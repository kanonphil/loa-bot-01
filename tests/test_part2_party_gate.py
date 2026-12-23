"""2부 입장 조건이 모든 길에서 같은 판정으로 적용되는지 — 숙제표·선호 난이도·공대 참여·초대·난이도 변경·공대 열기·디스코드."""
import os

os.environ.setdefault("DISCORD_TOKEN", "test-token")
os.environ.setdefault("ADMIN_API_KEY", "test-admin-key")
os.environ.setdefault("WEBAPP_API_KEY", "test-webapp-key")

import asyncio

import pytest
from fastapi.testclient import TestClient

import bot.data.raids as raids_module
import bot.database.manager as db
from bot.api import bot_ref
from bot.data.raid_entry import NOTE_STALE

run = asyncio.run
WEB = {"X-Webapp-Key": "test-webapp-key"}
ME, LEADER = "111", "222"
FRESH, STALE = "2026-12-22 21:00:00", "2026-12-22 20:59:59"


def set_char(name, level, cp, at=FRESH, uid=ME, cls="워로드"):
    async def go():
        await db.add_character(uid, name)
        await db.update_character_cache(uid, name, level, cls)
        async with db._connect() as con:
            await con.execute("UPDATE user_characters SET combat_power=?, combat_power_at=? WHERE discord_id=? AND character_name=?",
                              (cp, at, uid, name))
            await con.commit()

    run(go())


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "t.db"))
    run(db.init_db())
    run(raids_module.reload())
    bot_ref.set_bot(None)
    for uid in (ME, LEADER):
        run(db.set_user_api_key(uid, f"key-{uid}"))
    set_char("딱맞음", 1740, 4400)
    set_char("모자람", 1740, 4080)
    set_char("옛값", 1740, 4080, STALE)
    run(db.create_party(
        message_id="p1", channel_id="c1", guild_id="g1", leader_id=LEADER, raid_name="세르카", difficulty="마스터",
        proficiency="숙련", scheduled_time="12/30 20:00", scheduled_datetime="2026-12-30T20:00:00+09:00", total_slots=4, min_level=1740))
    from bot.api.server import app

    yield TestClient(app)
    run(raids_module.reload())


def _summary(client):
    data = client.get("/api/internal/raid-check-summary", params={"discord_id": ME}, headers=WEB).json()
    return data, {c["character_name"]: c for c in data["characters"]}


def test_homework_uses_power_and_marks_old_values(client):
    _, by = _summary(client)
    diffs = {n: {r["raid_name"]: r["difficulties"] for r in c["applicable_raids"]}["세르카"] for n, c in by.items()}
    assert diffs == {"딱맞음": ["노말", "하드", "마스터"], "모자람": ["노말", "하드"], "옛값": ["노말", "하드", "마스터"]}
    assert (by["딱맞음"]["power_note"], by["모자람"]["power_note"], by["옛값"]["power_note"]) == (None, None, NOTE_STALE)
    assert {"raid_name": "세르카", "difficulty": "마스터", "reason": "전투력 320 부족"} in by["모자람"]["power_locked"]
    assert by["옛값"]["power_locked"] == []


def test_join_switch_and_invite_share_the_rule(client):
    r = client.get("/api/internal/parties/p1/eligibility", params={"discord_id": ME}, headers=WEB).json()
    assert {q["name"]: q["note"] for q in r["qualifying"]} == {"딱맞음": None, "옛값": NOTE_STALE}
    assert [(c["name"], c["reason"]) for c in r["level_too_low"]] == [("모자람", "전투력 320 부족")]
    assert r["min_combat_power"] == 4400

    refused = client.post("/api/internal/parties/p1/join", json={"discord_id": ME, "character_name": "모자람"}, headers=WEB).json()
    assert refused["success"] is False and "전투력 320 부족" in refused["reason"]

    ok, _ = run(db.auto_assign_slot("p1", ME, "딱맞음", "워로드", "dps", 4))[:2]
    s = client.get("/api/internal/parties/p1/switch-eligibility", params={"discord_id": ME}, headers=WEB).json()
    assert [c["name"] for c in s["candidates"]] == ["옛값"] and s["level_too_low"][0]["reason"] == "전투력 320 부족"


