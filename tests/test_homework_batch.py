"""숙제 묶음 저장(/api/internal/homework/batch) — 본인 모드(여러 칸·일부 실패·남의 캐릭터·익스트림 거절)와
관리자 모드(권한·과거 주차·익스트림 원정대 1회·활동 기록·되돌리기), 관리자 격자 조회(/homework/admin-week)."""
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
import config
from bot.api import bot_ref

WEB = {"X-Webapp-Key": "test-webapp-key"}
ME = "111"
OTHER = "222"
ADMIN = "900"
URL = "/api/internal/homework/batch"


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "test.db"))
    monkeypatch.setattr(config, "ADMIN_DISCORD_IDS", {ADMIN})
    asyncio.run(db.init_db())
    asyncio.run(raids_module.reload())
    for uid, chars in ((ME, ("본캐", "부캐")), (OTHER, ("남캐",))):
        asyncio.run(db.set_user_api_key(uid, "dummy"))
        for c in chars:
            asyncio.run(db.add_character(uid, c))
            asyncio.run(db.update_character_cache(uid, c, 1740, "바드"))
    bot_ref.set_bot(None)
    from bot.api.server import app

    yield TestClient(app)
    bot_ref.set_bot(None)
    asyncio.run(raids_module.reload())


def _rows(uid=ME, week=None):
    con = sqlite3.connect(db.DB_PATH)
    try:
        return sorted(con.execute(
            "SELECT character_name, raid_name, difficulty FROM raid_completions WHERE discord_id=? AND week_key=?",
            (uid, week or db.get_week_key()),
        ).fetchall())
    finally:
        con.close()


def _item(char, raid="종막", diff="노말", done=True):
    return {"character_name": char, "raid_name": raid, "difficulty": diff, "done": done}


def _extreme():
    asyncio.run(db.add_category("익스", 9))
    asyncio.run(db.update_category_extreme("익스", True))
    asyncio.run(db.add_raid("익스A", "익스A", "🔥", "익스"))
    asyncio.run(db.add_difficulty("익스A", "노말", 1600, 8, 4, 1, 0))
    asyncio.run(db.add_difficulty("익스A", "하드", 1700, 8, 4, 1, 0))
    asyncio.run(raids_module.reload())


def _actions():
    con = sqlite3.connect(db.DB_PATH)
    try:
        return con.execute("SELECT id, action, summary, target, undo_json FROM admin_actions ORDER BY id").fetchall()
    finally:
        con.close()


# ── 본인 모드 ─────────────────────────────────────────────

def test_batch_saves_several_cells_in_one_request(client):
    body = client.post(URL, headers=WEB, json={"discord_id": ME, "items": [
        _item("본캐"), _item("부캐"), _item("본캐", "아르모체(4막)", "하드"),
    ]}).json()
    assert body["success"] is True and body["saved"] == 3 and body["failed"] == 0
    assert all(r["success"] and r["changed"] for r in body["results"])
    assert _rows() == sorted([("부캐", "종막", "노말"), ("본캐", "아르모체(4막)", "하드"), ("본캐", "종막", "노말")])


def test_batch_is_idempotent_and_turns_off(client):
    client.post(URL, headers=WEB, json={"discord_id": ME, "items": [_item("본캐"), _item("부캐")]})
    again = client.post(URL, headers=WEB, json={"discord_id": ME, "items": [_item("본캐")]}).json()
    assert again["results"][0] == {**_item("본캐"), "success": True, "changed": False, "reason": None}
    off = client.post(URL, headers=WEB, json={"discord_id": ME, "items": [_item("본캐", done=False), _item("부캐", done=False)]}).json()
    assert off["saved"] == 2 and _rows() == []


def test_batch_other_difficulty_replaces_like_single_toggle(client):
    client.post(URL, headers=WEB, json={"discord_id": ME, "items": [_item("본캐", diff="노말")]})
    client.post(URL, headers=WEB, json={"discord_id": ME, "items": [_item("본캐", diff="하드")]})
    assert _rows() == [("본캐", "종막", "하드")]


def test_batch_partial_failure_marks_failed_cells(client):
    body = client.post(URL, headers=WEB, json={"discord_id": ME, "items": [
        _item("본캐"), _item("본캐", "없는레이드"), _item("본캐", diff="지옥"), _item("부캐"),
    ]}).json()
    assert body["success"] is True and body["saved"] == 2 and body["failed"] == 2
    ok = [r["success"] for r in body["results"]]
    assert ok == [True, False, False, True]
    assert "레이드" in body["results"][1]["reason"] and "난이도" in body["results"][2]["reason"]
    assert _rows() == sorted([("부캐", "종막", "노말"), ("본캐", "종막", "노말")])


def test_batch_rejects_other_users_character(client):
    body = client.post(URL, headers=WEB, json={"discord_id": ME, "items": [_item("남캐")]}).json()
    assert body["success"] is False and "본인" in body["results"][0]["reason"]
    assert _rows(OTHER) == [] and _rows() == []


