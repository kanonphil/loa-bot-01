"""공대 자리 배치 저장(bot/services/party_arrange.py + /api/internal/parties/{id}/arrange) 검증."""
import os

os.environ.setdefault("DISCORD_TOKEN", "test-token")
os.environ.setdefault("ADMIN_API_KEY", "test-admin-key")
os.environ.setdefault("WEBAPP_API_KEY", "test-webapp-key")

import asyncio
import json
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi.testclient import TestClient

import config
import bot.data.raids as raids_module
import bot.database.manager as db
import bot.ui.views as views
from bot.api import bot_ref

HEADERS = {"X-Webapp-Key": "test-webapp-key"}
LEADER, SUP1, SUP2, DPS = "222", "333", "444", "555"
ADMIN = "999000"
OUTSIDER = "777"
URL = "/api/internal/parties/999/arrange"


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "test.db"))
    monkeypatch.setattr(config, "ADMIN_DISCORD_IDS", {ADMIN})
    asyncio.run(db.init_db())
    asyncio.run(raids_module.reload())
    asyncio.run(
        db.create_party(
            message_id="999", channel_id="555", guild_id="1", leader_id=LEADER,
            raid_name="아르모체(4막)", difficulty="노말", proficiency="숙련",
            scheduled_time="05/20 20:00", scheduled_datetime="2026-05-20T20:00:00+09:00",
            total_slots=8, min_level=1700,
        )
    )
    # 1파티: 1 파티장(딜) · 2 서포터1 / 2파티: 5 서포터2 · 6 딜러
    asyncio.run(db.auto_assign_slot("999", LEADER, "파티장캐", "워로드", "dps", 8, party_group=1, party_split=4))
    asyncio.run(db.auto_assign_slot("999", SUP1, "바드하나", "바드", "support", 8, party_group=1, party_split=4))
    asyncio.run(db.auto_assign_slot("999", SUP2, "홀나둘", "홀리나이트", "support", 8, party_group=2, party_split=4))
    asyncio.run(db.auto_assign_slot("999", DPS, "딜러셋", "블래스터", "dps", 8, party_group=2, party_split=4))

    from bot.api.server import app

    return TestClient(app)


@pytest.fixture()
def refresh(monkeypatch):
    """디스코드 모집글 갱신 — 저장 1번에 1번만 불려야 한다."""
    mock = AsyncMock()
    monkeypatch.setattr(views, "_refresh_party_embed_with_reserved", mock)
    bot_ref.set_bot(MagicMock())
    yield mock
    bot_ref.set_bot(None)


def _layout() -> dict[int, str]:
    return {s["slot_number"]: s["discord_id"] for s in asyncio.run(db.get_party_slots("999"))}


def _post(client, discord_id, slots, admin_mode=False):
    return client.post(URL, json={"discord_id": discord_id, "slots": slots, "admin_mode": admin_mode}, headers=HEADERS).json()


def _full(mapping: dict[int, str | None]) -> dict[str, str | None]:
    return {str(n): mapping.get(n) for n in range(1, 9)}


def test_swap_between_parties_and_move_to_empty(client, refresh):
    assert _layout() == {1: LEADER, 2: SUP1, 5: SUP2, 6: DPS}
    # 서포터1(2번) ↔ 딜러(6번) 맞바꾸고, 서포터2를 빈 8번으로 옮긴다
    body = _post(client, LEADER, _full({1: LEADER, 2: DPS, 6: SUP1, 8: SUP2}))
    assert body["success"] is True and body["changed"] == 3
    assert _layout() == {1: LEADER, 2: DPS, 6: SUP1, 8: SUP2}
    refresh.assert_awaited_once()
    # 캐릭터 정보는 사람을 따라간다
    slots = {s["discord_id"]: s for s in asyncio.run(db.get_party_slots("999"))}
    assert slots[SUP1]["character_name"] == "바드하나" and slots[SUP1]["role"] == "support"


def test_no_change_is_ok_without_refresh(client, refresh):
    body = _post(client, LEADER, _full({1: LEADER, 2: SUP1, 5: SUP2, 6: DPS}))
    assert body["success"] is True and body["changed"] == 0
    refresh.assert_not_awaited()


