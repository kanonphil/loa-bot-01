"""F4 공지 → 레이드 초안 — 봇 내부 API 호출(/api/internal/admin/raid-drafts…).

봇 서버가 아직 이 기능 배포 전이면(404) 목록은 None, 동작은 사유가 있는 실패로 돌려준다 — 초안 카드 때문에
레이드 관리 화면 전체가 죽으면 안 된다."""
import logging

import httpx

from webapp import config
from webapp.clients.bot_client import _get_client, _headers, _invalidate_raid_cache, _q

log = logging.getLogger(__name__)

_BASE = "/api/internal/admin/raid-drafts"


async def list_drafts(discord_id: str) -> list[dict] | None:
    try:
        resp = await _get_client().get(
            f"{config.BOT_API_BASE_URL}{_BASE}", params={"discord_id": discord_id}, headers=_headers(), timeout=10,
        )
        if resp.status_code != 200:
            return None
        items = resp.json().get("items")
        return items if isinstance(items, list) else None
    except (httpx.HTTPError, ValueError, AttributeError):
        return None
    except Exception:  # respx 목킹 누락 등 — 보조 데이터라 화면은 계속 그린다
        log.debug("raid drafts list failed", exc_info=True)
        return None


async def _post(path: str, discord_id: str, timeout: int = 15, **body) -> dict:
    try:
        resp = await _get_client().post(
            f"{config.BOT_API_BASE_URL}{_BASE}{path}",
            json={"discord_id": discord_id, **body}, headers=_headers(), timeout=timeout,
        )
    except httpx.HTTPError:
        return {"success": False, "reason": "봇 서버에 연결하지 못했습니다."}
    if resp.status_code == 404:
        return {"success": False, "reason": "봇 서버가 아직 이 기능을 지원하지 않습니다."}
    try:
        data = resp.json()
    except ValueError:
        data = None
    if not isinstance(data, dict) or (resp.status_code != 200 and "reason" not in data):
        return {"success": False, "reason": "처리하지 못했습니다. 잠시 후 다시 시도해주세요."}
    if data.get("success"):
        _invalidate_raid_cache()
    return data


async def from_link(discord_id: str, link: str) -> dict:
    # 공지 본문을 받는 데 최대 10초 — 여유를 둔다
    return await _post("/from-link", discord_id, timeout=25, link=link)


async def apply(discord_id: str, draft_id: int | str, payload: dict) -> dict:
    return await _post(f"/{_q(draft_id)}/apply", discord_id, payload=payload)


async def dismiss(discord_id: str, draft_id: int | str) -> dict:
    return await _post(f"/{_q(draft_id)}/dismiss", discord_id)
