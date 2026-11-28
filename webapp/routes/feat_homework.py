"""숙제 묶음 저장 — 홈 숙제표 "문질러서 체크"(본인)와 관리자 숙제 격자(관리자 모드).

- POST /raid-check/batch (home.js, JSON): 여러 칸을 요청 1번으로. 칸별 결과 + 바뀐 캐릭터의 진행률.
  한 칸 체크(/raid-check/toggle)와 같은 검증: 본인 캐릭터, 아이템레벨로 입장 가능한 (레이드, 난이도)만
  (익스트림은 applicable_raids가 빼므로 여기로 못 온다 — 원정대 주 1회 규칙은 기존 경로로만).
- GET /admin/completions: 사람을 고르면 그 사람의 모든 캐릭터 × 레이드 격자(주차 선택 유지).
- POST /admin/completions/batch (admin-completions.js, JSON): 격자에서 바뀐 칸을 한 번에 — 봇이
  관리자 권한을 다시 검사하고 관리자 활동 기록(되돌리기 가능)을 남긴다.
"""
import asyncio

import httpx
from fastapi import APIRouter, Depends, Request
from starlette.responses import JSONResponse

from webapp import config
from webapp.auth.dependencies import get_current_user, require_admin
from webapp.clients import bot_client, bot_homework
from webapp.raid_check import applicable_raids, is_extreme_available
from webapp.routes.raid_check import _character_progress

router = APIRouter()

MAX_ITEMS = 120
ERR_BOT = "봇 서버와 통신하지 못했습니다. 잠시 후 다시 시도해주세요."


def _bad(reason: str = "잘못된 요청입니다.", status: int = 400) -> JSONResponse:
    return JSONResponse({"success": False, "reason": reason}, status_code=status)


async def _read_items(request: Request) -> tuple[dict | None, list[dict] | None]:
    """JSON 본문 {items: [{character_name, raid_name, difficulty, done}], ...} 검사 — 형식이 틀리면 (None, None)."""
    try:
        body = await request.json()
    except ValueError:
        return None, None
    if not isinstance(body, dict) or not isinstance(body.get("items"), list):
        return None, None
    raw = body["items"]
    if not raw or len(raw) > MAX_ITEMS:
        return None, None
    items = []
    for it in raw:
        if not isinstance(it, dict):
            return None, None
        c, r, d, done = it.get("character_name"), it.get("raid_name"), it.get("difficulty"), it.get("done")
        if not all(isinstance(v, str) and v for v in (c, r, d)) or not isinstance(done, bool):
            return None, None
        items.append({"character_name": c, "raid_name": r, "difficulty": d, "done": done})
    return body, items


def _fail(item: dict, reason: str) -> dict:
    return {**item, "success": False, "changed": False, "reason": reason}


# ── 홈 숙제표 문지르기 ────────────────────────────────────

@router.post("/raid-check/batch")
async def raid_check_batch(request: Request, user: dict = Depends(get_current_user)):
    _, items = await _read_items(request)
    if items is None:
        return _bad()
    discord_id = user["discord_id"]
    try:
        characters, raids, categories = await asyncio.gather(
            bot_client.get_user_characters_grouped(discord_id),
            bot_client.get_raids(),
            bot_client.get_raid_categories(),
        )
        by_name = {c["character_name"]: c for c in characters}
        allowed = {
            name: {(r, d) for r, d, _ in applicable_raids(raids, c.get("item_level") or 0)}
            for name, c in by_name.items()
        }
        # 칸별로 먼저 거른다 — 남의 캐릭터·입장 불가·익스트림은 봇까지 보내지 않고 그 칸만 실패.
        results: list[dict | None] = []
        send: list[dict] = []
        for it in items:
            if it["character_name"] not in by_name:
                results.append(_fail(it, "본인 캐릭터만 체크할 수 있습니다."))
            elif (it["raid_name"], it["difficulty"]) not in allowed[it["character_name"]]:
                results.append(_fail(it, "체크할 수 없는 레이드입니다."))
            else:
                results.append(None)
                send.append(it)
        if send:
            bot = await bot_homework.save_batch(discord_id, send)
            sent = iter(bot.get("results") or [])
            fallback = bot.get("reason") or "저장하지 못했습니다."
            results = [r if r is not None else (next(sent, None) or _fail(it, fallback)) for r, it in zip(results, items)]
        touched = sorted({r["character_name"] for r in results if r["success"] and r["changed"]})
        progress = await asyncio.gather(*(_character_progress(discord_id, by_name[n], raids, categories) for n in touched))
    except httpx.HTTPError:
        return _bad(ERR_BOT, 502)

    failed = sum(1 for r in results if not r["success"])
    ok = failed < len(results)
    return {
        "success": ok,
        "reason": None if ok else (results[0]["reason"] or "저장하지 못했습니다."),
        "saved": sum(1 for r in results if r["success"] and r["changed"]),
        "failed": failed,
        "results": results,
        "characters": dict(zip(touched, progress)),
    }


