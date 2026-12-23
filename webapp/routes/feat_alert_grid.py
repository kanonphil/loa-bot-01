"""알림 설정 격자 — 레이드 × 난이도 칩 표로 웹 알림 필터와 디스코드 DM 구독을 한 번에 켜고 끈다.

저장소·저장 함수는 기존 것을 그대로 쓴다.
  - 웹(레이드 필터): notification_store.add_raid_filter / remove_raid_filter ("" = 모든 난이도)
  - 디스코드 DM(레이드 구독): bot_client.add_raid_subscription / remove_raid_subscription ("전체" = 모든 난이도)

격자 한 칸은 "그 난이도 알림을 받는가"다. 저장 상태에 "모든 난이도" 항목이 있으면 그 레이드의 칸이
전부 켜진 것으로 보인다. 레이드 이름(줄 전체)을 켜면 "모든 난이도" 항목 하나로 저장하고, 그 상태에서
칸 하나를 끄면 "모든 난이도"를 지우고 나머지 난이도를 하나씩 저장한다.

화면(settings.html)은 한 장의 폼이고 칸마다 submit 버튼이라 JS가 없어도 동작한다(303 + 토스트).
JS(alert-grid.js)는 같은 주소를 fetch(Accept: application/json)로 불러 바로 반영하고,
실패하면 서버가 돌려준 실제 상태(없으면 원래 상태)로 되돌린다.
"""
import logging

import httpx
from fastapi import APIRouter, Depends, Request
from starlette.responses import JSONResponse

from webapp import notification_store
from webapp.auth.dependencies import get_current_user
from webapp.clients import bot_client
from webapp.flash import redirect_with_toast
from webapp.raids import party_difficulties
from webapp.templating import templates

logger = logging.getLogger("webapp")

router = APIRouter()

ALL = {"web": "", "dm": "전체"}  # 종류별 "모든 난이도" 저장값
KIND_LABEL = {"web": "웹 알림", "dm": "디스코드 DM"}


# ── 격자 만들기(템플릿에서 씀) ─────────────────────────────

def active_raids(raids: dict | None) -> list[tuple[str, list[str]]]:
    """[(레이드, [난이도...])] — 비활성 레이드는 뺀다. 난이도 순서는 봇이 준 순서."""
    out = []
    for name, info in (raids or {}).items():
        if not info.get("is_active", True):
            continue
        diffs = list(party_difficulties(info))  # 동료 전용(노말)은 공대가 열리지 않아 알림도 없다
        if diffs:
            out.append((name, diffs))
    return out


def grid_columns(rows: list[tuple[str, list[str]]]) -> list[str]:
    """모든 레이드의 난이도를 처음 나온 순서대로 합친 열."""
    cols: list[str] = []
    for _, diffs in rows:
        for d in diffs:
            if d not in cols:
                cols.append(d)
    return cols


def _norm(difficulty, kind: str) -> str:
    """저장값 정규화 — 웹 필터는 None/"" , DM 구독은 "전체"가 "모든 난이도"."""
    if kind == "web":
        return difficulty or ""
    return difficulty or "전체"


def stored_by_raid(entries: list[dict] | None, kind: str) -> dict[str, set[str]]:
    out: dict[str, set[str]] = {}
    for e in entries or []:
        out.setdefault(e["raid_name"], set()).add(_norm(e.get("difficulty"), kind))
    return out


def effective_on(stored: set[str], diffs: list[str], kind: str) -> set[str]:
    if ALL[kind] in stored:
        return set(diffs)
    return {d for d in diffs if d in stored}


def build_grid(raids: dict | None, entries: list[dict] | None, kind: str) -> dict:
    """템플릿용 — {"columns", "rows": [{"raid", "cells": [{"diff", "available", "on"}], "all_on"}], "others"}.
    others는 격자에 없는(비활성·삭제된 레이드, 동료 전용이 된 난이도) 저장 항목 — 기존 삭제 버튼으로 보여준다."""
    rows = active_raids(raids)
    cols = grid_columns(rows)
    stored = stored_by_raid(entries, kind)
    grid_rows = []
    for name, diffs in rows:
        on = effective_on(stored.get(name, set()), diffs, kind)
        grid_rows.append({
            "raid": name,
            "cells": [{"diff": c, "available": c in diffs, "on": c in on} for c in cols],
            "all_on": len(on) == len(diffs),
        })
    playable = dict(rows)
    others = [
        e for e in entries or []
        if e["raid_name"] not in playable
        or _norm(e.get("difficulty"), kind) not in (ALL[kind], *playable[e["raid_name"]])
    ]
    return {"columns": cols, "rows": grid_rows, "others": others, "count": len(entries or [])}


# settings.html이 {{ alert_grid(raids, prefs.raid_filters, "web") }}로 부른다 — 설정 화면 라우트
# (notifications.py)를 고치지 않으려고 Jinja 전역으로 등록한다(feat_* 모듈은 앱 시작 때 import된다).
templates.env.globals["alert_grid"] = build_grid


# ── 바꾸기 계산 ───────────────────────────────────────────

