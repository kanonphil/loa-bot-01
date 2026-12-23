"""bot/api/armory_parser.py 검증 — V11(2부) 구조.

fixtures/armory_v11.json은 업데이트 직후 실제 응답 2건(딜러·서포터)에서 이름·칭호·영지·길드·서버를 가리고
안 쓰는 칸을 뺀 것이다. 2부 이전 응답 모양의 검증은 webapp/tests/test_character_detail_route.py의
옛 캐시 렌더 테스트가 맡는다(옛 응답은 이제 오지 않고, 남아 있는 것은 저장된 캐시뿐이다)."""
import json
import os
from pathlib import Path

for _key in ("DISCORD_TOKEN", "ADMIN_API_KEY", "WEBAPP_API_KEY"):  # 임베드 모듈이 config를 불러온다
    os.environ.setdefault(_key, f"test-{_key}")

from bot.api import armory_parser as parser  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
RAW = json.loads((ROOT / "tests/fixtures/armory_v11.json").read_text(encoding="utf-8"))
DEALER, SUPPORT = RAW["dealer"], RAW["support"]


def test_strip_html_converts_br_to_newline_and_removes_tags():
    raw = "<font color='#fff'>힘 +100</font><br>민첩 +50<BR>지능 +30"
    assert parser.strip_html(raw) == "힘 +100\n민첩 +50\n지능 +30"


def test_strip_html_handles_none_and_empty():
    assert parser.strip_html(None) == ""
    assert parser.strip_html("") == ""


def test_parse_tooltip_json_handles_invalid_json():
    assert parser.parse_tooltip_json("not json") == {}
    assert parser.parse_tooltip_json(None) == {}


def test_parse_tooltip_json_parses_valid_payload():
    raw = json.dumps({"Element_000": {"type": "NameTagBox", "value": "테스트"}})
    assert parser.parse_tooltip_json(raw) == {"Element_000": {"type": "NameTagBox", "value": "테스트"}}


CORE_TOOLTIP = json.dumps(
    {
        "Element_004": {
            "type": "ItemPartBox",
            "value": {"Element_000": "<FONT COLOR='#A9D0F5'>코어 타입</FONT>", "Element_001": "질서 - 해"},
        },
        "Element_005": {
            "type": "ItemPartBox",
            "value": {
                "Element_000": "<FONT COLOR='#A9D0F5'>코어 공급 의지력</FONT>",
                "Element_001": "<FONT COLOR='#B7FB00'>15</FONT> 포인트",
            },
        },
        "Element_006": {
            "type": "ItemPartBox",
            "value": {
                "Element_000": "<FONT COLOR='#A9D0F5'>코어 옵션</FONT>",
                "Element_001": "[10P] 아군 공격력 강화 효과 +1.3%<br>[18P] 아군 공격력 강화 효과 +0.15%",
            },
        },
    }
)

ARK_GRID = {
    "Slots": [
        {
            "Index": 0,
            "Icon": "https://example.com/core-sun.png",
            "Name": "질서의 해 코어 : 빛이 생명을 새긴다",
            "Point": 18,
            "Grade": "유물",
            "Tooltip": CORE_TOOLTIP,
            # 코어에 장착된 젬 원본 데이터(Gems)는 파서가 더 이상 읽지 않는다 —
            # 개별 젬 세부 정보는 너무 장황해서 종합 스탯(Effects)만 보여주기로 했다.
            "Gems": [{"Index": 0, "Icon": "https://example.com/gem-order.png", "IsActive": True, "Grade": "전설"}],
        }
    ],
    "Effects": [
        {"Name": "공격력", "Level": 29, "Tooltip": "공격력 <font color='#ffd200'>+1.06%</font>"},
        {"Name": "낙인력", "Level": 44, "Tooltip": "낙인력 <font color='#ffd200'>+7.33%</font>"},
    ],
}


