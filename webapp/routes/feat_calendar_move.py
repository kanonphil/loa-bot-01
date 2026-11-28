"""캘린더에서 일정 옮기기.

- 캘린더 렌더(calendar.py)가 `load_movable`로 "내가 파티장인 공대"를 받아 `annotate_movable`로 표시한다.
  조회가 실패해도 캘린더는 그대로 보이고 옮기기만 꺼진다.
- `POST /calendar/move`는 새 일정 변경 로직을 만들지 않고 기존 bot_client.reschedule_party
  (공대 상세의 "일정 변경"과 같은 기능 — 파티원 DM 포함)를 그대로 부른다. 다만 캘린더에서는
  파티장만 옮길 수 있다(관리자 대리 변경은 관리 화면에서).
- 주간 리셋(수요일 06:00 KST)을 넘어가는지는 `reset_crossing`으로 계산해 확인 시트에 경고로만
  보여준다 — 기존 일정 변경도 리셋을 넘어가는 변경을 막지 않는다(party_logic.reset_info와 같은 기준).
"""
import logging
import re
from datetime import datetime, timedelta

import httpx
from fastapi import APIRouter, Depends, Request
from starlette.responses import JSONResponse

from webapp import config
from webapp.auth.dependencies import get_current_user
from webapp.clients import bot_calendar_move, bot_client
from webapp.flash import redirect_with_toast
from webapp.format import KST

logger = logging.getLogger("webapp")

router = APIRouter()

_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_TIME_RE = re.compile(r"^\d{2}:\d{2}$")


# ── 주간 리셋 ────────────────────────────────────────────

def week_start_of(dt: datetime) -> datetime:
    """dt가 속한 주의 시작(가장 최근 수요일 06:00 KST). naive면 KST로 본다 — 봇 _week_start_for와 같은 기준."""
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=KST)
    dt = dt.astimezone(KST)
    start = (dt - timedelta(days=(dt.weekday() - 2) % 7)).replace(hour=6, minute=0, second=0, microsecond=0)
    if start > dt:
        start -= timedelta(days=7)
    return start


def reset_crossing(old_dt: datetime, new_dt: datetime) -> str | None:
    """옮기면서 주간 리셋을 넘어가면 경고 문구, 같은 주 안이면 None."""
    old_w, new_w = week_start_of(old_dt), week_start_of(new_dt)
    if old_w == new_w:
        return None
    if new_w > old_w:
        return "수요일 06:00 주간 리셋을 넘어가 다음 주 일정이 됩니다. 이번 주 숙제로는 기록되지 않습니다."
    return "수요일 06:00 주간 리셋 전으로 옮겨 지난 주 일정이 됩니다."


# ── 캘린더 표시 ──────────────────────────────────────────

async def load_movable(discord_id: str, start: str, end: str) -> dict[str, dict]:
    """{message_id: {"member_count": N}} — 실패하면 빈 dict(옮기기만 꺼진다)."""
    try:
        rows = await bot_calendar_move.get_movable_parties(config.DISCORD_GUILD_ID, discord_id, start, end)
    except Exception as exc:  # 캘린더 자체는 계속 보여야 한다
        logger.warning("calendar movable lookup failed: %s", exc)
        return {}
    return {str(r["message_id"]): {"member_count": int(r.get("member_count") or 0)} for r in rows or []}


def annotate_movable(entry: dict, movable: dict[str, dict]) -> dict:
    info = movable.get(str(entry.get("message_id")))
    entry["movable"] = bool(info) and entry.get("is_active", True)
    entry["member_count"] = info["member_count"] if info else 0
    return entry


# ── 옮기기 ───────────────────────────────────────────────

def _wants_json(request: Request) -> bool:
    return "application/json" in request.headers.get("accept", "")


def _parse_party_dt(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value)
    except ValueError:
        return None
    return dt.replace(tzinfo=KST) if dt.tzinfo is None else dt.astimezone(KST)


async def _read_body(request: Request) -> dict:
    if "application/json" in request.headers.get("content-type", ""):
        try:
            data = await request.json()
        except ValueError:
            return {}
        return data if isinstance(data, dict) else {}
    form = await request.form()
    return {k: form.get(k) for k in ("message_id", "date", "time", "back")}


@router.post("/calendar/move")
async def move_party(request: Request, user: dict = Depends(get_current_user)):
    as_json = _wants_json(request)
    body = await _read_body(request)
    message_id = str(body.get("message_id") or "").strip()
    date = str(body.get("date") or "").strip()
    time = str(body.get("time") or "").strip()
    back = str(body.get("back") or "/calendar")
    if not back.startswith("/calendar"):
        back = "/calendar"

    def fail(reason: str, status: int = 200):
        if as_json:
            return JSONResponse({"success": False, "reason": reason}, status_code=status)
        return redirect_with_toast(back, reason, "error")

    if not message_id or not _DATE_RE.match(date) or not _TIME_RE.match(time):
        return fail("날짜와 시간을 다시 골라주세요.", 400)
    try:
        new_dt = datetime.fromisoformat(f"{date}T{time}:00").replace(tzinfo=KST)
    except ValueError:
        return fail("날짜와 시간을 다시 골라주세요.", 400)

    try:
        party = await bot_client.get_party(message_id)
    except httpx.HTTPError:
        return fail("봇 서버와 통신하지 못했습니다. 잠시 후 다시 시도해주세요.", 502)
    if not party:
        return fail("공대를 찾지 못했습니다.", 404)
    # 캘린더에서는 파티장만 — 봇 쪽 일정 변경은 관리자도 허용하지만 여기서는 막는다.
    if str(party.get("leader_id")) != str(user["discord_id"]):
        return fail("파티장만 일정을 옮길 수 있습니다.", 403)

    old_dt = _parse_party_dt(party.get("scheduled_datetime"))
    warning = reset_crossing(old_dt, new_dt) if old_dt else None

    try:
        result = await bot_client.reschedule_party(message_id, user["discord_id"], new_dt.strftime("%Y-%m-%dT%H:%M:%S"))
    except httpx.HTTPError:
        return fail("봇 서버와 통신하지 못했습니다. 잠시 후 다시 시도해주세요.", 502)
    if not result.get("success"):
        return fail(result.get("reason") or "일정을 옮기지 못했습니다.")

    message = f"일정을 {result.get('scheduled_time') or new_dt.strftime('%m/%d %H:%M')}(으)로 옮겼습니다. 파티원에게 안내가 갑니다."
    if as_json:
        return {
            "success": True,
            "reason": None,
            "message": message,
            "scheduled_time": result.get("scheduled_time"),
            "reset_warning": warning,
        }
    return redirect_with_toast(back, message)
