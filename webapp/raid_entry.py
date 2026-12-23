"""레이드 입장 판정과 주간 골드 규칙 — 봇과 웹이 똑같이 쓰는 순수 함수.

이 파일은 bot/data/raid_entry.py 와 webapp/raid_entry.py 에 같은 내용으로 있다. 두 서버는 자기 폴더가
바뀔 때만 재시작되므로(scripts/deploy.sh) 공용 모듈로 빼지 않고 복사본을 두되, 테스트가 두 파일이 한 글자도
다르지 않은지 확인한다(tests/test_raid_entry.py). 고칠 때는 두 파일을 함께 바꾼다.

입장 판정(2부): 최소 전투력이 핵심이고 아이템 레벨도 함께 본다.
- 전투력을 2부 시작(2026-12-23 06:00 KST) 뒤에 API로 받았으면 그 값으로 막는다("전투력 320 부족").
- 그 전에 받은 값이거나 값이 없으면 막지 않고 알려만 준다. 개편으로 전투력 계산이 바뀌어(실측 +13~24%)
  옛 값으로 막으면 갈 수 있는 캐릭터를 막게 된다.
"""
from __future__ import annotations

import math
from datetime import datetime, timedelta, timezone

KST = timezone(timedelta(hours=9))
PART2_START = datetime(2026, 12, 23, 6, 0, tzinfo=KST)

NOTE_STALE = "전투력 확인 필요 · 동기화"
NOTE_MISSING = "전투력 미확인 · 동기화"
LEVEL_UNKNOWN = "아이템 레벨 미확인"

GOLD_RAIDS_PER_WEEK = 2  # 골드 보상은 캐릭터당 주 2회


def cp_state(combat_power, synced_at) -> str:
    """저장된 전투력을 믿을 수 있나 — fresh(2부 뒤에 받음) / stale(그 전에 받음) / missing(값 없음).
    synced_at은 user_characters.combat_power_at(API에서 실제로 받은 시각, UTC "YYYY-MM-DD HH:MM:SS")."""
    if not combat_power:
        return "missing"
    try:
        at = datetime.fromisoformat(str(synced_at))
    except (TypeError, ValueError):
        return "stale"
    if at.tzinfo is None:
        at = at.replace(tzinfo=timezone.utc)
    return "fresh" if at >= PART2_START else "stale"


def check_entry(item_level, combat_power, synced_at, min_level, min_combat_power) -> dict:
    """{"ok", "reason"(막힌 이유), "note"(막지는 않지만 알릴 것), "cp_state", "cp_short", "level_short"}.
    reason은 전투력 → 레벨 순서로 적는다. 정확히 같은 값이면 통과."""
    out = {"ok": False, "reason": None, "note": None, "cp_state": None, "cp_short": 0, "level_short": False}
    if min_combat_power:
        out["cp_state"] = cp_state(combat_power, synced_at)
        if out["cp_state"] == "fresh":
            # 0.01만 모자라도 "0 부족"으로 보이지 않게 올림
            out["cp_short"] = max(math.ceil(round(float(min_combat_power) - float(combat_power), 2)), 0)
        else:
            out["note"] = NOTE_STALE if out["cp_state"] == "stale" else NOTE_MISSING
    if item_level is None:
        out["reason"] = LEVEL_UNKNOWN
        return out
    out["level_short"] = bool(min_level) and item_level < min_level
    reasons = []
    if out["cp_short"]:
        reasons.append(f"전투력 {out['cp_short']:,} 부족")
    if out["level_short"]:
        reasons.append(f"레벨 {int(min_level)} 필요")
    out["reason"] = " · ".join(reasons) or None
    out["ok"] = not reasons
    return out


def check_difficulty(char: dict, diff: dict) -> dict:
    """캐릭터 dict(item_level, combat_power, combat_power_at) × 난이도 dict(min_level, min_combat_power)."""
    return check_entry(
        char.get("item_level"), char.get("combat_power"), char.get("combat_power_at"),
        diff.get("min_level"), diff.get("min_combat_power"),
    )


def requirement_text(min_level, min_combat_power) -> str:
    """입장 조건 표기 — 전투력을 먼저. "전투력 2,650 · 레벨 1715" / "레벨 1700"."""
    parts = []
    if min_combat_power:
        parts.append(f"전투력 {int(min_combat_power):,}")
    if min_level:
        parts.append(f"레벨 {int(min_level)}")
    return " · ".join(parts)


def allows_party(diff: dict) -> bool:
    """공대(파티 모드)로 갈 수 있는 난이도인가. 2부의 노말은 동료 모드 전용이라 숙제 체크만 된다."""
    return diff.get("party_mode") is not False


# ── 주간 골드 ─────────────────────────────────────────────

def difficulty_gold(diff: dict) -> tuple[int, int]:
    """(골드 합계, 그중 캐릭터 귀속). 동료 전용 난이도는 전액 귀속, 나머지는 파티 모드 기준."""
    total = diff.get("clear_gold") or 0
    if not allows_party(diff):
        return total, total
    return total, min(diff.get("bound_gold") or 0, total)


def weekly_gold(done: list[dict], open_raids: list[list[dict]], role: str = "gold") -> dict:
    """캐릭터 하나의 이번 주 골드 — {"earned", "earned_bound", "total", "total_bound", "left"}.
    left는 이번 주 골드를 더 받을 수 있는 횟수(0~2).

    done       끝낸 엔드 콘텐츠마다 그 난이도 dict 하나.
    open_raids 아직 안 끝낸 엔드 콘텐츠마다 입장할 수 있는 난이도 dict 목록.
    role       "gold"(골드 캐릭터) · "bound"(골드 캐릭터 6개를 다 정했을 때의 나머지 — 귀속 골드만) · "none".

    끝낸 것 중 큰 순서로 최대 2개를 받은 골드로, 남은 횟수만큼 갈 수 있는 것 중 큰 순서로 더해 total을 만든다.
    골드가 없는 레이드는 횟수를 쓰지 않는다."""
    if role == "none":
        return {"earned": 0, "earned_bound": 0, "total": 0, "total_bound": 0, "left": 0}

    def value(diff: dict) -> tuple[int, int]:
        total, bound = difficulty_gold(diff)
        return (bound, bound) if role == "bound" else (total, bound)

    def rank(v: tuple[int, int]) -> tuple[int, int]:
        return v[0], -v[1]  # 금액이 같으면 귀속이 적은(거래할 수 있는 골드가 많은) 쪽

    def paid(values) -> list[tuple[int, int]]:
        return sorted((v for v in values if v[0] > 0), key=rank, reverse=True)

    got = paid(value(d) for d in done)[:GOLD_RAIDS_PER_WEEK]
    best = paid(max((value(d) for d in diffs), default=(0, 0), key=rank) for diffs in open_raids)
    left = best[:GOLD_RAIDS_PER_WEEK - len(got)]
    return {
        "earned": sum(g for g, _ in got), "earned_bound": sum(b for _, b in got),
        "total": sum(g for g, _ in got + left), "total_bound": sum(b for _, b in got + left),
        "left": len(left),
    }
