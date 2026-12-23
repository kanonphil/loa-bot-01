"""로스트아크 오픈API V11(2부 개편)의 아머리 원본 응답을 웹·디스코드에 보여줄 수 있는 구조로 변환한다.

원본 API의 Tooltip 필드는 HTML 태그가 섞인 문자열이거나, 그 문자열이 다시
JSON으로 인코딩된 형태(Element_000, Element_001 ... 형식)라 그대로 쓸 수 없다.
이 모듈은 순수 함수만 모아뒀다 — 네트워크 호출은 bot/services/armory.py에서 한다.

결과에는 응답 판 번호(schema=ARMORY_SCHEMA)를 넣는다. 판 번호가 없는 캐시는 2부 이전에 저장된
것이라, 화면은 옛 구역을 그대로 그리고 안내를 띄운다(webapp/templates/character_detail.html).
"""
import json
import re

ARMORY_SCHEMA = 11

_HTML_TAG_RE = re.compile(r"<[^>]+>")
_GEM_LEVEL_PREFIX_RE = re.compile(r"^\d+레벨\s*")
_STAT_PERCENT_RE = re.compile(r"([^,.\n]+?)(?:이|가)\s*([\d.]+)%\s*(증가|감소)")
_SIMPLE_PERCENT_RE = re.compile(r"^(.+?)\s*([+-][\d.]+)%")
# "최대 마나 +6", "공격 증폭력 +1211" 같은 고정 수치 라인 (%가 붙으면 위 규칙이 먼저 잡는다)
_SIMPLE_FLAT_RE = re.compile(r"^(.+?)\s*\+([\d,]+)$")
# 문장 안의 "+1.99%" / "-6.00%" 같은 수치 토큰
_VALUE_TOKEN_RE = re.compile(r"[+-][\d.,]+%?")
# 아크그리드 코어 옵션의 "[10P] 효과 설명" 형식
_CORE_OPTION_RE = re.compile(r"^\[(\d+)P\]\s*(.*)$")


def strip_html(text: str | None) -> str:
    """HTML 태그를 제거하고 <br>/<BR>은 줄바꿈으로 바꾼 평문을 돌려준다."""
    if not text:
        return ""
    text = re.sub(r"<br\s*/?>", "\n", text, flags=re.IGNORECASE)
    text = _HTML_TAG_RE.sub("", text)
    return text.strip()