def test_parse_ark_grid_extracts_core_type_point_and_options():
    result = parser.parse_ark_grid(ARK_GRID)
    core = result["cores"][0]
    assert core["system"] == "질서"
    assert core["core_name"] == "해"
    assert core["point"] == 18
    assert core["grade"] == "유물"
    assert core["willpower"] == "15 포인트"
    assert core["flavor"] == "빛이 생명을 새긴다"
    assert core["option_lines"] == [
        "[10P] 아군 공격력 강화 효과 +1.3%",
        "[18P] 아군 공격력 강화 효과 +0.15%",
    ]
    # "[NP] 설명"을 (포인트, 설명)으로 분리 — 달성 여부 강조 표시에 쓴다
    assert core["options"] == [
        {"point": 10, "text": "아군 공격력 강화 효과 +1.3%", "sub_lines": []},
        {"point": 18, "text": "아군 공격력 강화 효과 +0.15%", "sub_lines": []},
    ]


def test_parse_ark_grid_attaches_fate_description_to_preceding_option():
    """"[NP]"로 시작하지 않는 줄("'운명: ...' : ..." 부연 설명)은 별개 옵션이 아니라
    바로 위 [14P]/[17P] 옵션에 종속된 설명으로 붙어야 한다."""
    tooltip = json.dumps(
        {
            "Element_006": {
                "type": "ItemPartBox",
                "value": {
                    "Element_000": "<FONT COLOR='#A9D0F5'>코어 옵션</FONT>",
                    "Element_001": (
                        "[10P] 아군 공격력 강화 효과가 1.3% 증가한다.<br>"
                        "[14P] '운명' 발동 시 60.0초 동안 '운명: 빛이 생명을 새긴다' 효과를 획득한다.<br>"
                        "'운명: 빛이 생명을 새긴다' : 적에게 주는 무력화 피해가 5.0% 증가한다.<br>"
                        "[17P] '운명' 발동 시 60.0초 동안 '운명: 증명된 빛' 효과를 획득한다.<br>"
                        "'운명: 증명된 빛' : 신의 증명의 아군 피해량 강화 효과가 27.0% 증가한다."
                    ),
                },
            }
        }
    )
    ark_grid = {"Slots": [{"Name": "질서의 해 코어 : 빛", "Point": 18, "Tooltip": tooltip}], "Effects": []}
    options = parser.parse_ark_grid(ark_grid)["cores"][0]["options"]
    assert [o["point"] for o in options] == [10, 14, 17]
    assert options[1]["sub_lines"] == ["'운명: 빛이 생명을 새긴다' : 적에게 주는 무력화 피해가 5.0% 증가한다."]
    assert options[2]["sub_lines"] == ["'운명: 증명된 빛' : 신의 증명의 아군 피해량 강화 효과가 27.0% 증가한다."]


def test_parse_ark_grid_does_not_include_per_core_gem_details():
    """코어에 장착된 젬의 세부 정보(아이콘/효과 텍스트)는 너무 장황해서 보여주지 않기로 했다."""
    result = parser.parse_ark_grid(ARK_GRID)
    assert "gems" not in result["cores"][0]


def test_parse_ark_grid_extracts_aggregate_stat_effects():
    result = parser.parse_ark_grid(ARK_GRID)
    assert result["effects"] == [
        {"name": "공격력", "level": 29, "text": "공격력 +1.06%", "value_text": "+1.06%"},
        {"name": "낙인력", "level": 44, "text": "낙인력 +7.33%", "value_text": "+7.33%"},
    ]


def test_parse_ark_grid_effect_value_text_when_name_differs_from_tooltip():
    """이름("아군 피해 강화")과 본문("아군 피해량 강화 효과 +1.99%")의 표현이 달라
    이름 제거 방식으로는 본문이 통째로 남아 중복돼 보였다 — 수치만 뽑은 value_text 제공."""
    ark_grid = {
        "Slots": [],
        "Effects": [{"Name": "아군 피해 강화", "Level": 38, "Tooltip": "아군 피해량 강화 효과 <font>+1.99%</font>"}],
    }
    result = parser.parse_ark_grid(ark_grid)
    assert result["effects"][0]["value_text"] == "+1.99%"


