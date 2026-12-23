"""원정대 캐릭터 순서 + 골드 캐릭터 — 백필, 대표 캐릭터, 저장 API 검증, 숙제표 순서·골드 합산."""
import os

os.environ.setdefault("DISCORD_TOKEN", "test-token")
os.environ.setdefault("ADMIN_API_KEY", "test-admin-key")
os.environ.setdefault("WEBAPP_API_KEY", "test-webapp-key")

import asyncio
import sqlite3

import pytest
from fastapi.testclient import TestClient

import bot.data.raids as raids_module
import bot.database.manager as db
from bot.database import schema_char_order as store

WEB = {"X-Webapp-Key": "test-webapp-key"}
ME = "111"
OTHER = "222"
NAMES = ["가캐", "나캐", "다캐", "라캐", "마캐", "바캐", "사캐", "아캐"]


def _set_added_at(name: str, at: str, discord_id: str = ME) -> None:
    con = sqlite3.connect(db.DB_PATH)
    con.execute("UPDATE user_characters SET added_at=? WHERE discord_id=? AND character_name=?", (at, discord_id, name))
    con.commit()
    con.close()


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "test.db"))
    asyncio.run(db.init_db())
    asyncio.run(db.add_category("골드테스트", 99))
    asyncio.run(db.add_raid("가토", "가토", "x", "골드테스트"))
    asyncio.run(db.add_difficulty("가토", "노말", 1600, 8, 4, 2, 0, 1000))
    asyncio.run(raids_module.reload())
    asyncio.run(db.set_user_api_key(ME, "dummy"))
    for i, n in enumerate(NAMES):
        asyncio.run(db.add_character(ME, n))
        asyncio.run(db.update_character_cache(ME, n, 1650, "바드"))
        _set_added_at(n, f"2026-01-01 00:00:{i:02d}")
    asyncio.run(db.set_user_api_key(OTHER, "dummy"))
    asyncio.run(db.add_character(OTHER, "남의캐"))
    from bot.api.server import app

    yield TestClient(app)
    asyncio.run(raids_module.reload())


def _save(client, order, gold=(), discord_id=ME):
    return client.put(
        "/api/internal/char-order", json={"discord_id": discord_id, "order": list(order), "gold": list(gold)}, headers=WEB
    ).json()


def _summary(client):
    return client.get("/api/internal/raid-check-summary", params={"discord_id": ME}, headers=WEB).json()


# ── 마이그레이션·백필 ──

def test_backfill_keeps_current_order(tmp_path, monkeypatch):
    """열이 없던 옛 DB → 지금 화면 순서(added_at) 그대로 sort_order가 채워지고, 순서 결과는 같다."""
    path = str(tmp_path / "old.db")
    monkeypatch.setattr(db, "DB_PATH", path)
    asyncio.run(db.init_db())
    for n, at in (("셋째", "2026-01-03"), ("첫째", "2026-01-01"), ("둘째", "2026-01-02")):
        asyncio.run(db.add_character(ME, n))
        _set_added_at(n, at)
    before = asyncio.run(db.get_user_characters(ME))
    # 옛 상태 재현: sort_order를 비운다
    con = sqlite3.connect(path)
    con.execute("UPDATE user_characters SET sort_order=NULL")
    con.commit()
    con.close()
    asyncio.run(db.init_db())
    con = sqlite3.connect(path)
    rows = con.execute("SELECT character_name, sort_order, is_gold FROM user_characters ORDER BY sort_order").fetchall()
    con.close()
    assert [r[0] for r in rows] == ["첫째", "둘째", "셋째"] == before
    assert [r[1] for r in rows] == [0, 1, 2]
    assert all(r[2] == 0 for r in rows)
    assert asyncio.run(db.get_user_characters(ME)) == before


def test_backfill_is_idempotent_and_does_not_touch_saved(client):
    _save(client, list(reversed(NAMES)))
    asyncio.run(db.init_db())
    assert asyncio.run(db.get_user_characters(ME)) == list(reversed(NAMES))


def test_new_character_after_save_goes_last(client):
    _save(client, list(reversed(NAMES)))
    asyncio.run(db.add_character(ME, "새캐"))
    assert asyncio.run(db.get_user_characters(ME)) == list(reversed(NAMES)) + ["새캐"]


# ── 대표 캐릭터 ──

def test_representative_unchanged_until_saved_then_top(client):
    state = asyncio.run(store.get_order_state(ME))
    assert state["saved"] is False and state["representative"] == "가캐"  # 예전 규칙(처음 추가)
    _save(client, ["다캐", "가캐", "나캐", "라캐", "마캐", "바캐", "사캐", "아캐"])
    state = asyncio.run(store.get_order_state(ME))
    assert state["saved"] is True and state["representative"] == "다캐"
    users = asyncio.run(db.get_invitable_users(set()))
    assert next(u for u in users if u["discord_id"] == ME)["representative"] == "다캐"
    admin = asyncio.run(db.get_admin_user_list())
    assert next(u for u in admin if u["discord_id"] == ME)["representative"] == "다캐"


