from __future__ import annotations

import re

import discord
from discord.ui import View, Button, Select, Modal, TextInput
from datetime import datetime, timezone, timedelta

from bot.data.raid_entry import allows_party, check_difficulty, check_entry, requirement_text
from bot.data.raids import (
    RAIDS, get_applicable_raids, get_difficulty_info, party_difficulties, recruit_order,
    SUPPORT_CLASSES, PROFICIENCY,
)
import bot.database.manager as db
from bot.database.schema_invites import end_invite, get_invited_ids
import bot.api.lostark as loa
from bot.services.expedition import (
    register_character_auto_detect,
    remove_character_and_leave_parties,
    sync_characters_for_discord_id,
)
from bot.services.guest import lookup_guest_character

KST = timezone(timedelta(hours=9))

COMPANION_ONLY = "노말은 동료 모드 전용이라 공대를 열 수 없습니다. 하드 이상을 골라주세요."


def _ineligible_lines(result: dict) -> str:
    """참여 가능한 캐릭터가 하나도 없을 때의 이유 — 참여하기 버튼과 초대 수락이 같은 문구를 쓴다."""
    lines: list[str] = []
    if result["level_too_low"]:
        need = requirement_text(result.get("min_level"), result.get("min_combat_power"))
        low = ", ".join(f"**{c['name']}** ({c['reason']})" for c in result["level_too_low"])
        lines.append(f"📉 입장 조건 미달 (최소 {need}): {low}")
    if result["gold_done"]:
        names = ", ".join(f"**{n}**" for n in result["gold_done"])
        lines.append(f"🏆 이번 주 골드 완료: {names}")
    if result["in_other_party"]:
        names = ", ".join(f"**{n}**" for n in result["in_other_party"])
        lines.append(f"⚔️ 다른 공대 참여 중: {names}")
    if result["no_cache"]:
        names = ", ".join(f"**{n}**" for n in result["no_cache"])
        lines.append(f"❓ 레벨 미확인: {names} — `/원정대`에서 동기화 후 다시 시도해주세요.")
    return "\n".join(lines) if lines else "(원인 불명)"


def _char_option(q: dict) -> discord.SelectOption:
    desc = f"{q['class']} | {q['level']:.0f}" + (f" | {q['note']}" if q.get("note") else "")
    return discord.SelectOption(label=q["name"], description=desc[:100], value=q["name"])


class PagedSelect(Select):
    """옵션이 25개(디스코드 Select 한도)를 넘으면 24개씩 끊고 마지막 칸을 "더 보기"로
    쓰는 Select. 한도를 넘는 옵션을 그대로 넣으면 디스코드가 400을 돌려 명령 자체가
    실패했다(캐릭터·초대 대상·구독이 많은 유저). on_select(interaction)는 기존 콜백과
    같은 시그니처 — 고른 값은 interaction.data["values"][0]로 그대로 읽으면 된다."""

    LIMIT = 25
    MORE_VALUE = "__more__"

    def __init__(self, options: list, on_select, *, placeholder: str | None = None, row: int | None = None, **kwargs) -> None:
        self._all_options = list(options)
        self._page = 0
        self._on_select_cb = on_select
        super().__init__(placeholder=placeholder, options=self._page_options(), row=row, **kwargs)

    def _pages(self) -> list:
        opts = self._all_options
        if len(opts) <= self.LIMIT:
            return [opts]
        size = self.LIMIT - 1
        return [opts[i:i + size] for i in range(0, len(opts), size)]

    def _page_options(self) -> list:
        pages = self._pages()
        page = list(pages[self._page % len(pages)])
        if len(pages) > 1:
            nxt = (self._page + 1) % len(pages)
            page.append(discord.SelectOption(
                label=f"▼ 더 보기 ({nxt + 1}/{len(pages)} 페이지)", value=self.MORE_VALUE,
            ))
        return page

    async def callback(self, interaction: discord.Interaction) -> None:
        values = (interaction.data or {}).get("values") or []
        if values and values[0] == self.MORE_VALUE:
            self._page = (self._page + 1) % len(self._pages())
            self.options = self._page_options()
            await interaction.response.edit_message(view=self.view)
            return
        await self._on_select_cb(interaction)


# ─────────────────────────────────────────────────────
# 파티 초대 — 응답 뷰 (ManageView에서 사용)
# ─────────────────────────────────────────────────────

async def _leave_party_core(bot: discord.Client, message_id: str, discord_id: str) -> tuple[bool, str | None]:
    """파티 나가기 핵심 로직 — 디스코드 "나가기" 버튼(PartyView._handle_leave)과 웹 API가
    공유. 리더가 나가면 다음 파티원에게 자동 위임(채널 공지 + 새 파티장 DM)하고, 아무도
    없으면 파티를 해체(채널 공지 + 스레드 아카이브/잠금)한다. 그 외의 경우 만석이었다가
    빈자리가 생기면 채널 공지 + 대기열(waitlist) 통지까지 처리한다 — 이전에는 웹 API로
    나가면 embed만 갱신되고 이 부수 효과들은 전혀 발생하지 않았다.
    반환: (success, 실패 사유 — 성공이면 None)."""
    party = await db.get_party(message_id)
    if db.is_ended(party):
        return False, "파티를 찾을 수 없습니다."

    is_leader = party["leader_id"] == discord_id
    was_full  = party["status"] == "full"
    removed = await db.leave_slot(message_id, discord_id)
    if not removed:
        return False, "파티에 참여하지 않았습니다."

    if is_leader:
        remaining = await db.get_party_slots(message_id)
        if remaining:
            new_leader = remaining[0]["discord_id"]
            await db.transfer_leader(message_id, new_leader)
            updated_party = await db.get_party(message_id)
            if bot and updated_party:
                await _refresh_party_embed_and_announce(bot, updated_party, was_full=was_full)
                try:
                    channel = bot.get_channel(int(updated_party["channel_id"]))
                    if channel is None:
                        channel = await bot.fetch_channel(int(updated_party["channel_id"]))
                    await channel.send(
                        f"👑 **파티장 변경** — <@{new_leader}>님이 새 파티장이 되었습니다."
                    )
                except discord.HTTPException:
                    pass
                await _send_dm(
                    bot, new_leader,
                    f"👑 **{updated_party['raid_name']} {updated_party['difficulty']}** "
                    f"공대의 파티장이 되었습니다!\n{_party_url(updated_party)}",
                    kind="leader_transferred", message_id=updated_party["message_id"],
                )
            return True, None

        await db.disband_party(message_id)
        if bot:
            try:
                from bot.ui.embeds import party_embed as _party_embed

                disbanded_party = {**party, "status": "disbanded"}
                channel = bot.get_channel(int(party["channel_id"]))
                if channel is None:
                    channel = await bot.fetch_channel(int(party["channel_id"]))
                msg = await channel.fetch_message(int(message_id))
                await msg.edit(embed=_party_embed(disbanded_party, []), view=None)
                raid_title = f"{party['raid_name']} {party['difficulty']}"
                await channel.send(f"🔒 **{raid_title}** 파티원이 모두 나가 공대가 종료되었습니다.")
                await channel.edit(archived=True, locked=True)
            except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                pass
        return True, None

    updated_party = await db.get_party(message_id)
    if bot and updated_party:
        await _refresh_party_embed_and_announce(bot, updated_party, was_full=was_full)

    return True, None


async def _after_join_core(
    bot: discord.Client, message_id: str, discord_id: str,
    character_name: str, character_class: str, role: str,
) -> None:
    """참여 직후 공통 후처리 — 대기열에서 제거, 임베드 갱신(예약 슬롯 포함), 만석이면 채널
    공지 + 파티원 웹 알림, 파티장에게 참여 DM(+웹 알림). 웹 참여 API, 디스코드 딜러 자동
    참여(_auto_join_dps), 역할 선택(RoleSelectView)이 모두 이 함수를 쓴다 — 예전엔 세 군데에
    각자 구현돼 있었다."""
    await db.remove_waitlist(message_id, discord_id)
    party = await db.get_party(message_id)
    if not bot or not party:
        return
    # 임베드 갱신을 리더 DM보다 먼저 — Discord 클라이언트가 즉시 반영하도록. interaction.channel이
    # 아니라 party의 실제 channel_id로 찾는다(공대 생성 직후 스레드 밖에서 참여하는 경우 대응).
    await _refresh_party_embed_with_reserved(bot, party)
    if party["status"] == "full":
        try:
            slots = await db.get_party_slots(message_id)
            channel = bot.get_channel(int(party["channel_id"])) or await bot.fetch_channel(int(party["channel_id"]))
            mentions = " ".join(f"<@{s['discord_id']}>" for s in slots)
            await channel.send(
                f"🎉 **{party['raid_name']} {party['difficulty']}** 파티가 완성되었습니다!\n{mentions}"
            )
        except Exception:
            pass
        await _notify_members_web(
            message_id, "party_full", f"{party['raid_name']} {party['difficulty']} 파티가 완성되었습니다.",
        )
    if party["leader_id"] != discord_id:
        raid_title = f"{party['raid_name']} {party['difficulty']}"
        role_icon = "🛡️" if role == "support" else "⚔️"
        await _send_dm(
            bot, party["leader_id"],
            f"{role_icon} **{raid_title}** 공대에 **{character_name}**({character_class})이(가) 참여했습니다!\n{_party_url(party)}",
            kind="member_joined", message_id=message_id,
        )


async def _after_invite_accept_core(
    bot: discord.Client, message_id: str, character_name: str, character_class: str,
    role: str, *, guest: bool = False, invite_row: dict | None = None, finalize_text: str | None = None,
) -> None:
    """초대 수락 직후 공통 후처리 — 웹 수락(_accept_invite_core)과 디스코드 수락 버튼 경로
    4곳(역할 선택/캐릭터 선택/캐릭터 1개 자동/게스트)이 공유. 파티장 알림을 _send_dm으로
    보내 웹 알림함에도 남긴다(예전 디스코드 경로는 DM만 보내 웹 알림이 빠졌다)."""
    party = await db.get_party(message_id)
    if not bot or not party:
        return
    if finalize_text and invite_row:
        await _finalize_invite_dm(bot, invite_row, finalize_text)
    await _refresh_party_embed_with_reserved(bot, party)
    role_text = "서포터" if role == "support" else "딜러"
    who = f"{character_class}, 게스트" if guest else f"{character_class}/{role_text}"
    await _send_dm(
        bot, party["leader_id"],
        f"✅ **{character_name}**({who})님이 **{party['raid_name']} {party['difficulty']}** 공대에 "
        f"참여했습니다!\n{_party_url(party)}",
        kind="member_joined", message_id=message_id,
    )


async def _refresh_party_embed_and_announce(
    client: discord.Client, party: dict, *, was_full: bool = False,
) -> None:
    """embed 갱신(_refresh_party_embed_with_reserved) + 만석이었다가 빈자리가 생긴
    경우의 채널 공지·대기열 통지 — PartyView._refresh_party와 동등한 부수 효과를
    interaction(discord.Message) 없이 bot+party만으로 수행한다."""
    await _refresh_party_embed_with_reserved(client, party)
    if was_full and party["status"] == "recruiting":
        try:
            channel = client.get_channel(int(party["channel_id"]))
            if channel is None:
                channel = await client.fetch_channel(int(party["channel_id"]))
            slots = await db.get_party_slots(party["message_id"])
            raid_title = f"{party['raid_name']} {party['difficulty']} {party['proficiency']}"
            await channel.send(
                f"📢 **{raid_title}** 파티에 빈 자리가 생겼습니다! "
                f"`{len(slots)}/{party['total_slots']}`"
            )
        except discord.HTTPException:
            pass
        await _notify_waitlist(client, party)


async def _switch_character_core(
    bot: discord.Client, message_id: str, discord_id: str, character_name: str
) -> dict:
    """참여 캐릭터 변경 핵심 로직 — 디스코드 "캐릭터 변경" 버튼과 웹 API가 공유.
    파티를 나갔다가 다시 들어올 필요 없이 현재 슬롯의 캐릭터만 교체한다.
    새 캐릭터가 같은 레이드·같은 주차의 다른 파티에 이미 참여 중이면(교체 자체는
    허용하되) 그 파티에서는 자동으로 나가게 해서 한 캐릭터가 같은 레이드에 중복
    참여하지 않도록 한다.

    반환: {"success": bool, "reason": str|None, "left_other_party": message_id|None}
    """
    party = await db.get_party(message_id)
    if db.is_ended(party):
        return {"success": False, "reason": "유효하지 않은 파티입니다.", "left_other_party": None}

    slots = await db.get_party_slots(message_id)
    current = next((s for s in slots if s["discord_id"] == discord_id), None)
    if not current:
        return {"success": False, "reason": "이 파티에 참여하고 있지 않습니다.", "left_other_party": None}
    if character_name == current["character_name"]:
        return {"success": False, "reason": "이미 이 캐릭터로 참여 중입니다.", "left_other_party": None}

    # 클라이언트가 보낸 후보를 그대로 믿지 않고 서버에서 다시 검증한다
    # (레벨/골드완료/캐시 여부는 eligibility와 동일 기준, 단 "타 공대 참여중"만 예외 허용).
    eligibility = await db.get_party_switch_eligibility(message_id, discord_id)
    if not eligibility["can_switch"]:
        return {"success": False, "reason": eligibility["reason"], "left_other_party": None}
    candidate = next((c for c in eligibility["candidates"] if c["name"] == character_name), None)
    if candidate is None:
        return {"success": False, "reason": "선택한 캐릭터는 참여 조건을 만족하지 않습니다.", "left_other_party": None}

    role = current["role"]
    if role == "support" and candidate["class"] not in SUPPORT_CLASSES:
        role = "dps"

    left_other_party: str | None = None
    if candidate["in_other_party"]:
        other_message_id = candidate["in_other_party"]["message_id"]
        ok, _ = await _leave_party_core(bot, other_message_id, discord_id)
        if ok:
            left_other_party = other_message_id

    await db.switch_party_character(message_id, discord_id, character_name, candidate["class"], role)

    updated_party = await db.get_party(message_id)
    if bot and updated_party:
        await _refresh_party_embed_with_reserved(bot, updated_party)

    return {"success": True, "reason": None, "left_other_party": left_other_party}


async def _switch_role_core(
    bot: discord.Client, message_id: str, discord_id: str, new_role: str
) -> dict:
    """참여 중인 슬롯의 역할(딜러/서포터)만 전환 — 캐릭터는 그대로 두고 파티를
    나갔다 재참여할 필요 없이 바꾼다. 디스코드 UI와 웹 API가 공유.

    반환: {"success": bool, "reason": str|None}"""
    success, message = await db.switch_party_role(message_id, discord_id, new_role)
    if not success:
        return {"success": False, "reason": message}

    party = await db.get_party(message_id)
    if bot and party:
        await _refresh_party_embed_with_reserved(bot, party)

    return {"success": True, "reason": None}


async def _create_invite_core(
    bot: discord.Client, message_id: str, leader_discord_id: str,
    target_discord_id: str, slot_number: int, leader_display_name: str | None = None,
) -> dict:
    """등록 유저 초대 생성 — Discord "초대" 버튼(InviteSlotSelectView._on_select)과
    웹 API가 공유. 리더/관리자만 가능, 슬롯 점유 여부와 대상이 이미 파티에
    있는지/이미 초대됐는지 검증한 뒤 DM으로 수락/거절 버튼을 보낸다.
    DM 발송에 실패하면(DM 비활성화) 초대를 롤백한다.
    leader_display_name: 디스코드 경로는 interaction.user.display_name(서버 닉네임)을
    그대로 넘겨준다 — bot.fetch_user()는 길드 멤버가 아닌 User를 반환해 닉네임이 아닌
    전역 사용자명이 나오므로, 넘겨받지 못했을 때만(웹 경로) fetch_user로 대체한다."""
    # 디스코드 ID는 숫자 문자열 — 아니면 초대 행이 저장된 뒤 int()에서 터져 슬롯이 예약 상태로 남았다
    target_discord_id = str(target_discord_id).strip()
    if not (target_discord_id.isascii() and target_discord_id.isdigit()):
        return {"success": False, "reason": "초대할 유저를 다시 골라주세요."}
    party = await db.get_party(message_id)
    err = _require_leader_or_admin(party, leader_discord_id)
    if err:
        return {"success": False, "reason": err}
    if party["status"] in db.ENDED_STATUSES:
        return {"success": False, "reason": "이미 종료된 파티입니다."}

    # 웹 폼이 난이도 변경 전 상태로 남아 있거나 직접 POST하면 정원 밖 번호가 올 수 있다 —
    # 정원 밖 슬롯에 들어간 사람은 임베드/웹 어디에도 안 그려지므로 여기서 막는다.
    if not (1 <= slot_number <= party["total_slots"]):
        return {"success": False, "reason": f"슬롯 번호는 1~{party['total_slots']} 사이여야 합니다."}

    slots = await db.get_party_slots(message_id)
    reserved = await db.get_reserved_slots(message_id)
    occupied = {s["slot_number"] for s in slots}
    if slot_number in occupied or slot_number in reserved:
        return {"success": False, "reason": "이미 사용 중인 슬롯입니다."}

    in_party_ids = {s["discord_id"] for s in slots} | await get_invited_ids(message_id) | {party["leader_id"]}
    if target_discord_id in in_party_ids:
        return {"success": False, "reason": "이미 파티에 참여했거나 초대된 유저입니다."}

    added = await db.create_invite(message_id, target_discord_id, slot_number)
    if not added:
        return {"success": False, "reason": "이미 초대된 유저입니다."}

    if not bot:
        return {"success": True, "reason": None}

    await _refresh_party_embed_with_reserved(bot, party)

    leader_name = leader_display_name
    if not leader_name:
        try:
            leader_user = await bot.fetch_user(int(leader_discord_id))
            leader_name = leader_user.display_name
        except (discord.NotFound, discord.HTTPException):
            leader_name = "공대장"

    raid_title = f"{party['raid_name']} {party['difficulty']} {party['proficiency']}"
    try:
        target_user = await bot.fetch_user(int(target_discord_id))
        dm_message = await target_user.send(
            f"⚔️ **{leader_name}**님이 **{raid_title}** 공대 **{slot_number}번** 슬롯에 초대했습니다!\n"
            f"일정: **{party['scheduled_time']}** | {_party_url(party)}\n\n"
            f"자리는 1시간 동안 맡아 둡니다. 그 뒤에도 공대 시작 전까지 빈 자리가 있으면 수락할 수 있습니다.\n"
            f"참여 의사를 알려주세요:",
            view=InviteResponseView(message_id, party, target_discord_id, client=bot),
        )
        # 웹에서 수락/거절하거나 만료됐을 때 이 DM의 버튼을 정리할 수 있도록 위치를 남긴다
        # (버튼으로 응답하는 경로는 interaction으로 스스로 편집하므로 이 값이 없어도 된다)
        try:
            await db.set_invite_dm_message(
                message_id, target_discord_id, str(dm_message.channel.id), str(dm_message.id),
            )
        except Exception:
            pass
        await db.add_web_notification(
            target_discord_id, "invited", message_id,
            f"{leader_name}님이 {raid_title} 공대 {slot_number}번 슬롯에 초대했습니다. 초대함에서 수락하거나 거절할 수 있습니다.",
        )
    except (discord.NotFound, discord.Forbidden, discord.HTTPException):
        await db.delete_invite(message_id, target_discord_id)
        await _refresh_party_embed_with_reserved(bot, party)
        return {"success": False, "reason": "해당 유저의 DM이 비활성화되어 있습니다."}

    return {"success": True, "reason": None}


