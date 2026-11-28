"""캘린더에서 일정 옮기기 — 웹 캘린더가 "내가 파티장인 공대"를 표시하는 데 필요한 조회만 둔다.

실제 일정 변경은 새 API를 만들지 않고 기존 `/parties/{id}/reschedule`(_reschedule_party_core)을
그대로 쓴다. 캘린더 응답(get_calendar_parties)에는 leader_id가 없어 이 조회를 따로 둔다
(manager.py의 공용 쿼리를 바꾸면 다른 화면까지 영향이 가서).
"""
import aiosqlite
from fastapi import APIRouter, Depends

from bot.api.auth import verify_webapp_key
from bot.database import manager as db
from bot.database.manager import _connect

router = APIRouter(dependencies=[Depends(verify_webapp_key)])


async def get_movable_parties(guild_id: str, discord_id: str, start_iso: str, end_iso: str) -> list[dict]:
    """[start, end) 구간에서 discord_id가 파티장이고 아직 끝나지 않은 공대.
    member_count는 일정 변경 DM을 받는 사람 수(파티장 제외 슬롯) — _reschedule_party_core와 같은 기준."""
    placeholders = ",".join("?" for _ in db.ENDED_STATUSES)
    async with _connect() as conn:
        conn.row_factory = aiosqlite.Row
        cur = await conn.execute(
            "SELECT p.message_id, p.scheduled_datetime, "
            "  (SELECT COUNT(*) FROM party_slots s WHERE s.party_message_id = p.message_id "
            "     AND s.discord_id IS NOT NULL AND s.discord_id != p.leader_id) AS member_count "
            "FROM parties p "
            f"WHERE p.guild_id = ? AND p.leader_id = ? AND p.status NOT IN ({placeholders}) "
            "  AND p.scheduled_datetime IS NOT NULL AND p.scheduled_datetime >= ? AND p.scheduled_datetime < ? "
            "ORDER BY p.scheduled_datetime ASC",
            (guild_id, discord_id, *db.ENDED_STATUSES, start_iso, end_iso),
        )
        rows = await cur.fetchall()
    return [dict(r) for r in rows]


@router.get("/calendar-move/movable")
async def movable_parties(guild_id: str, discord_id: str, start: str, end: str):
    return await get_movable_parties(guild_id, discord_id, start, end)
