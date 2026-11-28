"""캘린더 일정 옮기기 전용 봇 호출 — 내가 파티장인 공대 목록.
일정 변경 자체는 bot_client.reschedule_party(기존 기능)를 그대로 쓴다."""
from webapp import config
from webapp.clients.bot_client import _get_client, _headers  # 같은 연결·헤더 재사용


async def get_movable_parties(guild_id: str, discord_id: str, start: str, end: str) -> list[dict]:
    resp = await _get_client().get(
        f"{config.BOT_API_BASE_URL}/api/internal/calendar-move/movable",
        params={"guild_id": guild_id, "discord_id": discord_id, "start": start, "end": end},
        headers=_headers(),
        timeout=10,
    )
    resp.raise_for_status()
    return resp.json()
