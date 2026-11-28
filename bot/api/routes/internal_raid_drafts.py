"""F4 공지 → 레이드 초안 — 웹앱 관리자 레이드 화면이 부르는 내부 API.

매 요청 require_admin으로 관리자 여부를 다시 확인한다(웹앱 세션만 믿지 않음). 관리자가 아니면 403.
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from bot.api.auth import verify_webapp_key
from bot.services import raid_drafts
from bot.services.permissions import require_admin

router = APIRouter(dependencies=[Depends(verify_webapp_key)])


def _forbidden(reason: str) -> JSONResponse:
    return JSONResponse({"success": False, "reason": reason}, status_code=403)


def _public(d: dict) -> dict:
    return {k: d[k] for k in (
        "id", "notice_link", "notice_title", "kind", "raid_name", "payload", "evidence", "status", "created_at",
    )}


@router.get("/admin/raid-drafts")
async def list_raid_drafts(discord_id: str):
    err = require_admin(discord_id)
    if err:
        return _forbidden(err)
    return {"items": [_public(d) for d in await raid_drafts.list_pending()]}


class FromLinkBody(BaseModel):
    discord_id: str
    link: str
    title: str = ""


@router.post("/admin/raid-drafts/from-link")
async def raid_drafts_from_link(body: FromLinkBody):
    err = require_admin(body.discord_id)
    if err:
        return _forbidden(err)
    return await raid_drafts.build_from_link(body.link, body.title)


class ApplyBody(BaseModel):
    discord_id: str
    payload: dict[str, Any] | None = None


@router.post("/admin/raid-drafts/{draft_id}/apply")
async def apply_raid_draft(draft_id: int, body: ApplyBody):
    err = require_admin(body.discord_id)
    if err:
        return _forbidden(err)
    return await raid_drafts.apply_draft(draft_id, body.discord_id, body.payload)


class DismissBody(BaseModel):
    discord_id: str


@router.post("/admin/raid-drafts/{draft_id}/dismiss")
async def dismiss_raid_draft(draft_id: int, body: DismissBody):
    err = require_admin(body.discord_id)
    if err:
        return _forbidden(err)
    return await raid_drafts.dismiss_draft(draft_id, body.discord_id)