async def _accept_invite_core(
    bot: discord.Client, message_id: str, discord_id: str,
    character_name: str, role: str,
) -> dict:
    """초대 수락 — 웹 전용(디스코드는 단계별 위저드 뷰로 이미 동일 로직을 쓴다:
    InviteResponseView.accept → InviteRoleSelectView/InviteCharSelectView). 웹은
    캐릭터+역할을 폼 하나로 한 번에 받는다. 참여 규칙 검증(db.get_party_join_eligibility)과
    슬롯 배정(db.assign_invite_slot)은 디스코드 경로와 동일한 함수를 그대로 쓴다."""
    party = await db.get_party(message_id)
    if db.is_ended(party):
        return {"success": False, "reason": "이미 종료된 공대입니다."}

    eligibility = await db.get_party_join_eligibility(message_id, discord_id, via_invite=True)
    if not eligibility["can_join"]:
        return {"success": False, "reason": eligibility["reason"]}

    match = next((q for q in eligibility["qualifying"] if q["name"] == character_name), None)
    if not match:
        return {"success": False, "reason": "참여 가능한 캐릭터 목록에 없습니다."}

    if role not in ("dps", "support"):
        role = "dps"
    if role == "support" and match["class"] not in SUPPORT_CLASSES:
        return {"success": False, "reason": f"{match['class']}은(는) 서포터 역할을 맡을 수 없습니다."}

    invite_row = await db.get_invite(message_id, discord_id)
    ok, msg = await db.assign_invite_slot(message_id, discord_id, match["name"], match["class"], role)
    if not ok:
        return {"success": False, "reason": msg}

    await _after_invite_accept_core(
        bot, message_id, match["name"], match["class"], role,
        invite_row=invite_row,
        finalize_text=(
            f"✅ (웹에서) **{match['name']}**({match['class']})로 "
            f"**{party['raid_name']} {party['difficulty']}** 공대에 참여했습니다."
        ),
    )
    return {"success": True, "reason": None}


async def _decline_invite_core(
    bot: discord.Client, message_id: str, discord_id: str, *, finalize_dm: bool = True,
) -> dict:
    """초대 거절 — Discord InviteResponseView.거절과 웹 API가 공유.
    finalize_dm: 웹 경로는 DM의 수락/거절 버튼을 여기서 정리한다. 버튼 경로는 interaction으로
    그 메시지를 직접 편집하므로 False를 넘긴다."""
    party = await db.get_party(message_id)
    if not party:
        return {"success": False, "reason": "파티를 찾을 수 없습니다."}
    invite_row = await db.get_invite(message_id, discord_id)
    if not invite_row or not await end_invite(message_id, discord_id, "declined"):
        return {"success": False, "reason": "초대 정보를 찾을 수 없습니다."}
    if bot:
        if finalize_dm:
            await _finalize_invite_dm(bot, invite_row, "❌ (웹에서) 초대를 거절했습니다.")
        await _refresh_party_embed_with_reserved(bot, party)
        await _send_dm(
            bot, party["leader_id"],
            f"❌ <@{discord_id}>님이 **{party['raid_name']} {party['difficulty']}** 초대를 거절했습니다.\n"
            f"{_party_url(party)}",
            kind="invite_declined", message_id=message_id,
        )

    return {"success": True, "reason": None}


async def _post_comment_core(
    bot: discord.Client, message_id: str, discord_id: str,
    display_name: str, avatar_url: str, content: str,
) -> dict:
    """웹에서 쓴 댓글 저장 + 디스코드 스레드로 릴레이. 저장과 릴레이를 분리한다 —
    릴레이가 실패해도(스레드 잠김 등) 웹 화면에는 댓글이 남아야 한다."""
    from bot.services.comment_bridge import relay_comment_to_discord

    party = await db.get_party(message_id)
    if not party:
        return {"success": False, "reason": "파티를 찾을 수 없습니다."}
    if party["status"] in db.ENDED_STATUSES:
        return {"success": False, "reason": "이미 종료된 공대라 댓글을 남길 수 없습니다."}

    # 웹훅 릴레이에는 세션의 전역 계정명/아바타 대신, 조회되면 서버 별명/서버 프사를 쓴다.
    relay_display_name, relay_avatar_url = display_name, avatar_url
    guild = bot.get_guild(int(party["guild_id"])) if bot and party.get("guild_id") else None
    member = guild.get_member(int(discord_id)) if guild else None
    if member:
        relay_display_name = member.display_name
        relay_avatar_url = str(member.display_avatar.url)

    relayed, relay_reason, relay_message_id = True, None, None
    if bot:
        relayed, relay_reason, relay_message_id = await relay_comment_to_discord(
            bot, party, relay_display_name, relay_avatar_url, content
        )

    await db.add_party_comment(
        message_id, discord_id, display_name, content, source="web", discord_message_id=relay_message_id
    )

    return {"success": True, "relayed": relayed, "relay_reason": relay_reason}


async def _delete_comment_core(bot: discord.Client, message_id: str, comment_id: int, discord_id: str) -> dict:
    """웹 댓글 삭제 + 릴레이됐던 디스코드 메시지 삭제. 디스코드 쪽 삭제가 실패해도(메시지가 이미
    지워졌거나 권한 문제) 웹 삭제 자체는 성공으로 처리한다 — 릴레이 실패해도 웹 저장은 남기는
    _post_comment_core와 같은 철학."""
    from bot.services.comment_bridge import delete_relayed_message

    deleted, discord_message_id = await db.delete_party_comment(comment_id, discord_id)
    if not deleted:
        return {"success": False, "reason": "댓글을 찾을 수 없거나 삭제 권한이 없습니다."}

    if bot and discord_message_id:
        party = await db.get_party(message_id)
        if party:
            await delete_relayed_message(bot, party, discord_message_id)

    return {"success": True}


def _require_leader(party: dict | None, discord_id: str, *, as_admin: bool = False) -> str | None:
    """파티가 없거나 리더가 아니면 에러 사유 문자열, 문제없으면 None.
    디스코드 ⚙️관리 패널(_handle_manage)과 웹 API가 공유.
    as_admin: X-API-Key 관리자 API(Electron 앱)처럼 호출 주체가 이미 관리자로 인증된
    경로에서만 True — 요청 바디의 discord_id로는 절대 켜지지 않는다."""
    if not party:
        return "파티를 찾을 수 없습니다."
    if as_admin:
        return None
    if party["leader_id"] != discord_id:
        return "파티장만 사용할 수 있습니다."
    return None


def _require_admin(discord_id: str, *, as_admin: bool = False) -> str | None:
    """관리자 전용 액션(클리어 되돌리기 등) 검증 — bot.services.permissions.require_admin과 동일."""
    if as_admin:
        return None
    from bot.services.permissions import require_admin
    return require_admin(discord_id)


def _require_leader_or_admin(party: dict | None, discord_id: str, *, as_admin: bool = False) -> str | None:
    """파티장이거나 관리자(ADMIN_DISCORD_IDS)면 통과 — 관리자가 파티장 없이도
    강제 마감/재개/강퇴/위임/일정변경을 대신할 수 있어야 해서 _require_leader를
    느슨하게 확장한 버전. 클리어/취소/클리어되돌리기처럼 더 신중해야 하는
    액션에는 안 쓴다(각각 리더 전용 또는 관리자 전용으로 따로 둔다)."""
    if not party:
        return "파티를 찾을 수 없습니다."
    if as_admin or party["leader_id"] == discord_id:
        return None
    if _require_admin(discord_id) is None:
        return None
    return "파티장만 사용할 수 있습니다."


async def _log_party_admin_action(
    party: dict, discord_id: str, action: str, verb: str, *,
    as_admin: bool = False, source: str | None = None, log_admin: bool = True,
    admin_only: bool = False, undo: dict | None = None, detail: dict | None = None,
) -> None:
    """파티 코어가 "관리자로서" 한 일을 관리자 활동 기록에 남긴다. 파티장이 자기 공대에 한
    일은 관리자 활동이 아니라 남기지 않는다(admin_only 액션 — 클리어 되돌리기·파티 종료 — 은 항상)."""
    if not log_admin or not party:
        return
    if not admin_only and not as_admin and party.get("leader_id") == discord_id:
        return
    from bot.services.admin_log import record_admin_action, resolve_source

    await record_admin_action(
        discord_id, resolve_source(as_admin, source), action,
        f"{party.get('raid_name')} {party.get('difficulty')} 공대 {verb}",
        target=party.get("message_id"), detail=detail, undo=undo,
    )


async def _close_party_core(
    bot: discord.Client, message_id: str, discord_id: str, *, as_admin: bool = False,
    source: str | None = None, log_admin: bool = True,
) -> dict:
    """모집 마감 — 디스코드 관리 패널과 웹 API가 공유. 관리자는 파티장이 아니어도
    가능(파티장 없이 개입해야 하는 경우 대응)."""
    party = await db.get_party(message_id)
    err = _require_leader_or_admin(party, discord_id, as_admin=as_admin)
    if err:
        return {"success": False, "reason": err}
    if party["status"] == "closed" or party["status"] in db.ENDED_STATUSES:
        return {"success": False, "reason": "처리할 수 없는 상태입니다."}

    await db.close_party(message_id)
    await _log_party_admin_action(
        party, discord_id, "party.close", "강제 마감", as_admin=as_admin, source=source, log_admin=log_admin,
        undo={"type": "party_reopen", "message_id": message_id},
    )
    updated = await db.get_party(message_id)
    if bot and updated:
        await _refresh_party_embed_with_reserved(bot, updated)
    return {"success": True, "reason": None}


async def _reopen_party_core(
    bot: discord.Client, message_id: str, discord_id: str, *, as_admin: bool = False,
    source: str | None = None, log_admin: bool = True,
) -> dict:
    """모집 재개 — 디스코드 관리 패널과 웹 API가 공유. 관리자는 파티장이 아니어도 가능."""
    party = await db.get_party(message_id)
    err = _require_leader_or_admin(party, discord_id, as_admin=as_admin)
    if err:
        return {"success": False, "reason": err}
    if party["status"] != "closed":
        return {"success": False, "reason": "처리할 수 없는 상태입니다."}

    await db.reopen_party(message_id)
    await _log_party_admin_action(
        party, discord_id, "party.reopen", "모집 재개", as_admin=as_admin, source=source, log_admin=log_admin,
        undo={"type": "party_close", "message_id": message_id},
    )
    updated = await db.get_party(message_id)
    if bot and updated:
        await _refresh_party_embed_with_reserved(bot, updated)
        await _notify_waitlist(bot, updated)
    return {"success": True, "reason": None}


async def _clear_party_core(
    bot: discord.Client, message_id: str, discord_id: str, *, as_admin: bool = False,
) -> dict:
    """클리어 처리(레이드 체크 자동완료 + 파티 종료) — 디스코드 관리 패널, 웹 API, 관리자
    API(as_admin=True)가 공유. 관리자는 파티장이 아니어도 가능.
    반환: {"success", "reason", "cleared_count"}"""
    party = await db.get_party(message_id)
    err = _require_leader_or_admin(party, discord_id, as_admin=as_admin)
    if err:
        return {"success": False, "reason": err}
    if party["status"] in db.ENDED_STATUSES:
        return {"success": False, "reason": "이미 종료된 파티입니다."}

    slots = await db.get_party_slots(message_id)
    if not slots:
        return {"success": False, "reason": "파티원이 없어 클리어 처리할 수 없습니다."}

    count = await db.complete_raid_for_party(message_id)
    await db.disband_party(message_id, cleared=True)
    disbanded_party = {**party, "status": "disbanded"}

    if bot:
        from bot.ui.embeds import party_embed
        try:
            channel = bot.get_channel(int(party["channel_id"])) or await bot.fetch_channel(int(party["channel_id"]))
            msg = await channel.fetch_message(int(message_id))
            await msg.edit(embed=party_embed(disbanded_party, slots), view=None)
            raid_title = f"{party['raid_name']} {party['difficulty']}"
            mentions = " ".join(f"<@{s['discord_id']}>" for s in slots)
            await channel.send(
                f"🏆 **{raid_title}** 클리어!\n{mentions}\n"
                f"파티원 **{count}명**의 레이드 체크가 자동 완료되었습니다."
            )
            await channel.edit(archived=True, locked=True)
        except (discord.NotFound, discord.Forbidden, discord.HTTPException):
            pass

    return {"success": True, "reason": None, "cleared_count": count}


async def _unlock_party_thread(bot: discord.Client, party: dict) -> tuple[bool, str | None]:
    """클리어 처리로 잠긴/아카이브된 스레드를 다시 연다 — 관리자 API(parties.py)와 공유."""
    try:
        channel = bot.get_channel(int(party["channel_id"])) or await bot.fetch_channel(int(party["channel_id"]))
        await channel.edit(archived=False, locked=False)
        return True, None
    except (discord.NotFound, discord.Forbidden):
        return False, "채널을 찾을 수 없거나 권한이 없습니다."
    except discord.HTTPException as e:
        return False, str(e)


async def _unlock_party_thread_core(bot: discord.Client, message_id: str, discord_id: str) -> dict:
    """스레드 잠금 해제 — 관리자 전용(관리자 앱의 🔓 잠금 해제). 클리어된 공대의
    스레드를 파티장이 다시 쓸 수 있게 열어준다."""
    err = _require_admin(discord_id)
    if err:
        return {"success": False, "reason": err}
    party = await db.get_party(message_id)
    if not party:
        return {"success": False, "reason": "파티를 찾을 수 없습니다."}
    if not bot:
        return {"success": False, "reason": "봇이 준비되지 않았습니다."}
    ok, reason = await _unlock_party_thread(bot, party)
    return {"success": ok, "reason": reason}


async def _admin_disband_party_core(
    bot: discord.Client, message_id: str, discord_id: str, *, as_admin: bool = False,
    source: str | None = None, log_admin: bool = True,
) -> dict:
    """파티 종료(스레드 유지) — 관리자 전용(관리자 앱의 ⚫ 파티 종료). 취소(purge,
    스레드 삭제)와 달리 상태만 '종료됨'으로 바꾸고 기록과 스레드는 남긴다."""
    err = _require_admin(discord_id, as_admin=as_admin)
    if err:
        return {"success": False, "reason": err}
    party = await db.get_party(message_id)
    if not party:
        return {"success": False, "reason": "파티를 찾을 수 없습니다."}
    if party["status"] in db.ENDED_STATUSES:
        return {"success": False, "reason": "이미 종료된 파티입니다."}

    await db.disband_party(message_id)
    await _log_party_admin_action(
        party, discord_id, "party.disband", "관리자 종료", as_admin=as_admin, source=source,
        log_admin=log_admin, admin_only=True,
    )
    updated = await db.get_party(message_id)
    if bot and updated:
        await _refresh_party_embed_with_reserved(bot, updated)
        try:
            channel = bot.get_channel(int(updated["channel_id"])) or await bot.fetch_channel(int(updated["channel_id"]))
            await channel.send("⚫ 관리자가 이 파티를 종료했습니다.")
        except Exception:
            pass
    return {"success": True}


async def _admin_notify_party_core(
    bot: discord.Client, message_id: str, discord_id: str, content: str,
) -> dict:
    """파티원 전체에게 수동 DM — 관리자 전용(관리자 앱의 📨 공지 DM)."""
    from bot.services.broadcast import dm_party_members

    err = _require_admin(discord_id)
    if err:
        return {"success": False, "reason": err}
    content = (content or "").strip()
    if not content:
        return {"success": False, "reason": "보낼 내용을 입력해주세요."}
    party = await db.get_party(message_id)
    if not party:
        return {"success": False, "reason": "파티를 찾을 수 없습니다."}
    if not bot:
        return {"success": False, "reason": "봇이 준비되지 않았습니다."}
    sent, total = await dm_party_members(bot, message_id, content)
    if total == 0:
        return {"success": False, "reason": "파티원이 없습니다."}
    return {"success": True, "sent": sent, "total": total}


async def _admin_revert_clear_core(
    bot: discord.Client, message_id: str, discord_id: str, *, source: str | None = None,
) -> dict:
    """클리어 취소(되돌리기) — 관리자 전용. 실수로 클리어를 눌렀을 때 상태를 파티완성/
    모집중으로 되돌리고, 같이 기록된 파티원 전체의 레이드 완료 체크도 취소한다
    (상태만 되돌리면 "모집중"인데 이번 주 완료로 체크된 모순 상태가 남는다).

    의도적으로 파티장은 못 쓰게 막고 관리자 전용으로 뒀다(_require_admin, 파티장도
    되는 _require_leader_or_admin이 아님) — 이미 끝난 클리어를 당사자가 스스로
    되돌리게 하면 남용 소지가 있다는 요청에 따른 것.

    주간 리셋으로 이미 party_history로 purge된 파티는(원본 채널 정보까지 없어져)
    되돌릴 수 없다 — get_party가 None을 반환하므로 여기서 걸러진다.

    클리어로 끝난 공대(cleared_at 기록)만 받는다 — 파티원이 모두 나가 끝났거나 관리자가
    종료한 'disbanded', 기한 만료 'expired'는 클리어가 아니라 되돌릴 대상이 아니다.
    완료 기록은 그 클리어가 새로 만든 행(party_clear_completions)만 지운다 — 예전엔
    (레이드, 난이도, 주차)로 지워서 다른 공대·수동 체크로 얻은 기록까지 같이 지워졌다."""
    err = _require_admin(discord_id)
    if err:
        return {"success": False, "reason": err}

    party = await db.get_party(message_id)
    if not party:
        return {"success": False, "reason": "이미 정리된 파티라 되돌릴 수 없습니다."}
    if party["status"] != "disbanded" or not party.get("cleared_at"):
        return {"success": False, "reason": "클리어 상태가 아닙니다."}

    new_status = await db.revert_disbanded_party(message_id)
    if not new_status:
        return {"success": False, "reason": "되돌리지 못했습니다."}
    reverted = await db.revert_party_clear_completions(message_id)
    await _log_party_admin_action(
        party, discord_id, "party.revert_clear", "클리어 되돌리기", source=source, admin_only=True,
        detail={"new_status": new_status, "reverted_completions": reverted},
    )

    updated = await db.get_party(message_id)
    if bot and updated:
        await _refresh_party_embed_with_reserved(bot, updated)
        try:
            channel = bot.get_channel(int(updated["channel_id"])) or await bot.fetch_channel(int(updated["channel_id"]))
            await channel.edit(archived=False, locked=False)
            await channel.send("↩️ 관리자가 클리어 처리를 취소했습니다. 파티가 다시 진행됩니다.")
        except (discord.NotFound, discord.Forbidden, discord.HTTPException):
            pass

    return {"success": True, "reason": None, "new_status": new_status}


