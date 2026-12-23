"""모집 화면에서 쓰는 레이드 정렬 — 봇의 bot/data/raids.py:recruit_order와 같은 규칙.

봇 서버와 webapp은 서로 다른 머신이라 봇 코드를 직접 import하지 않는다
(webapp/raid_check.py가 get_applicable_raids를 재구현한 것과 같은 이유).
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from webapp.raid_entry import allows_party, check_difficulty, requirement_text

KST = timezone(timedelta(hours=9))


def party_difficulties(raid_info: dict) -> dict[str, dict]:
    """공대(파티 모드)로 갈 수 있는 난이도만. 2부의 노말은 동료 모드 전용이라 빠진다."""
    return {n: d for n, d in (raid_info.get("difficulties") or {}).items() if allows_party(d)}


def is_recruitable(raid_info: dict, now: datetime | None = None) -> bool:
    """모집 목록에 띄울 레이드인지 — 비활성이거나 익스트림 기간이 지났으면 뺀다."""
    if not raid_info.get("is_active", True):
        return False
    if raid_info.get("difficulties") and not party_difficulties(raid_info):
        return False  # 동료 전용 난이도뿐
    if raid_info.get("is_extreme"):
        until = raid_info.get("available_until")
        if until:
            try:
                if datetime.fromisoformat(until) < (now or datetime.now(KST)):
                    return False
            except (TypeError, ValueError):
                pass
    return True


def recruit_order(raids: dict, now: datetime | None = None) -> list[tuple[str, dict]]:
    """공대 개설 화면에 보여줄 레이드를 표시 순서대로.

    raids 자체가 이미 카테고리 → 관리자가 정한 sort_order 순으로 내려오므로,
    여기서는 상단 고정(is_pinned)만 앞으로 끌어올린다."""
    items = [(n, i) for n, i in raids.items() if is_recruitable(i, now)]
    return [x for x in items if x[1].get("is_pinned")] + [
        x for x in items if not x[1].get("is_pinned")
    ]


def picker_groups(raids: dict, characters: list[dict] | None = None, now=None) -> list[dict]:
    """공대 개설 레이드 선택기용 — 상단 고정을 먼저, 그다음 카테고리 순으로 묶는다.

    characters를 주면 난이도마다 그중 하나라도 입장 가능한지(enterable)와 안 되는 이유(why)를 함께 계산한다.
    막는 게 아니라 표시만 — 실제 참여 자격은 봇 API가 다시 검증한다."""
    ordered = recruit_order(raids, now)
    pinned = [(n, i) for n, i in ordered if i.get("is_pinned")]

    groups: list[dict] = []
    if pinned:
        groups.append({"label": "자주 여는 레이드", "pinned": True, "raids": pinned})

    seen: list[str] = []
    for _, info in ordered:
        if info["category"] not in seen:
            seen.append(info["category"])
    for category in seen:
        entries = [
            (n, i) for n, i in ordered
            if i["category"] == category and not i.get("is_pinned")
        ]
        if entries:
            groups.append({"label": category, "pinned": False, "raids": entries})

    return [
        {
            "label": g["label"],
            "pinned": g["pinned"],
            "raids": [_raid_entry(name, info, characters) for name, info in g["raids"]],
        }
        for g in groups
    ]


def _why_not(diff: dict, characters: list[dict] | None) -> str | None:
    """아무도 입장할 수 없으면 가장 가까운 캐릭터 기준의 이유("전투력 320 부족"), 한 명이라도 되면 None."""
    entries = [check_difficulty(c, diff) for c in characters or []]
    if not entries or any(e["ok"] for e in entries):
        return None
    return min(entries, key=lambda e: (e["level_short"], e["cp_short"]))["reason"]


def _raid_entry(name: str, info: dict, characters: list[dict] | None) -> dict:
    diffs = []
    playable = party_difficulties(info)
    for diff_name, diff in playable.items():
        why = _why_not(diff, characters)
        diffs.append(
            {
                "name": diff_name,
                "min_level": diff["min_level"],
                "min_combat_power": diff.get("min_combat_power"),
                "requirement": requirement_text(diff["min_level"], diff.get("min_combat_power")),
                "total_slots": diff["total_slots"],
                "party_split": diff.get("party_split"),
                "gates": diff.get("gates", 1),
                "enterable": why is None,
                "why": why,
            }
        )
    low = min(diffs, key=lambda d: d["min_level"]) if diffs else None
    return {
        "raid_name": name,
        "short_name": info.get("short_name") or name,
        "icon": info.get("icon") or "⚔️",
        "category": info["category"],
        "is_pinned": bool(info.get("is_pinned")),
        "min_level": low["min_level"] if low else None,
        "requirement": low["requirement"] if low else "",
        "difficulties": diffs,
        "enterable": any(d["enterable"] for d in diffs) if diffs else False,
    }
