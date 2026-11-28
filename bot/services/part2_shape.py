"""아머리 응답의 '모양' 요약과 비교(F2·F3-c·F5 공용, 전부 순수 함수).

모양은 값이 아니라 구조만 본다 — 최상위 키, 각 구역의 키, 구역 안 목록 항목의 키, 장비 Type 집합,
스탯 Type 집합, 아크 패시브 포인트/구역 이름. 캐릭터마다 다른 값(각인 이름, 아이템 이름)은 넣지 않는다.

shape는 {분류: 정렬된 문자열 목록} 딕셔너리라 JSON으로 그대로 저장된다.
"""
from __future__ import annotations

CATEGORY_LABELS = {
    "top": "최상위 항목",
    "equipment_types": "장비 부위",
    "stats": "스탯",
    "arkpassive_points": "아크 패시브 포인트",
    "arkpassive_sections": "아크 패시브 구역",
}


def _dict_keys(items) -> set[str]:
    keys: set[str] = set()
    for it in items or []:
        if isinstance(it, dict):
            keys.update(str(k) for k in it.keys())
    return keys


def _field_values(items, field: str) -> set[str]:
    out: set[str] = set()
    for it in items or []:
        if isinstance(it, dict) and it.get(field) not in (None, ""):
            out.add(str(it[field]))
    return out


def shape_of(raw) -> dict[str, list[str]]:
    if not isinstance(raw, dict):
        return {"top": [f"<{type(raw).__name__}>"]}
    shape: dict[str, set[str]] = {"top": {str(k) for k in raw.keys()}}
    for section, value in raw.items():
        if isinstance(value, dict):
            shape[f"keys:{section}"] = {str(k) for k in value.keys()}
            for child, sub in value.items():
                if isinstance(sub, list) and any(isinstance(x, dict) for x in sub):
                    shape[f"keys:{section}.{child}"] = _dict_keys(sub)
        elif isinstance(value, list) and any(isinstance(x, dict) for x in value):
            shape[f"keys:{section}"] = _dict_keys(value)

    shape["equipment_types"] = _field_values(raw.get("ArmoryEquipment"), "Type")
    profile = raw.get("ArmoryProfile") if isinstance(raw.get("ArmoryProfile"), dict) else {}
    shape["stats"] = _field_values(profile.get("Stats"), "Type")
    ark = raw.get("ArkPassive") if isinstance(raw.get("ArkPassive"), dict) else {}
    shape["arkpassive_points"] = _field_values(ark.get("Points"), "Name")
    shape["arkpassive_sections"] = _field_values(ark.get("Effects"), "Name")
    return {k: sorted(v) for k, v in shape.items()}


def union_shapes(shapes) -> dict[str, list[str]]:
    merged: dict[str, set[str]] = {}
    for s in shapes or []:
        for cat, items in (s or {}).items():
            merged.setdefault(cat, set()).update(items or [])
    return {k: sorted(v) for k, v in merged.items()}


def _section_of(cat: str) -> str | None:
    if not cat.startswith("keys:"):
        return None
    return cat[5:].split(".", 1)[0]


def diff_shapes(before: dict, after: dict) -> list[dict]:
    """before → after에서 생긴 것(added)과 없어진 것(removed). 구역이 통째로 생기거나 없어진 경우는
    최상위 항목(top) 한 줄로만 보이게, 그 구역의 키 목록은 따로 늘어놓지 않는다."""
    before = before or {}
    after = after or {}
    top_b, top_a = set(before.get("top", [])), set(after.get("top", []))
    out = []
    for cat in sorted(set(before) | set(after), key=lambda c: (c != "top", c.startswith("keys:"), c)):
        section = _section_of(cat)
        if section is not None and (section not in top_b or section not in top_a):
            continue
        if cat not in before or cat not in after:
            # 한쪽에만 있는 하위 목록(예: 보석이 0개라 Gems 키 목록이 없음)은 모양 차이로 보지 않는다
            if section is not None:
                continue
        b, a = set(before.get(cat, [])), set(after.get(cat, []))
        added, removed = sorted(a - b), sorted(b - a)
        if added or removed:
            out.append({"category": cat, "label": category_label(cat), "added": added, "removed": removed})
    return out


def added_only(base: dict, current: dict) -> list[dict]:
    """감시(F3-c)용 — 기준에 없던 것만. 캐릭터마다 없을 수 있는 항목(없어진 것)은 보지 않는다."""
    return [
        {**d, "removed": []} for d in diff_shapes(base, current) if d["added"]
    ]


def category_label(cat: str) -> str:
    if cat in CATEGORY_LABELS:
        return CATEGORY_LABELS[cat]
    if cat.startswith("keys:"):
        return f"{cat[5:]}의 키"
    return cat


def describe(diffs: list[dict], limit: int = 8) -> list[str]:
    """DM·화면용 한국어 줄 — '새 장비 부위: 완갑, 성물' / '없어진 스탯: 제압'."""
    lines = []
    for d in diffs:
        if d.get("added"):
            lines.append(f"새 {d['label']}: {_join(d['added'], limit)}")
        if d.get("removed"):
            lines.append(f"없어진 {d['label']}: {_join(d['removed'], limit)}")
    return lines


def _join(items: list[str], limit: int) -> str:
    if len(items) <= limit:
        return ", ".join(items)
    return ", ".join(items[:limit]) + f" 외 {len(items) - limit}개"
