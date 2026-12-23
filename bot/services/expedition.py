"""원정대(캐릭터 등록/동기화) 관련 다중 계정(부계정) 핵심 로직.

디스코드 명령어(bot/ui/views.py AddCharacterModal, ExpeditionView.sync_btn)와
웹앱이 호출하는 내부 API(bot/api/routes/internal.py)가 동일하게 사용하는
단일 로직 — 여기 말고 각자 구현하면 계정별 처리 규칙이 어긋날 수 있으니
반드시 이 모듈을 통해서만 판단/실행할 것.
"""
from __future__ import annotations

import asyncio

import config
import bot.api.lostark as loa
import bot.database.manager as db


async def verify_and_register_api_key(
    discord_id: str, key: str, name: str
) -> tuple[bool, str, list[dict] | None, int | None]:
    """API 키 검증 + 길드 확인 + 저장까지 처리. 매번 새 계정(부계정)으로 추가된다 — 몇 번을 호출해도
    기존에 등록된 다른 계정은 그대로 유지된다.
    (성공 여부, 유저에게 보낼 메시지, 원정대 캐릭터 목록, 새로 등록된 api_key_id) 반환.
    discord.Interaction 없이 동작해서 디스코드 모달(ApiKeyModal)과 웹 POST
    /expedition/add-account가 동일하게 사용한다."""
    # 같은 키를 두 번 등록하면 같은 원정대가 계정 두 개로 잡혀 동기화가 두 번 돈다
    if await db.api_key_already_registered(key):
        return False, "❌ 이미 등록된 API 키입니다. `/api확인`에서 등록된 계정을 확인해주세요.", None, None

    try:
        siblings = await loa.get_siblings(key, name)
    except RuntimeError as e:
        return False, f"❌ API 키 검증 실패: {e}", None, None

    if siblings is None:
        # 캐릭터를 못 찾았지만 API 키는 유효할 수 있음 (404)
        # 401이었으면 RuntimeError가 발생했을 것
        return False, (
            f"⚠️ API 키는 유효하지만 **{name}** 캐릭터를 찾을 수 없습니다.\n"
            "캐릭터 이름을 다시 확인한 뒤 재시도해주세요.\n\n"
            "API 키는 저장되지 않았습니다."
        ), None, None

    # 원정대 중복 등록 차단 — 캐릭터명은 게임 내에서 유일하므로, 이 원정대의 캐릭터 중
    # 하나라도 이미 다른 discord_id에 등록돼 있다면 이 원정대는 이미 다른 계정에 연결된 것이다.
    # 레이드 완료 체크·골드 분배 이력이 이중으로 잡히는 걸 막기 위해 등록 자체를 거부한다.
    sibling_names = [c.get("CharacterName") for c in siblings if c.get("CharacterName")]
    conflict = await db.find_conflicting_owner(sibling_names, discord_id)
    if conflict is not None:
        conflict_name, _owner_id = conflict
        return False, (
            f"❌ 이 원정대는 이미 다른 디스코드 계정에 등록되어 있습니다.\n"
            f"(원정대 캐릭터 **{conflict_name}** 기준)\n\n"
            "본인이 등록한 게 맞다면 그때 사용한 디스코드 계정으로 다시 시도해주세요.\n"
            "API 키는 저장되지 않았습니다."
        ), None, None

    # 길드 확인 — 실제 "동물롱장" 소속만 등록 허용 (디스코드 서버엔 길드원 아닌 인원도 있음)
    # 부계정을 추가로 등록할 때도 매번 동일하게 확인한다.
    if config.REQUIRED_GUILD_NAME:
        try:
            armory = await loa.get_armory(key, name)
        except RuntimeError as e:
            return False, f"❌ 길드 확인 중 오류: {e}", None, None
        if loa.is_empty_armory(armory):  # 길드 미가입으로 잘못 안내하지 않는다
            return False, (
                f"❌ **{name}** 캐릭터의 길드를 확인하지 못했습니다. {loa.ARMORY_EMPTY_MESSAGE}\n"
                "접속한 뒤 다시 시도해주세요. API 키는 저장되지 않았습니다."
            ), None, None
        profile = (armory or {}).get("ArmoryProfile") or {}
        guild_name = profile.get("GuildName") or ""
        if guild_name != config.REQUIRED_GUILD_NAME:
            detail = f" (현재: {guild_name})" if guild_name else " (길드 미가입)"
            return False, (
                f"❌ **{name}** 캐릭터는 **{config.REQUIRED_GUILD_NAME}** 길드 소속이 아닙니다{detail}.\n"
                "API 키는 저장되지 않았습니다."
            ), None, None

    api_key_id = await db.add_user_api_key_unique(discord_id, name, key)
    if api_key_id is None:
        # 검증 중(로스트아크 API 왕복 동안) 같은 키가 먼저 등록된 경우
        return False, "❌ 이미 등록된 API 키입니다. `/api확인`에서 등록된 계정을 확인해주세요.", None, None
    # /api삭제로 키를 지운 뒤 다시 등록하면, 그 원정대 캐릭터들은 api_key_id가 NULL로
    # 남아 일일 동기화에서 빠졌다 — 이 원정대에 속한 NULL 캐릭터를 새 키에 다시 연결한다.
    await db.relink_unlinked_characters(discord_id, api_key_id, sibling_names)
    return True, (
        f"✅ **API 키 등록 완료!** (원정대 캐릭터 **{len(siblings)}개** 확인)\n\n"
        f"원정대에 등록할 캐릭터를 선택하세요:"
    ), siblings, api_key_id