def parse_tooltip_json(raw: str | None) -> dict:
    """Tooltip 문자열(JSON 인코딩된 Element_XXX 딕셔너리)을 파싱. 실패하면 빈 dict."""
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
    except (json.JSONDecodeError, TypeError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _iter_item_parts(tooltip: dict):
    """ItemPartBox 구역을 (제목 원본, 본문 원본)으로 하나씩. V11은 Element 값이나 그 안의
    value가 null로 오는 자리가 섞여 있어 전부 건너뛴다."""
    for element in tooltip.values():
        if not isinstance(element, dict) or element.get("type") != "ItemPartBox":
            continue
        value = element.get("value")
        if isinstance(value, dict):
            yield value.get("Element_000") or "", value.get("Element_001") or ""


def find_item_part(tooltip: dict, header_contains: str) -> str | None:
    """제목에 header_contains가 포함된 구역의 본문(평문). 못 찾으면 None."""
    for header, body in _iter_item_parts(tooltip):
        if header_contains in header:
            return strip_html(body)
    return None


def _to_int(raw) -> int | None:
    """10, "10", "Lv.10", "1,750" → 정수. 숫자가 없으면 None."""
    match = re.search(r"\d[\d,]*", str(raw)) if raw is not None else None
    return int(match.group().replace(",", "")) if match else None


# ── 효과 한 줄의 색 ─────────────────────────────────────────────
# API가 수치에 <FONT COLOR='...'>를 입혀서 내려준다. '#'이 빠진 채(COLOR='91fe02') 오기도 한다.
_FONT_COLOR_RE = re.compile(r"<font[^>]*\bcolor=['\"]?#?([0-9a-fA-F]{6})", re.IGNORECASE)
# 마력 효과의 등급은 글자색으로만 온다. 색과 등급 이름의 대응이 확인된 것만 넣는다 — 2부 업데이트
# 공지의 예시 "스킬 피해 +0.14% (중급)"가 실제 응답의 파란 줄과 같다. 나머지 색(FE9600·CE43FC·
# 91FE02·FFFFFF)은 이름을 확인할 자료가 없어 등급은 None으로 두고 색만 그대로 싣는다.
_MAGIC_COLOR_TIER = {"00B5FF": "중급"}
# 줄 전체가 회색이면 지금 적용되지 않는 효과다 — 다른 직업의 주 스탯(686660), 보석이 꽂히지 않은
# 쪽 슬롯의 효과(787878). 넣으면 "피해량 44%"가 가속 보석에도 보이고 합산도 두 배가 된다.
_INACTIVE_COLORS = {"686660", "787878"}


def _line_color(raw_line: str) -> str | None:
    """효과 한 줄(원본 HTML)에 입혀진 첫 색 — "#CE43FC" 꼴. 없으면 None."""
    match = _FONT_COLOR_RE.search(raw_line)
    return f"#{match.group(1).upper()}" if match else None


def _is_inactive_line(raw_line: str) -> bool:
    match = _FONT_COLOR_RE.search(raw_line)
    return bool(match) and match.group(1).upper() in _INACTIVE_COLORS and not strip_html(raw_line[:match.start()])


def _active_raw_lines(raw_body: str) -> list[str]:
    """<br> 기준으로 원본 HTML을 줄 단위로 쪼개고(색이 살아 있어야 한다) 빈 줄·적용 안 되는 줄을 뺀다."""
    return [
        line for line in re.split(r"<br\s*/?>", raw_body, flags=re.IGNORECASE)
        if strip_html(line) and not _is_inactive_line(line)
    ]


# ── 스킬 · 보석 ────────────────────────────────────────────────

# V11부터 보석은 스킬에 붙어서만 온다. 필드가 곧 슬롯이라 이름·문구로 분류를 추정할 필요가 없다.
_GEM_SLOTS = (("DamageGem", "피해", "피해 슬롯"), ("HasteGem", "쿨감", "가속 슬롯"))


def parse_gems(skills: list[dict] | None) -> list[dict]:
    """스킬의 DamageGem(피해)·HasteGem(가속)에서 보석 목록을 만든다. 트라이포드를 하나도 안 찍은
    스킬(예: 도화가의 '음양 스킬')에도 보석이 꽂히므로 스킬 전부를 본다."""
    result = []
    for skill in skills or []:
        for field, kind, slot_header in _GEM_SLOTS:
            gem = skill.get(field)
            if not gem:
                continue
            lines = []
            for header, body in _iter_item_parts(parse_tooltip_json(gem.get("Tooltip"))):
                if slot_header in header or "공용 효과" in header:
                    lines += [strip_html(line) for line in _active_raw_lines(body)]
            result.append(
                {
                    "slot": len(result),
                    # 이름에 이미 "10레벨"이 붙어 있어 level을 따로 보여줄 때 중복되므로 뺀다.
                    "name": _GEM_LEVEL_PREFIX_RE.sub("", strip_html(gem.get("Name"))),
                    "level": _to_int(gem.get("Level")),
                    "grade": gem.get("Grade"),
                    "icon": gem.get("Icon"),
                    "skill_name": skill.get("Name"),
                    "skill_icon": skill.get("Icon"),
                    "effect_lines": lines,
                    "kind": kind,
                }
            )
    return result


_GEM_BASE_ATK_RE = re.compile(r"기본 공격력\s*(?:이|가)?\s*\+?([\d.]+)\s*%")


def summarize_gems(gems: list[dict]) -> dict:
    """보석을 피해/쿨감으로 나누고 기본 공격력 총합을 낸다. 지원 효과는 꽂은 스킬에만 걸리는
    값이라 합치지 않는다(보석마다 effect_lines에 그대로 보인다)."""
    base_atk = sum(
        float(v) for gem in gems for v in _GEM_BASE_ATK_RE.findall("\n".join(gem.get("effect_lines") or []))
    )
    return {
        "damage": [g for g in gems if g["kind"] == "피해"],
        "cooldown": [g for g in gems if g["kind"] == "쿨감"],
        "etc": [],
        "base_attack_total": f"{base_atk:.2f}%" if base_atk else None,
        "support_total": None,
    }


def parse_skills(skills: list[dict] | None) -> list[dict]:
    """쓰고 있는 스킬만 — 트라이포드를 선택했거나 보석을 꽂은 스킬."""
    result = []
    for skill in skills or []:
        selected_tripods = [t for t in (skill.get("Tripods") or []) if t.get("IsSelected")]
        if not selected_tripods and not any(skill.get(field) for field, _, _ in _GEM_SLOTS):
            continue
        result.append(
            {
                "name": skill.get("Name"),
                "icon": skill.get("Icon"),
                "level": skill.get("Level"),
                "tripods": [
                    {"tier": t.get("Tier"), "name": t.get("Name"), "icon": t.get("Icon")}
                    for t in sorted(selected_tripods, key=lambda t: t.get("Tier", 0))
                ],
            }
        )
    return result


# ── 아크 패시브 ────────────────────────────────────────────────

def _tooltip_text(raw: str | None) -> str:
    """스타일·특성 툴팁의 설명(MultiTextBox) 평문. 칸 구분용 '|'는 지운다."""
    for element in parse_tooltip_json(raw).values():
        if isinstance(element, dict) and element.get("type") == "MultiTextBox":
            return strip_html(str(element.get("value") or "").replace("|", ""))
    return ""


def parse_ark_passive(ark_passive: dict | None) -> dict:
    """전투 스타일 이름 + 습득한 패시브(Styles) + 전투 특성 포인트(Stats)."""
    ark_passive = ark_passive or {}
    return {
        "title": ark_passive.get("Title"),
        "icon": ark_passive.get("Icon"),
        "styles": [
            {
                "name": s.get("Name"),
                "icon": s.get("Icon"),
                "learned": bool(s.get("IsLearned")),
                "description": _tooltip_text(s.get("Tooltip")),
            }
            for s in ark_passive.get("Styles") or []
        ],
        # Stats 쪽만 필드 이름이 ToolTip이다(대문자 T 둘).
        "stats": [
            {"name": s.get("Name"), "icon": s.get("Icon"), "point": s.get("Point") or 0}
            for s in ark_passive.get("Stats") or []
        ],
    }


# ── 장비 17칸 ─────────────────────────────────────────────────

# 화면·정렬 순서이자 "아는 부위" 목록. detail의 세 구역(equipment/accessories/extra_equipment)은
# 이전 판과 이름을 맞춰 구역별 안전장치를 그대로 쓴다.
_EQUIPMENT_TYPES = ("무기", "완갑", "투구", "견갑", "상의", "하의", "장갑", "허리띠")
_ACCESSORY_TYPES = ("목걸이", "귀걸이", "반지")
_EXTRA_TYPES = ("성물", "인장", "팔찌", "보주")
# 일부러 화면에서 빼던 장비(전투와 무관). V11 응답에는 없지만 다시 오더라도 '새 부위'로 알리지 않는다.
_IGNORED_EQUIP_TYPES = {"나침반", "부적", "문장"}
_ITEM_LEVEL_RE = re.compile(r"아이템 레벨\s*([\d,]+)")
_ITEM_TIER_RE = re.compile(r"티어\s*(\d+)")
# "[연마] 3단계" — 연마 단계는 API 필드가 없고 이 표제로만 온다.
_POLISH_HEADER_RE = re.compile(r"^\[연마\]\s*(\d+)단계")


def _item_level(tooltip: dict) -> tuple[int | None, int | None]:
    """(아이템 레벨, 티어) — ItemTitle.leftStr2의 "아이템 레벨 1750 (티어 4)". 보주처럼 없으면 None."""
    for element in tooltip.values():
        if not isinstance(element, dict) or element.get("type") not in ("ItemTitle", "NameTagBox"):
            continue
        value = element.get("value")
        text = strip_html(value.get("leftStr2") if isinstance(value, dict) else str(value or ""))
        level = _ITEM_LEVEL_RE.search(text)
        if level:
            tier = _ITEM_TIER_RE.search(text)
            return _to_int(level.group(1)), int(tier.group(1)) if tier else None
    return None, None


def _slot_group(item_type: str | None) -> str:
    if item_type in _EQUIPMENT_TYPES:
        return "재련"
    if item_type == "보주":
        return "보주"
    if item_type in _ACCESSORY_TYPES or item_type in _EXTRA_TYPES:
        return "마력 주입"
    return "기타"  # 처음 보는 부위


def parse_gear_item(item: dict) -> dict:
    """장비 한 칸을 '슬롯에 남는 것'과 '아이템에 붙은 것'으로 나눈다(2부는 성장이 두 층이다).

    - group: 재련(8칸) / 마력 주입(8칸) / 보주 / 기타(처음 보는 부위)
    - slot: 장비를 바꿔도 남는다. level은 재련 단계(EnhanceLevel) 또는 위상 단계(EnchantLevel),
      effects는 재련 효과, phase_effect는 위상 기본 효과, magic_effects는 저장된 마력 효과
    - item: 장비를 바꾸면 사라진다. 연마 단계는 0이면 연마하지 않은 장비, 연마 효과는 고대부터 붙는다.
      base_effects는 기본 효과(보주는 보주 효과)

    표제가 한 칸에 겹쳐 오는 경우("[마력 주입] 위상 4단계<br>위상 기본 효과")가 있어 마지막 줄로 가른다."""
    tooltip = parse_tooltip_json(item.get("Tooltip"))
    item_level, item_tier = _item_level(tooltip)
    group = _slot_group(item.get("Type"))
    enhance, enchant = _to_int(item.get("EnhanceLevel")) or 0, _to_int(item.get("EnchantLevel")) or 0
    slot = {
        "level": {"재련": enhance, "마력 주입": enchant}.get(group, enhance or enchant),
        "effects": [],
        "phase_effect": None,
        "magic_effects": [],
    }
    gear = {
        "name": strip_html(item.get("Name")),
        "icon": item.get("Icon"),
        "grade": item.get("Grade"),
        "item_level": item_level,
        "item_tier": item_tier,
        "polish_level": 0,
        "polish_effects": [],
        "base_effects": [],
    }
    for raw_header, raw_body in _iter_item_parts(tooltip):
        title = strip_html(raw_header).split("\n")[-1].strip()
        raw_lines = _active_raw_lines(raw_body)
        lines = [strip_html(line) for line in raw_lines]
        polish = _POLISH_HEADER_RE.match(title)
        if polish:
            gear["polish_level"] = int(polish.group(1))
            gear["polish_effects"] = lines
        elif title.startswith("[재련]"):
            slot["effects"] = lines
        elif title == "위상 기본 효과":
            slot["phase_effect"] = "\n".join(lines) or None
        elif title == "마력 주입 효과":
            for raw_line, text in zip(raw_lines, lines):
                color = _line_color(raw_line)
                tier = _MAGIC_COLOR_TIER.get(color[1:]) if color else None
                slot["magic_effects"].append({"text": text, "tier": tier, "color": color})
        elif "효과" in title:  # 기본 효과, 보주 효과, 처음 보는 부위의 효과. 획득처 안내 등은 버린다
            gear["base_effects"] += lines
    return {"type": item.get("Type"), "group": group, "slot": slot, "item": gear}


def _parse_slots(equipment: list[dict] | None, types: tuple[str, ...]) -> list[dict]:
    items = [parse_gear_item(i) for i in equipment or [] if i.get("Type") in types]
    return sorted(items, key=lambda x: types.index(x["type"]))  # 안정 정렬 — 같은 부위 2개는 API 순서 유지


def parse_weapon_armor(equipment: list[dict] | None) -> list[dict]:
    """무기·완갑 + 방어구 6칸 — 재련하는 8칸."""
    return _parse_slots(equipment, _EQUIPMENT_TYPES)


def parse_accessories(equipment: list[dict] | None) -> list[dict]:
    """목걸이·귀걸이 2·반지 2."""
    return _parse_slots(equipment, _ACCESSORY_TYPES)


def unknown_equipment_types(equipment: list[dict] | None) -> list[str]:
    """처음 보는 장비 부위 이름 목록. 화면은 '새 부위'로 보여주고, 변경 감지(F3-c)가 그대로 기록한다."""
    known = {*_EQUIPMENT_TYPES, *_ACCESSORY_TYPES, *_EXTRA_TYPES, *_IGNORED_EQUIP_TYPES}
    seen: list[str] = []
    for item in equipment or []:
        t = item.get("Type") if isinstance(item, dict) else None
        if t and t not in known and t not in seen:
            seen.append(t)
    return seen


def parse_extra_equipment(equipment: list[dict] | None) -> list[dict]:
    """보구(성물·인장)·팔찌·보주. 처음 보는 부위도 버리지 않고 is_new=True로 뒤에 붙인다."""
    new_types = tuple(unknown_equipment_types(equipment))
    result = _parse_slots(equipment, _EXTRA_TYPES + new_types)
    for entry in result:
        if entry["type"] in new_types:
            entry["is_new"] = True
    return result


# ── 전투 특성 ─────────────────────────────────────────────────

_COMBAT_STAT_ORDER = ["치명", "특화", "신속", "기량"]


def _format_int(raw) -> str | None:
    if raw is None:
        return None
    try:
        return f"{int(float(raw)):,}"
    except (TypeError, ValueError):
        return str(raw)


def parse_profile_stats(stats: list[dict] | None) -> dict:
    """프로필 Stats에서 공격력/최대 생명력과 전투 특성 4종(치명/특화/신속/기량)의 수치를 뽑는다."""
    by_type = {s.get("Type"): s.get("Value") for s in stats or []}
    return {
        "attack_power": _format_int(by_type.get("공격력")),
        "max_hp": _format_int(by_type.get("최대 생명력")),
        "combat": [
            {"type": t, "value": by_type[t]} for t in _COMBAT_STAT_ORDER if by_type.get(t) is not None
        ],
    }


def parse_stat_effects(stats: list[dict] | None) -> list[dict]:
    """전투 특성 툴팁에서 "OOO가 N% 증가/감소합니다" 형태의 실제 효과 문장만 뽑아 정리한다.
    보상/카드도감 안내 문구는 "%" 표기가 없어 자동으로 걸러진다. 공격력·최대 생명력 툴팁의 %는
    장비의 생명 활성력 등이 환산된 값이라(같은 효과를 두 번 세게 된다) 보지 않는다."""
    result = []
    for stat in stats or []:
        if stat.get("Type") not in _COMBAT_STAT_ORDER:
            continue
        for raw_line in stat.get("Tooltip") or []:
            line = strip_html(raw_line)
            match = _STAT_PERCENT_RE.search(line)
            if not match:
                continue
            name, value, direction = match.groups()
            sign = "+" if direction == "증가" else "-"
            result.append({"stat": stat.get("Type"), "text": f"{name.strip()} {sign}{value}%"})
    return result


def parse_engravings(engraving: dict | None) -> list[dict]:
    """각인 — enhance_level은 각인 슬롯 업그레이드 단계(0~7). 설명 문구의 수치에는 이미 반영돼 있다."""
    return [
        {
            "name": e.get("Name"),
            "grade": e.get("Grade"),
            "level": e.get("Level"),
            "enhance_level": e.get("EnhanceLevel") or 0,
            "description": strip_html(e.get("Description")),
        }
        for e in (engraving or {}).get("Effects") or []
    ]


# ── 효과 영수증 ────────────────────────────────────────────────

def _iter_percent_effects(text: str):
    """한 텍스트(문장/여러 줄) 안에서 "OOO가 N% 증가/감소" 또는 "OOO +N.NN%" 형태를
    전부 찾아 (이름, 부호 있는 값) 쌍으로 내보낸다. 여러 절이 붙은 긴 문장(각인 설명 등)에도
    대응하기 위해 첫 매치만 보지 않고 finditer로 전부 훑는다."""
    for match in _STAT_PERCENT_RE.finditer(text):
        name, value, direction = match.groups()
        sign = 1 if direction == "증가" else -1
        yield name.strip(), sign * float(value)
    for line in text.split("\n"):
        match = _SIMPLE_PERCENT_RE.match(line.strip())
        if match:
            name, value = match.groups()
            yield name.strip(), float(value)


# 효과 영수증에 넣기엔 이름이 아닌 문장 조각인 항목을 걸러내는 기준.
# 실제 스탯 이름은 "상태이상 공격 지속시간"(12자) 정도가 최장이라 20자면 충분하다.
_EFFECT_NAME_MAX_LEN = 20
_BRACKET_PREFIX_RE = re.compile(r"^\[[^\]]+\]\s*")
# 각인 설명과 전투 특성 툴팁의 띄어쓰기가 달라 같은 스탯이 두 줄로 갈리는 이름
_EFFECT_ALIASES = {"공격속도": "공격 속도", "이동속도": "이동 속도"}


def _clean_effect_name(name: str) -> str:
    """"[비수] 무기 공격력" 같은 대괄호 태그 접두어를 떼고 띄어쓰기를 맞춘다."""
    name = _BRACKET_PREFIX_RE.sub("", name).strip()
    return _EFFECT_ALIASES.get(name, name)


def _iter_flat_effects(text: str):
    """"최대 마나 +6", "공격 증폭력 +1211" 같은 %가 없는 고정 수치 라인을 (이름, 값)으로 내보낸다."""
    for line in text.split("\n"):
        line = line.strip()
        if "%" in line:
            continue
        match = _SIMPLE_FLAT_RE.match(line)
        if match:
            name, value = match.groups()
            try:
                yield name.strip(), int(value.replace(",", ""))
            except ValueError:
                continue


def parse_aggregate_effects(
    stat_effects: list[dict] | None, engravings: list[dict] | None, gear: list[dict] | None,
) -> list[dict]:
    """전투 특성 + 각인 + 장비 부가 효과(재련·연마·마력 주입)를 이름별로 합산한다("효과 영수증").
    같은 효과를 두 번 세지 않도록 한 출처에서 한 번씩만 읽는다 — 장비 기본 효과(무기 공격력·주 스탯)는
    공격력·최대 생명력에, 전투 특성 포인트는 특성 수치에, 각인 슬롯 단계는 각인 설명에 이미 들어 있어
    뺀다. 보주는 조건부 발동 효과라 뺀다. 조건부 효과까지 반영한 정확한 총합은 아닌 참고용 종합치다.
    반환 항목: name / value_text(우측 정렬용 값) / text(전체 문장)."""
    totals: dict[tuple[str, str], float] = {}  # (이름, "pct"|"flat") → 합계, 등장 순서 유지

    def add_all(text: str) -> None:
        found = [(n, "pct", v) for n, v in _iter_percent_effects(text)]
        found += [(n, "flat", v) for n, v in _iter_flat_effects(text)]
        for raw_name, kind, value in found:
            name = _clean_effect_name(raw_name)
            if name and len(name) <= _EFFECT_NAME_MAX_LEN:  # 넘으면 스탯 이름이 아니라 문장 조각
                totals[(name, kind)] = totals.get((name, kind), 0) + value

    for effect in stat_effects or []:
        add_all(effect.get("text") or "")
    for eng in engravings or []:
        add_all(eng.get("description") or "")
    for piece in gear or []:
        if piece.get("type") == "보주":
            continue
        slot, item = piece.get("slot") or {}, piece.get("item") or {}
        for text in (*(slot.get("effects") or []), slot.get("phase_effect") or "",
                     *(m.get("text") or "" for m in slot.get("magic_effects") or []),
                     *(item.get("polish_effects") or [])):
            add_all(text)

    result = []
    for (name, kind), total in totals.items():
        value_text = f"{total:+.2f}%" if kind == "pct" else f"{int(total):+,}"
        result.append({"name": name, "value_text": value_text, "text": f"{name} {value_text}"})
    return result


# ── 아크 그리드 ────────────────────────────────────────────────

def parse_ark_grid(ark_grid: dict | None) -> dict:
    """아크그리드: 질서/혼돈 해·달·별 코어 6개와, 전체 장착 젬을 합산한
    종합 스탯 효과(Effects)를 정리한다. 코어별 개별 젬 세부 정보는 너무 장황해서
    보여주지 않기로 했다 — 종합 스탯만으로 충분하다."""
    ark_grid = ark_grid or {}

    cores = []
    for slot in ark_grid.get("Slots") or []:
        tooltip = parse_tooltip_json(slot.get("Tooltip"))
        core_type = find_item_part(tooltip, "코어 타입") or ""
        system, _, core_name = core_type.partition(" - ")
        option_text = find_item_part(tooltip, "코어 옵션") or ""
        # Name은 "질서의 해 코어 : 빛이 생명을 새긴다"처럼 시스템/코어명 뒤에
        # 콜론으로 구분된 플레이버 텍스트가 붙어있다 — 부제로 따로 보여준다.
        _, _, flavor = (slot.get("Name") or "").partition(" : ")

        option_lines = [line for line in option_text.split("\n") if line.strip()]
        # "[10P] 효과 설명"을 (달성 포인트, 설명)으로 분리 — 달성 여부 강조 표시에 쓴다.
        # "[NP]"로 시작하지 않는 줄("'운명: ...' : ..." 같은 부연 설명)은 별개 옵션이
        # 아니라 바로 위 옵션에 종속된 설명이므로 sub_lines로 붙인다.
        options = []
        for line in option_lines:
            match = _CORE_OPTION_RE.match(line)
            if match:
                options.append({"point": int(match.group(1)), "text": match.group(2).strip(), "sub_lines": []})
            elif options:
                options[-1]["sub_lines"].append(line)
            else:
                options.append({"point": None, "text": line, "sub_lines": []})

        cores.append(
            {
                "name": slot.get("Name"),
                "flavor": flavor or None,
                "icon": slot.get("Icon"),
                "grade": slot.get("Grade"),
                "point": slot.get("Point"),
                "system": system or None,
                "core_name": core_name or None,
                "willpower": find_item_part(tooltip, "코어 공급 의지력"),
                "option_lines": option_lines,
                "options": options,
            }
        )

    effects = []
    for e in ark_grid.get("Effects") or []:
        text = strip_html(e.get("Tooltip"))
        # 이름("아군 피해 강화")과 본문("아군 피해량 강화 효과 +1.99%")의 표현이 미묘하게
        # 달라 이름 제거 방식으로는 중복이 남는다 — 수치 토큰만 따로 뽑아 value_text로 준다.
        values = _VALUE_TOKEN_RE.findall(text)
        effects.append(
            {
                "name": e.get("Name"),
                "level": e.get("Level"),
                "text": text,
                "value_text": values[-1] if values else None,
            }
        )

    return {"cores": cores, "effects": effects}


def _format_combat_power(raw) -> str | None:
    """전투력은 쉼표 섞인 문자열로 내려오는데(예: "4,368.47"), 콤마 때문에 그냥
    숫자로 파싱하면 실패한다 — lostark.parse_combat_power로 콤마를 제거해 숫자로
    만든 뒤(소수점 2자리 보존) 다시 천단위 콤마를 붙인다."""
    from bot.api.lostark import parse_combat_power

    cp = parse_combat_power(raw)
    return f"{cp:,.2f}" if cp is not None else None


# 구역 이름 → 그 구역이 채우는 detail 키. 한 구역 파싱이 실패하면 이 키들만 이전 캐시 값으로
# 되돌린다(bot/services/armory.py — 같은 판 번호의 캐시일 때만).
ARMORY_SECTIONS: dict[str, tuple[str, ...]] = {
    "equipment": ("equipment",),
    "accessories": ("accessories",),
    "extra_equipment": ("extra_equipment",),
    "engravings": ("engravings",),
    "gems": ("gems", "gem_summary"),
    "skills": ("skills",),
    "ark_passive": ("ark_passive",),
    "ark_grid": ("ark_grid",),
    "profile_stats": ("profile_stats", "stat_effects"),
    "aggregate_effects": ("aggregate_effects",),
}

_SECTION_DEFAULTS = {
    "equipment": list, "accessories": list, "extra_equipment": list, "engravings": list,
    "gems": list, "gem_summary": dict, "skills": list, "ark_passive": dict, "ark_grid": dict,
    "profile_stats": dict, "stat_effects": list, "aggregate_effects": list,
}


def parse_armory_detail(raw: dict) -> dict:
    """아머리 원본 응답(profiles+equipment+combat-skills+engravings+arkpassive+arkgrid 필터) 전체를 정리.

    구역(ARMORY_SECTIONS)마다 따로 감싸서, 한 구역이 예외를 내도 나머지는 정상 값으로 채운다.
    실패한 구역 이름은 failed_sections에 담기고 그 키는 빈 기본값이 된다 — 이전 캐시로
    되돌리는 건 호출하는 쪽(services/armory.py) 몫이다."""
    if not isinstance(raw, dict):
        raise TypeError("armory response is not an object")
    failed: dict[str, str] = {}

    def safe(section: str, fn, *args):
        try:
            return fn(*args)
        except Exception as e:  # 응답 모양이 바뀌었을 때 구역 하나만 포기한다
            failed[section] = f"{type(e).__name__}: {e}"[:200]
            return None

    profile = raw.get("ArmoryProfile") or {}
    if not isinstance(profile, dict):
        profile = {}
    stats = profile.get("Stats")
    raw_equipment = raw.get("ArmoryEquipment")
    raw_skills = raw.get("ArmorySkills")

    equipment = safe("equipment", parse_weapon_armor, raw_equipment) or []
    accessories = safe("accessories", parse_accessories, raw_equipment) or []
    extra_equipment = safe("extra_equipment", parse_extra_equipment, raw_equipment) or []
    engravings = safe("engravings", parse_engravings, raw.get("ArmoryEngraving"))
    stat_effects = safe("profile_stats", parse_stat_effects, stats)
    gems = safe("gems", parse_gems, raw_skills) or []

    # 스킬 줄에 레벨/분류 배지를 달아주기 위한 스킬명 → 보석 매핑
    skills = safe("skills", parse_skills, raw_skills) or []
    for skill in skills:
        skill["gems"] = [
            {"level": g["level"], "kind": g["kind"], "name": g["name"]}
            for g in gems if g["skill_name"] == skill["name"]
        ]

    detail = {
        "schema": ARMORY_SCHEMA,
        "character_name": profile.get("CharacterName"),
        "character_class": profile.get("CharacterClassName"),
        "item_level": profile.get("ItemAvgLevel"),
        "combat_power": _format_combat_power(profile.get("CombatPower")),
        "character_image": profile.get("CharacterImage"),
        "character_level": profile.get("CharacterLevel"),
        "expedition_level": profile.get("ExpeditionLevel"),
        "guild_name": profile.get("GuildName"),
        "guild_member_grade": profile.get("GuildMemberGrade"),
        "honor_point": profile.get("HonorPoint"),
        "town_level": profile.get("TownLevel"),
        "town_name": profile.get("TownName"),
        "server_name": profile.get("ServerName"),
        "using_skill_point": profile.get("UsingSkillPoint"),
        "total_skill_point": profile.get("TotalSkillPoint"),
        "profile_stats": safe("profile_stats", parse_profile_stats, stats),
        "skills": skills,
        "ark_passive": safe("ark_passive", parse_ark_passive, raw.get("ArkPassive")),
        "equipment": equipment,
        "accessories": accessories,
        "extra_equipment": extra_equipment,
        "gems": gems,
        "gem_summary": safe("gems", summarize_gems, gems),
        "ark_grid": safe("ark_grid", parse_ark_grid, raw.get("ArkGrid")),
        "stat_effects": stat_effects,
        "engravings": engravings,
        "aggregate_effects": safe(
            "aggregate_effects", parse_aggregate_effects,
            stat_effects, engravings, equipment + accessories + extra_equipment,
        ),
    }
    for key, default in _SECTION_DEFAULTS.items():
        if detail.get(key) is None:
            detail[key] = default()
    detail["unknown_equipment_types"] = safe("extra_equipment", unknown_equipment_types, raw_equipment) or []
    detail["failed_sections"] = sorted(failed)
    detail["failed_reasons"] = failed
    return detail
