"""공대 자리 배치 저장 — 봇 /api/internal/parties/{id}/arrange 호출."""
from webapp import config
from webapp.clients.bot_client import _get_client, _headers, _q


async def arrange_party(
    message_id: str, discord_id: str, slots: dict[str, str | None], *, admin_mode: bool = False,
) -> dict:
    resp = await _get_client().post(
        f"{config.BOT_API_BASE_URL}/api/internal/parties/{_q(message_id)}/arrange",
        json={"discord_id": discord_id, "slots": slots, "admin_mode": admin_mode},
        headers=_headers(),
        timeout=10,
    )
    resp.raise_for_status()
    return resp.json()