def test_parse_ark_grid_handles_none():
    result = parser.parse_ark_grid(None)
    assert result == {"cores": [], "effects": []}


def test_format_combat_power_strips_commas_before_parsing():
    """회귀 테스트: 로스트아크 오픈API는 CombatPower를 쉼표 섞인 문자열로 내려준다
    (예: "4,368.47" — 실측 확인된 실제 게임 내 전투력과 동일한 값). 이 쉼표 때문에
    그냥 float() 파싱하면 실패해서 대부분의 캐릭터가 전투력 랭킹에서 빠지던 버그가
    있었다. 쉼표를 제거해 파싱하되, 소수점 2자리는 의미 있는 정보라 버리지 않고
    다시 천단위 콤마를 붙여야 한다."""
    assert parser._format_combat_power("4,368.47") == "4,368.47"
    assert parser._format_combat_power("123456789") == "123,456,789.00"


def test_format_combat_power_handles_none_and_non_numeric():
    assert parser._format_combat_power(None) is None
    assert parser._format_combat_power("모름") is None


STATS_SAMPLE = [
    {
        "Type": "신속",
        "Value": "1804",
        "Tooltip": [
            "<textformat indent='-21' leftMargin='10'><font> </font> 공격 속도가 <font color='#99ff99'>30.99%</font> 증가합니다.</textformat>",
            "<textformat indent='-21' leftMargin='10'><font> </font> 이동 속도가 <font color='#99ff99'>30.99%</font> 증가합니다.</textformat>",
            "<textformat indent='-21' leftMargin='10'><font> </font> 스킬 재사용 대기시간이 <font color='#99ff99'>38.73%</font> 감소합니다.</textformat>",
            "<textformat indent='-21' leftMargin='10'><font> </font> 물약 및 원정대 레벨 보상 효과로 <font color='#99ff99'>32</font>만큼 영구적으로 증가되었습니다.</textformat>",
            "<textformat indent='-21' leftMargin='10'><font> </font> 카드 도감 누적 효과가 반영된 값으로 전투정보실에서는 별도 수치를 표기하지 않습니다.</textformat>",
        ],
    }
]


def test_parse_stat_effects_extracts_percent_lines_only():
    result = parser.parse_stat_effects(STATS_SAMPLE)
    texts = [r["text"] for r in result]
    assert texts == ["공격 속도 +30.99%", "이동 속도 +30.99%", "스킬 재사용 대기시간 -38.73%"]
    assert all(r["stat"] == "신속" for r in result)


def test_parse_stat_effects_ignores_boilerplate_lines_without_percent():
    """"32만큼 영구적으로 증가" 같은 보상 안내 문구는 %가 없어서 자동으로 제외돼야 한다."""
    result = parser.parse_stat_effects(STATS_SAMPLE)
    assert not any("32" in r["text"] for r in result)
    assert not any("카드 도감" in r["text"] for r in result)


def test_parse_stat_effects_handles_none():
    assert parser.parse_stat_effects(None) == []


def test_find_item_part_matches_by_header_substring_and_skips_null():
    tooltip = {
        "Element_000": None,
        "Element_001": {"type": "ItemPartBox", "value": {"Element_000": None, "Element_001": "x"}},
        "Element_002": {"type": "ItemPartBox", "value": {"Element_000": "<b>코어 타입</b>", "Element_001": "질서 - 해"}},
    }
    assert parser.find_item_part(tooltip, "코어 타입") == "질서 - 해"
    assert parser.find_item_part(tooltip, "없는 제목") is None


# ── 디스코드 /대시보드 임베드 ────────────────────────────