def test_batch_keeps_extreme_rule(client):
    """익스트림은 원정대 주 1회 — 묶음으로도 캐릭터마다 켤 수 없다(기존 /completions/extreme/set으로만)."""
    _extreme()
    body = client.post(URL, headers=WEB, json={"discord_id": ME, "items": [
        _item("본캐", "익스A", "노말"), _item("부캐", "익스A", "노말"),
    ]}).json()
    assert body["failed"] == 2 and all("익스트림" in r["reason"] for r in body["results"])
    assert _rows() == []


def test_batch_rejects_empty_and_too_many(client):
    assert client.post(URL, headers=WEB, json={"discord_id": ME, "items": []}).json()["success"] is False
    resp = client.post(URL, headers=WEB, json={"discord_id": ME, "items": [_item("본캐")] * 121})
    assert resp.status_code == 422


def test_batch_requires_webapp_key(client):
    assert client.post(URL, json={"discord_id": ME, "items": [_item("본캐")]}).status_code in (401, 403)


# ── 관리자 모드 ───────────────────────────────────────────

def test_admin_batch_requires_admin(client):
    body = client.post(URL, headers=WEB, json={"discord_id": ME, "target_discord_id": OTHER, "items": [_item("남캐")]}).json()
    assert body["success"] is False and "관리자" in body["reason"]
    assert _rows(OTHER) == [] and _actions() == []


def test_admin_batch_past_week_logs_and_undo(client):
    week = "2026-09-09"
    asyncio.run(db.add_completion(ME, "부캐", "종막", "하드", week))
    body = client.post(URL, headers=WEB, json={
        "discord_id": ADMIN, "target_discord_id": ME, "week_key": week, "items": [
            _item("본캐", diff="노말"), _item("부캐", diff="하드", done=False), _item("부캐", diff="노말"),
            _item("남캐"),  # 이 유저의 캐릭터가 아님
        ],
    }).json()
    assert body["saved"] == 3 and body["failed"] == 1 and "캐릭터" in body["results"][3]["reason"]
    assert body["week_key"] == week
    assert _rows(ME, week) == sorted([("부캐", "종막", "노말"), ("본캐", "종막", "노말")])
    acts = _actions()
    assert len(acts) == 1
    _id, action, summary, target, undo = acts[0]
    assert action == "completion.batch" and target == ME and "3칸" in summary and week in summary

    resp = client.post(f"/api/internal/admin/actions/{_id}/undo", json={"discord_id": ADMIN}, headers=WEB).json()
    assert resp["success"] is True
    assert _rows(ME, week) == [("부캐", "종막", "하드")]


def test_admin_batch_no_change_no_log(client):
    body = client.post(URL, headers=WEB, json={
        "discord_id": ADMIN, "target_discord_id": ME, "items": [_item("본캐", done=False)],
    }).json()
    assert body["success"] is True and body["saved"] == 0 and _actions() == []


def test_admin_batch_extreme_once_per_account(client):
    _extreme()
    week = db.get_week_key()
    body = client.post(URL, headers=WEB, json={
        "discord_id": ADMIN, "target_discord_id": ME, "items": [_item("본캐", "익스A", "노말"), _item("부캐", "익스A", "하드")],
    }).json()
    assert [r["success"] for r in body["results"]] == [True, False]
    assert "원정대" in body["results"][1]["reason"]
    # 같은 묶음에서 기존 기록을 해제하고 옮기면 된다(해제를 먼저 처리)
    moved = client.post(URL, headers=WEB, json={
        "discord_id": ADMIN, "target_discord_id": ME,
        "items": [_item("부캐", "익스A", "하드"), _item("본캐", "익스A", "노말", done=False)],
    }).json()
    assert moved["failed"] == 0
    assert _rows(ME, week) == [("부캐", "익스A", "하드")]


def test_admin_batch_bad_week(client):
    body = client.post(URL, headers=WEB, json={
        "discord_id": ADMIN, "target_discord_id": ME, "week_key": "어제", "items": [_item("본캐")],
    }).json()
    assert body["success"] is False and "주차" in body["reason"]


def test_admin_week_lists_all_characters(client):
    asyncio.run(db.add_completion(ME, "본캐", "종막", "노말", "2026-09-09"))
    asyncio.run(db.add_completion(ME, "부캐", "종막", "하드", "2026-09-09"))
    url = "/api/internal/homework/admin-week"
    body = client.get(url, params={"discord_id": ADMIN, "target_discord_id": ME, "week_key": "2026-09-09"}, headers=WEB).json()
    assert body["success"] and body["completions"] == {"본캐": ["종막_노말"], "부캐": ["종막_하드"]}
    denied = client.get(url, params={"discord_id": ME, "target_discord_id": ME}, headers=WEB).json()
    assert denied["success"] is False and denied["completions"] == {}