NOT_OWN_EXPEDITION = (
    "등록한 계정의 원정대에 속한 캐릭터만 추가할 수 있습니다. "
    "다른 원정대의 캐릭터라면 그 원정대의 API 키를 계정으로 먼저 추가해주세요."
)


async def resolve_character_account(
    discord_id: str, character_name: str, *, require_linked: bool = False,
) -> tuple[dict | None, int | None, str | None]:
    """discord_id가 등록한 계정들 중 character_name이 실제로 속한 계정을 찾는다.

    등록된 계정을 등록 순서대로 하나씩 시도해서, 그 계정의 원정대(siblings)
    목록에 character_name이 있는 첫 번째 계정을 사용한다.

    require_linked=True(캐릭터 등록): 원정대 조회는 어떤 키로 어떤 캐릭터를 물어도 답이 오므로
    "목록에 그 이름이 있다"만으로는 본인 원정대라는 증거가 되지 않는다. 그 원정대 목록에 이 유저가
    이미 갖고 있는 것(계정 인증 캐릭터 = 계정 라벨, 또는 등록해 둔 캐릭터)이 하나라도 있어야 한다.

    반환: (해당 캐릭터의 siblings 목록 중 character_name 항목, 그 계정의 api_key_id, 에러 메시지)
    성공 시 에러 메시지는 None. 어느 계정에서도 못 찾으면 (None, None, 에러메시지).
    """
    accounts = await db.list_user_api_keys(discord_id)
    if not accounts:
        return None, None, "먼저 /api등록으로 API 키를 등록해주세요."

    own_names: set[str] = set()
    if require_linked:
        own_names = set(await db.get_user_characters(discord_id)) - {character_name}

    last_error: str | None = None
    fallback: tuple[dict, int] | None = None
    unlinked = False
    for acc in accounts:
        api_key = await db.get_user_api_key_by_id(acc["id"])
        if not api_key:
            continue
        try:
            siblings = await loa.get_siblings(api_key, character_name)
        except RuntimeError as e:
            last_error = str(e)
            continue
        if not siblings:
            continue
        char = next((c for c in siblings if c.get("CharacterName") == character_name), None)
        if char is None:
            continue
        if not require_linked:
            return char, acc["id"], None
        names = {c.get("CharacterName") for c in siblings}
        if acc.get("label") in names:
            return char, acc["id"], None  # 이 계정을 인증한 캐릭터와 같은 원정대
        if names & own_names:
            fallback = fallback or (char, acc["id"])
        else:
            unlinked = True

    if fallback is not None:
        return fallback[0], fallback[1], None
    if unlinked:
        return None, None, NOT_OWN_EXPEDITION
    if last_error:
        return None, None, last_error
    return None, None, f"{character_name} 캐릭터를 찾을 수 없습니다. 이름과 API 키를 확인해주세요."


