"""F1 · 2부 개편 대비 파싱 안전장치.

- 처음 보는 장비 부위는 버리지 않고 '기타 장비'로 남는다.
- 한 구역 파싱이 실패하면 그 구역만 이전 캐시 값으로 되돌리고 stale_sections에 적는다.
- 응답 전체가 이상하면 동기화는 에러로 끝나고 캐시는 그대로다.
- 판 번호(schema)가 다른 옛 캐시와는 섞지 않고, null 응답은 캐시를 건드리지 않는다.
"""
import asyncio
import copy
import json
import os

os.environ.setdefault("DISCORD_TOKEN", "test-token")
os.environ.setdefault("ADMIN_API_KEY", "test-admin-key")
os.environ.setdefault("WEBAPP_API_KEY", "test-webapp-key")

import pytest

import bot.api.armory_parser as parser
import bot.database.manager as db
import bot.services.armory as armory_service
import bot.services.expedition as expedition_service
from bot.database import schema_part2

SIBLINGS = [{"CharacterName": "발키리", "CharacterClassName": "홀리나이트", "ItemMaxLevel": "1,720.00"}]

GEM = {"Name": "10레벨 광휘의 보석", "Level": "Lv.10", "Grade": "고대", "Tooltip": json.dumps({})}

RAW = {
    "ArmoryProfile": {"CharacterName": "발키리", "CharacterClassName": "홀리나이트", "ItemAvgLevel": "1720.00", "CombatPower": "1,000.00"},
    "ArmorySkills": [{"Name": "심판의 빛", "Level": 10, "Tripods": [{"Tier": 0, "Slot": 1, "Name": "t", "IsSelected": True}], "DamageGem": GEM}],
    "ArmoryEquipment": [
        {"Type": "무기", "Name": "무기", "Grade": "고대", "EnhanceLevel": 25, "Tooltip": json.dumps({})},
        {"Type": "견갑", "Name": "견갑", "Grade": "고대", "EnhanceLevel": 20, "Tooltip": json.dumps({})},
        {"Type": "망토", "Name": "망토", "Grade": "고대", "Icon": "x.png",
         "Tooltip": json.dumps({"Element_000": {"type": "NameTagBox", "value": "아이템 레벨 1730"}})},
        {"Type": "나침반", "Name": "나침반", "Grade": "유물", "Tooltip": json.dumps({})},
    ],
    "ArkGrid": {"Slots": [], "Effects": []},
}


def test_unknown_equipment_type_is_kept_as_new_extra():
    detail = parser.parse_armory_detail(copy.deepcopy(RAW))
    assert [x["type"] for x in detail["extra_equipment"]] == ["망토"]  # 나침반은 일부러 뺀다
    new = detail["extra_equipment"][0]
    assert new["is_new"] is True
    assert new["group"] == "기타"
    assert new["item"]["item_level"] == 1730
    assert detail["unknown_equipment_types"] == ["망토"]  # 이제 아는 부위인 견갑은 들어가지 않는다
    assert [x["type"] for x in detail["equipment"]] == ["무기", "견갑"]
    assert detail["failed_sections"] == []


def test_one_broken_section_does_not_break_others(monkeypatch):
    def boom(_):
        raise KeyError("Gems")

    monkeypatch.setattr(parser, "parse_gems", boom)
    detail = parser.parse_armory_detail(copy.deepcopy(RAW))
    assert detail["failed_sections"] == ["gems"]
    assert detail["gems"] == []
    assert detail["gem_summary"] is not None
    assert detail["skills"][0]["name"] == "심판의 빛"
    assert detail["character_name"] == "발키리"


def test_non_object_response_raises():
    with pytest.raises(TypeError):
        parser.parse_armory_detail(["not", "a", "dict"])