def test_preference_rejects_difficulty_blocked_by_power(client):
    def pref(name):
        return client.post("/api/internal/raid-difficulty-pref", json={
            "discord_id": ME, "character_name": name, "raid_name": "세르카", "difficulty": "마스터"}, headers=WEB).json()["success"]

    assert pref("딱맞음") and pref("옛값") and not pref("모자람")


def test_difficulty_change_checks_power_and_companion_only(client):
    run(db.auto_assign_slot("p1", ME, "딱맞음", "워로드", "dps", 4))

    def edit(diff):
        return client.post("/api/internal/parties/p1/edit-difficulty",
                           json={"discord_id": LEADER, "difficulty": diff, "proficiency": "숙련"}, headers=WEB).json()

    r = edit("나이트메어")
    assert r["success"] is False and "딱맞음(전투력 2,500 부족 · 레벨 1765 필요)" in r["reason"]
    assert "동료 모드 전용" in edit("노말")["reason"]
    assert edit("하드")["success"] is True


def test_companion_only_party_cannot_be_created(client):
    r = client.post("/api/internal/parties/create", json={
        "discord_id": LEADER, "guild_id": "g1", "raid_name": "세르카", "difficulty": "노말", "proficiency": "숙련",
        "scheduled_datetime": "2099-01-01T20:00"}, headers=WEB).json()
    assert r["success"] is False and "동료 모드 전용" in r["reason"]
    sub = client.post("/api/internal/subscriptions", json={"discord_id": ME, "raid_name": "세르카", "difficulty": "노말"}, headers=WEB).json()
    assert sub["success"] is False


def test_companion_only_still_counts_as_homework(client):
    r = client.post("/api/internal/completions/toggle", json={
        "discord_id": ME, "character_name": "딱맞음", "raid_name": "세르카", "difficulty": "노말"}, headers=WEB).json()
    assert r == {"success": True, "completed": True}
    data, by = _summary(client)
    c = by["딱맞음"]
    # 세르카 노말 30,000(전액 귀속) + 남은 1회: 벨가르딘 하드 50,000(25,000) = 지평 마스터 50,000(50,000) — 같은 값이면 귀속이 적은 쪽
    assert (c["gold_earned"], c["gold_earned_bound"], c["gold_total"], c["gold_total_bound"]) == (30000, 30000, 80000, 55000)
    assert data["gold"]["earned"] == 30000 and data["gold_raids_per_week"] == 2


def test_discord_views_hide_companion_only_and_show_power(client):
    from bot.ui.embeds import party_embed, raid_checklist_embed
    from bot.ui.views import DifficultyEditView, RecruitView

    async def go():
        view = RecruitView("1", "2")
        view.selected_raid = "세르카"
        view._build()
        edit = DifficultyEditView(await db.get_party("p1"), None, 4)
        return [o.value for o in view.children[0].options], [(o.value, o.description) for o in view.children[1].options], \
            [o.value for o in edit.children[0].options]

    raids, diffs, edit = run(go())
    assert "아르모체(4막)" not in raids and {"세르카", "벨가르딘", "지평의 성당"} == set(raids)
    assert diffs[0] == ("하드", "최소 전투력 2,650 · 레벨 1715 | 4인") and [d for d, _ in diffs] == ["하드", "마스터", "나이트메어"]
    assert edit == ["하드", "마스터", "나이트메어"]
    assert "최소 전투력 4,400 · 레벨 1740" in party_embed(run(db.get_party("p1")), []).description
    e = raid_checklist_embed("모자람", 1740, set(), combat_power=4080, combat_power_at=FRESH)
    assert "세르카 마스터 — 전투력 320 부족" in e.fields[-1].value
    assert NOTE_STALE in raid_checklist_embed("옛값", 1740, set(), combat_power=4080, combat_power_at=STALE).description
