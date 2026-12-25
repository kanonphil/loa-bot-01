"""공대 초대 전용 봇 호출 — 이력·공대별 대기 초대·취소·자리 다시 맡기."""
import logging

from webapp import config
from webapp.clients.bot_client import _get_client, _headers, _q

logger = logging.getLogger("webapp.invites")


async def _get_or(default, path: str, params: dict):
    """부가 정보 조회 — 봇이 아직 옛 버전이거나 응답하지 못하면 기본값. 초대 표시만 빠지고 화면은 그대로 뜬다."""
    try:
        resp = await _get_client().get(
            f"{config.BOT_API_BASE_URL}/api/internal{path}", params=params, headers=_headers(), timeout=5,
        )
        resp.raise_for_status()
        return resp.json()
    except Exception as e:  # noqa: BLE001
        logger.warning("초대 정보 조회 실패(%s): %s", path, type(e).__name__)
        return default


async def get_invite_log(discord_id: str) -> list[dict]:
    """내가 받은 지난 초대(최근 30일, 최신순)."""
    rows = await _get_or([], "/my-invite-log", {"discord_id": discord_id})
    return rows if isinstance(rows, list) else []


async def get_party_invites(message_id: str, discord_id: str) -> list[dict]:
    """이 공대의 응답 대기 초대. 파티장·관리자가 아니면 맡아 둔 자리 번호와 남은 시간만 온다."""
    data = await _get_or({}, f"/parties/{_q(message_id)}/invites", {"discord_id": discord_id})
    return data.get("invites") or [] if isinstance(data, dict) else []


async def _invite_post(message_id: str, action: str, discord_id: str, target_discord_id: str) -> dict:
    resp = await _get_client().post(
        f"{config.BOT_API_BASE_URL}/api/internal/parties/{_q(message_id)}/invite/{action}",
        json={"discord_id": discord_id, "target_discord_id": target_discord_id}, headers=_headers(), timeout=10,
    )
    resp.raise_for_status()
    return resp.json()


async def cancel_invite(message_id: str, discord_id: str, target_discord_id: str) -> dict:
    return await _invite_post(message_id, "cancel", discord_id, target_discord_id)


async def hold_again(message_id: str, discord_id: str, target_discord_id: str) -> dict:
    return await _invite_post(message_id, "hold", discord_id, target_discord_id)