async def _cancel_party_core(
    bot: discord.Client, message_id: str, discord_id: str, reason: str | None,
    *, as_admin: bool = False,
) -> dict:
    """파티 취소(이력만 보관하고 완전 삭제) — 디스코드 관리 패널과 웹 API, 관리자
    API(as_admin=True)가 공유. DB만 지우고 스레드를 남기는 일이 없도록 스레드 삭제까지 한다."""
    party = await db.get_party(message_id)
    err = _require_leader(party, discord_id, as_admin=as_admin)
    if err:
        return {"success": False, "reason": err}
    if party["status"] in db.ENDED_STATUSES:
        return {"success": False, "reason": "이미 종료된 파티입니다."}

    slots = await db.get_party_slots(message_id)
    raid_title = f"{party['raid_name']} {party['difficulty']}"
    reason_text = (reason or "").strip()

    await db.purge_party(message_id, archived_status="cancelled")

    if bot:
        dm_content = f"❌ **{raid_title}** 공대가 파티장에 의해 취소되었습니다."
        if reason_text:
            dm_content += f"\n📌 사유: {reason_text}"
        for s in slots:
            if s["discord_id"] != party["leader_id"]:
                await _send_dm(bot, s["discord_id"], dm_content, kind="cancelled", message_id=None)

        from bot.ui.embeds import party_embed
        try:
            channel = bot.get_channel(int(party["channel_id"])) or await bot.fetch_channel(int(party["channel_id"]))
            cancelled_party = {**party, "status": "disbanded"}
            msg = await channel.fetch_message(int(message_id))
            await msg.edit(embed=party_embed(cancelled_party, slots), view=None)
            await channel.delete()
        except (discord.NotFound, discord.Forbidden, discord.HTTPException):
            pass

    return {"success": True, "reason": None}


async def _kick_member_core(
    bot: discord.Client, message_id: str, discord_id: str, target_discord_id: str,
    *, as_admin: bool = False, source: str | None = None,
) -> dict:
    """강제 퇴장 — 디스코드 관리 패널과 웹 API가 공유.

    통합 전엔 웹 쪽만 _refresh_party_embed_with_reserved(대기열 알림 없음)를 써서,
    만석이었다가 빈자리가 생겨도 대기열에 알림이 안 가는 차이가 있었다(디스코드는
    _refresh_party 안에서 처리하고 있었음) — leave와 동일하게
    _refresh_party_embed_and_announce로 통일해서 양쪽 다 알림이 가게 고쳤다.
    이미 종료된 파티에서 강제 퇴장을 막는 것도 디스코드에만 있던 체크라 같이 맞췄다.
    관리자는 파티장이 아니어도 가능."""
    party = await db.get_party(message_id)
    err = _require_leader_or_admin(party, discord_id, as_admin=as_admin)
    if err:
        return {"success": False, "reason": err}
    if party["status"] in db.ENDED_STATUSES:
        return {"success": False, "reason": "이미 종료된 파티입니다."}
    if target_discord_id == discord_id:
        return {"success": False, "reason": "본인은 강제 퇴장시킬 수 없습니다."}

    raid_title = f"{party['raid_name']} {party['difficulty']}"
    if target_discord_id == party["leader_id"]:
        # 관리자가 파티장을 내보내는 경우 — 나가기와 같은 경로로 다음 파티원에게 위임
        # (아무도 없으면 종료)해서 leader_id가 파티에 없는 사람을 가리키지 않게 한다.
        leader_slot = next((x for x in await db.get_party_slots(message_id) if x["discord_id"] == target_discord_id), None)
        ok, reason = await _leave_party_core(bot, message_id, target_discord_id)
        if not ok:
            return {"success": False, "reason": "파티원을 찾을 수 없습니다."}
        await _log_kick(party, discord_id, target_discord_id, as_admin, source, leader_slot)
        if bot:
            await _send_dm(
                bot, target_discord_id,
                f"⚠️ **{raid_title}** 공대에서 관리자에 의해 퇴장되었습니다.",
                kind="kicked", message_id=message_id,
            )
        return {"success": True, "reason": None}

    was_full = party["status"] == "full"
    kicked_slot = next((x for x in await db.get_party_slots(message_id) if x["discord_id"] == target_discord_id), None)
    removed = await db.leave_slot(message_id, target_discord_id)
    if not removed:
        return {"success": False, "reason": "파티원을 찾을 수 없습니다."}
    await _log_kick(party, discord_id, target_discord_id, as_admin, source, kicked_slot)

    if bot:
        await _send_dm(
            bot, target_discord_id,
            f"⚠️ **{raid_title}** 공대에서 파티장에 의해 퇴장되었습니다.",
            kind="kicked", message_id=message_id,
        )
        updated = await db.get_party(message_id)
        if updated:
            await _refresh_party_embed_and_announce(bot, updated, was_full=was_full)

    return {"success": True, "reason": None}


async def _log_kick(
    party: dict, discord_id: str, target_discord_id: str, as_admin: bool, source: str | None,
    slot: dict | None = None,
) -> None:
    who = (slot or {}).get("character_name")
    if not who:
        from bot.services.admin_log import actor_name
        who = await actor_name(target_discord_id)
    await _log_party_admin_action(
        party, discord_id, "party.kick", f"{who} 강퇴", as_admin=as_admin, source=source,
        detail={"target_discord_id": target_discord_id},
    )


# _reschedule_party_core의 memo 자리에 넘기면 메모를 건드리지 않는다(웹이 메모를 따로
# 저장하게 바뀐 뒤 일정 변경 요청에 memo가 빠져 오는 경우). None은 여전히 "메모 지우기".
MEMO_UNCHANGED = object()


async def _reschedule_party_core(
    bot: discord.Client, message_id: str, discord_id: str, dt_kst: datetime, memo,
    *, source: str | None = None,
) -> dict:
    """일정/메모 변경 — 디스코드 관리 패널과 웹 API가 공유. 날짜 입력 파싱(디스코드는
    한글 축약 표기, 웹은 ISO 문자열)은 각자 호출부에서 끝내고, 이미 KST datetime으로
    변환된 값을 넘겨받는다.

    통합 전엔 디스코드만 파티원(리더 제외)에게 일정 변경 DM을 보내고 웹은 안 보냈다 —
    양쪽 다 DM이 가도록 맞췄다. 관리자는 파티장이 아니어도 가능(파티장이 일정 변경을
    안 챙기는 경우 관리자가 대신 조정할 수 있어야 한다는 요청으로 추가)."""
    party = await db.get_party(message_id)
    err = _require_leader_or_admin(party, discord_id)
    if err:
        return {"success": False, "reason": err}
    if party["status"] in db.ENDED_STATUSES:
        return {"success": False, "reason": "이미 종료된 파티입니다."}
    if dt_kst < datetime.now(KST):
        return {"success": False, "reason": "과거 날짜로는 변경할 수 없습니다."}

    scheduled_time = _format_schedule(dt_kst)
    await db.update_party_schedule(message_id, scheduled_time, dt_kst.isoformat())
    if memo is MEMO_UNCHANGED:
        memo = None  # 아래 DM의 "사유"로 기존 메모를 다시 보내지 않는다
    else:
        await db.update_party_memo(message_id, memo)
    await _log_party_admin_action(
        party, discord_id, "party.reschedule", f"일정 변경 ({party.get('scheduled_time')} → {scheduled_time})",
        source=source, detail={"from": party.get("scheduled_datetime"), "to": dt_kst.isoformat()},
    )
    updated = await db.get_party(message_id)

    if bot and updated:
        await _refresh_party_embed_with_reserved(bot, updated)
        try:
            channel = bot.get_channel(int(updated["channel_id"])) or await bot.fetch_channel(int(updated["channel_id"]))
            await channel.send(f"📅 일정이 **{scheduled_time}**으로 변경되었습니다.")
        except Exception:
            pass

        raid_title = f"{updated['raid_name']} {updated['difficulty']}"
        link = _party_url(updated)
        leader_id = updated["leader_id"]
        slots = await db.get_party_slots(message_id)
        reason_text = f"\n📝 사유: {memo}" if memo else ""
        for s in slots:
            if s["discord_id"] != leader_id:
                await _send_dm(
                    bot, s["discord_id"],
                    f"📅 **{raid_title}** 공대 일정이 변경되었습니다.\n"
                    f"새 일정: **{scheduled_time}**{reason_text}\n{link}",
                    kind="rescheduled", message_id=message_id,
                )
        _rename_party_thread_later(bot, updated)

    return {"success": True, "reason": None, "scheduled_time": scheduled_time}


async def _update_party_memo_core(
    bot: discord.Client, message_id: str, discord_id: str, memo: str | None,
    *, source: str | None = None,
) -> dict:
    """메모만 변경 — 웹 공대 상세의 메모 저장. 권한·종료 검사와 관리자 기록은 일정 변경과
    같고, 디스코드 임베드는 갱신하지만 파티원 DM·스레드 공지는 보내지 않는다(일정이
    바뀐 게 아니라서). 빈 문자열/None이면 메모를 지운다."""
    party = await db.get_party(message_id)
    err = _require_leader_or_admin(party, discord_id)
    if err:
        return {"success": False, "reason": err}
    if party["status"] in db.ENDED_STATUSES:
        return {"success": False, "reason": "이미 종료된 파티입니다."}
    memo = (memo or "").strip()[:150] or None

    await db.update_party_memo(message_id, memo)
    await _log_party_admin_action(
        party, discord_id, "party.memo", "메모 변경" if memo else "메모 삭제",
        source=source, detail={"from": party.get("memo"), "to": memo},
    )
    updated = await db.get_party(message_id)
    if bot and updated:
        await _refresh_party_embed_with_reserved(bot, updated)
    return {"success": True, "reason": None, "memo": memo}


async def _edit_party_difficulty_core(
    bot: discord.Client, message_id: str, discord_id: str, difficulty: str, proficiency: str,
    *, source: str | None = None,
) -> dict:
    """난이도/숙련도 변경 — 디스코드 관리 패널과 웹 API가 공유. 파티장뿐 아니라
    관리자도 가능(reschedule과 동일). 숙련도는 정원/레벨에 영향이 없어 항상 바꿀 수
    있지만, 난이도는 새 정원/레벨 요건에 현재 참여자가 다 맞아야만 바꿀 수 있다 —
    슬롯 재배치는 하지 않고 정원/레벨 검증만 한다(트라이→숙련처럼 인원 그대로
    유지한 채 전환하는 게 목적)."""
    party = await db.get_party(message_id)
    err = _require_leader_or_admin(party, discord_id)
    if err:
        return {"success": False, "reason": err}
    if party["status"] in db.ENDED_STATUSES:
        return {"success": False, "reason": "이미 종료된 파티입니다."}

    diff_info = get_difficulty_info(party["raid_name"], difficulty)
    if not diff_info:
        return {"success": False, "reason": "존재하지 않는 난이도입니다."}
    if difficulty != party["difficulty"] and not allows_party(diff_info):
        return {"success": False, "reason": COMPANION_ONLY}
    new_total_slots, new_min_level = diff_info["total_slots"], diff_info["min_level"]

    filled = await db.get_party_slot_item_levels(message_id)
    if len(filled) > new_total_slots:
        return {
            "success": False,
            "reason": f"현재 참여 인원({len(filled)}명)이 새 난이도의 정원({new_total_slots}명)보다 많습니다.",
        }
    # 인원 수가 맞아도 슬롯 "번호"가 새 정원을 넘으면 임베드/웹이 그 슬롯을 그리지 않아
    # 참여자가 화면에서 사라진다(둘 다 1..total_slots만 그림). 재배치는 분할 파티(1파티/
    # 2파티) 그룹 규칙과 충돌할 수 있어 하지 않고, 누가 몇 번인지 알려주며 거부한다.
    slots = await db.get_party_slots(message_id)
    reserved = await db.get_reserved_slots(message_id)
    out_of_range = [
        f"{s['slot_number']}번 슬롯 {s['character_name']}" for s in slots if s["slot_number"] > new_total_slots
    ]
    out_of_range += [f"{n}번 슬롯 초대 대기" for n in sorted(reserved) if n > new_total_slots]
    if out_of_range:
        return {
            "success": False,
            "reason": (
                f"새 난이도의 정원({new_total_slots}명)을 벗어난 슬롯이 있습니다: {', '.join(out_of_range)} — "
                "먼저 퇴장/이동시키거나 초대가 만료된 뒤 다시 시도해주세요."
            ),
        }
    short = [(f["character_name"], check_difficulty(f, diff_info)) for f in filled]
    short = [f"{name}({entry['reason']})" for name, entry in short if not entry["ok"]]
    if short:
        need = requirement_text(new_min_level, diff_info.get("min_combat_power"))
        return {
            "success": False,
            "reason": f"새 난이도의 입장 조건(최소 {need})에 못 미치는 파티원이 있습니다: {', '.join(short)}",
        }

    await db.update_party_difficulty(message_id, difficulty, proficiency, new_total_slots, new_min_level)
    await _log_party_admin_action(
        party, discord_id, "party.difficulty",
        f"난이도 변경 ({party.get('difficulty')} {party.get('proficiency')} → {difficulty} {proficiency})",
        source=source,
    )
    updated = await db.get_party(message_id)

    if bot and updated:
        await _refresh_party_embed_with_reserved(bot, updated)
        try:
            channel = bot.get_channel(int(updated["channel_id"])) or await bot.fetch_channel(int(updated["channel_id"]))
            await channel.send(f"🛠️ 난이도/숙련도가 **{updated['difficulty']} {updated['proficiency']}**로 변경되었습니다.")
        except Exception:
            pass

        raid_title = f"{updated['raid_name']} {updated['difficulty']}"
        link = _party_url(updated)
        leader_id = updated["leader_id"]
        for f in filled:
            if f["discord_id"] != leader_id:
                await _send_dm(
                    bot, f["discord_id"],
                    f"🛠️ **{raid_title}** 공대의 난이도/숙련도가 변경되었습니다.\n{link}",
                    kind="difficulty_changed", message_id=message_id,
                )
        _rename_party_thread_later(bot, updated)

    return {"success": True}


# 백그라운드 태스크 참조 보관 — asyncio는 태스크를 약한 참조로만 들고 있어서 참조를 안
# 잡아두면 실행 중에 가비지 컬렉션될 수 있다.
_BACKGROUND_TASKS: set = set()


def _spawn_background(coro, label: str):
    """응답을 기다리게 할 필요 없는 디스코드 작업(스레드 이름 변경, 구독 DM 등)을 뒤로 돌린다.
    실패해도 호출자에게 영향 없이 로그만 남긴다."""
    import asyncio

    async def runner():
        try:
            await coro
        except Exception as e:
            print(f"[백그라운드:{label}] 실패: {type(e).__name__}: {e}")

    task = asyncio.get_running_loop().create_task(runner())
    _BACKGROUND_TASKS.add(task)
    task.add_done_callback(_BACKGROUND_TASKS.discard)
    return task


def _party_thread_name(party: dict) -> str:
    raid_info = RAIDS.get(party["raid_name"], {})
    short_name = raid_info.get("short_name", party["raid_name"])
    return f"{short_name} {party['difficulty']} {party['proficiency']} — {party['scheduled_time']}"


async def _rename_party_thread(bot: discord.Client, party: dict) -> None:
    channel = bot.get_channel(int(party["channel_id"])) or await bot.fetch_channel(int(party["channel_id"]))
    await channel.edit(name=_party_thread_name(party))


def _rename_party_thread_later(bot: discord.Client, party: dict):
    """스레드 이름 변경은 디스코드 한도(10분에 2회 정도)에 걸리면 수 분씩 대기한다 — 일정/난이도
    변경 응답이 그걸 기다리다 웹 타임아웃(10초)으로 실패처럼 보이던 문제(DB는 이미 바뀐 상태).
    DB·DM 처리를 끝낸 뒤 백그라운드로 돌린다."""
    return _spawn_background(_rename_party_thread(bot, party), "스레드 이름 변경")


async def _transfer_leader_core(
    bot: discord.Client, message_id: str, discord_id: str, new_leader_discord_id: str,
    *, as_admin: bool = False, source: str | None = None, log_admin: bool = True,
) -> dict:
    """파티장 위임 — 디스코드 관리 패널과 웹 API가 공유. 관리자는 파티장이 아니어도 가능."""
    party = await db.get_party(message_id)
    err = _require_leader_or_admin(party, discord_id, as_admin=as_admin)
    if err:
        return {"success": False, "reason": err}

    slots = await db.get_party_slots(message_id)
    if new_leader_discord_id not in {s["discord_id"] for s in slots}:
        return {"success": False, "reason": "파티에 참여 중인 인원만 파티장으로 위임할 수 있습니다."}

    await db.transfer_leader(message_id, new_leader_discord_id)
    new_leader = next((x.get("character_name") for x in slots if x["discord_id"] == new_leader_discord_id), None)
    await _log_party_admin_action(
        party, discord_id, "party.transfer", f"파티장 위임 → {new_leader or new_leader_discord_id}",
        as_admin=as_admin, source=source, log_admin=log_admin,
        detail={"from": party.get("leader_id"), "to": new_leader_discord_id},
    )
    updated = await db.get_party(message_id)

    if bot and updated:
        await _refresh_party_embed_with_reserved(bot, updated)
        try:
            channel = bot.get_channel(int(updated["channel_id"])) or await bot.fetch_channel(int(updated["channel_id"]))
            await channel.send(f"👑 **파티장 변경** — <@{new_leader_discord_id}>님이 새 파티장이 되었습니다.")
        except Exception:
            pass
        await _send_dm(
            bot, new_leader_discord_id,
            f"👑 **{updated['raid_name']} {updated['difficulty']}** 공대의 파티장이 되었습니다!\n{_party_url(updated)}",
            kind="leader_transferred", message_id=message_id,
        )

    return {"success": True, "reason": None}


async def _refresh_party_embed_with_reserved(client: discord.Client, party: dict) -> None:
    from bot.ui.embeds import party_embed as _party_embed
    try:
        thread = client.get_channel(int(party["channel_id"]))
        if thread is None:
            thread = await client.fetch_channel(int(party["channel_id"]))
        msg      = await thread.fetch_message(int(party["message_id"]))
        slots    = await db.get_party_slots(party["message_id"])
        reserved = await db.get_reserved_slots(party["message_id"])
        closed   = party["status"] == "closed"
        # 끝난 공대(disbanded/expired)에는 참여/관리 버튼을 다시 붙이지 않는다
        view = None if db.is_ended(party) else PartyView(total_slots=party["total_slots"], closed=closed)
        await msg.edit(embed=_party_embed(party, slots, reserved), view=view)
    except (discord.NotFound, discord.Forbidden, discord.HTTPException):
        pass


def _invite_retry_view(msg: str, message_id: str, party: dict | None, invitee_id: str) -> "InviteResponseView | None":
    """수락에 실패했을 때 DM에 남길 버튼 — 빈 자리가 없어서면 초대가 아직 유효하니 다시 누를 수 있게 둔다."""
    return InviteResponseView(message_id, party, invitee_id) if msg == db.INVITE_NO_SEAT else None


