"""공대 상세 "자리 배치" 저장 — 끌어다 놓기 화면이 fetch(JSON)로 부른다.

응답은 다른 fetch 엔드포인트와 같은 {success, reason}. 화면은 성공하면 .page-content만 다시 받아 바꾼다.
권한(파티장 / 관리자 모드의 관리자)·인원 일치·종료 여부는 봇이 매번 다시 검사한다.
"""
import logging

import httpx
from fastapi import APIRouter, Depends, Request
from starlette.responses import JSONResponse

from webapp.auth.dependencies import get_current_user
from webapp.clients import bot_party_arrange

logger = logging.getLogger("webapp.party_arrange")
router = APIRouter()

_MAX_SLOTS = 64


def _fail(reason: str, status_code: int = 200) -> JSONResponse:
    return JSONResponse({"success": False, "reason": reason}, status_code=status_code)


@router.post("/parties/{message_id}/arrange")
async def arrange_party(request: Request, message_id: str, user: dict = Depends(get_current_user)):
    try:
        body = await request.json()
    except Exception:
        return _fail("자리표를 읽지 못했습니다.", 400)
    slots = body.get("slots") if isinstance(body, dict) else None
    if not isinstance(slots, dict) or not slots or len(slots) > _MAX_SLOTS:
        return _fail("자리표를 읽지 못했습니다.", 400)
    clean: dict[str, str | None] = {}
    for key, value in slots.items():
        if not str(key).isdigit() or not (value is None or isinstance(value, str)):
            return _fail("자리표를 읽지 못했습니다.", 400)
        clean[str(int(key))] = value or None

    admin_mode = bool(user.get("is_admin") and user.get("admin_mode"))
    try:
        result = await bot_party_arrange.arrange_party(
            message_id, user["discord_id"], clean, admin_mode=admin_mode,
        )
    except httpx.HTTPError:
        logger.warning("자리 배치 저장 실패", exc_info=True)
        return _fail("봇 서버와 통신하지 못했습니다. 잠시 후 다시 시도해주세요.", 502)
    return {"success": bool(result.get("success")), "reason": result.get("reason"), "changed": result.get("changed", 0)}