@pytest.fixture()
def registered(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "test.db"))
    asyncio.run(db.init_db())
    asyncio.run(db.add_user_api_key("111", "본계정", "dummy-loa-key"))
    asyncio.run(db.add_character("111", "발키리"))

    async def siblings(api_key, name):
        return SIBLINGS

    monkeypatch.setattr(expedition_service.loa, "get_siblings", siblings)
    return monkeypatch


def _serve(monkeypatch, raw):
    async def get_armory(api_key, name, filters=None):
        return raw

    monkeypatch.setattr(armory_service.loa, "get_armory", get_armory)


def test_failed_section_falls_back_to_previous_cache(registered):
    mp = registered
    _serve(mp, copy.deepcopy(RAW))
    first = asyncio.run(armory_service.sync_character_armory_detail("111", "발키리"))
    assert first["gems"] and not first.get("stale_sections")

    def boom(_):
        raise ValueError("new shape")

    mp.setattr(parser, "parse_gems", boom)
    second = asyncio.run(armory_service.sync_character_armory_detail("111", "발키리"))
    assert second["stale_sections"] == ["gems"]
    assert second["gems"] == first["gems"]  # 이전 값 유지
    assert second["stale_since"]

    alerts = {a["signature"] for a in asyncio.run(schema_part2.list_schema_alerts())}
    assert "section_failed:gems" in alerts
    assert "new_equipment_type:망토" in alerts


def test_whole_parse_failure_keeps_cache_and_returns_error(registered):
    mp = registered
    _serve(mp, copy.deepcopy(RAW))
    asyncio.run(armory_service.sync_character_armory_detail("111", "발키리"))
    before = asyncio.run(db.get_character_armory_cache("111", "발키리"))

    _serve(mp, ["완전히", "다른", "모양"])
    result = asyncio.run(armory_service.sync_character_armory_detail("111", "발키리"))
    assert "error" in result
    after = asyncio.run(db.get_character_armory_cache("111", "발키리"))
    assert after["detail"] == before["detail"]


def test_same_alert_is_counted_once(registered):
    assert asyncio.run(schema_part2.record_schema_alert("k", "sig:1", "d")) is True
    assert asyncio.run(schema_part2.record_schema_alert("k", "sig:1", "d")) is False
    rows = asyncio.run(schema_part2.list_schema_alerts())
    assert len(rows) == 1 and rows[0]["count"] == 2


OLD_CACHE = {"character_name": "발키리", "gems": [{"slot": 0, "level": 8, "kind": "피해"}], "cards": {"cards": [{"name": "아만"}]}}


def test_failed_section_never_mixes_values_from_old_schema(registered):
    mp = registered
    asyncio.run(db.set_character_armory_cache("111", "발키리", OLD_CACHE))

    def boom(_):
        raise ValueError("new shape")

    mp.setattr(parser, "parse_gems", boom)
    _serve(mp, copy.deepcopy(RAW))
    detail = asyncio.run(armory_service.sync_character_armory_detail("111", "발키리"))
    assert detail["schema"] == 11
    assert detail["gems"] == [] and "cards" not in detail
    assert detail["stale_sections"] == ["gems"] and detail["stale_since"] is None


@pytest.mark.parametrize("raw", [None, {}, {"ArmoryProfile": None, "ArmoryEquipment": None}])
def test_empty_response_keeps_cache_and_explains(registered, raw):
    asyncio.run(db.set_character_armory_cache("111", "발키리", OLD_CACHE))
    _serve(registered, raw)
    result = asyncio.run(armory_service.sync_character_armory_detail("111", "발키리"))
    assert "접속하면" in result["error"] and "이전에 받아 둔 정보는 그대로" in result["error"]
    cached = asyncio.run(armory_service.get_character_armory_detail("111", "발키리"))
    assert cached["gems"] == OLD_CACHE["gems"] and "schema" not in cached


def test_removed_filters_are_not_requested():
    for filters in (armory_service.loa.ARMORY_FILTERS, armory_service.loa.ARMORY_DETAIL_FILTERS):
        assert not {"cards", "gems"} & set(filters.split("+"))