class InviteRoleSelectView(View):
    def __init__(self, message_id: str, party: dict, invitee_id: str,
                 char_name: str, char_class: str, *, guest: bool = False) -> None:
        super().__init__(timeout=300)
        self.message_id = message_id
        self.party      = party
        self.invitee_id = invitee_id
        self.char_name  = char_name
        self.char_class = char_class
        self.guest      = guest

        is_support = char_class in SUPPORT_CLASSES
        dps_btn = Button(label="딜러", emoji="⚔️", style=discord.ButtonStyle.secondary)
        dps_btn.callback = self._make_cb("dps")
        self.add_item(dps_btn)
        sup_btn = Button(
            label="서포터 (추천)" if is_support else "서포터",
            emoji="🛡️", style=discord.ButtonStyle.primary,
        )
        sup_btn.callback = self._make_cb("support")
        self.add_item(sup_btn)

    def _make_cb(self, role: str):
        async def cb(interaction: discord.Interaction) -> None:
            if str(interaction.user.id) != self.invitee_id:
                await interaction.response.send_message("본인만 선택할 수 있습니다.", ephemeral=True)
                return
            ok, msg = await db.assign_invite_slot(
                self.message_id, self.invitee_id, self.char_name, self.char_class, role,
            )
            role_text = "서포터" if role == "support" else "딜러"
            if ok:
                await interaction.response.edit_message(
                    content=f"✅ **{self.char_name}** ({role_text})로 공대에 참여했습니다!", view=None
                )
                await _after_invite_accept_core(
                    interaction.client, self.message_id, self.char_name, self.char_class, role,
                    guest=self.guest,
                )
            else:
                await interaction.response.edit_message(
                    content=f"❌ {msg}", view=_invite_retry_view(msg, self.message_id, self.party, self.invitee_id),
                )
            self.stop()
        return cb


class InviteCharSelectView(View):
    def __init__(self, message_id: str, party: dict, invitee_id: str,
                 qualifying: list[dict]) -> None:
        super().__init__(timeout=300)
        self.message_id = message_id
        self.party      = party
        self.invitee_id = invitee_id
        self.char_map   = {q["name"]: q for q in qualifying}

        options = [
            _char_option(q) for q in qualifying
        ]
        self.add_item(PagedSelect(options, self._on_select, placeholder="참여할 캐릭터를 선택하세요"))

    async def _on_select(self, interaction: discord.Interaction) -> None:
        if str(interaction.user.id) != self.invitee_id:
            await interaction.response.send_message("본인만 선택할 수 있습니다.", ephemeral=True)
            return
        char_name = interaction.data["values"][0]
        char_info = self.char_map[char_name]
        if char_info["class"] in SUPPORT_CLASSES:
            view = InviteRoleSelectView(self.message_id, self.party, self.invitee_id, char_name, char_info["class"])
            await interaction.response.edit_message(
                content=f"**{char_name}** ({char_info['class']}) — 역할을 선택하세요:", view=view
            )
        else:
            ok, msg = await db.assign_invite_slot(self.message_id, self.invitee_id, char_name, char_info["class"], "dps")
            if ok:
                await interaction.response.edit_message(content=f"✅ **{char_name}**으로 공대에 참여했습니다!", view=None)
                await _after_invite_accept_core(interaction.client, self.message_id, char_name, char_info["class"], "dps")
            else:
                await interaction.response.edit_message(
                    content=f"❌ {msg}", view=_invite_retry_view(msg, self.message_id, self.party, self.invitee_id),
                )
        self.stop()


class InviteResponseView(View):
    """초대 DM의 수락/거절 버튼. 영속 뷰(timeout=None + 공대별 custom_id)라 봇이 재시작돼도
    restore_invite_views가 대기 중인 초대 DM에 다시 붙여 버튼이 살아 있다 — 예전엔 메모리
    뷰라 재시작 뒤 버튼을 누르면 "상호작용 실패"만 떴다. 자리 보장·만료는 DB 시각 기준으로
    services/invites.process_invite_deadlines가 처리한다(뷰 timeout에 의존하지 않음)."""

    def __init__(self, message_id: str, party: dict | None = None, invitee_id: str | None = None,
                 client: discord.Client | None = None) -> None:
        super().__init__(timeout=None)
        self.message_id = message_id
        self.party      = party
        self.invitee_id = invitee_id
        self._client    = client
        self.accept.custom_id  = f"invite:accept:{message_id}"
        self.decline.custom_id = f"invite:decline:{message_id}"

    @discord.ui.button(label="수락", style=discord.ButtonStyle.success, emoji="✅")
    async def accept(self, interaction: discord.Interaction, button: Button) -> None:
        if self.invitee_id is not None and str(interaction.user.id) != self.invitee_id:
            await interaction.response.send_message("본인만 응답할 수 있습니다.", ephemeral=True)
            return
        party = await db.get_party(self.message_id)
        if db.is_ended(party):
            await interaction.response.edit_message(content="❌ 이미 종료된 공대입니다.", view=None)
            self.stop()
            return
        discord_id = str(interaction.user.id)
        api_key    = await db.get_user_api_key(discord_id)
        if not api_key:
            # API 키 미등록자 = 게스트. 차단하지 않고 캐릭터 닉네임만 입력받아
            # 관리자 API 키로 직업/전투력/아이템레벨을 조회하는 흐름으로 안내한다.
            # (self.stop()을 호출하지 않음 — 모달을 닫아버려도 수락 버튼을 다시 누를 수 있어야 함)
            await interaction.response.send_modal(
                GuestCharacterNameModal(self.message_id, party, discord_id)
            )
            return
        # 참여 규칙(레벨/골드완료/같은 레이드 타 공대 중복/익스트림 주1회/모집 상태)은
        # 일반 "참여하기" 버튼과 동일한 단일 로직(db.get_party_join_eligibility)으로
        # 검증한다 — 이전에는 여기서 최소 레벨만 확인해서, 초대를 통하면 이 규칙들을
        # 전부 우회해 참여할 수 있는 구멍이 있었다.
        result = await db.get_party_join_eligibility(self.message_id, discord_id, via_invite=True)
        if not result["can_join"]:
            if party["status"] == "full":
                # 자리 보장이 끝난 사이 꽉 찼다 — 자리가 나면 다시 누를 수 있게 버튼은 남긴다
                await interaction.response.send_message(f"❌ {db.INVITE_NO_SEAT}", ephemeral=True)
                return
            await interaction.response.edit_message(content=f"❌ {result['reason']}", view=None)
            self.stop()
            return
        qualifying = result["qualifying"]
        if not qualifying:
            detail = _ineligible_lines(result)
            await interaction.response.edit_message(
                content=f"❌ **{party['raid_name']} {party['difficulty']}** 에 참여 가능한 캐릭터가 없습니다.\n{detail}",
                view=None,
            )
            self.stop()
            return
        if len(qualifying) == 1:
            q = qualifying[0]
            if q["class"] in SUPPORT_CLASSES:
                view = InviteRoleSelectView(self.message_id, party, discord_id, q["name"], q["class"])
                await interaction.response.edit_message(content=f"**{q['name']}** ({q['class']}) — 역할을 선택하세요:", view=view)
            else:
                ok, msg = await db.assign_invite_slot(self.message_id, discord_id, q["name"], q["class"], "dps")
                if ok:
                    await interaction.response.edit_message(content=f"✅ **{q['name']}**으로 공대에 참여했습니다!", view=None)
                    await _after_invite_accept_core(interaction.client, self.message_id, q["name"], q["class"], "dps")
                else:
                    await interaction.response.edit_message(
                        content=f"❌ {msg}", view=_invite_retry_view(msg, self.message_id, party, discord_id),
                    )
        else:
            view = InviteCharSelectView(self.message_id, party, discord_id, qualifying)
            await interaction.response.edit_message(content="참여할 캐릭터를 선택하세요:", view=view)
        self.stop()

    @discord.ui.button(label="거절", style=discord.ButtonStyle.danger, emoji="❌")
    async def decline(self, interaction: discord.Interaction, button: Button) -> None:
        if self.invitee_id is not None and str(interaction.user.id) != self.invitee_id:
            await interaction.response.send_message("본인만 응답할 수 있습니다.", ephemeral=True)
            return
        await _decline_invite_core(interaction.client, self.message_id, str(interaction.user.id), finalize_dm=False)
        await interaction.response.edit_message(content="❌ 초대를 거절했습니다.", view=None)
        self.stop()


async def restore_invite_views(bot) -> int:
    """대기 중인 초대 DM마다 InviteResponseView를 다시 등록(봇 재시작 대비). 반환: 등록 수."""
    count = 0
    for inv in await db.get_pending_invites_with_dm():
        try:
            bot.add_view(
                InviteResponseView(inv["message_id"], None, inv["discord_id"], client=bot),
                message_id=int(inv["dm_message_id"]),
            )
            count += 1
        except (ValueError, TypeError):
            continue
    return count


class InviteSlotSelectView(View):
    """유저 선택 후 슬롯 선택."""

    def __init__(self, party: dict, original_message: discord.Message,
                 total_slots: int, target_id: str, target_name: str,
                 occupied: set[int], reserved: set[int]) -> None:
        super().__init__(timeout=60)
        self.party           = party
        self.original_message = original_message
        self.total_slots_count = total_slots
        self.target_id       = target_id
        self.target_name     = target_name

        available = [
            sn for sn in range(1, total_slots + 1)
            if sn not in occupied and sn not in reserved
        ]
        options = [
            discord.SelectOption(label=f"{sn}번 슬롯", value=str(sn))
            for sn in available
        ]
        if not options:
            options = [discord.SelectOption(label="빈 슬롯 없음", value="none")]

        sel = Select(
            placeholder="예약할 슬롯을 선택하세요",
            options=options,
            disabled=not available,
        )
        sel.callback = self._on_select
        self.add_item(sel)

    async def _on_select(self, interaction: discord.Interaction) -> None:
        val = interaction.data["values"][0]
        if val == "none":
            await interaction.response.edit_message(content="❌ 빈 슬롯이 없습니다.", view=None)
            return

        slot = int(val)
        result = await _create_invite_core(
            interaction.client, self.party["message_id"], str(interaction.user.id),
            self.target_id, slot, leader_display_name=interaction.user.display_name,
        )
        if not result["success"]:
            await interaction.response.edit_message(content=f"❌ {result['reason']}", view=None)
        else:
            await interaction.response.edit_message(
                content=f"✅ **{self.target_name}**님에게 **{slot}번** 슬롯 초대를 발송했습니다.",
                view=None,
            )
        self.stop()


class InviteUserSelectView(View):
    """API 등록 유저 목록에서 초대할 유저 선택."""

    def __init__(self, party: dict, original_message: discord.Message,
                 total_slots: int, users: list[dict],
                 occupied: set[int], reserved: set[int]) -> None:
        super().__init__(timeout=60)
        self.party            = party
        self.original_message = original_message
        self.total_slots_count = total_slots
        self.occupied         = occupied
        self.reserved         = reserved
        self.user_map         = {u["discord_id"]: u.get("representative") or u["discord_id"] for u in users}

        options = [
            discord.SelectOption(
                label=u.get("representative") or u["discord_id"],
                description=u["discord_id"],
                value=u["discord_id"],
            )
            for u in users
        ]
        # 예전엔 users[:25]로 잘라 26번째 이후 유저는 초대할 방법이 없었다
        self.add_item(PagedSelect(options, self._on_select, placeholder="초대할 유저를 선택하세요"))

    async def _on_select(self, interaction: discord.Interaction) -> None:
        target_id   = interaction.data["values"][0]
        target_name = self.user_map.get(target_id, target_id)
        view = InviteSlotSelectView(
            self.party, self.original_message, self.total_slots_count,
            target_id, target_name, self.occupied, self.reserved,
        )
        await interaction.response.edit_message(
            content=f"**{target_name}**님을 초대할 슬롯을 선택하세요:",
            view=view,
        )
        self.stop()


class GuestUserSelectView(View):
    """API 등록 여부와 무관하게 디스코드 서버 멤버 아무나 골라 게스트로 초대."""

    def __init__(self, party: dict, original_message: discord.Message,
                 total_slots: int, occupied: set[int], reserved: set[int],
                 exclude_ids: set[str]) -> None:
        super().__init__(timeout=60)
        self.party             = party
        self.original_message  = original_message
        self.total_slots_count = total_slots
        self.occupied          = occupied
        self.reserved          = reserved
        self.exclude_ids       = exclude_ids

        select = discord.ui.UserSelect(placeholder="초대할 게스트를 선택하세요")
        select.callback = self._on_select
        self.add_item(select)
        self._select = select

    async def _on_select(self, interaction: discord.Interaction) -> None:
        target    = self._select.values[0]
        target_id = str(target.id)
        if target_id in self.exclude_ids:
            await interaction.response.edit_message(content="❌ 이미 파티에 있거나 예약된 유저입니다.", view=None)
            return
        view = InviteSlotSelectView(
            self.party, self.original_message, self.total_slots_count,
            target_id, target.display_name, self.occupied, self.reserved,
        )
        await interaction.response.edit_message(
            content=f"**{target.display_name}**님을 초대할 슬롯을 선택하세요:",
            view=view,
        )
        self.stop()