def test_dashboard_embed_shows_v11_growth_engravings_and_gems():
    from bot.ui.embeds import _clip_lines, character_embed

    fields = {f.name: f.value for f in character_embed(SUPPORT).fields}
    assert "기량 432" in fields["전투 특성"]
    assert "무기 25" in fields["장비 성장"] and "성물 2" in fields["장비 성장"]
    assert "`각성 Lv.4 · 슬롯 7단계`" in fields["🔮 전투 각인"]
    assert len(fields["💎 보석"].split("\n")) == 11
    assert "Lv.10 광휘의 보석 · 피해 (음양 스킬)" in fields["💎 보석"]
    clipped = _clip_lines(["가" * 100] * 20)
    assert len(clipped) <= 1024 and clipped.endswith("외 10개")


# ── 장비 17칸 ───────────────────────────────────────────

def _pieces(raw):
    detail = parser.parse_armory_detail(raw)
    return detail["equipment"] + detail["accessories"] + detail["extra_equipment"]


def _one(raw, item_type):
    return next(p for p in _pieces(raw) if p["type"] == item_type)


def test_every_equipment_slot_matches_the_raw_response():
    for raw in (DEALER, SUPPORT):
        pieces = _pieces(raw)
        assert len(pieces) == len(raw["ArmoryEquipment"]) == 17
        assert not any(p.get("is_new") for p in pieces)
        assert [p["group"] for p in pieces].count("재련") == 8
        assert [p["group"] for p in pieces].count("마력 주입") == 8
        expected = sorted((e["Type"], max(e["EnhanceLevel"], e["EnchantLevel"])) for e in raw["ArmoryEquipment"])
        assert sorted((p["type"], p["slot"]["level"]) for p in pieces) == expected


def test_enhanced_slot_splits_slot_growth_from_item():
    weapon = _one(SUPPORT, "무기")
    assert weapon["slot"] == {"level": 25, "effects": ["공격 증폭력 +2679"], "phase_effect": None, "magic_effects": []}
    item = weapon["item"]
    assert (item["name"], item["grade"], item["item_level"], item["item_tier"]) == ("운명의 붓", "고대", 1815, 4)
    assert item["polish_level"] == 3
    assert item["polish_effects"] == ["기본 공격력 +600"] * 3
    assert item["base_effects"] == ["무기 공격력 +141933"]


def test_infused_slot_reads_phase_and_magic_effects_from_doubled_header():
    """표제가 "[마력 주입] 위상 5단계<br>위상 기본 효과"로 겹쳐 온다 — '위상 기본 효과'가 '기본 효과'로 새면 안 된다."""
    necklace = _one(SUPPORT, "목걸이")
    assert necklace["slot"]["level"] == 5
    assert necklace["slot"]["phase_effect"] == "기본 공격력 +0.31%"
    assert [m["text"] for m in necklace["slot"]["magic_effects"]] == [
        "스킬 위력 지원 +0.27%", "스킬 위력 지원 +0.08%", "스킬 피해 지원 +0.04%",
    ]
    assert necklace["item"]["polish_level"] == 3
    assert necklace["item"]["polish_effects"] == []  # 유물 장비는 연마해도 효과가 없다
    assert len(necklace["item"]["base_effects"]) == 4


def test_magic_effect_tier_is_only_set_for_the_confirmed_color():
    effects = _one(DEALER, "목걸이")["slot"]["magic_effects"]
    assert [(m["tier"], m["color"]) for m in effects] == [(None, "#CE43FC"), ("중급", "#00B5FF"), (None, "#91FE02")]


def test_inactive_main_stats_are_dropped():
    """다른 직업의 주 스탯은 회색(#686660)으로 같이 온다."""
    assert _one(DEALER, "투구")["item"]["base_effects"] == ["물리 방어력 +6444", "마법 방어력 +6823", "민첩 +137335", "체력 +17246"]


def test_unenhanced_slot_and_orb():
    assert _one(DEALER, "허리띠")["slot"]["level"] == 0
    orb = _one(DEALER, "보주")
    assert orb["group"] == "보주"
    assert orb["item"]["item_level"] is None
    assert orb["item"]["base_effects"][0] == "[천둥채움]"


