"""관리자 화면 '2부 대비'(/admin/part2)용 내부 API.

웹앱 세션만 믿지 않고 매 요청 require_admin으로 다시 검사한다. 개편 스위치 켜기/끄기는 관리자 활동
기록에 남고 되돌릴 수 있다(admin_log의 part2_mode undo).
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

import bot.database.manager as db
from bot.api.auth import verify_webapp_key
from bot.database import schema_part2
from bot.services import notice_watch, part2_samples, part2_watch
from bot.services.admin_log import record_admin_action
from bot.services.permissions import require_admin

router = APIRouter(dependencies=[Depends(verify_webapp_key)])


def _admin_or_403(discord_id: str) -> None:
    err = require_admin(discord_id)
    if err:
        raise HTTPException(status_code=403, detail=err)


@router.get("/admin/part2")
async def part2_overview(discord_id: str):
    _admin_or_403(discord_id)
    prompt = await part2_watch.get_prompt()
    if prompt:
        prompt = {k: v for k, v in prompt.items() if k != "messages"}
    return {
        "mode": await schema_part2.get_part2_mode(),
        "prompt": prompt,
        "samples": await part2_samples.samples_status(),
        "report": await part2_samples.compare_report(),
        "alerts": await schema_part2.list_schema_alerts(100),
        "notices": await notice_watch.recent_notices(),
        "notices_started": (await notice_watch.load_seen()) is not None,
        "keywords": await notice_watch.get_keywords(),
        "changelog_version": await db.get_setting(part2_watch.CHANGELOG_KEY),
    }


class ModeBody(BaseModel):
    discord_id: str
    on: bool


@router.post("/admin/part2/mode")
async def part2_set_mode(body: ModeBody):
    err = require_admin(body.discord_id)
    if err:
        return {"success": False, "reason": err}
    changed = await part2_watch.set_mode(body.on, body.discord_id, "web")
    return {"success": True, "changed": changed, "mode": body.on}


class SamplesBody(BaseModel):
    discord_id: str
    phase: str
    confirm: bool = False


@router.post("/admin/part2/samples")
async def part2_capture_samples(body: SamplesBody):
    err = require_admin(body.discord_id)
    if err:
        return {"success": False, "reason": err}
    result = await part2_samples.capture_samples(body.phase, confirm=body.confirm)
    if result.get("success"):
        label = "개편 전" if body.phase == "before" else "개편 후"
        await record_admin_action(
            body.discord_id, "web", "part2.samples", f"2부 기준 샘플 저장({label}, {len(result['saved'])}개)",
            detail={"phase": body.phase, "saved": [s["sample_key"] for s in result["saved"]],
                    "failed": len(result.get("failed") or [])},
        )
    return result


class KeywordsBody(BaseModel):
    discord_id: str
    raid: list[str] | str = []
    alert: list[str] | str = []


@router.post("/admin/part2/keywords")
async def part2_set_keywords(body: KeywordsBody):
    err = require_admin(body.discord_id)
    if err:
        return {"success": False, "reason": err}
    before = await notice_watch.get_keywords()
    after = await notice_watch.set_keywords(body.raid, body.alert)
    if before != after:
        await record_admin_action(
            body.discord_id, "web", "part2.keywords", "공지 감지 키워드 변경", detail={"before": before, "after": after},
        )
    return {"success": True, "keywords": after}