class GuestCharacterNameModal(Modal, title="게스트 캐릭터 확인"):
    """API 키 미등록자가 초대를 수락할 때 캐릭터 닉네임만 입력받아, 관리자 API 키로
    직업/전투력/아이템레벨을 조회해서 보여준다 (본인 입력을 신뢰하지 않고 실제로 검증)."""

    character_name = TextInput(label="캐릭터 닉네임", placeholder="예: 발키리", min_length=2, max_length=12)

    def __init__(self, message_id: str, party: dict, invitee_id: str) -> None:
        super().__init__()
        self.message_id = message_id
        self.party      = party
        self.invitee_id = invitee_id

    async def on_submit(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer(thinking=True)
        info = await lookup_guest_character(self.character_name.value.strip())
        if "error" in info:
            await interaction.followup.send(f"❌ {info['error']}")
            return

        # 익스트림 원정대 주 1회 규칙은 게스트에게도 똑같이(예전엔 게스트 경로만 확인이 없었다)
        party_now = await db.get_party(self.message_id)
        if db.is_ended(party_now):
            await interaction.followup.send("❌ 이미 종료된 공대입니다.")
            return
        block = await db.get_extreme_join_block_reason(self.invitee_id, party_now)
        if block:
            await interaction.followup.send(f"❌ {block}")
            return

        # 방금 API로 받은 값이라 전투력도 바로 판정한다
        need = db.party_requirement(self.party)
        entry = check_entry(
            info["item_level"], info.get("combat_power"), datetime.now(timezone.utc).isoformat(),
            need["min_level"], need["min_combat_power"],
        )
        if not entry["ok"]:
            await interaction.followup.send(
                f"❌ 입장 조건(최소 {requirement_text(need['min_level'], need['min_combat_power'])})에 못 미칩니다: {entry['reason']}"
            )
            return

        cp      = info.get("combat_power")
        cp_text = f"{cp:,.2f}" if cp else "?"
        header  = (
            f"✅ **{info['character_name']}** ({info['character_class']}, "
            f"Lv.{info['item_level']:.0f}, 전투력 {cp_text})\n"
        )

        if info["character_class"] in SUPPORT_CLASSES:
            view = InviteRoleSelectView(
                self.message_id, self.party, self.invitee_id,
                info["character_name"], info["character_class"], guest=True,
            )
            await interaction.followup.send(header + "역할을 선택하세요:", view=view)
            return

        ok, msg = await db.assign_invite_slot(
            self.message_id, self.invitee_id,
            info["character_name"], info["character_class"], "dps",
        )
        if not ok:
            await interaction.followup.send(f"❌ {msg}")
            return

        await interaction.followup.send(header + "게스트로 공대에 참여했습니다!")
        await _after_invite_accept_core(
            interaction.client, self.message_id, info["character_name"], info["character_class"], "dps",
            guest=True,
        )


# ─────────────────────────────────────────────────────
# 유틸
# ─────────────────────────────────────────────────────

_WEB_TEXT_URL = re.compile(r"https?://\S+")
_WEB_TEXT_LEADING_SYMBOLS = re.compile(r"^[^\w가-힣(]+")


def _web_text(content: str) -> str:
    """DM 본문을 웹 알림용 한 줄로 — 마크다운 굵게/디스코드 링크/맨 앞 이모지를 걷어낸다
    (웹 토스트에는 이모지를 쓰지 않기로 함)."""
    lines = []
    for line in content.replace("**", "").splitlines():
        line = _WEB_TEXT_URL.sub("", line).strip(" |")
        line = _WEB_TEXT_LEADING_SYMBOLS.sub("", line).strip()
        if line:
            lines.append(line)
    return " ".join(lines)


async def _get_user(client: discord.Client, discord_id: str):
    """캐시(get_user)에 있으면 API 호출 없이, 없을 때만 fetch_user — DM마다 fetch_user로
    디스코드 API를 한 번씩 더 부르던 낭비를 줄인다."""
    getter = getattr(client, "get_user", None)
    user = None
    if callable(getter):
        try:
            user = getter(int(discord_id))
        except Exception:
            user = None
    if not isinstance(user, (discord.User, discord.Member)):
        user = await client.fetch_user(int(discord_id))
    return user


async def _send_dm(
    client: discord.Client, discord_id: str, content: str,
    *, kind: str = "dm", message_id: str | None = None,
) -> None:
    """디스코드 DM + 같은 내용을 웹 알림함에도 남긴다(DM이 막혀 있어도 웹에는 남도록
    DM 성공 여부와 무관하게 기록)."""
    try:
        user = await _get_user(client, discord_id)
        await user.send(content)
    except (discord.NotFound, discord.Forbidden, discord.HTTPException):
        pass
    try:
        await db.add_web_notification(discord_id, kind, message_id, _web_text(content))
    except Exception:
        pass


async def _notify_members_web(message_id: str, kind: str, text: str, exclude: str | None = None) -> None:
    """채널 공지(파티 완성/시작 시간)처럼 DM이 아닌 알림을 파티원 전원의 웹 알림함에 남긴다."""
    try:
        for s in await db.get_party_slots(message_id):
            if s["discord_id"] != exclude:
                await db.add_web_notification(s["discord_id"], kind, message_id, text)
    except Exception:
        pass


def _party_url(party: dict) -> str:
    """DM용 공대 스레드 직접 링크 — 채널 멘션(<#id>)은 포럼 스레드에서 알 수 없음으로 표시."""
    return f"https://discord.com/channels/{party['guild_id']}/{party['channel_id']}"


INVITE_EXPIRED_DM_TEXT = "⌛ 공대가 시작되어 초대가 끝났습니다."


async def _finalize_invite_dm(bot: discord.Client, invite_row: dict | None, content: str) -> None:
    """초대 DM을 버튼 없는 최종 상태로 편집한다 — 웹에서 수락/거절했거나 만료된 초대의
    수락/거절 버튼이 DM에 그대로 남아 있던 문제. 버튼 경로(interaction)는 스스로 편집하므로
    여기 오지 않는다. 위치가 기록되지 않은 옛 초대나 삭제된 DM은 조용히 넘어간다."""
    if not bot or not invite_row or not invite_row.get("dm_message_id") or not invite_row.get("dm_channel_id"):
        return
    try:
        channel = bot.get_channel(int(invite_row["dm_channel_id"]))
        if channel is None:
            channel = await bot.fetch_channel(int(invite_row["dm_channel_id"]))
        message = await channel.fetch_message(int(invite_row["dm_message_id"]))
        await message.edit(content=content, view=None)
    except (discord.NotFound, discord.Forbidden, discord.HTTPException, ValueError, TypeError, AttributeError):
        pass


async def _notify_waitlist(client: discord.Client, party: dict) -> None:
    waitlist = await db.get_waitlist(party["message_id"])
    if not waitlist:
        return
    raid_title = f"{party['raid_name']} {party['difficulty']}"
    link = _party_url(party)
    for discord_id in waitlist:
        await _send_dm(
            client, discord_id,
            f"🔔 **{raid_title}** 공대에 빈 자리가 생겼습니다!\n{link}",
            kind="waitlist_open", message_id=party["message_id"],
        )
    await db.clear_waitlist(party["message_id"])


def _parse_schedule(date_str: str, time_str: str) -> datetime | None:
    """날짜/시간 문자열을 유연하게 파싱. 실패 시 None 반환.

    날짜: YYYYMMDD | MMDD | MDD | YYYY/MM/DD | YYYY-MM-DD
    시간: HHMM | HH | HH:MM
    """
    d = date_str.strip().replace("/", "").replace("-", "").replace(".", "").replace(" ", "")
    t = time_str.strip().replace(":", "").replace(" ", "")
    now = datetime.now(KST)
    try:
        if len(d) == 8:
            year, month, day = int(d[:4]), int(d[4:6]), int(d[6:8])
        elif len(d) == 4:
            year, month, day = now.year, int(d[:2]), int(d[2:4])
        elif len(d) == 3:
            year, month, day = now.year, int(d[:1]), int(d[1:3])
        else:
            return None
        if len(t) == 4:
            hour, minute = int(t[:2]), int(t[2:4])
        elif len(t) in (1, 2):
            hour, minute = int(t), 0
        else:
            return None
        dt = datetime(year, month, day, hour, minute, tzinfo=KST)
        # 연도 미지정(3~4자리) 입력에서 이미 지난 날짜면 내년으로 자동 전진
        if len(d) in (3, 4) and dt < now:
            dt = dt.replace(year=now.year + 1)
        return dt
    except (ValueError, IndexError):
        return None


def validate_party_schedule(dt: datetime, raid_info: dict) -> str | None:
    """공대 일정(dt)이 유효한지 검증 — 과거 날짜 거부 + 익스트림 레이드 운영 기간 확인.
    디스코드 ScheduleAndMemoModal과 웹 공대 개설 API(internal.create_party)가 공유하는
    단일 검증 로직 — 웹 경로가 이 검증을 하지 않아 과거 일정·운영 기간 밖 익스트림
    공대를 만들 수 있던 버그가 있었다.
    반환: 문제 없으면 None, 있으면 사용자에게 보여줄 에러 메시지."""
    if dt < datetime.now(KST):
        return "❌ 과거 날짜로는 설정할 수 없습니다."

    if raid_info.get("is_extreme"):
        from bot.data.raids import _parse_aware

        # naive로 저장된 기간 값은 KST로 간주 — aware인 dt와 비교하다 TypeError(잡지 않던
        # 예외)로 모달/웹 개설이 통째로 실패하던 문제
        from_dt = _parse_aware(raid_info.get("available_from"))
        until_dt = _parse_aware(raid_info.get("available_until"))
        if from_dt and dt < from_dt:
            return (
                f"❌ 이 익스트림 레이드는 **{from_dt.month}/{from_dt.day}**부터 진행 가능합니다.\n"
                f"공대 모집은 가능하지만 일정은 그 이후로 잡아주세요."
            )
        if until_dt and dt > until_dt:
            return f"❌ 이 익스트림 레이드는 **{until_dt.month}/{until_dt.day}**까지 진행 가능합니다."

    return None


def _format_schedule(dt: datetime) -> str:
    """datetime → 12시간제 한국어 표시 문자열."""
    hour = dt.hour
    ampm = "오전" if hour < 12 else "오후"
    display_hour = hour if hour <= 12 else hour - 12
    if display_hour == 0:
        display_hour = 12
    if dt.minute == 0:
        return f"{dt.year}/{dt.month:02d}/{dt.day:02d} {ampm} {display_hour}시 정각"
    return f"{dt.year}/{dt.month:02d}/{dt.day:02d} {ampm} {display_hour}시 {dt.minute:02d}분"


async def _refresh_expedition(
    message: discord.Message,
    discord_id: str,
    user: discord.User | discord.Member,
) -> None:
    """캐시 기반으로 원정대 embed를 즉시 갱신. ServerName은 '?'로 표시."""
    char_names = await db.get_user_characters(discord_id)
    cache_map  = {
        c["character_name"]: c
        for c in await db.get_cached_characters(discord_id, max_age_hours=99999)
    }
    characters = [
        {
            "CharacterName":      name,
            "CharacterClassName": (cache_map.get(name) or {}).get("character_class") or "?",
            "ItemMaxLevel":       str((cache_map.get(name) or {}).get("item_level") or 0),
            "ServerName":         "?",
        }
        for name in char_names
    ]
    from bot.ui.embeds import expedition_embed, no_characters_embed
    embed = expedition_embed(user, characters) if characters else no_characters_embed(user)
    await message.edit(embed=embed)


# ─────────────────────────────────────────────────────
# 레이드 체크리스트
# ─────────────────────────────────────────────────────

class RaidChecklistView(View):
    def __init__(
        self, discord_id: str, char: str, item_level: float, completions: set[str],
        extreme_status: list[dict] | None = None, *, combat_power=None, combat_power_at=None,
    ) -> None:
        super().__init__(timeout=300)
        self.discord_id = discord_id
        self.char = char
        self.power = {"combat_power": combat_power, "combat_power_at": combat_power_at}
        self.item_level = item_level
        self.completions = completions
        # 원정대 단위 익스트림 상태 — 표시만(토글은 웹/공대 클리어). 버튼은 캐릭터 레이드만.
        self.extreme_status = extreme_status
        self._build()

    def _build(self) -> None:
        self.clear_items()
        applicable = get_applicable_raids(self.item_level, **self.power)

        # 카테고리 순서(RAIDS 순서)대로 한 줄에 5개씩, 최대 25개(디스코드 한도: 5행×5개).
        # 예전엔 카테고리 하나를 한 행에 몰아 넣어서, 한 카테고리에 (레이드×난이도)가 5개를
        # 넘으면 ValueError로 뷰 생성 자체가 실패했고 6번째 카테고리부터는 조용히 빠졌다.
        for idx, (raid_name, diff_name, _) in enumerate(applicable[:25]):
            key  = f"{raid_name}_{diff_name}"
            done = key in self.completions
            short = RAIDS[raid_name].get("short_name", raid_name)
            btn = Button(
                label=f"{short} {diff_name}",
                emoji="✅" if done else "⬜",
                style=discord.ButtonStyle.success if done else discord.ButtonStyle.secondary,
                row=idx // 5,
            )
            btn.callback = self._make_toggle(raid_name, diff_name, key)
            self.add_item(btn)

    def _make_toggle(self, raid_name: str, diff_name: str, key: str):
        async def cb(interaction: discord.Interaction) -> None:
            if str(interaction.user.id) != self.discord_id:
                await interaction.response.send_message("본인의 체크리스트만 수정할 수 있습니다.", ephemeral=True)
                return
            now_done = await db.toggle_completion(self.discord_id, self.char, raid_name, diff_name)
            if now_done:
                # DB에서 같은 레이드의 다른 난이도 체크는 자동으로 대체됐으니,
                # 화면에 들고 있는 completions도 동일하게 맞춰준다.
                self.completions = {
                    k for k in self.completions if not k.startswith(f"{raid_name}_")
                }
                self.completions.add(key)
            else:
                self.completions.discard(key)
            self._build()
            from bot.ui.embeds import raid_checklist_embed
            await interaction.response.edit_message(
                embed=raid_checklist_embed(
                    self.char, self.item_level, self.completions, self.extreme_status, **self.power),
                view=self,
            )
        return cb


# ─────────────────────────────────────────────────────
# 원정대 관리
# ─────────────────────────────────────────────────────

class ExpeditionView(View):
    def __init__(self, discord_id: str) -> None:
        super().__init__(timeout=300)
        self.discord_id = discord_id

    @discord.ui.button(label="캐릭터 추가", emoji="➕", style=discord.ButtonStyle.primary)
    async def add_btn(self, interaction: discord.Interaction, button: Button) -> None:
        if str(interaction.user.id) != self.discord_id:
            await interaction.response.send_message("본인만 수정할 수 있습니다.", ephemeral=True)
            return
        accounts = await db.list_user_api_keys(self.discord_id)
        if not accounts:
            await interaction.response.send_message(
                "먼저 `/api등록`으로 API 키를 등록해주세요.", ephemeral=True
            )
            return
        await interaction.response.send_modal(AddCharacterModal(self.discord_id, interaction.message))

    @discord.ui.button(label="캐릭터 삭제", emoji="➖", style=discord.ButtonStyle.danger)
    async def remove_btn(self, interaction: discord.Interaction, button: Button) -> None:
        if str(interaction.user.id) != self.discord_id:
            await interaction.response.send_message("본인만 수정할 수 있습니다.", ephemeral=True)
            return
        chars = await db.get_user_characters(self.discord_id)
        if not chars:
            await interaction.response.send_message("등록된 캐릭터가 없습니다.", ephemeral=True)
            return
        view = RemoveCharacterView(self.discord_id, chars, interaction.message)
        await interaction.response.send_message("삭제할 캐릭터를 선택해주세요.", view=view, ephemeral=True)

    @discord.ui.button(label="동기화", emoji="🔄", style=discord.ButtonStyle.secondary)
    async def sync_btn(self, interaction: discord.Interaction, button: Button) -> None:
        if str(interaction.user.id) != self.discord_id:
            await interaction.response.send_message("본인만 동기화할 수 있습니다.", ephemeral=True)
            return
        accounts = await db.list_user_api_keys(self.discord_id)
        if not accounts:
            await interaction.response.send_message(
                "먼저 `/api등록`으로 API 키를 등록해주세요.", ephemeral=True
            )
            return

        await interaction.response.defer(thinking=True, ephemeral=True)

        # 계정(부계정 포함)별로 그룹핑해서 동기화하는 공용 로직 — 웹 동기화 API, 일일 자동
        # 동기화 태스크와 동일한 코드를 사용한다.
        updated, total = await sync_characters_for_discord_id(self.discord_id)

        cached = await db.get_cached_characters(self.discord_id, max_age_hours=99999)
        characters = [
            {
                "CharacterName": c["character_name"],
                "CharacterClassName": c["character_class"] or "조회 실패",
                "ItemMaxLevel": str(c["item_level"] or 0),
                "ServerName": "?",
            }
            for c in cached
        ]

        from bot.ui.embeds import expedition_embed
        try:
            await interaction.message.edit(
                embed=expedition_embed(interaction.user, characters), view=self
            )
        except Exception:
            pass

        await interaction.followup.send(
            f"🔄 **{updated}/{total}**개 캐릭터 동기화 완료!", ephemeral=True
        )


class AddCharacterModal(Modal, title="캐릭터 등록"):
    char_name = TextInput(label="캐릭터 이름", placeholder="정확한 캐릭터 이름", min_length=2, max_length=12)

    def __init__(self, discord_id: str, expedition_message: discord.Message | None = None) -> None:
        super().__init__()
        self.discord_id = discord_id
        self.expedition_message = expedition_message

    async def on_submit(self, interaction: discord.Interaction) -> None:
        name = self.char_name.value.strip()
        await interaction.response.defer(ephemeral=True, thinking=True)

        # 등록된 계정(부계정 포함)들을 순서대로 시도해서 이 캐릭터가 속한 계정을 자동 판별.
        result = await register_character_auto_detect(self.discord_id, name)
        if not result["success"]:
            await interaction.followup.send(result["reason"], ephemeral=True)
            return

        level = result["item_level"]
        level_str = f"{level:,.2f}" if level > 0 else "?"
        await interaction.followup.send(
            f"✅ **{name}** ({result['character_class']} / {level_str}) 등록 완료!",
            ephemeral=True,
        )
        if self.expedition_message:
            await _refresh_expedition(self.expedition_message, self.discord_id, interaction.user)


class RemoveCharacterView(View):
    def __init__(self, discord_id: str, characters: list[str], expedition_message: discord.Message | None = None) -> None:
        super().__init__(timeout=60)
        self.discord_id = discord_id
        self.expedition_message = expedition_message
        self.add_item(PagedSelect(
            [discord.SelectOption(label=c, value=c) for c in characters],
            self._on_select, placeholder="삭제할 캐릭터 선택",
        ))

    async def _on_select(self, interaction: discord.Interaction) -> None:
        name    = interaction.data["values"][0]
        removed = await remove_character_and_leave_parties(interaction.client, self.discord_id, name)
        msg     = f"🗑️ **{name}** 삭제 완료." if removed else "캐릭터를 찾을 수 없습니다."
        await interaction.response.edit_message(content=msg, view=None)
        if removed and self.expedition_message:
            await _refresh_expedition(self.expedition_message, self.discord_id, interaction.user)


# ─────────────────────────────────────────────────────
# 공대 모집 — 통합 생성 뷰
# ─────────────────────────────────────────────────────

class RecruitView(View):
    """레이드·난이도·숙련도·일정을 한 화면에서 설정하는 공대 모집 뷰."""

    SELECT_LIMIT = 25          # 디스코드 Select 옵션 최대 개수
    PAGE_SIZE    = SELECT_LIMIT - 1  # 마지막 한 칸은 "더 보기"용
    MORE_VALUE   = "__more__"

    def __init__(self, leader_id: str, forum_channel_id: str) -> None:
        super().__init__(timeout=300)
        self.leader_id       = leader_id
        self.forum_channel_id = forum_channel_id
        self.raid_page:          int = 0
        self.selected_raid:       str | None = None
        self.selected_difficulty: str | None = None
        self.selected_proficiency:str | None = None
        self.scheduled_time:      str | None = None
        self.scheduled_datetime:  str | None = None
        self.memo:                str | None = None
        self._uid = f"{id(self):x}"  # 인스턴스마다 고유 — custom_id 일관성 유지
        self._original_interaction: discord.Interaction | None = None
        self._creating = False  # 공대 생성 중복 실행 방지
        self._build()

    # ── 뷰 재구성 ──────────────────────────────────

    @classmethod
    def _paginate(cls, ordered: list) -> list[list]:
        """25개 이하면 한 페이지에 전부, 넘으면 24개씩 끊는다."""
        if not ordered:
            return []
        if len(ordered) <= cls.SELECT_LIMIT:
            return [ordered]
        return [
            ordered[i:i + cls.PAGE_SIZE]
            for i in range(0, len(ordered), cls.PAGE_SIZE)
        ]

    def _raid_option(self, name: str, info: dict) -> discord.SelectOption:
        diffs = party_difficulties(info)
        desc = f"{info['category']}"
        if diffs:
            low = min(diffs.values(), key=lambda d: d["min_level"])
            desc += f" | 최소 {requirement_text(low['min_level'], low.get('min_combat_power'))}"
        else:
            desc += " | 난이도 미등록"
        if info.get("is_extreme") and info.get("available_until"):
            try:
                until_dt = datetime.fromisoformat(info["available_until"])
                desc += f" | ~{until_dt.month}/{until_dt.day} 까지"
            except ValueError:
                pass
        return discord.SelectOption(
            label=("📌 " + name) if info.get("is_pinned") else name,
            description=desc, emoji=info["icon"],
            value=name, default=(name == self.selected_raid),
        )

    def _build(self) -> None:
        self.clear_items()

        # 레이드 Select — 상단 고정 → 카테고리 → 관리자가 정한 순서.
        # 디스코드 Select는 옵션이 최대 25개라, 그보다 많으면 24개씩 끊고
        # 마지막 한 칸을 "더 보기"로 써서 페이지를 넘긴다(예전엔 자르지 않고
        # 전부 넣어서, 26개째가 생기는 순간 /공대모집 자체가 죽었다).
        ordered = recruit_order()
        pages = self._paginate(ordered)
        if self.raid_page >= len(pages):
            self.raid_page = 0
        page = pages[self.raid_page] if pages else []

        raid_options = [self._raid_option(name, info) for name, info in page]
        if len(pages) > 1:
            nxt = (self.raid_page + 1) % len(pages)
            raid_options.append(discord.SelectOption(
                label=f"▼ 다른 레이드 더 보기 ({nxt + 1}/{len(pages)} 페이지)",
                description="레이드 목록의 다음 묶음을 봅니다",
                value=self.MORE_VALUE,
            ))
        if not raid_options:
            raid_options = [discord.SelectOption(label="모집 가능한 레이드가 없습니다", value="-")]

        u = self._uid
        raid_sel = Select(
            custom_id=f"rc:{u}:r",
            placeholder="레이드 선택", options=raid_options, row=0,
            disabled=not ordered,
        )
        raid_sel.callback = self._on_raid
        self.add_item(raid_sel)

        # 난이도 Select — 레이드 선택 전엔 비활성
        if self.selected_raid and self.selected_raid in RAIDS:
            diff_options = [
                discord.SelectOption(
                    label=diff,
                    description=f"최소 {requirement_text(info['min_level'], info.get('min_combat_power'))} | {info['total_slots']}인",
                    value=diff,
                    default=(diff == self.selected_difficulty),
                )
                for diff, info in party_difficulties(RAIDS[self.selected_raid]).items()
            ]
            diff_sel = Select(
                custom_id=f"rc:{u}:d",
                placeholder="난이도 선택", options=diff_options, row=1,
            )
        else:
            diff_sel = Select(
                custom_id=f"rc:{u}:d",
                placeholder="레이드를 먼저 선택하세요",
                options=[discord.SelectOption(label="-", value="-")],
                disabled=True, row=1,
            )
        diff_sel.callback = self._on_difficulty
        self.add_item(diff_sel)

        # 숙련도 Select
        prof_options = [
            discord.SelectOption(
                label=p, description=desc, value=p,
                default=(p == self.selected_proficiency),
            )
            for p, desc in PROFICIENCY.items()
        ]
        prof_sel = Select(
            custom_id=f"rc:{u}:p",
            placeholder="숙련도 선택", options=prof_options, row=2,
        )
        prof_sel.callback = self._on_proficiency
        self.add_item(prof_sel)

        # 일정·메모 버튼
        schedule_label = f"📅 {self.scheduled_time}" if self.scheduled_time else "📅 날짜 · 시간 · 메모 설정"
        schedule_btn = Button(
            custom_id=f"rc:{u}:s",
            label=schedule_label,
            style=discord.ButtonStyle.secondary if not self.scheduled_time else discord.ButtonStyle.primary,
            row=3,
        )
        schedule_btn.callback = self._on_schedule
        self.add_item(schedule_btn)

        # 공대 생성 버튼 — 모두 선택 시 활성화
        all_set = all([self.selected_raid, self.selected_difficulty,
                       self.selected_proficiency, self.scheduled_time])
        create_btn = Button(
            custom_id=f"rc:{u}:c",
            label="✅ 공대 생성",
            style=discord.ButtonStyle.success,
            disabled=not all_set,
            row=4,
        )
        create_btn.callback = self._on_create
        self.add_item(create_btn)

    async def on_timeout(self) -> None:
        if self._original_interaction:
            try:
                await self._original_interaction.edit_original_response(
                    content="⏱️ 공대 모집 설정이 만료되었습니다. `/공대모집`으로 다시 시작해주세요.",
                    view=None,
                )
            except discord.HTTPException:
                pass

    def _status_text(self) -> str:
        def v(val: str | None, label: str) -> str:
            return f"{label}: **{val}**" if val else f"{label}: `미선택`"

        lines = [
            "**⚔️ 공대 모집 설정**\n",
            v(self.selected_raid,        "레이드"),
            v(self.selected_difficulty,  "난이도"),
            v(self.selected_proficiency, "숙련도"),
            f"일정: **{self.scheduled_time}**" if self.scheduled_time else "일정: `미설정`",
        ]
        if self.memo:
            lines.append(f"메모: {self.memo}")
        if not all([self.selected_raid, self.selected_difficulty,
                    self.selected_proficiency, self.scheduled_time]):
            lines.append("\n모든 항목을 설정하면 **공대 생성** 버튼이 활성화됩니다.")
        return "\n".join(lines)

    # ── 콜백 ──────────────────────────────────────

    async def _on_raid(self, interaction: discord.Interaction) -> None:
        if str(interaction.user.id) != self.leader_id:
            await interaction.response.send_message("파티장만 설정할 수 있습니다.", ephemeral=True)
            return
        chosen = interaction.data["values"][0]
        if chosen == self.MORE_VALUE:
            # 레이드를 고른 게 아니라 목록의 다음 묶음을 보려는 것 — 선택은 유지한다.
            self.raid_page += 1
            self._build()
            await interaction.response.edit_message(content=self._status_text(), view=self)
            return
        self.selected_raid = chosen
        self.selected_difficulty = None
        self._build()
        await interaction.response.edit_message(content=self._status_text(), view=self)

    async def _on_difficulty(self, interaction: discord.Interaction) -> None:
        if str(interaction.user.id) != self.leader_id:
            await interaction.response.send_message("파티장만 설정할 수 있습니다.", ephemeral=True)
            return
        self.selected_difficulty = interaction.data["values"][0]
        self._build()
        await interaction.response.edit_message(content=self._status_text(), view=self)

    async def _on_proficiency(self, interaction: discord.Interaction) -> None:
        if str(interaction.user.id) != self.leader_id:
            await interaction.response.send_message("파티장만 설정할 수 있습니다.", ephemeral=True)
            return
        self.selected_proficiency = interaction.data["values"][0]
        self._build()
        await interaction.response.edit_message(content=self._status_text(), view=self)

    async def _on_schedule(self, interaction: discord.Interaction) -> None:
        if str(interaction.user.id) != self.leader_id:
            await interaction.response.send_message("파티장만 설정할 수 있습니다.", ephemeral=True)
            return
        raid_info = RAIDS.get(self.selected_raid, {}) if self.selected_raid else {}
        await interaction.response.send_modal(ScheduleAndMemoModal(self, raid_info))

    async def _on_create(self, interaction: discord.Interaction) -> None:
        if str(interaction.user.id) != self.leader_id:
            await interaction.response.send_message("파티장만 설정할 수 있습니다.", ephemeral=True)
            return
        if self._creating:
            await interaction.response.send_message("이미 공대를 생성 중입니다.", ephemeral=True)
            return
        # 메뉴를 띄운 뒤 관리자가 난이도를 동료 전용으로 바꿨거나 지웠을 수 있다
        if self.selected_difficulty not in party_difficulties(RAIDS.get(self.selected_raid) or {}):
            await interaction.response.send_message(
                "지금은 공대를 열 수 없는 난이도입니다. `/공대모집`으로 다시 골라주세요.", ephemeral=True)
            return
        self._creating = True  # 첫 번째 await 이전에 플래그 설정 — 경쟁 조건 방지
        self.stop()  # 생성 완료 후 타임아웃 핸들러가 메시지를 덮지 않도록 중단
        await _post_party(
            interaction,
            self.selected_raid, self.selected_difficulty, self.selected_proficiency,
            self.scheduled_time, self.scheduled_datetime, self.forum_channel_id,
            memo=self.memo,
        )


class ScheduleAndMemoModal(Modal, title="일정 및 메모 설정"):
    date_input = TextInput(
        label="날짜",
        placeholder="예) 0514  /  20260514  /  2026/05/14",
        min_length=3,
        max_length=10,
    )
    time_input = TextInput(
        label="시간",
        placeholder="예) 2000  /  20  /  20:00",
        min_length=1,
        max_length=5,
    )
    memo_input = TextInput(
        label="공지/메모 (선택사항)",
        placeholder="예) 신규 환영, 헤드셋 필수, 도구 챙겨오세요",
        required=False,
        max_length=150,
        style=discord.TextStyle.short,
    )

    def __init__(self, recruit_view: "RecruitView", raid_info: dict | None = None) -> None:
        super().__init__()
        self.recruit_view = recruit_view
        self.raid_info = raid_info or {}

    async def on_submit(self, interaction: discord.Interaction) -> None:
        dt = _parse_schedule(self.date_input.value, self.time_input.value)
        if dt is None:
            await interaction.response.send_message(
                "❌ 날짜/시간 형식이 올바르지 않습니다.\n"
                "날짜: `0514` `20260514` `2026/05/14`\n"
                "시간: `2000` `20` `20:00`",
                ephemeral=True,
            )
            return
        error = validate_party_schedule(dt, self.raid_info)
        if error:
            await interaction.response.send_message(error, ephemeral=True)
            return

        self.recruit_view.scheduled_time     = _format_schedule(dt)
        self.recruit_view.scheduled_datetime = dt.isoformat()
        self.recruit_view.memo = self.memo_input.value.strip() or None
        self.recruit_view._build()

        await interaction.response.defer()
        orig = self.recruit_view._original_interaction
        if orig:
            await orig.edit_original_response(
                content=self.recruit_view._status_text(),
                view=self.recruit_view,
            )


class CancelModal(Modal, title="공대 취소"):
    reason = TextInput(
        label="취소 사유 (선택사항)",
        placeholder="예) 인원 부족, 일정 변경, 개인 사정 등",
        required=False,
        max_length=200,
        style=discord.TextStyle.short,
    )

    def __init__(self, party: dict) -> None:
        super().__init__()
        self.party = party

    async def on_submit(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer(ephemeral=True)
        result = await _cancel_party_core(
            interaction.client, self.party["message_id"], str(interaction.user.id),
            self.reason.value.strip(),
        )
        if not result["success"]:
            await interaction.followup.send(f"❌ {result['reason']}", ephemeral=True)
            return
        await interaction.followup.send("❌ 공대가 취소되었습니다.", ephemeral=True)


class ScheduleChangeModal(Modal, title="일정 및 메모 변경"):
    date_input = TextInput(
        label="날짜",
        placeholder="예) 0514  /  20260514  /  2026/05/14",
        min_length=3,
        max_length=10,
    )
    time_input = TextInput(
        label="시간",
        placeholder="예) 2000  /  20  /  20:00",
        min_length=1,
        max_length=5,
    )
    memo_input = TextInput(
        label="공지/메모 (비워두면 기존 메모 삭제)",
        required=False,
        max_length=150,
        style=discord.TextStyle.short,
    )

    def __init__(self, party: dict) -> None:
        super().__init__()
        self.party = party
        if party.get("memo"):
            self.memo_input.default = party["memo"]

    async def on_submit(self, interaction: discord.Interaction) -> None:
        dt_kst = _parse_schedule(self.date_input.value, self.time_input.value)
        if dt_kst is None:
            await interaction.response.send_message(
                "❌ 날짜/시간 형식이 올바르지 않습니다.\n"
                "날짜: `0514` `20260514` `2026/05/14`\n"
                "시간: `2000` `20` `20:00`",
                ephemeral=True,
            )
            return

        await interaction.response.defer(ephemeral=True)
        memo = self.memo_input.value.strip() or None
        result = await _reschedule_party_core(
            interaction.client, self.party["message_id"], str(interaction.user.id), dt_kst, memo,
            source="discord",
        )
        if not result["success"]:
            await interaction.followup.send(f"❌ {result['reason']}", ephemeral=True)
            return
        await interaction.followup.send(
            f"📅 일정이 **{result['scheduled_time']}**으로 변경되었습니다.", ephemeral=True
        )


async def _create_party_core(
    bot,
    guild_id: str,
    leader_id: str,
    forum_channel_id: str,
    raid_name: str,
    difficulty: str,
    proficiency: str,
    scheduled_time: str,
    scheduled_datetime: str | None = None,
    memo: str | None = None,
) -> dict:
    """공대 생성 핵심 로직 — 디스코드 명령어(/공대모집)와 웹 API가 공유.
    interaction 없이 bot 인스턴스만으로 동작해서 웹에서 트리거해도 그대로 쓸 수 있다.

    같은 파티장의 생성 요청은 파티장별 락으로 한 번에 하나씩 처리한다 — 중복 확인이 스레드
    생성 전이고 DB 저장은 스레드 생성 뒤라, 두 요청이 동시에 오면 둘 다 중복 없음으로 보고
    스레드를 두 개 만들었다. DB 저장이 실패하면 방금 만든 스레드를 지워 고아 스레드를 남기지
    않고, 구독자 DM은 응답을 붙잡지 않도록 백그라운드로 보낸다(웹 20초 타임아웃)."""
    import asyncio

    lock = _create_party_locks.setdefault(leader_id, asyncio.Lock())
    async with lock:
        return await _create_party_locked(
            bot, guild_id, leader_id, forum_channel_id, raid_name, difficulty, proficiency,
            scheduled_time, scheduled_datetime, memo,
        )


_create_party_locks: dict = {}


async def _create_party_locked(
    bot, guild_id: str, leader_id: str, forum_channel_id: str, raid_name: str, difficulty: str,
    proficiency: str, scheduled_time: str, scheduled_datetime: str | None, memo: str | None,
) -> dict:
    # 응답이 느릴 때 폼 재제출/더블클릭으로 같은 조건의 파티가 짧은 시간 안에 다시
    # 요청되면, 스레드를 또 만들지 않고 방금 만든 파티를 그대로 반환한다
    # (정상 스레드 + 빈 스레드가 함께 생기던 증상의 원인).
    duplicate = await db.find_recent_duplicate_party(leader_id, raid_name, difficulty, scheduled_datetime)
    if duplicate:
        return duplicate

    diff_info   = get_difficulty_info(raid_name, difficulty)
    total_slots = diff_info["total_slots"]
    min_level   = diff_info["min_level"]

    raid_info  = RAIDS.get(raid_name, {})
    short_name = raid_info.get("short_name", raid_name)

    tmp_party = {
        "message_id": "0", "channel_id": "0", "guild_id": guild_id,
        "leader_id": leader_id, "raid_name": raid_name,
        "difficulty": difficulty, "proficiency": proficiency,
        "scheduled_time": scheduled_time, "total_slots": total_slots,
        "min_level": min_level, "status": "recruiting",
    }

    from bot.ui.embeds import party_embed
    embed = party_embed(tmp_party, [])
    view  = PartyView(total_slots=total_slots)

    forum = bot.get_channel(int(forum_channel_id))
    if forum is None:
        forum = await bot.fetch_channel(int(forum_channel_id))
    thread_name = f"{short_name} {difficulty} {proficiency} — {scheduled_time}"
    thread, starter_msg = await forum.create_thread(name=thread_name, embed=embed, view=view)

    try:
        await db.create_party(
            message_id=str(starter_msg.id), channel_id=str(thread.id),
            guild_id=guild_id, leader_id=leader_id,
            raid_name=raid_name, difficulty=difficulty, proficiency=proficiency,
            scheduled_time=scheduled_time, scheduled_datetime=scheduled_datetime,
            total_slots=total_slots, min_level=min_level, memo=memo,
        )
    except Exception:
        # DB에 못 남긴 스레드는 버튼이 전부 "유효하지 않은 파티"가 되는 고아 — 지운다
        try:
            await thread.delete()
        except Exception:
            pass
        raise

    # 실제 message_id 기반 embed 갱신
    party = await db.get_party(str(starter_msg.id))
    try:
        await starter_msg.edit(embed=party_embed(party, []), view=view)
    except discord.HTTPException:
        pass

    _spawn_background(
        _notify_new_party_subscribers(
            bot, guild_id, leader_id, raid_name, difficulty, proficiency,
            scheduled_time, scheduled_datetime, str(thread.id), str(starter_msg.id),
        ),
        "구독자 DM",
    )
    return party


async def _notify_new_party_subscribers(
    bot, guild_id: str, leader_id: str, raid_name: str, difficulty: str, proficiency: str,
    scheduled_time: str, scheduled_datetime: str | None, thread_id: str, new_msg_id: str,
) -> None:
    """새 공대 구독자 DM 발송 (생성자·이미 해당 레이드 참여 중인 유저 제외)."""
    targets = await _new_party_dm_targets(raid_name, difficulty, leader_id, scheduled_datetime, new_msg_id)
    if targets:
        dm_embed = discord.Embed(
            title=f"🔔 {raid_name} {difficulty} 새 공대가 모집을 시작했습니다!",
            url=f"https://discord.com/channels/{guild_id}/{thread_id}/{new_msg_id}",
            description=f"숙련도: **{proficiency}** | 일정: **{scheduled_time}**",
            color=0x3498DB,
        )
        for sub_id in targets:
            try:
                user = await _get_user(bot, sub_id)
                await user.send(embed=dm_embed)
            except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                pass
            await db.log_notification(sub_id, raid_name, difficulty, new_msg_id)


async def _new_party_dm_targets(
    raid_name: str, difficulty: str, leader_id: str | None, scheduled_datetime: str | None,
    new_msg_id: str = "",
) -> list[str]:
    """새 공대 구독자 DM을 받을 사람 — 실제 발송(_notify_new_party_subscribers)과 개설 화면의
    "구독자 N명" 미리보기(/api/internal/raid-subscribers-count)가 같은 규칙을 쓰도록 한 곳에 둔다.
    규칙: 이 레이드의 해당 난이도 또는 '전체' 난이도 구독자(같은 사람은 한 번) 중에서
    개설자(leader_id)와, 공대 일정이 속한 주차(일정 없으면 이번 주)에 같은 레이드의 다른
    활성 공대(모집중/만석/마감)에 이미 들어가 있는 사람을 뺀다. DM 차단 여부는 보내 봐야
    알 수 있어 빼지 않는다."""
    subscribers = list(dict.fromkeys(await db.get_raid_subscribers(raid_name, difficulty)))
    if not subscribers:
        return []
    try:
        party_week_key = db.get_week_key_for_dt(scheduled_datetime) if scheduled_datetime else db.get_week_key()
    except ValueError:
        party_week_key = db.get_week_key()
    targets = []
    for sub_id in subscribers:
        if sub_id == leader_id:
            continue
        if await db.get_user_active_slots_in_raid(sub_id, raid_name, new_msg_id, party_week_key):
            continue
        targets.append(sub_id)
    return targets


async def _post_party(
    interaction: discord.Interaction,
    raid_name: str,
    difficulty: str,
    proficiency: str,
    scheduled_time: str,
    scheduled_datetime: str | None = None,
    forum_channel_id: str | None = None,
    memo: str | None = None,
) -> None:
    leader_id = str(interaction.user.id)
    await interaction.response.edit_message(content="✅ 공대 모집 게시물을 생성합니다.", view=None)
    try:
        party = await _create_party_core(
            interaction.client, str(interaction.guild_id), leader_id, forum_channel_id,
            raid_name, difficulty, proficiency, scheduled_time, scheduled_datetime, memo,
        )
    except discord.HTTPException as e:
        # 포럼 채널이 삭제됐거나 권한이 없는 등 스레드 생성이 실패한 경우 — 이전에는
        # 예외가 조용히 사라져서 사용자가 "생성합니다" 메시지만 보고 방치됐다(스레드는
        # 안 만들어졌는데 재시도할 방법도 안내되지 않음).
        try:
            await interaction.edit_original_response(
                content=f"❌ 공대 생성에 실패했습니다: {e}\n`/공대모집`으로 다시 시도해주세요.",
            )
        except discord.HTTPException:
            pass
        return
    await _offer_leader_join(interaction, party)


async def _offer_leader_join(interaction: discord.Interaction, party: dict) -> None:
    """공대 생성 직후 리더에게 바로 참여할 캐릭터를 물어본다(웹의 개설 폼에 있는
    "참여할 캐릭터" 선택과 동등한 경험을 디스코드에도 제공). 참여 가능한 캐릭터가
    없으면 조용히 넘어가고, 나중에 "참여하기" 버튼으로 참가할 수 있다."""
    message_id = party["message_id"]
    leader_id = party["leader_id"]
    result = await db.get_party_join_eligibility(message_id, leader_id)
    if not result["can_join"] or not result["qualifying"]:
        return

    party_view = PartyView(total_slots=result["total_slots"])
    view = CharSelectView(leader_id, result["qualifying"], message_id, result["total_slots"], party_view)
    try:
        msg = await interaction.followup.send(
            "공대가 생성되었습니다! 참여할 캐릭터를 선택하세요 "
            "(선택하지 않아도 나중에 '참여하기' 버튼으로 참가할 수 있습니다):",
            view=view, ephemeral=True,
        )
        view.message = msg
    except discord.HTTPException:
        pass


async def _auto_join_dps(
    interaction: discord.Interaction,
    discord_id: str,
    char_info: dict,
    message_id: str,
    total_slots: int,
    party_view: "PartyView",
    *,
    party_group: int | None = None,
    party_split: int | None = None,
    responded: bool = False,
) -> None:
    """딜러 클래스 자동 딜러 배정 후 참여."""
    ok, slot_number, msg_text = await db.auto_assign_slot(
        message_id, discord_id,
        char_info["name"], char_info["class"], "dps", total_slots,
        party_group=party_group,
        party_split=party_split,
    )
    result = (
        f"✅ **{char_info['name']}** ({char_info['class']}) ⚔️ 딜러로 "
        f"**{slot_number}번** 슬롯에 참여했습니다!"
        if ok else f"❌ {msg_text}"
    )
    if responded:
        await interaction.response.edit_message(content=result, view=None)
    else:
        await interaction.response.send_message(result, ephemeral=True)

    if ok:
        # 웹 참여 API와 같은 후처리(대기열 제거·임베드·만석 공지·파티장 DM).
        # 임베드는 interaction.channel이 아니라 party의 실제 channel_id로 찾는다 — 공대 생성
        # 직후 리더가 스레드 밖에서 바로 참여하면 interaction.channel은 그 스레드가 아니다.
        await _after_join_core(
            interaction.client, message_id, discord_id, char_info["name"], char_info["class"], "dps",
        )


# ─────────────────────────────────────────────────────
# 공대 모집 — 참여 기반 View
# ─────────────────────────────────────────────────────

class PartyView(View):
    """공대 뷰 — 참여하기 / 나가기 / 빈자리 알림 / ⚙️ 관리(파티장 전용 패널)."""

    def __init__(self, total_slots: int = 8, closed: bool = False) -> None:
        super().__init__(timeout=None)
        self.total_slots = total_slots

        join_btn = Button(
            label="참여하기", emoji="⚔️",
            style=discord.ButtonStyle.primary,
            custom_id="party:join",
            disabled=closed,
            row=0,
        )
        join_btn.callback = self._handle_join
        self.add_item(join_btn)

        leave_btn = Button(
            label="나가기", emoji="🚪",
            style=discord.ButtonStyle.secondary,
            custom_id="party:leave",
            row=0,
        )
        leave_btn.callback = self._handle_leave
        self.add_item(leave_btn)

        waitlist_btn = Button(
            label="빈자리 알림", emoji="🔔",
            style=discord.ButtonStyle.secondary,
            custom_id="party:waitlist",
            row=1,
        )
        waitlist_btn.callback = self._handle_waitlist
        self.add_item(waitlist_btn)

        manage_btn = Button(
            label="관리", emoji="⚙️",
            style=discord.ButtonStyle.secondary,
            custom_id="party:manage",
            row=1,
        )
        manage_btn.callback = self._handle_manage
        self.add_item(manage_btn)

        switch_btn = Button(
            label="캐릭터 변경", emoji="🔁",
            style=discord.ButtonStyle.secondary,
            custom_id="party:switch",
            row=2,
        )
        switch_btn.callback = self._handle_switch_character
        self.add_item(switch_btn)

        role_btn = Button(
            label="역할 변경", emoji="🔄",
            style=discord.ButtonStyle.secondary,
            custom_id="party:switch-role",
            row=2,
        )
        role_btn.callback = self._handle_switch_role
        self.add_item(role_btn)

    # ── 참여하기 ────────────────────────────────────

    async def _handle_join(self, interaction: discord.Interaction) -> None:
        party = await db.get_party_by_channel(str(interaction.channel.id))
        if not party:
            await interaction.response.send_message("유효하지 않은 파티입니다.", ephemeral=True)
            return

        message_id = party["message_id"]
        discord_id = str(interaction.user.id)

        # 참여 가능 여부 판단은 웹 참여 API와 공유하는 단일 로직(db.get_party_join_eligibility)을 통해서만.
        result = await db.get_party_join_eligibility(message_id, discord_id)
        if not result["can_join"]:
            await interaction.response.send_message(result["reason"], ephemeral=True)
            return

        qualifying = result["qualifying"]

        if not qualifying:
            detail = _ineligible_lines(result)
            await interaction.response.send_message(
                f"**{party['raid_name']} {party['difficulty']}** 에 참여 가능한 캐릭터가 없습니다.\n{detail}",
                ephemeral=True,
            )
            return

        p_split     = result["party_split"]
        total_slots = result["total_slots"]

        if len(qualifying) == 1:
            q = qualifying[0]
            if p_split and total_slots > p_split:
                current_slots = await db.get_party_slots(message_id)
                view = PartyGroupSelectView(
                    discord_id, q, message_id, total_slots,
                    p_split, current_slots, self,
                )
                await interaction.response.send_message(
                    f"**{q['name']}** ({q['class']}) — 참여할 파티를 선택하세요:",
                    view=view, ephemeral=True,
                )
                try:
                    view.message = await interaction.original_response()
                except discord.HTTPException:
                    pass
            elif q["class"] in SUPPORT_CLASSES:
                view = RoleSelectView(discord_id, q, message_id, total_slots, self)
                await interaction.response.send_message(
                    f"**{q['name']}** ({q['class']}) — 역할을 선택하세요:",
                    view=view, ephemeral=True,
                )
                try:
                    view.message = await interaction.original_response()
                except discord.HTTPException:
                    pass
            else:
                await _auto_join_dps(
                    interaction, discord_id, q, message_id, total_slots, self,
                )
        else:
            view = CharSelectView(discord_id, qualifying, message_id, total_slots, self)
            await interaction.response.send_message("참여할 캐릭터를 선택하세요:", view=view, ephemeral=True)
            try:
                view.message = await interaction.original_response()
            except discord.HTTPException:
                pass

    # ── 나가기 ─────────────────────────────────────

    async def _handle_leave(self, interaction: discord.Interaction) -> None:
        party = await db.get_party_by_channel(str(interaction.channel.id))
        if db.is_ended(party):
            await interaction.response.send_message("유효하지 않은 파티입니다.", ephemeral=True)
            return

        message_id = party["message_id"]
        discord_id = str(interaction.user.id)

        # 웹 API와 같은 _leave_party_core — 파티장 위임/전원 이탈 종료/빈자리 공지·대기열 알림까지
        # 한 곳에서 처리한다(예전엔 여기 따로 구현돼 있어 결과가 어긋날 수 있었다).
        # 임베드 편집·채널 공지 등 디스코드 호출이 여러 번이라 먼저 defer로 응답을 확보한다.
        await interaction.response.defer(ephemeral=True, thinking=True)
        ok, reason = await _leave_party_core(interaction.client, message_id, discord_id)
        if not ok:
            await interaction.followup.send(reason or "파티에 참여하지 않았습니다.", ephemeral=True)
            return
        updated = await db.get_party(message_id)
        if updated and updated["leader_id"] != party["leader_id"] and party["leader_id"] == discord_id:
            await interaction.followup.send(
                f"파티에서 나갔습니다. <@{updated['leader_id']}>님이 새 파티장이 되었습니다.", ephemeral=True
            )
        else:
            await interaction.followup.send("파티에서 나갔습니다.", ephemeral=True)

    # ── 관리 패널 오픈 ───────────────────────────────

    async def _handle_manage(self, interaction: discord.Interaction) -> None:
        party = await db.get_party_by_channel(str(interaction.channel.id))
        if db.is_ended(party):
            await interaction.response.send_message("유효하지 않은 파티입니다.", ephemeral=True)
            return
        # 패널 안의 모든 액션이 _require_leader_or_admin이라 진입도 같은 기준으로 —
        # 이전엔 진입만 파티장 전용이라 관리자가 웹에서는 되고 디스코드에서는 안 됐다.
        err = _require_leader_or_admin(party, str(interaction.user.id))
        if err:
            await interaction.response.send_message(err, ephemeral=True)
            return
        # self.total_slots는 봇 재시작 후 재등록된 영속 뷰에서는 기본값(8)이라 믿을 수 없다 —
        # 항상 DB의 현재 정원을 쓴다(난이도 변경으로 정원이 바뀌었을 수도 있음).
        view = ManageView(party, interaction.message, party["total_slots"])
        await interaction.response.send_message("⚙️ **공대 관리**", view=view, ephemeral=True)
        view._manage_interaction = interaction

    # ── 캐릭터 변경 ────────────────────────────────────

    async def _handle_switch_character(self, interaction: discord.Interaction) -> None:
        party = await db.get_party_by_channel(str(interaction.channel.id))
        if db.is_ended(party):
            await interaction.response.send_message("유효하지 않은 파티입니다.", ephemeral=True)
            return

        discord_id = str(interaction.user.id)
        result = await db.get_party_switch_eligibility(party["message_id"], discord_id)
        if not result["can_switch"]:
            await interaction.response.send_message(result["reason"], ephemeral=True)
            return
        if not result["candidates"]:
            await interaction.response.send_message(
                "변경할 수 있는 다른 캐릭터가 없습니다.", ephemeral=True
            )
            return

        view = CharacterSwitchSelectView(discord_id, party["message_id"], result["candidates"], self)
        await interaction.response.send_message(
            f"현재 **{result['current_character']}**(으)로 참여 중입니다. 변경할 캐릭터를 선택하세요:",
            view=view, ephemeral=True,
        )
        try:
            view.message = await interaction.original_response()
        except discord.HTTPException:
            pass

    # ── 역할 변경 ────────────────────────────────────
    # 캐릭터는 그대로 두고 딜러/서포터만 바꾸는 저비용 액션 — 웹(party_detail.html)엔
    # 이미 있었는데 디스코드엔 버튼이 안 붙어있었다. 직업 적합성/같은 소파티 내 서포터
    # 중복 여부는 db.switch_party_role(_switch_role_core 경유)이 이미 검증하고 사유
    # 메시지까지 만들어주므로 여기서 따로 재검증하지 않고 그대로 토글만 시도한다.

    async def _handle_switch_role(self, interaction: discord.Interaction) -> None:
        party = await db.get_party_by_channel(str(interaction.channel.id))
        if db.is_ended(party):
            await interaction.response.send_message("유효하지 않은 파티입니다.", ephemeral=True)
            return

        discord_id = str(interaction.user.id)
        slots = await db.get_party_slots(party["message_id"])
        my_slot = next((s for s in slots if s["discord_id"] == discord_id), None)
        if not my_slot:
            await interaction.response.send_message("이 파티에 참여 중이 아닙니다.", ephemeral=True)
            return

        new_role = "dps" if my_slot["role"] == "support" else "support"
        result = await _switch_role_core(interaction.client, party["message_id"], discord_id, new_role)
        if not result["success"]:
            await interaction.response.send_message(result["reason"], ephemeral=True)
            return
        label = "서포터" if new_role == "support" else "딜러"
        await interaction.response.send_message(f"✅ 역할이 **{label}**(으)로 변경되었습니다.", ephemeral=True)

    # ── 빈자리 알림 ──────────────────────────────────

    async def _handle_waitlist(self, interaction: discord.Interaction) -> None:
        party = await db.get_party_by_channel(str(interaction.channel.id))
        if db.is_ended(party):
            await interaction.response.send_message("유효하지 않은 파티입니다.", ephemeral=True)
            return
        discord_id = str(interaction.user.id)
        message_id = party["message_id"]

        # 이미 파티에 참여 중이면 알림 불필요
        slots = await db.get_party_slots(message_id)
        if any(s["discord_id"] == discord_id for s in slots):
            await interaction.response.send_message(
                "이미 파티에 참여 중입니다.", ephemeral=True
            )
            return

        waitlist = await db.get_waitlist(message_id)
        if discord_id in waitlist:
            await db.remove_waitlist(message_id, discord_id)
            await interaction.response.send_message(
                "🔕 빈자리 알림이 취소되었습니다.", ephemeral=True
            )
        else:
            await db.add_waitlist(message_id, discord_id)
            await interaction.response.send_message(
                "🔔 빈자리가 생기면 DM으로 알려드립니다.", ephemeral=True
            )



# ─────────────────────────────────────────────────────
# 공대 모집 — 캐릭터 선택 → 파티 선택 → 역할 선택 플로우
# ─────────────────────────────────────────────────────

class PartyGroupSelectView(View):
    """다중 파티일 때 참여할 파티(1파티/2파티)를 선택하는 뷰."""

    def __init__(
        self,
        discord_id: str,
        char_info: dict,
        message_id: str,
        total_slots: int,
        party_split: int,
        current_slots: list[dict],
        party_view: PartyView,
    ) -> None:
        super().__init__(timeout=60)
        self.discord_id  = discord_id
        self.char_info   = char_info
        self.message_id  = message_id
        self.total_slots = total_slots
        self.party_split = party_split
        self.party_view  = party_view
        self.message: discord.Message | None = None

        slot_map    = {s["slot_number"]: s for s in current_slots}
        num_parties = total_slots // party_split

        for p in range(num_parties):
            start  = p * party_split + 1
            filled = sum(1 for sn in range(start, start + party_split) if sn in slot_map)
            is_full = filled >= party_split
            btn = Button(
                label=f"{p + 1}파티  {filled}/{party_split}" + ("  (만석)" if is_full else ""),
                style=discord.ButtonStyle.secondary if is_full else discord.ButtonStyle.primary,
                disabled=is_full,
            )
            btn.callback = self._make_cb(p + 1)
            self.add_item(btn)

    async def on_timeout(self) -> None:
        if self.message:
            try:
                await self.message.edit(content="⏱️ 선택 시간(60초)이 초과되었습니다.", view=None)
            except discord.HTTPException:
                pass

    def _make_cb(self, party_group: int):
        async def cb(interaction: discord.Interaction) -> None:
            if str(interaction.user.id) != self.discord_id:
                await interaction.response.send_message("본인만 선택할 수 있습니다.", ephemeral=True)
                return
            party = await db.get_party(self.message_id)
            if db.is_ended(party):
                await interaction.response.edit_message(content="❌ 파티가 이미 종료되었습니다.", view=None)
                return
            if party["status"] == "closed":
                await interaction.response.edit_message(content="❌ 모집이 마감되어 참여할 수 없습니다.", view=None)
                return
            if self.char_info["class"] in SUPPORT_CLASSES:
                view = RoleSelectView(
                    self.discord_id, self.char_info, self.message_id,
                    self.total_slots, self.party_view,
                    party_group=party_group, party_split=self.party_split,
                )
                await interaction.response.edit_message(
                    content=(
                        f"**{self.char_info['name']}** ({self.char_info['class']}) "
                        f"{party_group}파티 — 역할을 선택하세요:"
                    ),
                    view=view,
                )
                try:
                    view.message = await interaction.original_response()
                except discord.HTTPException:
                    pass
            else:
                await _auto_join_dps(
                    interaction, self.discord_id, self.char_info,
                    self.message_id, self.total_slots, self.party_view,
                    party_group=party_group, party_split=self.party_split,
                    responded=True,
                )
        return cb


class CharSelectView(View):
    def __init__(
        self,
        discord_id: str,
        qualifying: list[dict],
        message_id: str,
        total_slots: int,
        party_view: PartyView,
    ) -> None:
        super().__init__(timeout=60)
        self.discord_id = discord_id
        self.char_map = {q["name"]: q for q in qualifying}
        self.message_id = message_id
        self.total_slots = total_slots
        self.party_view = party_view
        self.message: discord.Message | None = None

        options = [
            _char_option(q) for q in qualifying
        ]
        self.add_item(PagedSelect(options, self._on_select, placeholder="참여할 캐릭터를 선택하세요"))

    async def on_timeout(self) -> None:
        if self.message:
            try:
                await self.message.edit(content="⏱️ 선택 시간(60초)이 초과되었습니다.", view=None)
            except discord.HTTPException:
                pass

    async def _on_select(self, interaction: discord.Interaction) -> None:
        if str(interaction.user.id) != self.discord_id:
            await interaction.response.send_message("본인만 선택할 수 있습니다.", ephemeral=True)
            return
        char_name = interaction.data["values"][0]
        char_info = self.char_map[char_name]

        party = await db.get_party(self.message_id)
        if db.is_ended(party):
            await interaction.response.edit_message(content="❌ 파티가 이미 종료되었습니다.", view=None)
            return
        if party["status"] == "closed":
            await interaction.response.edit_message(content="❌ 모집이 마감되어 참여할 수 없습니다.", view=None)
            return

        p_split = None
        raid_info = RAIDS.get(party["raid_name"], {})
        p_split = (raid_info.get("difficulties") or {}).get(party["difficulty"], {}).get("party_split")

        if p_split and self.total_slots > p_split:
            current_slots = await db.get_party_slots(self.message_id)
            view = PartyGroupSelectView(
                self.discord_id, char_info, self.message_id,
                self.total_slots, p_split, current_slots, self.party_view,
            )
            await interaction.response.edit_message(
                content=f"**{char_name}** ({char_info['class']}) — 참여할 파티를 선택하세요:",
                view=view,
            )
            try:
                view.message = await interaction.original_response()
            except discord.HTTPException:
                pass
        elif char_info["class"] in SUPPORT_CLASSES:
            view = RoleSelectView(self.discord_id, char_info, self.message_id, self.total_slots, self.party_view)
            await interaction.response.edit_message(
                content=f"**{char_name}** ({char_info['class']}) — 역할을 선택하세요:",
                view=view,
            )
            try:
                view.message = await interaction.original_response()
            except discord.HTTPException:
                pass
        else:
            await _auto_join_dps(
                interaction, self.discord_id, char_info,
                self.message_id, self.total_slots, self.party_view,
                responded=True,
            )


class CharacterSwitchSelectView(View):
    """"캐릭터 변경" 1단계 — 후보 캐릭터 선택. 같은 레이드의 다른 공대에 이미
    참여 중인 캐릭터도 후보에 포함하되 라벨에 "(타 공대 참여중)"을 붙여 보여준다."""

    def __init__(
        self, discord_id: str, message_id: str, candidates: list[dict], party_view: PartyView,
    ) -> None:
        super().__init__(timeout=60)
        self.discord_id = discord_id
        self.message_id = message_id
        self.candidate_map = {c["name"]: c for c in candidates}
        self.party_view = party_view
        self.message: discord.Message | None = None

        options = [
            discord.SelectOption(
                label=c["name"],
                description=(
                    f"{c['class']} | {c['level']:.0f}"
                    + (" | 타 공대 참여중" if c["in_other_party"] else "")
                ),
                value=c["name"],
            )
            for c in candidates
        ]
        self.add_item(PagedSelect(options, self._on_select, placeholder="변경할 캐릭터를 선택하세요"))

    async def on_timeout(self) -> None:
        if self.message:
            try:
                await self.message.edit(content="⏱️ 선택 시간(60초)이 초과되었습니다.", view=None)
            except discord.HTTPException:
                pass

    async def _on_select(self, interaction: discord.Interaction) -> None:
        if str(interaction.user.id) != self.discord_id:
            await interaction.response.send_message("본인만 선택할 수 있습니다.", ephemeral=True)
            return
        char_name = interaction.data["values"][0]
        candidate = self.candidate_map[char_name]

        view = CharacterSwitchConfirmView(self.discord_id, self.message_id, candidate, self.party_view)
        warning = (
            "\n⚠️ 이 캐릭터가 참여 중인 다른 공대에서는 자동으로 나가게 됩니다."
            if candidate["in_other_party"] else ""
        )
        await interaction.response.edit_message(
            content=f"**{char_name}**(으)로 변경하시겠습니까?{warning}", view=view,
        )
        try:
            view.message = await interaction.original_response()
        except discord.HTTPException:
            pass


class CharacterSwitchConfirmView(View):
    """"캐릭터 변경" 2단계 — 최종 확인/취소."""

    def __init__(
        self, discord_id: str, message_id: str, candidate: dict, party_view: PartyView,
    ) -> None:
        super().__init__(timeout=60)
        self.discord_id = discord_id
        self.message_id = message_id
        self.candidate = candidate
        self.party_view = party_view
        self.message: discord.Message | None = None

        confirm_btn = Button(label="확인", style=discord.ButtonStyle.danger)
        confirm_btn.callback = self._on_confirm
        self.add_item(confirm_btn)

        cancel_btn = Button(label="취소", style=discord.ButtonStyle.secondary)
        cancel_btn.callback = self._on_cancel
        self.add_item(cancel_btn)

    async def on_timeout(self) -> None:
        if self.message:
            try:
                await self.message.edit(content="⏱️ 확인 시간(60초)이 초과되었습니다.", view=None)
            except discord.HTTPException:
                pass

    async def _on_confirm(self, interaction: discord.Interaction) -> None:
        if str(interaction.user.id) != self.discord_id:
            await interaction.response.send_message("본인만 사용할 수 있습니다.", ephemeral=True)
            return
        result = await _switch_character_core(
            interaction.client, self.message_id, self.discord_id, self.candidate["name"]
        )
        if not result["success"]:
            await interaction.response.edit_message(content=f"❌ {result['reason']}", view=None)
            return
        note = "\n(참여 중이던 다른 공대에서는 자동으로 나갔습니다.)" if result["left_other_party"] else ""
        await interaction.response.edit_message(
            content=f"✅ **{self.candidate['name']}**(으)로 변경되었습니다.{note}", view=None,
        )

    async def _on_cancel(self, interaction: discord.Interaction) -> None:
        if str(interaction.user.id) != self.discord_id:
            await interaction.response.send_message("본인만 사용할 수 있습니다.", ephemeral=True)
            return
        await interaction.response.edit_message(content="취소되었습니다.", view=None)


class RoleSelectView(View):
    def __init__(
        self,
        discord_id: str,
        char_info: dict,
        message_id: str,
        total_slots: int,
        party_view: PartyView,
        *,
        party_group: int | None = None,
        party_split: int | None = None,
    ) -> None:
        super().__init__(timeout=60)
        self.discord_id  = discord_id
        self.char_info   = char_info
        self.message_id  = message_id
        self.total_slots = total_slots
        self.party_view  = party_view
        self.party_group = party_group
        self.party_split = party_split
        self.message: discord.Message | None = None

        is_support = char_info["class"] in SUPPORT_CLASSES

        dps_btn = Button(label="딜러", emoji="⚔️", style=discord.ButtonStyle.secondary)
        dps_btn.callback = self._make_role_cb("dps")
        self.add_item(dps_btn)

        support_btn = Button(
            label="서포터 (추천)" if is_support else "서포터",
            emoji="🛡️",
            style=discord.ButtonStyle.primary,
        )
        support_btn.callback = self._make_role_cb("support")
        self.add_item(support_btn)

    async def on_timeout(self) -> None:
        if self.message:
            try:
                await self.message.edit(content="⏱️ 선택 시간(60초)이 초과되었습니다.", view=None)
            except discord.HTTPException:
                pass

    def _make_role_cb(self, role: str):
        async def cb(interaction: discord.Interaction) -> None:
            if str(interaction.user.id) != self.discord_id:
                await interaction.response.send_message("본인만 선택할 수 있습니다.", ephemeral=True)
                return

            # 역할 선택 시점에 party 상태 재확인
            party = await db.get_party(self.message_id)
            if db.is_ended(party):
                await interaction.response.edit_message(content="❌ 파티가 이미 종료되었습니다.", view=None)
                return
            if party["status"] == "closed":
                await interaction.response.edit_message(content="❌ 모집이 마감되어 참여할 수 없습니다.", view=None)
                return

            char = self.char_info
            ok, slot_number, msg_text = await db.auto_assign_slot(
                self.message_id, self.discord_id,
                char["name"], char["class"], role, self.total_slots,
                party_group=self.party_group,
                party_split=self.party_split,
            )
            if not ok:
                await interaction.response.edit_message(content=f"❌ {msg_text}", view=None)
                return
            role_icon = "🛡️" if role == "support" else "⚔️"
            role_text = "서포터" if role == "support" else "딜러"
            await interaction.response.edit_message(
                content=(
                    f"✅ **{char['name']}** ({char['class']}) {role_icon} {role_text}로 "
                    f"**{slot_number}번** 슬롯에 참여했습니다!"
                ),
                view=None,
            )
            await _after_join_core(
                interaction.client, self.message_id, self.discord_id, char["name"], char["class"], role,
            )
        return cb


# ─────────────────────────────────────────────────────
# 난이도/숙련도 수정 선택 뷰
# ─────────────────────────────────────────────────────

class DifficultyEditView(View):
    """난이도 Select + 숙련도 Select를 한 화면에 두고 "확인" 버튼으로 한 번에
    제출한다 — Modal은 TextInput만 지원해 고정 선택지인 난이도/숙련도엔 안 맞는다."""

    def __init__(
        self, party: dict, original_message: discord.Message | None, total_slots: int,
    ) -> None:
        super().__init__(timeout=60)
        self.party             = party
        self.original_message  = original_message
        self.total_slots       = total_slots
        self.selected_difficulty  = party["difficulty"]
        self.selected_proficiency = party["proficiency"]

        raid_info = RAIDS.get(party["raid_name"], {})
        diff_options = [
            discord.SelectOption(label=d, value=d, default=(d == party["difficulty"]))
            for d, info in (raid_info.get("difficulties") or {}).items()
            if allows_party(info) or d == party["difficulty"]
        ]
        diff_select = Select(placeholder="난이도 선택", options=diff_options, row=0)
        diff_select.callback = self._on_select_difficulty
        self.add_item(diff_select)

        prof_options = [
            discord.SelectOption(label=p, value=p, description=desc, default=(p == party["proficiency"]))
            for p, desc in PROFICIENCY.items()
        ]
        prof_select = Select(placeholder="숙련도 선택", options=prof_options, row=1)
        prof_select.callback = self._on_select_proficiency
        self.add_item(prof_select)

        confirm_btn = Button(label="확인", style=discord.ButtonStyle.primary, row=2)
        confirm_btn.callback = self._on_confirm
        self.add_item(confirm_btn)

    async def _on_select_difficulty(self, interaction: discord.Interaction) -> None:
        self.selected_difficulty = interaction.data["values"][0]
        await interaction.response.defer()

    async def _on_select_proficiency(self, interaction: discord.Interaction) -> None:
        self.selected_proficiency = interaction.data["values"][0]
        await interaction.response.defer()

    async def _on_confirm(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer()
        result = await _edit_party_difficulty_core(
            interaction.client, self.party["message_id"], str(interaction.user.id),
            self.selected_difficulty, self.selected_proficiency, source="discord",
        )
        if not result["success"]:
            await interaction.edit_original_response(content=f"❌ {result['reason']}", view=None)
            return
        label = f"{self.selected_difficulty} {self.selected_proficiency}"
        if self.original_message:
            post_party = await db.get_party(self.party["message_id"])
            if post_party and not db.is_ended(post_party):
                manage_view = ManageView(post_party, self.original_message, post_party["total_slots"])
                await interaction.edit_original_response(
                    content=f"✅ 난이도/숙련도가 **{label}**로 변경되었습니다.", view=manage_view,
                )
                manage_view._manage_interaction = interaction
                return
        await interaction.edit_original_response(
            content=f"✅ 난이도/숙련도가 **{label}**로 변경되었습니다.", view=None
        )


# ─────────────────────────────────────────────────────
# 강제 퇴장 선택 뷰
# ─────────────────────────────────────────────────────

class KickSelectView(View):
    def __init__(
        self, message_id: str, slots: list[dict], total_slots: int,
        original_message: discord.Message | None = None,
    ) -> None:
        super().__init__(timeout=60)
        self.message_id       = message_id
        self.total_slots      = total_slots
        self.original_message = original_message
        self.char_map         = {s["discord_id"]: s["character_name"] for s in slots}

        options = [
            discord.SelectOption(
                label=s["character_name"],
                description=f"{s['character_class']} | {'서포터' if s['role'] == 'support' else '딜러'} | {s['slot_number']}번 슬롯",
                value=s["discord_id"],
            )
            for s in slots
        ]
        sel = Select(placeholder="퇴장시킬 파티원 선택", options=options)
        sel.callback = self._on_select
        self.add_item(sel)

    async def _on_select(self, interaction: discord.Interaction) -> None:
        target_id = interaction.data["values"][0]
        char_name = self.char_map.get(target_id, "알 수 없음")
        await interaction.response.defer()
        result = await _kick_member_core(
            interaction.client, self.message_id, str(interaction.user.id), target_id, source="discord",
        )
        if not result["success"]:
            await interaction.edit_original_response(content=f"❌ {result['reason']}", view=None)
            return
        # 관리 패널로 복귀
        if self.original_message:
            post_party = await db.get_party(self.message_id)
            if post_party and not db.is_ended(post_party):
                manage_view = ManageView(post_party, self.original_message, post_party["total_slots"])
                await interaction.edit_original_response(
                    content=f"✅ **{char_name}**을(를) 강제 퇴장시켰습니다.",
                    view=manage_view,
                )
                manage_view._manage_interaction = interaction
                return
        await interaction.edit_original_response(
            content=f"✅ **{char_name}**을(를) 강제 퇴장시켰습니다.", view=None
        )


# ─────────────────────────────────────────────────────
# 파티장 전용 관리 패널
# ─────────────────────────────────────────────────────

class ManageView(View):
    """⚙️ 관리 버튼으로 열리는 파티장 전용 ephemeral 패널."""

    def __init__(self, party: dict, original_message: discord.Message, total_slots: int) -> None:
        super().__init__(timeout=120)
        self.party            = party
        self.original_message = original_message
        self.total_slots      = total_slots
        self._manage_interaction: discord.Interaction | None = None
        self._build()

    async def on_timeout(self) -> None:
        if self._manage_interaction:
            try:
                await self._manage_interaction.edit_original_response(
                    content="⏱️ 관리 패널 시간이 초과되었습니다. ⚙️ 관리 버튼을 다시 눌러주세요.",
                    view=None,
                )
            except discord.HTTPException:
                pass

    def _build(self) -> None:
        self.clear_items()
        closed = self.party["status"] == "closed"

        if closed:
            reopen_btn = Button(label="모집 재개", emoji="🔓",
                                style=discord.ButtonStyle.primary, row=0)
            reopen_btn.callback = self._handle_reopen
            self.add_item(reopen_btn)
        else:
            disband_btn = Button(label="모집 마감", emoji="🔒",
                                 style=discord.ButtonStyle.danger, row=0)
            disband_btn.callback = self._handle_disband
            self.add_item(disband_btn)

        clear_btn = Button(label="클리어", emoji="🏆",
                           style=discord.ButtonStyle.success, row=0)
        clear_btn.callback = self._handle_clear
        self.add_item(clear_btn)

        cancel_btn = Button(label="파티 취소", emoji="❌",
                            style=discord.ButtonStyle.danger, row=1)
        cancel_btn.callback = self._handle_cancel
        self.add_item(cancel_btn)

        kick_btn = Button(label="강제 퇴장", emoji="🚫",
                          style=discord.ButtonStyle.secondary, row=1)
        kick_btn.callback = self._handle_kick
        self.add_item(kick_btn)

        reschedule_btn = Button(label="일정 변경", emoji="📅",
                                style=discord.ButtonStyle.secondary, row=2)
        reschedule_btn.callback = self._handle_reschedule
        self.add_item(reschedule_btn)

        delegate_btn = Button(label="파티장 위임", emoji="👑",
                              style=discord.ButtonStyle.secondary, row=2)
        delegate_btn.callback = self._handle_delegate
        self.add_item(delegate_btn)

        invite_btn = Button(label="초대", emoji="👥",
                            style=discord.ButtonStyle.primary, row=3)
        invite_btn.callback = self._handle_invite
        self.add_item(invite_btn)

        guest_invite_btn = Button(label="게스트 초대", emoji="🧑‍🤝‍🧑",
                                  style=discord.ButtonStyle.secondary, row=3)
        guest_invite_btn.callback = self._handle_guest_invite
        self.add_item(guest_invite_btn)

        edit_difficulty_btn = Button(label="난이도 수정", emoji="🛠️",
                                     style=discord.ButtonStyle.secondary, row=4)
        edit_difficulty_btn.callback = self._handle_edit_difficulty
        self.add_item(edit_difficulty_btn)


    # ── 모집 마감 ─────────────────────────────────────

    async def _handle_disband(self, interaction: discord.Interaction) -> None:
        # 웹 API와 공유하는 _close_party_core가 채널/메시지를 다시 조회해 embed까지
        # 갱신하므로(여러 번의 디스코드 API 호출), 3초 응답 제한을 피하려면 먼저
        # defer()로 응답부터 확보해야 한다.
        await interaction.response.defer()
        result = await _close_party_core(
            interaction.client, self.party["message_id"], str(interaction.user.id), source="discord",
        )
        if not result["success"]:
            await interaction.edit_original_response(content=result["reason"], view=None)
            return
        self.party = await db.get_party(self.party["message_id"])
        self._build()
        await interaction.edit_original_response(
            content="🔒 모집이 마감되었습니다. 추가 작업이 필요하면 아래 버튼을 이용하세요.", view=self
        )

    # ── 모집 재개 ─────────────────────────────────────

    async def _handle_reopen(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer()
        result = await _reopen_party_core(
            interaction.client, self.party["message_id"], str(interaction.user.id), source="discord",
        )
        if not result["success"]:
            await interaction.edit_original_response(content=result["reason"], view=None)
            return
        self.party = await db.get_party(self.party["message_id"])
        self._build()
        await interaction.edit_original_response(
            content="🔓 모집이 재개되었습니다. 추가 작업이 필요하면 아래 버튼을 이용하세요.", view=self
        )

    # ── 클리어 ───────────────────────────────────────

    async def _handle_clear(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer()
        result = await _clear_party_core(
            interaction.client, self.party["message_id"], str(interaction.user.id)
        )
        if not result["success"]:
            await interaction.edit_original_response(content=result["reason"], view=None)
            return
        await interaction.edit_original_response(content="🏆 클리어 처리 완료!", view=None)

    # ── 파티 취소 ─────────────────────────────────────

    async def _handle_cancel(self, interaction: discord.Interaction) -> None:
        party = await db.get_party(self.party["message_id"])
        if db.is_ended(party):
            await interaction.response.edit_message(content="이미 종료된 파티입니다.", view=None)
            return
        await interaction.response.send_modal(CancelModal(party))

    # ── 강제 퇴장 ─────────────────────────────────────

    async def _handle_kick(self, interaction: discord.Interaction) -> None:
        party = await db.get_party(self.party["message_id"])
        if db.is_ended(party):
            await interaction.response.edit_message(content="이미 종료된 파티입니다.", view=None)
            return
        slots    = await db.get_party_slots(party["message_id"])
        kickable = [s for s in slots if s["discord_id"] != str(interaction.user.id)]
        if not kickable:
            await interaction.response.send_message("강제 퇴장시킬 파티원이 없습니다.", ephemeral=True)
            return
        view = KickSelectView(party["message_id"], kickable, self.total_slots, self.original_message)
        await interaction.response.edit_message(content="퇴장시킬 파티원을 선택하세요:", view=view)

    # ── 일정 변경 ─────────────────────────────────────

    async def _handle_reschedule(self, interaction: discord.Interaction) -> None:
        party = await db.get_party(self.party["message_id"])
        if db.is_ended(party):
            await interaction.response.edit_message(content="이미 종료된 파티입니다.", view=None)
            return
        await interaction.response.send_modal(ScheduleChangeModal(party))

    # ── 초대 ──────────────────────────────────────────

    async def _handle_invite(self, interaction: discord.Interaction) -> None:
        party = await db.get_party(self.party["message_id"])
        if db.is_ended(party):
            await interaction.response.edit_message(content="이미 종료된 파티입니다.", view=None)
            return

        slots_in_party = await db.get_party_slots(party["message_id"])
        reserved       = await db.get_reserved_slots(party["message_id"])
        occupied       = {s["slot_number"] for s in slots_in_party}
        in_party_ids   = {s["discord_id"] for s in slots_in_party} | await get_invited_ids(party["message_id"])
        in_party_ids.add(party["leader_id"])

        # 웹 API(/parties/{id}/invitable-users)와 공유하는 조회 함수.
        invitable = await db.get_invitable_users(in_party_ids)
        if not invitable:
            await interaction.response.send_message("초대 가능한 유저가 없습니다.", ephemeral=True)
            return

        view = InviteUserSelectView(
            party, self.original_message, self.total_slots,
            invitable, occupied, set(reserved.keys()),
        )
        await interaction.response.edit_message(content="초대할 유저를 선택하세요:", view=view)

    # ── 게스트 초대 (API 키 미등록자 포함, 서버 멤버 아무나) ──────

    async def _handle_guest_invite(self, interaction: discord.Interaction) -> None:
        party = await db.get_party(self.party["message_id"])
        if db.is_ended(party):
            await interaction.response.edit_message(content="이미 종료된 파티입니다.", view=None)
            return

        slots_in_party = await db.get_party_slots(party["message_id"])
        reserved       = await db.get_reserved_slots(party["message_id"])
        occupied       = {s["slot_number"] for s in slots_in_party}
        in_party_ids   = {s["discord_id"] for s in slots_in_party} | await get_invited_ids(party["message_id"])
        in_party_ids.add(party["leader_id"])

        view = GuestUserSelectView(
            party, self.original_message, self.total_slots,
            occupied, set(reserved.keys()), in_party_ids,
        )
        await interaction.response.edit_message(content="초대할 게스트(서버 멤버 아무나)를 선택하세요:", view=view)

    # ── 파티장 위임 ───────────────────────────────────

    async def _handle_delegate(self, interaction: discord.Interaction) -> None:
        party = await db.get_party(self.party["message_id"])
        if db.is_ended(party):
            await interaction.response.edit_message(content="이미 종료된 파티입니다.", view=None)
            return
        slots     = await db.get_party_slots(party["message_id"])
        delegable = [s for s in slots if s["discord_id"] != str(interaction.user.id)]
        if not delegable:
            await interaction.response.send_message("위임할 파티원이 없습니다.", ephemeral=True)
            return
        view = DelegateSelectView(party, delegable)
        await interaction.response.edit_message(content="👑 파티장을 위임할 파티원을 선택하세요:", view=view)

    # ── 난이도/숙련도 수정 ─────────────────────────────

    async def _handle_edit_difficulty(self, interaction: discord.Interaction) -> None:
        party = await db.get_party(self.party["message_id"])
        if db.is_ended(party):
            await interaction.response.edit_message(content="이미 종료된 파티입니다.", view=None)
            return
        view = DifficultyEditView(party, self.original_message, self.total_slots)
        await interaction.response.edit_message(content="🛠️ 변경할 난이도/숙련도를 선택하세요:", view=view)


# ─────────────────────────────────────────────────────
# 파티장 위임 선택 뷰
# ─────────────────────────────────────────────────────

class DelegateSelectView(View):
    def __init__(self, party: dict, slots: list[dict]) -> None:
        super().__init__(timeout=60)
        self.party      = party
        self.member_map = {s["discord_id"]: s["character_name"] for s in slots}

        options = [
            discord.SelectOption(
                label=s["character_name"],
                description=s["character_class"],
                value=s["discord_id"],
            )
            for s in slots
        ]
        sel = Select(placeholder="파티장을 넘겨줄 파티원 선택", options=options)
        sel.callback = self._on_select
        self.add_item(sel)

    async def _on_select(self, interaction: discord.Interaction) -> None:
        new_leader_id = interaction.data["values"][0]
        char_name     = self.member_map.get(new_leader_id, "알 수 없음")

        await interaction.response.defer()
        result = await _transfer_leader_core(
            interaction.client, self.party["message_id"], str(interaction.user.id), new_leader_id,
            source="discord",
        )
        if not result["success"]:
            await interaction.edit_original_response(content=f"❌ {result['reason']}", view=None)
            return
        await interaction.edit_original_response(
            content=f"✅ **{char_name}**님께 파티장을 위임했습니다.", view=None
        )