# ── 관리자 숙제 격자 ──────────────────────────────────────

def _grid_raids(raids: dict, completions: dict[str, list[str]]) -> list[dict]:
    """격자 열 — 운영 중인 레이드(익스트림은 운영 기간 안일 때만) + 기록이 남아 있는 레이드(비활성이어도 숨기지 않게)."""
    recorded = {k.rsplit("_", 1)[0] for keys in completions.values() for k in keys}
    cols = []
    for name, info in raids.items():
        live = info.get("is_active", True) and (not info.get("is_extreme") or is_extreme_available(info))
        if not live and name not in recorded:
            continue
        diffs = info.get("difficulties") or {}
        cols.append({
            "raid_name": name, "short_name": info.get("short_name") or name,
            "is_extreme": bool(info.get("is_extreme")),
            "diffs": list(diffs.keys()),
            "min_level": min((d.get("min_level") or 0 for d in diffs.values()), default=0),
        })
    return cols


def build_grid(target_discord_id: str, week: str, characters: list[dict], raids: dict, completions: dict) -> dict:
    cols = _grid_raids(raids, completions)
    rows = []
    for c in characters:
        name = c["character_name"]
        done = set(completions.get(name) or [])
        ilvl = c.get("item_level") or 0
        cells = []
        for col in cols:
            on = [d for d in col["diffs"] if f"{col['raid_name']}_{d}" in done]
            cells.append({**col, "done": on, "low": bool(ilvl) and ilvl < col["min_level"] and not on})
        rows.append({"name": name, "cls": c.get("character_class") or "?", "item_level": ilvl, "cells": cells})
    return {"target_discord_id": target_discord_id, "week_key": week, "raids": cols, "chars": rows}


@router.get("/admin/completions")
async def admin_completions_page(
    request: Request, target_discord_id: str | None = None, week_key: str | None = None,
    user: dict = Depends(require_admin),
):
    from webapp.routes.admin import _render  # 관리 화면 공통 렌더(봇 상태 칩)

    uid = user["discord_id"]
    users = await bot_client.admin_list_users(uid, config.DISCORD_GUILD_ID)
    ctx: dict = {"users": users, "target_discord_id": target_discord_id, "characters": [], "weeks": [], "week": None, "grid": None}
    if target_discord_id:
        characters, weeks = await asyncio.gather(
            bot_client.admin_get_user_characters(uid, target_discord_id),
            bot_client.admin_stats_weeks(uid),
        )
        week = week_key if week_key in weeks["weeks"] else weeks["current"]
        ctx.update(characters=characters, weeks=weeks["weeks"], week=week)
        if characters:
            raids, data = await asyncio.gather(bot_client.get_raids(), bot_homework.admin_week(uid, target_discord_id, week))
            ctx["grid"] = build_grid(target_discord_id, week, characters, raids, data.get("completions") or {})
            target = next((u for u in users if u.get("discord_id") == target_discord_id), {})
            ctx["grid"]["target_name"] = target.get("representative") or target.get("discord_nick") or target_discord_id
            ctx["grid"]["is_current"] = week == weeks["current"]
    return await _render(request, "admin_completions.html", user, "admin_completions", ctx)


@router.post("/admin/completions/batch")
async def admin_completions_batch(request: Request, user: dict = Depends(require_admin)):
    body, items = await _read_items(request)
    if items is None:
        return _bad()
    target, week = body.get("target_discord_id"), body.get("week_key")
    if not (isinstance(target, str) and target and isinstance(week, str) and week):
        return _bad()
    try:
        result = await bot_homework.save_batch(user["discord_id"], items, target_discord_id=target, week_key=week)
    except httpx.HTTPError:
        return _bad(ERR_BOT, 502)
    if not result.get("results"):
        return _bad(result.get("reason") or "저장하지 못했습니다.", 403 if "권한" in (result.get("reason") or "") else 400)
    return {
        "success": bool(result.get("success")),
        "reason": result.get("reason"),
        "saved": result.get("saved", 0),
        "failed": result.get("failed", 0),
        "results": result["results"],
    }