def test_representative_saved_overrides_verified_label(client):
    asyncio.run(db.add_user_api_key(ME, "나캐", "key2"))  # 인증 캐릭터 = 나캐
    users = asyncio.run(db.get_invitable_users(set()))
    assert next(u for u in users if u["discord_id"] == ME)["representative"] == "나캐"
    _save(client, ["라캐"] + [n for n in NAMES if n != "라캐"])
    users = asyncio.run(db.get_invitable_users(set()))
    assert next(u for u in users if u["discord_id"] == ME)["representative"] == "라캐"


# ── 저장 검증 ──

def test_save_rejects_more_than_six_gold(client):
    r = _save(client, NAMES, NAMES[:7])
    assert r["success"] is False and "6개" in r["reason"]


def test_save_rejects_other_users_character(client):
    r = _save(client, NAMES + ["남의캐"])
    assert r["success"] is False
    r = _save(client, NAMES[:-1] + ["남의캐"])
    assert r["success"] is False


def test_save_rejects_missing_character(client):
    r = _save(client, NAMES[:-1])
    assert r["success"] is False and "새로고침" in r["reason"]


def test_save_rejects_duplicates_and_gold_outside_order(client):
    assert _save(client, NAMES + ["가캐"])["success"] is False
    assert _save(client, NAMES, ["남의캐"])["success"] is False


def test_save_with_multi_account_is_one_order(client):
    """부계정 캐릭터가 섞여 있어도 원정대 전체가 하나의 순서."""
    asyncio.run(db.add_user_api_key(ME, "나캐", "key2"))

    con = sqlite3.connect(db.DB_PATH)
    key_id = con.execute("SELECT id FROM user_api_keys WHERE discord_id=? AND label='나캐'", (ME,)).fetchone()[0]
    con.execute("UPDATE user_characters SET api_key_id=? WHERE character_name IN ('나캐','라캐')", (key_id,))
    con.commit()
    con.close()
    order = ["라캐", "가캐", "나캐", "다캐", "마캐", "바캐", "사캐", "아캐"]
    assert _save(client, order, ["라캐", "가캐"])["success"] is True
    grouped = client.get("/api/internal/user-characters-grouped", params={"discord_id": ME}, headers=WEB).json()
    assert [c["character_name"] for c in grouped] == order
    assert [c["character_name"] for c in grouped if c["is_gold"]] == ["라캐", "가캐"]


def test_get_state_endpoint(client):
    _save(client, NAMES, ["나캐"])
    s = client.get("/api/internal/char-order", params={"discord_id": ME}, headers=WEB).json()
    assert s["gold_count"] == 1 and s["gold_limit"] == 6
    assert [c["character_name"] for c in s["characters"]] == NAMES
    assert client.get("/api/internal/char-order", params={"discord_id": ME}).status_code in (401, 403)


# ── 숙제표 순서·골드 ──

def test_raid_check_order_follows_saved_order(client):
    order = list(reversed(NAMES))
    _save(client, order)
    assert [c["character_name"] for c in _summary(client)["characters"]] == order
    assert [c["character_name"] for c in client.get("/api/internal/user-characters", params={"discord_id": ME}, headers=WEB).json()] == order


def test_gold_without_designation_is_unchanged(client):
    before = _summary(client)
    assert before["gold"] == {"earned": 0, "total": 1000 * len(NAMES), "earned_bound": 0, "total_bound": 0}
    assert before["gold_designated"] == 0
    _save(client, NAMES)  # 순서만 저장, 골드 지정 없음
    after = _summary(client)
    assert after["gold"] == before["gold"]
    assert all(c["counts_gold"] for c in after["characters"])


def test_gold_counts_only_designated(client):
    _save(client, NAMES, ["가캐", "다캐"])
    asyncio.run(db.add_completion(ME, "다캐", "가토", "노말", db.get_week_key()))
    s = _summary(client)
    assert s["gold"] == {"earned": 1000, "total": 2000, "earned_bound": 0, "total_bound": 0}
    assert s["gold_designated"] == 2
    by = {c["character_name"]: c for c in s["characters"]}
    assert by["가캐"]["is_gold"] and by["가캐"]["counts_gold"]
    assert by["나캐"]["gold_total"] == 0 and not by["나캐"]["counts_gold"]
    # 숙제 진행률은 골드와 무관하게 그대로
    assert by["나캐"]["total_slots"] == 1


def test_gold_caps_at_six_even_if_db_has_more(client):
    con = sqlite3.connect(db.DB_PATH)
    con.execute("UPDATE user_characters SET is_gold=1 WHERE discord_id=?", (ME,))
    con.commit()
    con.close()
    s = _summary(client)
    assert s["gold_designated"] == 6
    assert s["gold"]["total"] == 6000


def test_seventh_character_gets_bound_gold_only_when_all_six_designated(client):
    asyncio.run(db.update_difficulty("가토", "노말", 1600, 8, 4, 2, clear_gold=1000, bound_gold=300))
    asyncio.run(raids_module.reload())
    _save(client, NAMES, NAMES[:5])
    assert _summary(client)["gold"] == {"earned": 0, "total": 5000, "earned_bound": 0, "total_bound": 1500}
    _save(client, NAMES, NAMES[:6])
    s = _summary(client)
    extra = [c for c in s["characters"] if c["gold_role"] == "bound"]
    assert len(extra) == len(NAMES) - 6 and all((c["gold_total"], c["gold_total_bound"]) == (300, 300) for c in extra)
    assert s["gold"]["total"] == 6000 + 300 * len(extra)
