"""관리 › 2부 대비(/admin/part2) — 개편 스위치, 기준 샘플(F2), 비교 리포트, 응답 변화 기록, 감지한 공지·키워드.

화면 권한은 다른 관리 화면과 같이 require_admin(관리자 + 관리자 모드)이고, 실제 실행 권한은 봇 서버가
매 요청 다시 검사한다(bot/api/routes/internal_part2.py).
"""
from fastapi import APIRouter, Depends, Form, Request

from webapp.auth.dependencies import require_admin
from webapp.clients import bot_part2
from webapp.flash import redirect_result, redirect_with_toast
from webapp.routes.admin import _render

router = APIRouter()

PATH = "/admin/part2"

ALERT_KIND_LABELS = {
    "shape": "응답 모양",
    "new_equipment_type": "새 장비 부위",
    "section_failed": "구역 파싱 실패",
    "parse_failed": "전체 파싱 실패",
}
NOTICE_CATEGORY = {
    "raid": ("레이드 · DM", "accent"),
    "alert": ("알림 · DM", "warn"),
    "log": ("기록만", ""),
}
PROMPT_STATUS = {
    "waiting": ("답을 기다리는 중", "warn"),
    "snoozed": ("1시간 뒤 다시 묻기", "warn"),
    "on": ("켜기로 답함", "ok"),
    "declined": ("이번 아님", ""),
    "expired": ("만료됨", ""),
}


@router.get(PATH)
async def admin_part2_page(request: Request, user: dict = Depends(require_admin)):
    data = await bot_part2.overview(user["discord_id"])
    return await _render(request, "admin_part2.html", user, "admin", {
        "data": data,
        "alert_kind_labels": ALERT_KIND_LABELS,
        "notice_category": NOTICE_CATEGORY,
        "prompt_status": PROMPT_STATUS,
    })


@router.post(f"{PATH}/mode")
async def admin_part2_mode(on: str = Form(...), user: dict = Depends(require_admin)):
    turn_on = on == "1"
    result = await bot_part2.set_mode(user["discord_id"], turn_on)
    done = (
        "개편 스위치를 켰습니다. 작업 기록에서 되돌릴 수 있습니다." if turn_on
        else "개편 스위치를 껐습니다. 작업 기록에서 되돌릴 수 있습니다."
    )
    if result.get("success") and not result.get("changed"):
        done = "이미 그 상태입니다."
    return redirect_result(PATH, result, done, "개편 스위치를 바꾸지 못했습니다.")


@router.post(f"{PATH}/samples")
async def admin_part2_samples(
    phase: str = Form(...), confirm: str = Form(""), user: dict = Depends(require_admin),
):
    if phase not in ("before", "after"):
        return redirect_with_toast(PATH, "알 수 없는 샘플 구분입니다.", "error")
    result = await bot_part2.capture_samples(user["discord_id"], phase, confirm == "1")
    if result.get("needs_confirm"):
        return redirect_with_toast(PATH, result.get("reason") or "이미 기준 샘플이 있습니다.", "info")
    saved = len(result.get("saved") or [])
    failed = len(result.get("failed") or [])
    label = "개편 전" if phase == "before" else "개편 후"
    done = f"{label} 기준 샘플 {saved}개를 저장했습니다." + (f" 못 받은 캐릭터 {failed}명." if failed else "")
    return redirect_result(PATH, result, done, "샘플을 저장하지 못했습니다.")


def _split(text: str) -> list[str]:
    return [p.strip() for p in (text or "").replace("\n", ",").split(",") if p.strip()]


@router.post(f"{PATH}/keywords")
async def admin_part2_keywords(
    raid: str = Form(""), alert: str = Form(""), user: dict = Depends(require_admin),
):
    result = await bot_part2.set_keywords(user["discord_id"], _split(raid), _split(alert))
    return redirect_result(PATH, result, "키워드를 저장했습니다.", "키워드를 저장하지 못했습니다.")