def test_tooltip_with_null_elements_does_not_break():
    tooltip = json.dumps({
        "Element_000": None,
        "Element_001": {"type": "ItemTitle", "value": None},
        "Element_002": {"type": "ItemPartBox", "value": None},
        "Element_003": {"type": "ItemPartBox", "value": {"Element_000": None, "Element_001": None}},
    })
    piece = parser.parse_gear_item({"Type": "무기", "Name": None, "Tooltip": tooltip})
    assert piece["slot"]["level"] == 0 and piece["item"]["base_effects"] == []


def test_equipment_parsers_handle_none():
    assert parser.parse_weapon_armor(None) == parser.parse_accessories(None) == parser.parse_extra_equipment(None) == []


# ── 스킬 · 보석 ──────────────────────────────────────────

def test_gems_come_from_skills_and_counts_match():
    for raw, damage, cooldown in ((DEALER, 5, 6), (SUPPORT, 3, 8)):
        expected = sum(bool(s.get(k)) for s in raw["ArmorySkills"] for k in ("DamageGem", "HasteGem"))
        detail = parser.parse_armory_detail(raw)
        assert len(detail["gems"]) == expected == 11
        assert len(detail["gem_summary"]["damage"]) == damage
        assert len(detail["gem_summary"]["cooldown"]) == cooldown


def test_gem_shows_only_the_effects_of_its_slot():
    """툴팁에는 피해·가속 양쪽 효과가 다 오고, 적용되지 않는 쪽은 회색(#787878)이다."""
    gems = parser.parse_gems(DEALER["ArmorySkills"])
    damage = next(g for g in gems if g["level"] == 11)
    assert (damage["name"], damage["kind"], damage["skill_name"]) == ("성휘의 보석", "피해", "샷건의 지배자")
    assert damage["effect_lines"] == ["피해량 48% 증가", "무력화 10% 증가", "기본 공격력 1.4% 증가"]
    haste = next(g for g in gems if g["kind"] == "쿨감")
    assert haste["effect_lines"] == ["재사용 대기시간 24% 감소", "스킬 시전 속도 10% 증가", "기본 공격력 1.2% 증가"]


def test_summarize_gems_totals_base_attack_once_per_gem():
    assert parser.parse_armory_detail(DEALER)["gem_summary"]["base_attack_total"] == "13.40%"  # 1.2 x 10 + 1.4
    assert parser.summarize_gems([])["base_attack_total"] is None


def test_skills_keep_used_ones_with_sorted_tripods_and_gem_badges():
    skills = {s["name"]: s for s in parser.parse_armory_detail(DEALER)["skills"]}
    assert len(skills) == 12
    assert "메테오 스트림" not in skills  # 트라이포드도 보석도 없는 스킬
    judgement = skills["심판의 날"]
    assert [t["tier"] for t in judgement["tripods"]] == [0, 1, 2]
    assert [(g["level"], g["kind"]) for g in judgement["gems"]] == [(10, "피해"), (10, "쿨감")]
    assert "rune" not in judgement


def test_skill_with_gem_but_no_tripod_is_kept():
    skills = {s["name"]: s for s in parser.parse_armory_detail(SUPPORT)["skills"]}
    assert skills["음양 스킬"]["tripods"] == [] and len(skills["음양 스킬"]["gems"]) == 1


# ── 각인 · 아크 패시브 · 전투 특성 ────────────────────────

def test_engravings_have_grade_level_and_slot_upgrade():
    engravings = parser.parse_engravings(DEALER["ArmoryEngraving"])
    assert [(e["name"], e["grade"], e["level"], e["enhance_level"]) for e in engravings] == [
        ("원한", "유물", 4, 7), ("기습의 대가", "유물", 4, 7), ("돌격대장", "유물", 3, 0),
        ("질량 증가", "유물", 4, 0), ("아드레날린", "유물", 4, 0),
    ]
    assert "26.25%" in engravings[0]["description"] and "<" not in engravings[0]["description"]
    assert parser.parse_engravings(None) == []