async def register_character_auto_detect(
    discord_id: str, character_name: str
) -> dict:
    """캐릭터를 등록할 계정을 자동으로 찾아 등록까지 처리.

    /캐릭터등록(AddCharacterModal), 웹 POST /characters/add 에서 공유하는 핵심 로직.
    반환: {"success": bool, "reason": str} 또는
          {"success": True, "character_name", "character_class", "item_level"}
    """
    name = character_name.strip()

    # 본인 원정대 캐릭터인지 확인 — 계정을 인증한 캐릭터나 이미 등록한 캐릭터와 같은 원정대여야 한다.
    char, api_key_id, error = await resolve_character_account(discord_id, name, require_linked=True)
    if char is None:
        return {"success": False, "reason": error}

    added = await db.add_character(discord_id, name, api_key_id=api_key_id)
    if not added:
        return {"success": False, "reason": f"{name}은(는) 이미 등록된 캐릭터입니다."}

    level = loa.parse_item_level(char)
    char_class = char.get("CharacterClassName", "?")
    if level > 0:
        await db.update_character_cache(discord_id, name, level, char_class, api_key_id=api_key_id)

    return {
        "success": True,
        "character_name": name,
        "character_class": char_class,
        "item_level": level,
    }


async def remove_character_and_leave_parties(bot, discord_id: str, character_name: str) -> bool:
    """캐릭터 삭제 + 그 캐릭터가 현재 참여 중이던 활성 공대에서 자동으로 나가기까지 처리.

    Discord /캐릭터삭제(bot.cogs.expedition), RemoveCharacterView(bot/ui/views.py),
    웹 POST /characters/remove(bot/api/routes/internal.py)가 공유하는 핵심 로직.
    이전에는 캐릭터를 삭제해도 참여 중이던 파티 슬롯이 그대로 남아 유령 파티원이
    되는 문제가 있었다. bot이 None이어도(봇 준비 전) 안전하게 동작한다 — 그 경우
    embed 갱신·DM 등 discord 부수효과만 건너뛴다(_leave_party_core가 처리).
    """
    active_message_ids = await db.get_active_party_slots_for_character(discord_id, character_name)
    removed = await db.remove_character(discord_id, character_name)
    if not removed:
        return False

    if active_message_ids:
        from bot.ui.views import _leave_party_core

        for message_id in active_message_ids:
            await _leave_party_core(bot, message_id, discord_id)

    return True


async def sync_characters_for_discord_id(discord_id: str) -> tuple[int, int]:
    """유저의 등록된 모든 캐릭터를, 각자 연결된 계정(api_key_id)별로 그룹핑해서 동기화.

    Discord "동기화" 버튼(ExpeditionView.sync_btn)과 웹 POST /characters/sync,
    그리고 일일 자동 동기화 태스크(bot.bot.LoABot.account_sync_task)가
    공유하는 핵심 로직.

    api_key_id가 없는(레거시) 캐릭터는 유저의 첫 번째 등록 계정으로 간주해 동기화한다.
    아이템레벨/직업과 함께 랭킹용 전투력(combat_power)도 캐릭터당 1회씩 추가로 조회해
    갱신한다 — 이전에는 이 버튼이 전투력을 건드리지 않아서, 캐릭터 상세를 따로 열어보지
    않은 대부분의 유저가 전투력 랭킹에 아예 안 잡히는 문제가 있었다.

    반환: (updated_count, total_count)
    """
    # get_cached_characters_with_account가 캐릭터별 api_key_id를 조인 쿼리 한 번으로
    # 같이 내려주므로, 캐릭터마다 get_character_api_key_id를 따로 호출해 커넥션을
    # 여닫을 필요가 없다(예전엔 캐릭터 수만큼 N+1 쿼리였다).
    char_rows = await db.get_cached_characters_with_account(discord_id, max_age_hours=99999)
    char_names = [c["character_name"] for c in char_rows]
    if not char_names:
        return 0, 0

    accounts = await db.list_user_api_keys(discord_id)
    if not accounts:
        return 0, len(char_names)

    # 캐릭터를 api_key_id별로 그룹핑. api_key_id가 없으면(레거시 데이터) 첫 계정으로 fallback.
    default_key_id = accounts[0]["id"]
    chars_by_key: dict[int, list[str]] = {}
    for row in char_rows:
        key_id = row["api_key_id"] if row["api_key_id"] is not None else default_key_id
        chars_by_key.setdefault(key_id, []).append(row["character_name"])

    updated = 0
    for key_id, names in chars_by_key.items():
        api_key = await db.get_user_api_key_by_id(key_id)
        if not api_key:
            continue
        try:
            siblings = await loa.get_siblings(api_key, names[0])
            siblings_map = {c["CharacterName"]: c for c in siblings} if siblings else {}
        except Exception:
            siblings_map = {}

        for name in names:
            char = siblings_map.get(name)
            if char:
                level = loa.parse_item_level(char)
                char_class = char.get("CharacterClassName", "?")
                if level > 0:
                    await db.update_character_cache(discord_id, name, level, char_class, api_key_id=key_id)
                    updated += 1

            try:
                cp = await loa.get_combat_power(api_key, name)
                if cp:
                    await db.update_character_combat_power(discord_id, name, cp)
            except Exception:
                pass
            await asyncio.sleep(0.2)  # 캐릭터가 많은 유저도 분당 100건 한도 아래로 유지

    return updated, len(char_names)