def test_member_set_mismatch_is_rejected(client, refresh):
    # 한 명 빠짐(그 사이 나갔다고 화면이 믿는 경우)
    body = _post(client, LEADER, _full({1: LEADER, 2: SUP1, 5: SUP2}))
    assert body["success"] is False and "공대 인원이 바뀌었습니다" in body["reason"]
    # 모르는 사람이 끼어 있음
    body = _post(client, LEADER, _full({1: LEADER, 2: SUP1, 5: SUP2, 6: DPS, 7: OUTSIDER}))
    assert body["success"] is False and "공대 인원이 바뀌었습니다" in body["reason"]
    assert _layout() == {1: LEADER, 2: SUP1, 5: SUP2, 6: DPS}
    refresh.assert_not_awaited()


def test_duplicate_person_rejected(client, refresh):
    body = _post(client, LEADER, _full({1: LEADER, 2: SUP1, 3: SUP1, 5: SUP2, 6: DPS}))
    assert body["success"] is False
    assert _layout() == {1: LEADER, 2: SUP1, 5: SUP2, 6: DPS}


def test_out_of_range_slot_rejected(client, refresh):
    slots = _full({1: LEADER, 2: SUP1, 5: SUP2})
    slots["9"] = DPS
    body = _post(client, LEADER, slots)
    assert body["success"] is False and "1~8" in body["reason"]


def test_non_leader_rejected(client, refresh):
    body = _post(client, SUP1, _full({1: SUP1, 2: LEADER, 5: SUP2, 6: DPS}))
    assert body["success"] is False and "파티장만" in body["reason"]
    assert _layout() == {1: LEADER, 2: SUP1, 5: SUP2, 6: DPS}


def test_admin_allowed_only_in_admin_mode_and_logged(client, refresh):
    target = _full({1: LEADER, 2: DPS, 5: SUP2, 6: SUP1})
    off = _post(client, ADMIN, target, admin_mode=False)
    assert off["success"] is False and "파티장만" in off["reason"]

    on = _post(client, ADMIN, target, admin_mode=True)
    assert on["success"] is True
    assert _layout() == {1: LEADER, 2: DPS, 5: SUP2, 6: SUP1}
    rows = _admin_rows()
    assert any(r["action"] == "party.arrange" and r["target"] == "999" for r in rows)
    detail = json.loads(next(r["detail_json"] for r in rows if r["action"] == "party.arrange"))
    assert {"character_name": "딜러셋", "from": 6, "to": 2} in detail["moves"]


def test_leader_change_is_not_admin_logged(client, refresh):
    _post(client, LEADER, _full({1: SUP1, 2: LEADER, 5: SUP2, 6: DPS}))
    assert not any(r["action"] == "party.arrange" for r in _admin_rows())


def _admin_rows() -> list[dict]:
    import sqlite3

    conn = sqlite3.connect(db.DB_PATH)
    conn.row_factory = sqlite3.Row
    try:
        return [dict(r) for r in conn.execute("SELECT * FROM admin_actions")]
    finally:
        conn.close()


def test_ended_party_rejected(client, refresh):
    asyncio.run(db.disband_party("999", cleared=True))
    body = _post(client, LEADER, _full({1: SUP1, 2: LEADER, 5: SUP2, 6: DPS}))
    assert body["success"] is False and "종료" in body["reason"]


def test_closed_party_allowed(client, refresh):
    asyncio.run(db.close_party("999"))
    body = _post(client, LEADER, _full({1: SUP1, 2: LEADER, 5: SUP2, 6: DPS}))
    assert body["success"] is True
    assert _layout() == {1: SUP1, 2: LEADER, 5: SUP2, 6: DPS}
    assert asyncio.run(db.get_party("999"))["status"] == "closed"  # 상태는 그대로


def test_cannot_move_into_reserved_invite_slot(client, refresh):
    asyncio.run(db.create_invite("999", OUTSIDER, 3))
    body = _post(client, LEADER, _full({1: LEADER, 3: SUP1, 5: SUP2, 6: DPS}))
    assert body["success"] is False and "초대 대기" in body["reason"]
    assert _layout() == {1: LEADER, 2: SUP1, 5: SUP2, 6: DPS}


def test_requires_webapp_key(client):
    resp = client.post(URL, json={"discord_id": LEADER, "slots": {}})
    assert resp.status_code in (401, 403)