def plan_change(stored: set[str], diffs: list[str], kind: str, difficulty: str | None, on: bool) -> tuple[list[str], list[str]]:
    """(추가할 저장값, 지울 저장값). difficulty가 None이면 줄 전체."""
    all_token = ALL[kind]
    if difficulty is None:
        desired = {all_token} if on else set()
    else:
        current = effective_on(stored, diffs, kind)
        target = (current | {difficulty}) if on else (current - {difficulty})
        if all_token in stored and target == set(diffs):
            desired = set(stored)  # 이미 "모든 난이도" — 그대로
        elif all_token in stored:
            desired = target  # "모든 난이도"를 풀어 남은 난이도를 하나씩
        else:
            desired = (stored - set(diffs)) | target  # 알 수 없는 옛 저장값은 건드리지 않는다
    adds = [d for d in [all_token, *diffs] if d in desired and d not in stored]
    removes = sorted(d for d in stored if d not in desired)
    return adds, removes


# ── 저장소 어댑터(기존 기능 그대로) ─────────────────────────

async def _load(kind: str, discord_id: str) -> list[dict]:
    if kind == "web":
        return (await notification_store.get_preferences(discord_id))["raid_filters"]
    return await bot_client.get_raid_subscriptions(discord_id)


async def _add(kind: str, discord_id: str, raid: str, value: str) -> dict:
    if kind == "web":
        await notification_store.add_raid_filter(discord_id, raid, value or None)
        return {"success": True}
    return await bot_client.add_raid_subscription(discord_id, raid, value)


async def _remove(kind: str, discord_id: str, raid: str, value: str) -> dict:
    if kind == "web":
        await notification_store.remove_raid_filter(discord_id, raid, value or None)
        return {"success": True}
    return await bot_client.remove_raid_subscription(discord_id, raid, value)


def _row_state(entries: list[dict], kind: str, raid: str, diffs: list[str]) -> dict:
    on = effective_on(stored_by_raid(entries, kind).get(raid, set()), diffs, kind)
    return {"raid_name": raid, "on": [d for d in diffs if d in on], "all_on": len(on) == len(diffs), "count": len(entries)}


async def _read_request(request: Request) -> dict:
    if "application/json" in request.headers.get("content-type", ""):
        try:
            data = await request.json()
        except ValueError:
            return {}
        return data if isinstance(data, dict) else {}
    form = await request.form()
    data = {"kind": form.get("kind")}
    cell = form.get("cell") or ""  # "<1|0>:<난이도 또는 빈칸=줄 전체>:<레이드>" — JS 없는 폼 제출
    parts = cell.split(":", 2)
    if len(parts) == 3:
        data.update(on=parts[0] == "1", difficulty=parts[1] or None, raid_name=parts[2])
    return data


@router.post("/settings/alert-grid/toggle")
async def toggle_alert_cell(request: Request, user: dict = Depends(get_current_user)):
    as_json = "application/json" in request.headers.get("accept", "")
    data = await _read_request(request)
    kind = data.get("kind")
    raid = str(data.get("raid_name") or "").strip()
    difficulty = data.get("difficulty")
    difficulty = str(difficulty).strip() or None if difficulty is not None else None
    on = bool(data.get("on"))
    discord_id = user["discord_id"]

    def reply(success: bool, reason: str | None, message: str | None = None, state: dict | None = None, status: int = 200):
        if as_json:
            return JSONResponse({"success": success, "reason": reason, "message": message, **(state or {})}, status_code=status)
        return redirect_with_toast("/settings", reason if not success else message, "success" if success else "error")

    if kind not in ALL or not raid:
        return reply(False, "잘못된 요청입니다.", status=400)
    try:
        raids = await bot_client.get_raids()
    except httpx.HTTPError:
        return reply(False, "봇 서버와 통신하지 못했습니다. 잠시 후 다시 시도해주세요.", status=502)
    diffs = dict(active_raids(raids)).get(raid)
    if not diffs or (difficulty is not None and difficulty not in diffs):
        return reply(False, "없는 레이드나 난이도입니다.", status=400)

    try:
        entries = await _load(kind, discord_id)
        stored = stored_by_raid(entries, kind).get(raid, set())
        adds, removes = plan_change(stored, diffs, kind, difficulty, on)
        failure = None
        # 추가를 먼저 — 중간에 실패해도 알림이 사라지는 쪽보다 남는 쪽이 낫다
        for value in adds:
            res = await _add(kind, discord_id, raid, value)
            if not res.get("success"):
                failure = res.get("reason") or "저장하지 못했습니다."
                break
        if failure is None:
            for value in removes:
                res = await _remove(kind, discord_id, raid, value)
                if not res.get("success"):
                    failure = res.get("reason") or "저장하지 못했습니다."
                    break
        if adds or removes or failure:
            entries = await _load(kind, discord_id)
    except httpx.HTTPError:
        return reply(False, "봇 서버와 통신하지 못했습니다. 잠시 후 다시 시도해주세요.", status=502)

    state = _row_state(entries, kind, raid, diffs)
    what = f"{raid} {difficulty}" if difficulty else f"{raid} 전체"
    if failure:
        return reply(False, failure, state=state)
    return reply(True, None, f"{KIND_LABEL[kind]} · {what} {'켬' if on else '끔'}", state=state)