# discord_id → 진행 중인 동기화 태스크. 웹 재시도/중복 클릭으로 같은 유저 동기화가
# 겹쳐 로스트아크 API를 두 배로 부르지 않게 한다.
_sync_tasks: dict = {}


async def sync_characters_shared(discord_id: str, wait_seconds: float = 15.0) -> tuple[int, int] | None:
    """sync_characters_for_discord_id를 백그라운드 태스크로 돌리고 최대 wait_seconds만 기다린다.
    끝나면 (updated, total), 시간 안에 안 끝나면 None(동기화는 계속 진행된다)."""
    task = _sync_tasks.get(discord_id)
    if task is None or task.done():
        task = asyncio.get_running_loop().create_task(sync_characters_for_discord_id(discord_id))
        _sync_tasks[discord_id] = task

        def _cleanup(t: asyncio.Task, key: str = discord_id) -> None:
            if _sync_tasks.get(key) is t:
                _sync_tasks.pop(key, None)
            if not t.cancelled() and t.exception() is not None:
                print(f"[동기화] 실패 (discord_id={key}): {t.exception()}")

        task.add_done_callback(_cleanup)
    try:
        return await asyncio.wait_for(asyncio.shield(task), timeout=wait_seconds)
    except asyncio.TimeoutError:
        return None


async def resolve_api_key_for_character(discord_id: str, char_name: str, fallback_key: str) -> str:
    """캐릭터가 연결된 계정(api_key_id)의 키를 우선 사용 — 부계정 캐릭터도 올바른 키로 조회.
    api_key_id가 없는(레거시) 캐릭터는 fallback_key(레거시 단일 키)를 그대로 사용.
    /레이드체크(cogs/raid.py)와 /대시보드(cogs/dashboard.py)가 공유."""
    key_id = await db.get_character_api_key_id(discord_id, char_name)
    if key_id is not None:
        resolved = await db.get_user_api_key_by_id(key_id)
        if resolved:
            return resolved
    return fallback_key


async def get_user_delete_impact(discord_id: str) -> dict:
    """관리자 유저 삭제 확인 창용 — 삭제하면 같이 사라지거나 바뀌는 것.
    active_parties[].handover_to는 delete_user_and_leave_parties가 실제로 넘길 대상과 같은
    규칙(남은 파티원 중 첫 슬롯, 없으면 None = 공대 종료)이다."""
    characters = await db.get_user_characters(discord_id)
    api_keys = await db.list_user_api_keys(discord_id)
    done = await db.get_week_completions_by_character(discord_id, db.get_week_key())

    parties: list[dict] = []
    seen: set[str] = set()
    for party in await db.get_user_parties(discord_id) + await db.get_parties_led_by(discord_id):
        if party["message_id"] in seen:
            continue
        seen.add(party["message_id"])
        is_leader = party.get("leader_id") == discord_id
        handover = None
        if is_leader:
            others = [s for s in await db.get_party_slots(party["message_id"]) if s["discord_id"] != discord_id]
            if others:
                handover = {"discord_id": others[0]["discord_id"], "name": others[0].get("character_name")}
        parties.append({
            "message_id": party["message_id"],
            "raid_name": party.get("raid_name"),
            "difficulty": party.get("difficulty"),
            "is_leader": is_leader,
            "handover_to": handover,
        })

    return {
        "characters": len(characters),
        "api_keys": len(api_keys),
        "active_parties": parties,
        "completions_this_week": sum(len(v) for v in done.values()),
    }


