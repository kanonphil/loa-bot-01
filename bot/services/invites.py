"""공대 초대의 파티장 쪽 조작(취소·자리 다시 맡기)과 자리 보장 만료 처리 — 웹 API와 디스코드가 함께 쓴다."""
from __future__ import annotations

import bot.database.manager as db
from bot.database import schema_invites as store

CANCELLED_DM_TEXT = "🚫 파티장이 초대를 취소했습니다."


async def seat_opened(bot, message_id: str) -> None:
    """맡아 둔 자리가 풀렸을 때 — 모집 글의 "예약됨"을 지우고, 빈자리 알림을 켠 사람에게 알린다."""
    from bot.ui.views import _notify_waitlist, _refresh_party_embed_with_reserved

    party = await db.get_party(message_id)
    if not bot or db.is_ended(party):
        return
    await _refresh_party_embed_with_reserved(bot, party)
    if party["status"] != "recruiting":
        return
    used = len(await db.get_party_slots(message_id)) + len(await db.get_reserved_slots(message_id))
    if used < party["total_slots"]:
        await _notify_waitlist(bot, party)


async def cancel_invite(bot, message_id: str, discord_id: str, target_discord_id: str) -> dict:
    from bot.ui.views import _finalize_invite_dm, _require_leader_or_admin

    party = await db.get_party(message_id)
    err = _require_leader_or_admin(party, discord_id)
    if err:
        return {"success": False, "reason": err}
    row = await db.get_invite(message_id, target_discord_id)
    if not row or not await store.end_invite(message_id, target_discord_id, "cancelled"):
        return {"success": False, "reason": "이미 응답했거나 취소된 초대입니다."}
    if bot:
        await _finalize_invite_dm(bot, row, CANCELLED_DM_TEXT)
        await seat_opened(bot, message_id)
    return {"success": True, "reason": None}


async def hold_seat_again(bot, message_id: str, discord_id: str, target_discord_id: str) -> dict:
    from bot.ui.views import _refresh_party_embed_with_reserved, _require_leader_or_admin

    party = await db.get_party(message_id)
    err = _require_leader_or_admin(party, discord_id)
    if err:
        return {"success": False, "reason": err}
    if db.is_ended(party):
        return {"success": False, "reason": "이미 종료된 파티입니다."}
    if not await db.get_invite(message_id, target_discord_id):
        return {"success": False, "reason": "이미 응답했거나 취소된 초대입니다."}
    slot = await store.hold_again(message_id, target_discord_id)
    if slot is None:
        return {"success": False, "reason": "지금은 맡아 둘 빈 자리가 없습니다."}
    if bot:
        await _refresh_party_embed_with_reserved(bot, party)
    return {"success": True, "reason": None, "slot_number": slot}


async def process_invite_deadlines(bot) -> None:
    """30초마다 — 자리 보장이 끝난 자리를 풀고, 유효 기간이 끝난 초대를 정리한다. 한 건이 실패해도 나머지는 계속."""
    from bot.ui.views import INVITE_EXPIRED_DM_TEXT, _finalize_invite_dm

    for invite in await store.get_expired_invites():
        try:
            if not await store.end_invite(invite["message_id"], invite["discord_id"], "expired"):
                continue
            await _finalize_invite_dm(bot, invite, INVITE_EXPIRED_DM_TEXT)
            await seat_opened(bot, invite["message_id"])
        except Exception as e:  # noqa: BLE001
            print(f"[초대 만료] 정리 실패 (message_id={invite.get('message_id')}): {type(e).__name__}: {e}")
    for message_id in await store.get_newly_released():
        try:
            await seat_opened(bot, message_id)
        except Exception as e:  # noqa: BLE001
            print(f"[자리 보장 종료] 갱신 실패 (message_id={message_id}): {type(e).__name__}: {e}")