def test_ark_passive_styles_and_stat_points():
    ark = parser.parse_ark_passive(SUPPORT["ArkPassive"])
    assert ark["title"] == "만개"
    assert len(ark["styles"]) == 6 and all(s["learned"] for s in ark["styles"])
    assert "조화의 구슬" in ark["styles"][0]["description"] and "|" not in ark["styles"][0]["description"]
    assert [(s["name"], s["point"]) for s in ark["stats"]] == [("치명", 0), ("특화", 12), ("신속", 16), ("기량", 4)]
    assert parser.parse_ark_passive(None) == {"title": None, "icon": None, "styles": [], "stats": []}


def test_profile_stats_include_proficiency_and_drop_removed_ones():
    stats = parser.parse_profile_stats(SUPPORT["ArmoryProfile"]["Stats"] + [{"Type": "제압", "Value": "1"}])
    assert stats["attack_power"] == "894,616" and stats["max_hp"] == "643,795"
    assert [s["type"] for s in stats["combat"]] == ["치명", "특화", "신속", "기량"]
    assert stats["combat"][3]["value"] == "432"
    assert parser.parse_profile_stats(None) == {"attack_power": None, "max_hp": None, "combat": []}


# ── 효과 영수증 ──────────────────────────────────────────

def _receipt(raw):
    return [e["text"] for e in parser.parse_armory_detail(raw)["aggregate_effects"]]


def test_receipt_sums_each_source_once():
    dealer = _receipt(DEALER)
    assert "공격 증폭력 +4,447" in dealer  # 무기·완갑 1211 x 2 + 방어구 405 x 5
    assert "스킬 피해 +4.70%" in dealer  # 장신구 (0.37+0.14+0.11) x 5 + 인장 1.60
    assert "적에게 주는 피해 +33.61%" in dealer  # 기습 12.35 + 질량 19.00 + 기량 2.26
    assert "공격 속도 +21.55%" in dealer  # 신속 31.55 - 질량 '공격속도' 10.00
    support = _receipt(SUPPORT)
    assert "기본 공격력 +8,160" in support  # 연마 600 x 12 + 허리띠 200 x 3 + 팔찌 360
    assert "기본 공격력 +1.16%" in support  # 위상 0.31 x 3 + 0.23


def test_receipt_skips_values_already_inside_other_numbers():
    for raw in (DEALER, SUPPORT):
        names = [e["name"] for e in parser.parse_armory_detail(raw)["aggregate_effects"]]
        assert "무기 공격력" not in names and "체력" not in names  # 공격력·최대 생명력에 이미 포함
        assert not any("최대 생명력" in n for n in names)  # 생명 활성력을 환산한 값
        assert all(len(n) <= 20 for n in names)


def test_parse_aggregate_effects_handles_all_none():
    assert parser.parse_aggregate_effects(None, None, None) == []


# ── 전체 ────────────────────────────────────────────────

def test_detail_has_schema_and_no_removed_sections():
    detail = parser.parse_armory_detail(DEALER)
    assert detail["schema"] == 11
    assert "cards" not in detail
    assert detail["failed_sections"] == [] and detail["unknown_equipment_types"] == []
    assert detail["character_class"] == "데빌헌터"
    assert (detail["using_skill_point"], detail["total_skill_point"]) == (480, 483)
    assert len(detail["ark_grid"]["cores"]) == 6


def test_web_render_fixture_is_the_current_parser_output():
    """웹 렌더 테스트는 봇 코드를 불러오지 않고 저장된 결과를 쓴다 — 파서를 바꾸면 이 파일도 다시 만들어야 한다
    ({키: parse_armory_detail(raw)}를 json.dumps(ensure_ascii=False, indent=1)로 저장)."""
    saved = json.loads((ROOT / "webapp/tests/fixtures/armory_v11_detail.json").read_text(encoding="utf-8"))
    assert saved == {key: parser.parse_armory_detail(raw) for key, raw in RAW.items()}
