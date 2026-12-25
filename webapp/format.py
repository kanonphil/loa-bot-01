"""화면에 그대로 뿌릴 표시 문자열을 만드는 순수 함수들.

공대 목록·메인·캘린더가 같은 일정을 서로 다른 문장으로 보여주던 걸 한 곳으로 모은다.
템플릿에서 날짜 계산을 하지 않기 위한 것이라 datetime을 인자로 받을 수 있게 해서
테스트에서 "지금"을 고정할 수 있다.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

KST = timezone(timedelta(hours=9))
_WEEKDAYS = ["월", "화", "수", "목", "금", "토", "일"]

# 이 시간 안으로 다가온 일정은 "임박"으로 본다(경고색).
URGENT_HOURS = 6


def _parse(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return None
    return dt.replace(tzinfo=KST) if dt.tzinfo is None else dt


def relative_days(target: datetime, now: datetime) -> str:
    """오늘/내일/모레 — 그 외는 월/일(요일)."""
    delta_days = (target.date() - now.date()).days
    if delta_days == 0:
        return "오늘"
    if delta_days == 1:
        return "내일"
    if delta_days == 2:
        return "모레"
    if delta_days == -1:
        return "어제"
    return f"{target.month}/{target.day}({_WEEKDAYS[target.weekday()]})"


def countdown(target: datetime, now: datetime) -> str:
    """남은 시간을 한 덩어리로 — '3시간 뒤', '25분 뒤', '2일 뒤'."""
    delta = target - now
    seconds = int(delta.total_seconds())
    if seconds < 0:
        return "시작함"
    if seconds < 60:
        return "곧 시작"
    minutes = seconds // 60
    if minutes < 60:
        return f"{minutes}분 뒤"
    hours = minutes // 60
    if hours < 24:
        return f"{hours}시간 뒤"
    return f"{hours // 24}일 뒤"


def schedule_view(
    scheduled_datetime: str | None,
    fallback: str | None = None,
    now: datetime | None = None,
) -> dict:
    """공대 일정 한 건을 화면 표시용으로 변환.

    when       — '오늘 21:00'처럼 사람이 쓰는 말
    countdown  — '3시간 뒤' (지난 일정이면 None)
    tone       — 'warn'(임박) / 'past'(지남) / '' (그 외)
    """
    now = now or datetime.now(KST)
    target = _parse(scheduled_datetime)
    if target is None:
        return {"when": fallback or "일정 미정", "countdown": None, "tone": "", "is_past": False}

    when = f"{relative_days(target, now)} {target.strftime('%H:%M')}"
    if target < now:
        return {"when": when, "countdown": None, "tone": "past", "is_past": True}

    remaining = countdown(target, now)
    urgent = target - now <= timedelta(hours=URGENT_HOURS)
    return {
        "when": when,
        "countdown": remaining,
        "tone": "warn" if urgent else "",
        "is_past": False,
    }


def next_reset(now: datetime | None = None) -> datetime:
    """다음 주간 리셋 시각 — 매주 수요일 06:00 KST (봇의 get_week_key와 같은 기준)."""
    now = now or datetime.now(KST)
    days_until_wed = (2 - now.weekday()) % 7
    reset = (now + timedelta(days=days_until_wed)).replace(
        hour=6, minute=0, second=0, microsecond=0
    )
    if reset <= now:
        reset += timedelta(days=7)
    return reset


def reset_view(now: datetime | None = None) -> dict:
    """레이드 초기화까지 남은 시간. 하루 안으로 들어오면 경고색."""
    now = now or datetime.now(KST)
    reset = next_reset(now)
    remaining = reset - now
    return {
        "when": f"{relative_days(reset, now)} 06:00",
        "countdown": countdown(reset, now),
        "tone": "warn" if remaining <= timedelta(days=1) else "",
    }


# 공대 상태 표기 — 홈·달력·이력·목록·상세·관리가 전부 이것만 쓴다(같은 상태는 어디서나 같은 글자·색).
# 파티완성은 골드(warn): 클리어(ok, 초록)와 둘 다 초록이면 구분이 어려웠다.
STATUS_LABELS: dict[str, tuple[str, str]] = {
    "recruiting": ("모집중", "accent"),
    "full": ("파티완성", "warn"),
    "closed": ("마감", ""),
    "disbanded": ("종료", ""),
    "cleared": ("클리어", "ok"),
    "expired": ("기한 만료", "past"),
    "cancelled": ("취소", "danger"),
}


def status_view(party: dict) -> tuple[str, str]:
    """(라벨, 톤). disbanded는 클리어로 끝난 것과 관리자가 종료한 것이 같은 상태값이라 cleared_at으로 나눈다 —
    cleared_at 칸이 있는데 비어 있으면 "종료", 칸 자체가 없는 응답(이력 목록)은 예전처럼 "클리어"."""
    status = party.get("status")
    if status == "disbanded" and ("cleared_at" not in party or party.get("cleared_at")):
        status = "cleared"
    return STATUS_LABELS.get(status, (str(status or ""), ""))


def party_view(party: dict, now: datetime | None = None) -> dict:
    """공대 카드가 필요로 하는 표시 정보를 한 번에 붙여준다."""
    filled = len(party.get("slots") or [])
    total = party.get("total_slots") or 0
    status_label, tone = status_view(party)
    return {
        **party,
        "schedule": schedule_view(party.get("scheduled_datetime"), party.get("scheduled_time"), now),
        "filled": filled,
        "pct": round(filled / total * 100) if total else 0,
        "is_full": bool(total) and filled >= total,
        "status_tone": tone,
        "status_label": status_label,
    }


def period_view(available_until: str | None, now: datetime | None = None) -> dict | None:
    """익스트림 레이드처럼 운영 기간이 있는 레이드의 "종료까지" 표시. 기간이 없으면 None.
    label — '운영 종료 D-3' / '오늘 종료' / '운영 종료됨', tone — 3일 안이면 warn, 지났으면 past."""
    now = now or datetime.now(KST)
    end = _parse(available_until)
    if end is None:
        return None
    days = (end.date() - now.date()).days
    if end < now:
        return {"label": "운영 종료됨", "tone": "past", "days": days, "is_past": True}
    if days <= 0:
        return {"label": "오늘 운영 종료", "tone": "warn", "days": 0, "is_past": False}
    return {"label": f"운영 종료 D-{days}", "tone": "warn" if days <= 3 else "", "days": days, "is_past": False}


INVITE_HOLD_MINUTES = 60
INVITE_STATUS = {"accepted": ("수락", "ok"), "declined": ("거절", ""), "cancelled": ("취소됨", ""), "expired": ("시간 지남", "")}


def invite_hold_view(invite: dict, now: datetime | None = None) -> dict:
    """받은 초대의 자리 상태. 보낸 뒤 1시간은 자리를 맡아 두고(held), 그 뒤에는 공대 시작 전까지
    빈 자리가 있으면 수락할 수 있다. pct는 남은 보장 시간 막대."""
    minutes = invite.get("hold_minutes")
    if minutes is None:  # 봇이 아직 값을 안 주면 초대한 시각으로 계산한다
        try:
            sent = datetime.fromisoformat(invite.get("invited_at") or "")
        except ValueError:
            sent = None
        if sent is None:
            return {"held": False, "minutes": 0, "pct": 0, "label": "", "tone": ""}
        if sent.tzinfo is None:
            sent = sent.replace(tzinfo=timezone.utc)
        left = sent + timedelta(minutes=INVITE_HOLD_MINUTES) - (now or datetime.now(timezone.utc))
        minutes = max(0, int(left.total_seconds() // 60))
    if invite.get("held", minutes > 0):
        return {"held": True, "minutes": minutes, "pct": min(100, round(minutes / INVITE_HOLD_MINUTES * 100)),
                "label": f"자리 보장 {minutes}분" if minutes else "자리 보장 곧 끝남", "tone": "warn"}
    free = invite.get("free_slots")
    label = "자리 보장 끝남" if free is None else (f"빈 자리 {free}" if free > 0 else "빈 자리 없음")
    return {"held": False, "minutes": 0, "pct": 0, "label": label, "tone": ""}


def invite_log_view(rows: list[dict]) -> list[dict]:
    """지난 초대 한 줄씩 — 레이드, 공대 날짜, 결과."""
    out = []
    for r in rows:
        label, tone = INVITE_STATUS.get(r.get("status"), (r.get("status") or "", ""))
        when = _parse(r.get("scheduled_datetime"))
        out.append({
            **r, "label": label, "tone": tone,
            "day": f"{when.month}/{when.day}" if when else (r.get("scheduled_time") or "").split(" ")[0],
        })
    return out


def is_overdue_party(party: dict, now: datetime | None = None) -> bool:
    """일정이 이미 지났는데 아직 모집중/파티완성인 공대 — 파티장이 클리어/취소를 안 눌러 방치된 것.
    관리자 공대 관리의 "문제 공대"와 메인의 "처리 안 한 내 공대"가 같은 규칙을 쓴다."""
    if party.get("status") not in ("recruiting", "full"):
        return False
    dt = _parse(party.get("scheduled_datetime"))
    return dt is not None and dt < (now or datetime.now(KST))
