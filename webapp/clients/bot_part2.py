"""관리 › 2부 대비 화면이 쓰는 봇 내부 API. 조회 실패는 None(화면이 '불러오지 못함'으로 그린다),
POST 실패는 {"success": False, "reason": ...}."""
from webapp.clients.bot_admin import _get_optional, _post_optional


async def overview(discord_id: str) -> dict | None:
    return await _get_optional("admin/part2", discord_id)


async def set_mode(discord_id: str, on: bool) -> dict:
    return await _post_optional("admin/part2/mode", discord_id, on=on)


async def capture_samples(discord_id: str, phase: str, confirm: bool = False) -> dict:
    # 대표 6명을 1.5초 간격으로 조회하므로 10초 넘게 걸릴 수 있다
    return await _post_optional("admin/part2/samples", discord_id, timeout=45, phase=phase, confirm=confirm)


async def set_keywords(discord_id: str, raid: list[str], alert: list[str]) -> dict:
    return await _post_optional("admin/part2/keywords", discord_id, raid=raid, alert=alert)
