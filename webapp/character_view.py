"""캐릭터 상세의 스킬·아크 그리드·보석 탭 — 2부 데이터를 표로 보기 좋게 묶는다(화면은 _char_tabs.html)."""
from __future__ import annotations

import re

MAIN_SKILL_LEVEL = 10
CORE_ORDER = {"해": 0, "달": 1, "별": 2}

# 보석 효과 줄 → 표의 열. 여기 없는 효과는 버리지 않고 그 스킬 줄 아래에 원문으로 보여준다.
GEM_COLUMNS = (
    ("damage", re.compile(r"^피해량 ([\d.]+%) 증가")),
    ("stagger", re.compile(r"^무력화 ([\d.]+%) 증가")),
    ("cooldown", re.compile(r"^재사용 대기시간 ([\d.]+%) 감소")),
    ("cast", re.compile(r"^스킬 시전 속도 ([\d.]+%) 증가")),
    ("support", re.compile(r"^지원 효과 ([\d.]+%) 증가")),
    ("attack", re.compile(r"^기본 공격력 ([\d.]+%) 증가")),
)


def split_skills(skills: list[dict]) -> dict:
    """주력(보석을 꼈거나 레벨 10 이상, 레벨 높은 순) / 보조. 트라이포드는 세 칸으로 맞춘다."""
    main, sub = [], []
    for s in skills or []:
        tripods = [None, None, None]
        for i, t in enumerate(s.get("tripods") or []):
            tier = t.get("tier") if isinstance(t.get("tier"), int) else i
            if 0 <= tier < 3:
                tripods[tier] = t
        gems = {g.get("kind"): g.get("level") for g in s.get("gems") or []}
        row = {**s, "tripod_cells": tripods, "gem_damage": gems.get("피해"), "gem_cooldown": gems.get("쿨감")}
        is_main = bool(gems) or (s.get("level") or 0) >= MAIN_SKILL_LEVEL
        (main if is_main else sub).append(row)
    main.sort(key=lambda s: -(s.get("level") or 0))
    sub.sort(key=lambda s: -(s.get("level") or 0))
    return {"main": main, "sub": sub}


def core_groups(cores: list[dict]) -> list[dict]:
    """질서·혼돈별로 묶고 해·달·별 순서로. 달성한 단계와 바로 다음 단계만 골라 둔다."""
    groups: dict[str, list[dict]] = {}
    for c in cores or []:
        point = c.get("point") or 0
        options = c.get("options") or []
        reached = [o for o in options if o.get("point") is None or o["point"] <= point]
        ahead = [o for o in options if o.get("point") is not None and o["point"] > point]
        groups.setdefault(c.get("system") or "기타", []).append({
            **c,
            "reached": reached,
            "next": ahead[0] if ahead else None,
            "steps": [{"point": o["point"], "on": o["point"] <= point} for o in options if o.get("point") is not None],
            "notes": [line for o in reached for line in o.get("sub_lines") or []],
        })
    for items in groups.values():
        items.sort(key=lambda c: CORE_ORDER.get(c.get("core_name"), 9))
    return [{"system": k, "cores": v} for k, v in groups.items()]


def gem_table(gems: list[dict]) -> dict:
    """같은 스킬의 피해·쿨감 보석을 한 줄로. 스킬이 없는 보석은 loose로 따로."""
    rows: dict[str, dict] = {}
    loose = []
    for g in gems or []:
        skill = g.get("skill_name")
        side = {"피해": "dmg", "쿨감": "cd"}.get(g.get("kind"))
        if not skill or not side or (rows.get(skill) or {}).get(side):
            loose.append(g)
            continue
        cells, extra, attack = {}, [], None
        for line in g.get("effect_lines") or ([g["effect"]] if g.get("effect") else []):
            for key, pattern in GEM_COLUMNS:
                m = pattern.match(line)
                if m:
                    if key == "attack":
                        attack = float(m.group(1)[:-1])
                    else:
                        cells[key] = m.group(1)
                    break
            else:
                extra.append(line)
        row = rows.setdefault(skill, {"skill": skill, "icon": g.get("skill_icon"), "dmg": None, "cd": None, "attack": None, "extra": []})
        row[side] = {"level": g.get("level"), "name": g.get("name"), "grade": g.get("grade"), "gem_icon": g.get("icon"), **cells}
        row["extra"] += extra
        if attack is not None:
            row["attack"] = round((row["attack"] or 0) + attack, 2)
    out = sorted(rows.values(), key=lambda r: (r["dmg"] is None, r["cd"] is None))
    return {
        "rows": out,
        "loose": loose,
        "has_support": any((r["dmg"] or {}).get("support") for r in out),
        "damage_count": sum(1 for r in out if r["dmg"]),
        "cooldown_count": sum(1 for r in out if r["cd"]),
    }


def build_tabs(detail: dict) -> dict:
    return {
        "skills": split_skills(detail.get("skills") or []),
        "cores": core_groups((detail.get("ark_grid") or {}).get("cores") or []),
        "gems": gem_table(detail.get("gems") or []),
    }
