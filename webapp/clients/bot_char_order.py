"""원정대 캐릭터 순서 + 골드 캐릭터 — 봇 /api/internal/char-order.

조회는 실패해도 화면이 떠야 하므로 None을 돌려준다(정하기 버튼만 숨김). 저장은 {success, reason}.
"""
import logging

from webapp import config
from webapp.clients.bot_client import _get_client, _headers

log = logging.getLogger(__name__)

_URL = "/api/internal/char-order"


async def get_char_order(discord_id: str) -> dict | None:
    try:
        resp = await _get_client().get(
            f"{config.BOT_API_BASE_URL}{_URL}", params={"discord_id": discord_id}, headers=_headers(), timeout=8
        )
        resp.raise_for_status()
        data = resp.json()
    except Exception as exc:  # noqa: BLE001 — 404·타임아웃 모두 "없음"
        log.info("캐릭터 순서 조회 실패: %s", exc)
        return None
    return data if isinstance(data, dict) else None


async def save_char_order(discord_id: str, order: list[str], gold: list[str]) -> dict:
    try:
        resp = await _get_client().put(
            f"{config.BOT_API_BASE_URL}{_URL}",
            json={"discord_id": discord_id, "order": order, "gold": gold},
            headers=_headers(),
            timeout=10,
        )
        if resp.status_code == 404:
            return {"success": False, "reason": "봇 서버가 아직 이 기능을 지원하지 않습니다."}
        if resp.status_code == 422:
            return {"success": False, "reason": "보낸 목록이 올바르지 않습니다. 새로고침한 뒤 다시 정해 주세요."}
        resp.raise_for_status()
        data = resp.json()
    except Exception as exc:  # noqa: BLE001
        log.info("캐릭터 순서 저장 실패: %s", exc)
        return {"success": False, "reason": "봇 서버에 연결하지 못했습니다. 잠시 후 다시 시도해주세요."}
    return data if isinstance(data, dict) else {"success": False}