async def delete_user_and_leave_parties(
    bot, discord_id: str, *, actor_discord_id: str | None = None, source: str = "web",
) -> None:
    """관리자 유저 삭제 — 참여 중이던 활성 공대에서 먼저 정상 경로(_leave_party_core)로 나가게
    한 뒤(파티장이면 다음 파티원에게 위임, 아무도 없으면 종료, 만석→모집중 복원, 임베드 갱신)
    데이터를 지운다. 예전엔 슬롯만 지워서 4/4 공대가 3/4인데도 'full'로 남거나, 파티장이
    지워진 공대의 leader_id가 없는 사람을 가리켰다.
    웹(/admin/users/{id}/delete)과 관리자 API(DELETE /api/users/{id})가 공유.
    관리자 활동 기록에는 "유저 삭제" 한 줄만 남긴다(그 과정의 위임/종료는 따로 남기지 않음)."""
    from bot.services.admin_log import actor_name, record_admin_action
    from bot.ui.views import (
        _leave_party_core, _refresh_party_embed_with_reserved, _transfer_leader_core,
        _admin_disband_party_core,
    )

    impact = await get_user_delete_impact(discord_id)
    target_name = await actor_name(discord_id)

    for party in await db.get_user_parties(discord_id):
        await _leave_party_core(bot, party["message_id"], discord_id)

    # 슬롯 없이 파티장만 맡고 있던(공대만 만들고 참여는 안 한) 활성 공대
    for party in await db.get_parties_led_by(discord_id):
        slots = await db.get_party_slots(party["message_id"])
        if slots:
            await _transfer_leader_core(
                bot, party["message_id"], "", slots[0]["discord_id"], as_admin=True, log_admin=False,
            )
        else:
            await _admin_disband_party_core(bot, party["message_id"], "", as_admin=True, log_admin=False)

    invited_parties = await db.get_user_invites(discord_id)
    await db.delete_user(discord_id)
    await record_admin_action(
        actor_discord_id, source, "user.delete",
        f"유저 {target_name} 삭제 · 캐릭터 {impact['characters']}, 진행 중 공대 {len(impact['active_parties'])}",
        target=discord_id, detail=impact,
    )
    if bot:
        # 예약(초대) 슬롯 표시도 지워지도록 임베드 갱신
        for inv in invited_parties:
            party = await db.get_party(inv["message_id"])
            if party and not db.is_ended(party):
                await _refresh_party_embed_with_reserved(bot, party)


async def sync_all_accounts_daily() -> None:
    """모든 유저의 모든 등록 계정을 순회하며 캐릭터 정보를 갱신하는 일일 자동 동기화.

    bot.bot.LoABot.account_sync_task(@tasks.loop(hours=24))에서 호출된다.
    계정 하나가 실패(키 만료/네트워크 오류)해도 다른 계정 처리에 영향 주지 않도록
    각 계정 처리를 try/except로 감싼다.
    """
    all_keys = await db.get_all_api_keys()
    for entry in all_keys:
        try:
            key_id = entry["id"]
            api_key = await db.get_user_api_key_by_id(key_id)
            if not api_key:
                continue
            char_names = await db.get_characters_by_api_key_id(key_id)
            if not char_names:
                continue
            try:
                siblings = await loa.get_siblings(api_key, char_names[0])
            except RuntimeError:
                continue
            siblings_map = {c["CharacterName"]: c for c in siblings} if siblings else {}
            for name in char_names:
                char = siblings_map.get(name)
                if not char:
                    continue
                level = loa.parse_item_level(char)
                char_class = char.get("CharacterClassName", "?")
                if level > 0:
                    await db.update_character_cache(
                        entry["discord_id"], name, level, char_class, api_key_id=key_id
                    )
                # 랭킹용 전투력 — 캐릭터당 아머리 1회 조회. 일일 배치에서만 갱신하며(수동
                # 동기화는 빠르게 유지), 실패해도 다른 캐릭터에 영향 주지 않도록 개별 처리.
                try:
                    cp = await loa.get_combat_power(api_key, name)
                    if cp:
                        await db.update_character_combat_power(entry["discord_id"], name, cp)
                except Exception:
                    pass
                await asyncio.sleep(0.5)  # 키당 분당 100건 한도 아래로 유지
        except Exception as e:
            print(f"[account_sync_task] 계정 동기화 실패 (api_key_id={entry.get('id')}): {e}")
        await asyncio.sleep(1)
