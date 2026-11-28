"""공대 자리 배치 — 파티장(또는 관리자 모드의 관리자)이 웹에서 끌어다 놓아 바꾼 자리표를 한 번에 저장한다.

웹은 "전체 자리표"(slot_number → discord_id 또는 빈칸)를 보낸다. 바뀐 칸만 보내면 그 사이 누가 나가거나
들어왔을 때 엉뚱한 자리로 옮겨질 수 있어서, 보낸 사람 집합이 지금 공대 인원과 정확히 같을 때만 저장한다.

party_slots의 기본 키가 (party_message_id, slot_number)라 두 사람을 맞바꾸면 중간에 같은 번호가 겹친다 —
한 트랜잭션 안에서 모든 자리를 임시 음수 번호로 옮긴 뒤 최종 번호로 다시 옮긴다.

저장 뒤 처리는 다른 파티장 코어(_close_party_core 등)와 같다: 디스코드 모집글을 한 번 다시 그리고,
관리자가 남의 공대를 바꿨으면 관리자 활동 기록을 남긴다. 웹 화면은 party_events 폴링이 슬롯 변경을
감지해 SSE로 알아서 갱신한다(slots 지문에 slot_number가 들어 있다).
"""
from __future__ import annotations

import bot.database.manager as db
from bot.database.manager import _connect

MEMBERS_CHANGED = "공대 인원이 바뀌었습니다. 새로 불러온 뒤 다시 배치해 주세요."


class _MembersChanged(Exception):
    pass


def _normalize(arrangement) -> dict[int, str] | str:
    """{"1": "123", "2": None, ...} 또는 [{"slot_number": 1, "discord_id": "123"}, ...] → {slot: discord_id}.
    빈칸은 뺀다. 형식이 틀리면 사유 문자열."""
    pairs: list[tuple] = []
    if isinstance(arrangement, dict):
        pairs = list(arrangement.items())
    elif isinstance(arrangement, list):
        for item in arrangement:
            if not isinstance(item, dict):
                return "자리표 형식이 올바르지 않습니다."
            pairs.append((item.get("slot_number"), item.get("discord_id")))
    else:
        return "자리표 형식이 올바르지 않습니다."

    result: dict[int, str] = {}
    for raw_slot, raw_id in pairs:
        try:
            slot = int(raw_slot)
        except (TypeError, ValueError):
            return "자리 번호가 올바르지 않습니다."
        if raw_id in (None, ""):
            continue
        member = str(raw_id).strip()
        if slot in result:
            return "같은 자리에 두 사람을 놓을 수 없습니다."
        result[slot] = member
    return result


async def _apply(message_id: str, target: dict[int, str], expected_members: set[str]) -> int:
    """한 트랜잭션으로 자리를 옮긴다. 쓰기 잠금을 잡은 뒤 인원을 다시 확인한다(검사와 저장 사이에 누가
    들어오거나 나가면 _MembersChanged). 반환: 실제로 자리가 바뀐 사람 수."""
    async with _connect() as conn:
        await conn.execute("BEGIN IMMEDIATE")
        try:
            cur = await conn.execute(
                "SELECT slot_number, discord_id FROM party_slots WHERE party_message_id=?", (message_id,),
            )
            current = {row[1]: row[0] for row in await cur.fetchall()}
            if set(current) != expected_members:
                raise _MembersChanged()
            moves = {member: slot for slot, member in target.items() if current[member] != slot}
            if moves:
                # 옮길 사람만 임시 음수 번호로 — 옮기지 않는 사람의 번호는 목표 번호와 겹치지 않는다
                # (목표 자리표는 사람마다 한 칸이고, 안 옮기는 사람은 자기 칸을 그대로 쓴다).
                for member in moves:
                    await conn.execute(
                        "UPDATE party_slots SET slot_number=-slot_number WHERE party_message_id=? AND discord_id=?",
                        (message_id, member),
                    )
                for member, slot in moves.items():
                    await conn.execute(
                        "UPDATE party_slots SET slot_number=? WHERE party_message_id=? AND discord_id=?",
                        (slot, message_id, member),
                    )
            await conn.commit()
        except BaseException:
            await conn.rollback()
            raise
    return len(moves)


async def arrange_party_slots(
    bot, message_id: str, discord_id: str, arrangement, *,
    admin_mode: bool = True, source: str | None = "web",
) -> dict:
    """자리표 저장. admin_mode=False면 관리자라도 자기 공대만(웹 사이드바의 관리자 모드가 꺼진 상태).
    반환: {"success", "reason", "changed"}"""
    from bot.ui.views import (
        _log_party_admin_action, _refresh_party_embed_with_reserved, _require_leader_or_admin,
    )

    party = await db.get_party(message_id)
    if not party:
        return {"success": False, "reason": "파티를 찾을 수 없습니다.", "changed": 0}
    if admin_mode:
        err = _require_leader_or_admin(party, discord_id)
    else:
        err = None if party["leader_id"] == discord_id else "파티장만 사용할 수 있습니다."
    if err:
        return {"success": False, "reason": err, "changed": 0}
    if db.is_ended(party):
        return {"success": False, "reason": "이미 종료된 파티입니다.", "changed": 0}

    target = _normalize(arrangement)
    if isinstance(target, str):
        return {"success": False, "reason": target, "changed": 0}

    total = int(party["total_slots"] or 0)
    if any(not (1 <= slot <= total) for slot in target):
        return {"success": False, "reason": f"자리 번호는 1~{total} 사이여야 합니다.", "changed": 0}
    if len(set(target.values())) != len(target):
        return {"success": False, "reason": "같은 사람을 두 자리에 놓을 수 없습니다.", "changed": 0}

    slots = await db.get_party_slots(message_id)
    members = {s["discord_id"] for s in slots}
    if set(target.values()) != members:
        return {"success": False, "reason": MEMBERS_CHANGED, "changed": 0}

    reserved = await db.get_reserved_slots(message_id)
    if any(slot in reserved for slot in target):
        return {"success": False, "reason": "초대 대기 중인 자리에는 옮길 수 없습니다.", "changed": 0}

    try:
        changed = await _apply(message_id, target, members)
    except _MembersChanged:
        return {"success": False, "reason": MEMBERS_CHANGED, "changed": 0}

    if not changed:
        return {"success": True, "reason": None, "changed": 0}

    before = {s["discord_id"]: s["slot_number"] for s in slots}
    names = {s["discord_id"]: s["character_name"] for s in slots}
    await _log_party_admin_action(
        party, discord_id, "party.arrange", "자리 배치 변경", source=source,
        detail={"moves": [
            {"character_name": names[m], "from": before[m], "to": slot}
            for slot, m in sorted(target.items()) if before[m] != slot
        ]},
    )
    updated = await db.get_party(message_id)
    if bot and updated:
        await _refresh_party_embed_with_reserved(bot, updated)
    return {"success": True, "reason": None, "changed": changed}
