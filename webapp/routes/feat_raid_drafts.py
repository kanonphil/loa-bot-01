"""F4 공지 → 레이드 초안 — 관리 › 레이드 맨 위 초안 카드.

카드 영역은 레이드 화면이 그려진 뒤 htmx로 따로 불러온다(/admin/raids/drafts/panel). 초안 조회가 실패해도
레이드 관리 화면은 그대로 쓸 수 있고, admin.py의 레이드 화면 핸들러를 고치지 않아도 된다.
저장 동작(링크로 만들기·승인·무시)은 일반 폼 POST → flash.py 303 + ?toast=.
관리자 여부는 웹(require_admin: 관리자 + 관리자 모드)과 봇(매 요청 require_admin)이 둘 다 본다.
"""
from __future__ import annotations

from urllib.parse import quote

from fastapi import APIRouter, Depends, Request
from starlette.responses import RedirectResponse

from webapp.auth.dependencies import require_admin
from webapp.clients import bot_client, bot_raid_drafts
from webapp.flash import redirect_result, redirect_with_toast
from webapp.templating import templates

router = APIRouter()

RAIDS_PATH = "/admin/raids"
NEW_CATEGORY = "__new__"
KIND_LABELS = {"new": "새 레이드 초안", "change": "레이드 변경 초안", "end": "익스트림 종료 초안"}


def _local_dt(iso: str | None) -> str:
    """ISO(+09:00) → datetime-local 입력 값(YYYY-MM-DDTHH:MM)."""
    return iso[:16] if iso and len(iso) >= 16 else ""


def _view(d: dict, category_names: set[str]) -> dict:
    p = d.get("payload") or {}
    ev = d.get("evidence") or {}
    view = {**d, "label": KIND_LABELS.get(d.get("kind"), "레이드 초안"), "p": p, "ev": ev}
    if d.get("kind") == "new":
        cat = p.get("category") or ""
        view["category_missing"] = not cat
        view["category_is_new"] = bool(cat) and cat not in category_names
        view["until_local"] = _local_dt(p.get("available_until"))
    elif d.get("kind") == "end":
        view["until_local"] = _local_dt(p.get("available_until"))
        view["current_until_local"] = _local_dt(p.get("current_until"))
    return view


@router.get("/admin/raids/drafts/panel")
async def raid_drafts_panel(request: Request, user: dict = Depends(require_admin)):
    drafts = await bot_raid_drafts.list_drafts(user["discord_id"])
    try:
        categories = await bot_client.get_raid_categories()
    except Exception:
        categories = []
    names = {c["name"] for c in categories}
    return templates.TemplateResponse(request, "_admin_raid_drafts.html", {
        "user": user,
        "raid_drafts": None if drafts is None else [_view(d, names) for d in drafts],
        "draft_categories": categories,
        "drafts_unavailable": drafts is None,
    })


@router.post("/admin/raids/drafts/from-link")
async def raid_drafts_from_link(request: Request, user: dict = Depends(require_admin)):
    form = await request.form()
    link = str(form.get("link") or "").strip()
    if not link:
        return redirect_with_toast(RAIDS_PATH, "공지 링크를 붙여넣어 주세요.", "error")
    result = await bot_raid_drafts.from_link(user["discord_id"], link)
    if not result.get("success"):
        return redirect_with_toast(RAIDS_PATH, result.get("reason") or "초안을 만들지 못했습니다.", "error")
    created, found = int(result.get("created") or 0), int(result.get("found") or 0)
    if created:
        return redirect_with_toast(RAIDS_PATH, f"레이드 초안 {created}개를 만들었습니다.")
    if found:
        return redirect_with_toast(RAIDS_PATH, "이 공지의 초안은 이미 만들었거나 무시했습니다.", "info")
    return redirect_with_toast(RAIDS_PATH, "이 공지에서는 추가하거나 바꿀 레이드를 찾지 못했습니다.", "info")


def _s(form, key: str, limit: int = 60) -> str:
    return str(form.get(key) or "").strip()[:limit]


def _payload_new(form) -> dict:
    category = _s(form, "category", 40)
    is_new = category == NEW_CATEGORY
    if is_new:
        category = _s(form, "new_category", 30)
    diffs = []
    for i in range(min(int(_s(form, "diff_count", 2) or 0), 8)):
        if not form.get(f"d{i}_on"):
            continue
        diffs.append({
            "difficulty": _s(form, f"d{i}_name", 20),
            "min_level": _s(form, f"d{i}_level", 6),
            "clear_gold": _s(form, f"d{i}_gold", 12),
        })
    until = _s(form, "available_until", 20)
    return {
        "name": _s(form, "name", 40), "short_name": _s(form, "short_name", 20), "icon": _s(form, "icon", 8),
        "category": category, "category_is_new": is_new,
        "gates": _s(form, "gates", 3), "total_slots": _s(form, "total_slots", 3), "party_split": _s(form, "party_split", 3),
        "difficulties": diffs,
        "available_until": f"{until}:00+09:00" if until else None,
    }


def _payload_change(form) -> dict:
    changes = []
    for i in range(min(int(_s(form, "change_count", 2) or 0), 8)):
        if not form.get(f"c{i}_on"):
            continue
        changes.append({
            "difficulty": _s(form, f"c{i}_name", 20),
            "min_level": _s(form, f"c{i}_level", 6),
            "clear_gold": _s(form, f"c{i}_gold", 12),
        })
    return {
        "changes": changes, "gates": _s(form, "gates", 3),
        "total_slots": _s(form, "total_slots", 3), "party_split": _s(form, "party_split", 3),
    }


def _payload_end(form) -> dict:
    until = _s(form, "available_until", 20)
    return {"available_until": f"{until}:00+09:00" if until else None}


@router.post("/admin/raids/drafts/{draft_id}/apply")
async def raid_draft_apply(draft_id: int, request: Request, user: dict = Depends(require_admin)) -> RedirectResponse:
    form = await request.form()
    kind = _s(form, "kind", 10)
    builder = {"new": _payload_new, "change": _payload_change, "end": _payload_end}.get(kind)
    if builder is None:
        return redirect_with_toast(RAIDS_PATH, "알 수 없는 초안입니다.", "error")
    try:
        payload = builder(form)
    except ValueError:
        return redirect_with_toast(RAIDS_PATH, "입력 값을 확인해주세요.", "error")
    result = await bot_raid_drafts.apply(user["discord_id"], draft_id, payload)
    raid = result.get("raid")
    path = f"{RAIDS_PATH}?raid={quote(str(raid))}" if result.get("success") and raid else RAIDS_PATH
    done = {"new": "레이드를 추가했습니다. 작업 기록에서 되돌릴 수 있습니다.",
            "change": "난이도를 바꿨습니다. 작업 기록에서 되돌릴 수 있습니다.",
            "end": "운영 종료 시각을 저장했습니다."}[kind]
    return redirect_result(path, result, done, "초안을 저장하지 못했습니다.")


@router.post("/admin/raids/drafts/{draft_id}/dismiss")
async def raid_draft_dismiss(draft_id: int, user: dict = Depends(require_admin)) -> RedirectResponse:
    result = await bot_raid_drafts.dismiss(user["discord_id"], draft_id)
    return redirect_result(RAIDS_PATH, result, "초안을 무시했습니다. 같은 초안은 다시 뜨지 않습니다.", "초안을 무시하지 못했습니다.")
