"""캐릭터 등록은 본인 원정대 캐릭터만 — 원정대 조회는 어떤 키로 어떤 캐릭터를 물어도 답이 온다."""
import os

os.environ.setdefault("DISCORD_TOKEN", "test-token")
os.environ.setdefault("ADMIN_API_KEY", "test-admin-key")
os.environ.setdefault("WEBAPP_API_KEY", "test-webapp-key")

import asyncio

import pytest

import bot.database.manager as db
import bot.services.expedition as svc

MINE = [
    {"CharacterName": "내본캐", "CharacterClassName": "버서커", "ItemMaxLevel": "1,720.00"},
    {"CharacterName": "내부캐", "CharacterClassName": "바드", "ItemMaxLevel": "1,700.00"},
]
OTHERS = [
    {"CharacterName": "남의본캐", "CharacterClassName": "소서리스", "ItemMaxLevel": "1,760.00"},
    {"CharacterName": "남의부캐", "CharacterClassName": "건슬링어", "ItemMaxLevel": "1,740.00"},
]


@pytest.fixture()
def clean_db(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "test.db"))
    asyncio.run(db.init_db())

    async def public_lookup(api_key, name):
        """실제 조회처럼 키와 무관하게 '그 이름이 속한 원정대'를 돌려준다."""
        for group in (MINE, OTHERS):
            if any(c["CharacterName"] == name for c in group):
                return group
        return None

    monkeypatch.setattr(svc.loa, "get_siblings", public_lookup)


def test_cannot_register_character_of_another_expedition(clean_db):
    key_id = asyncio.run(db.add_user_api_key("111", "내본캐", "key-mine"))
    asyncio.run(db.add_character("111", "내본캐", api_key_id=key_id))

    result = asyncio.run(svc.register_character_auto_detect("111", "남의본캐"))

    assert result["success"] is False
    assert result["reason"] == svc.NOT_OWN_EXPEDITION
    assert asyncio.run(db.get_user_characters("111")) == ["내본캐"]


def test_own_expedition_character_still_registers(clean_db):
    key_id = asyncio.run(db.add_user_api_key("111", "내본캐", "key-mine"))
    asyncio.run(db.add_character("111", "내본캐", api_key_id=key_id))

    result = asyncio.run(svc.register_character_auto_detect("111", "내부캐"))

    assert result["success"] is True
    assert asyncio.run(db.get_characters_by_api_key_id(key_id)) == ["내본캐", "내부캐"]


def test_registers_by_account_label_when_no_character_yet(clean_db):
    """캐릭터를 다 지운 뒤에도 계정을 인증한 캐릭터(라벨)와 같은 원정대면 등록된다."""
    asyncio.run(db.add_user_api_key("111", "내본캐", "key-mine"))

    assert asyncio.run(svc.register_character_auto_detect("111", "내부캐"))["success"] is True
    assert asyncio.run(svc.register_character_auto_detect("111", "남의부캐"))["success"] is False


def test_legacy_label_uses_registered_characters(clean_db):
    """라벨이 캐릭터 이름이 아닌 옛 계정('기본 계정')은 등록해 둔 캐릭터로 같은 원정대인지 본다."""
    key_id = asyncio.run(db.add_user_api_key("111", "기본 계정", "key-mine"))
    asyncio.run(db.add_character("111", "내본캐", api_key_id=key_id))

    assert asyncio.run(svc.register_character_auto_detect("111", "내부캐"))["success"] is True
    assert asyncio.run(svc.register_character_auto_detect("111", "남의본캐"))["success"] is False
