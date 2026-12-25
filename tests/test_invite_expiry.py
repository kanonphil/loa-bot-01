"""초대: 자리 보장(1시간)과 유효 시간(공대 시작 전)을 나눈 규칙, 파티장 취소, 이력."""
import os

os.environ.setdefault("DISCORD_TOKEN", "test-token")
os.environ.setdefault("ADMIN_API_KEY", "test-admin-key")
os.environ.setdefault("WEBAPP_API_KEY", "test-webapp-key")

import asyncio
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock

import aiosqlite
import pytest
from fastapi.testclient import TestClient

import bot.data.raids as raids_module
import bot.database.manager as db
from bot.api import bot_ref
from bot.database import schema_invites as store
from bot.services import invites as svc

KST = timezone(timedelta(hours=9))
LEADER, A, B = "111", "222", "333"
PARTY = "700"
HEADERS = {"X-Webapp-Key": "test-webapp-key"}


def run(coro):
    return asyncio.run(coro)


async def make_party(message_id=PARTY, start_in=timedelta(days=2), total=8, difficulty="하드"):
    start = datetime.now(KST) + start_in if start_in is not None else None
    await db.create_party(
        message_id=message_id, channel_id="600", guild_id="1", leader_id=LEADER, raid_name="벨가르딘",
        difficulty=difficulty, proficiency="숙련", scheduled_time="12/27 21:00",
        scheduled_datetime=start.isoformat() if start else None, total_slots=total, min_level=1740,
    )


@pytest.fixture()
def setup(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "test.db"))
    run(db.init_db())
    run(raids_module.reload())
    for uid, name in ((LEADER, "리더캐릭"), (A, "에이캐릭"), (B, "비캐릭")):
        run(db.set_user_api_key(uid, "k" + uid))
        run(db.add_character(uid, name))
    run(make_party())


@pytest.fixture()
def fake_bot():
    message = AsyncMock()
    channel = MagicMock()
    channel.fetch_message = AsyncMock(return_value=message)
    channel.send = AsyncMock()
    bot = MagicMock(message=message)
    bot.get_channel = MagicMock(return_value=channel)
    bot.fetch_user = AsyncMock(return_value=MagicMock(send=AsyncMock(), display_name="유저"))
    bot_ref.set_bot(bot)
    yield bot
    bot_ref.set_bot(None)


async def _sql(sql, *args):
    async with aiosqlite.connect(db.DB_PATH) as conn:
        cur = await conn.execute(sql, args)
        rows = await cur.fetchall()
        await conn.commit()
        return rows


def end_hold(user=A, party=PARTY):
    run(_sql("UPDATE party_invites SET hold_until=datetime('now','-1 minutes') WHERE message_id=? AND discord_id=?", party, user))


def log_of(user):
    return [(r["status"], r["character_name"]) for r in run(store.get_invite_log(user))]


# ── 자리 보장 ────────────────────────────────────────────

def test_hold_is_one_hour_but_never_past_the_start():
    now = datetime(2026, 12, 25, 12, 0, tzinfo=timezone.utc)
    assert store.hold_until_for((now + timedelta(days=1)).isoformat(), now) == "2026-12-25 13:00:00"
    assert store.hold_until_for((now + timedelta(minutes=20)).isoformat(), now) == "2026-12-25 12:20:00"
    assert store.hold_until_for((now - timedelta(hours=2)).isoformat(), now) == "2026-12-25 13:00:00"  # 뒤늦게 부르는 경우
    assert store.hold_until_for(None, now) == "2026-12-25 13:00:00"


def test_seat_opens_after_hold_but_invite_stays(setup):
    run(db.create_invite(PARTY, A, 3))
    assert run(db.get_reserved_slots(PARTY)) == {3: A}
    end_hold()
    assert run(db.get_reserved_slots(PARTY)) == {}
    invite = run(db.get_user_invites(A))[0]
    assert invite["held"] is False and invite["hold_minutes"] == 0 and invite["free_slots"] == 8
    assert run(store.get_expired_invites()) == []


def test_invites_made_before_this_change_keep_the_one_hour_rule(setup):
    run(_sql("INSERT INTO party_invites (message_id, discord_id, slot_number, invited_at) VALUES (?,?,1,datetime('now','-30 minutes'))", PARTY, A))
    run(_sql("INSERT INTO party_invites (message_id, discord_id, slot_number, invited_at) VALUES (?,?,2,datetime('now','-90 minutes'))", PARTY, B))
    assert run(db.get_reserved_slots(PARTY)) == {1: A}


def test_accept_after_hold_takes_another_free_seat(setup):
    run(db.create_invite(PARTY, A, 1))
    end_hold()
    assert run(db.auto_assign_slot(PARTY, B, "비캐릭", "워로드", "dps", 8))[1] == 1  # 풀린 자리에 다른 사람
    ok, _ = run(db.assign_invite_slot(PARTY, A, "에이캐릭", "워로드", "dps"))
    assert ok and {s["discord_id"]: s["slot_number"] for s in run(db.get_party_slots(PARTY))} == {B: 1, A: 2}
    assert log_of(A) == [("accepted", "에이캐릭")]


def test_accept_after_hold_does_not_take_a_seat_held_for_someone_else(setup):
    run(make_party("701", total=1))
    run(db.create_invite("701", A, 1))
    end_hold(party="701")
    run(db.create_invite("701", B, 1))
    ok, msg = run(db.assign_invite_slot("701", A, "에이캐릭", "워로드", "dps"))
    assert not ok and msg == db.INVITE_NO_SEAT
    assert run(db.get_invite("701", A)) is not None  # 자리가 나면 다시 수락할 수 있다


def test_support_after_hold_goes_to_a_group_without_support(setup):
    run(db.auto_assign_slot(PARTY, B, "비캐릭", "바드", "support", 8, party_group=1, party_split=4))
    run(db.create_invite(PARTY, A, 2))
    ok, msg = run(db.assign_invite_slot(PARTY, A, "에이캐릭", "바드", "support"))
    assert not ok and "1파티" in msg  # 보장 중에는 맡아 둔 자리 그대로
    end_hold()
    ok, _ = run(db.assign_invite_slot(PARTY, A, "에이캐릭", "바드", "support"))
    assert ok and next(s for s in run(db.get_party_slots(PARTY)) if s["discord_id"] == A)["slot_number"] == 5


def test_joining_normally_settles_the_invite(setup):
    run(db.create_invite(PARTY, A, 1))
    ok, slot, _ = run(db.auto_assign_slot(PARTY, A, "에이캐릭", "워로드", "dps", 8))
    assert ok and slot == 1 and run(db.get_invite(PARTY, A)) is None
    assert log_of(A) == [("accepted", "에이캐릭")]


# ── 정리 루프 ────────────────────────────────────────────

def test_deadlines_release_once_and_notify_waitlist(setup, fake_bot, monkeypatch):
    notified = AsyncMock()
    monkeypatch.setattr("bot.ui.views._notify_waitlist", notified)
    run(db.create_invite(PARTY, A, 1))
    run(svc.process_invite_deadlines(fake_bot))
    assert notified.await_count == 0
    end_hold()
    run(svc.process_invite_deadlines(fake_bot))
    run(svc.process_invite_deadlines(fake_bot))
    assert notified.await_count == 1 and run(db.get_invite(PARTY, A)) is not None


def test_invite_ends_when_party_starts(setup, fake_bot):
    run(make_party("702", start_in=timedelta(minutes=-1)))
    run(db.create_invite("702", A, 1))
    assert run(store.get_expired_invites()) == []  # 시작 뒤에 부른 초대는 보장 시간까지
    end_hold(party="702")
    run(db.set_invite_dm_message("702", A, "44", "55"))
    run(svc.process_invite_deadlines(fake_bot))
    assert run(db.get_invite("702", A)) is None and log_of(A) == [("expired", None)]
    assert "초대가 끝났습니다" in fake_bot.message.edit.await_args_list[0].kwargs["content"]


def test_unscheduled_and_ended_parties(setup):
    run(make_party("703", start_in=None))
    run(db.create_invite("703", A, 1))
    assert run(store.get_expired_invites()) == []
    run(_sql("UPDATE party_invites SET invited_at=datetime('now','-25 hours') WHERE message_id='703'"))
    run(db.create_invite(PARTY, B, 1))
    run(_sql("UPDATE parties SET status='disbanded' WHERE message_id=?", PARTY))
    assert {(r["message_id"], r["discord_id"]) for r in run(store.get_expired_invites())} == {("703", A), (PARTY, B)}


def test_cancelled_party_leaves_invite_in_log(setup):
    run(db.create_invite(PARTY, A, 1))
    run(db.purge_party(PARTY, archived_status="cancelled"))
    rows = run(store.get_invite_log(A))
    assert [(r["status"], r["raid_name"], r["leader_name"]) for r in rows] == [("cancelled", "벨가르딘", "리더캐릭")]


# ── 취소·다시 맡기 API ───────────────────────────────────

@pytest.fixture()
def client(setup, fake_bot):
    from bot.api.server import app

    return TestClient(app)


def test_leader_cancels_invite(client, fake_bot):
    run(db.create_invite(PARTY, A, 1))
    run(db.set_invite_dm_message(PARTY, A, "44", "55"))
    url = f"/api/internal/parties/{PARTY}/invite/cancel"
    denied = client.post(url, json={"discord_id": B, "target_discord_id": A}, headers=HEADERS).json()
    assert denied["success"] is False and run(db.get_invite(PARTY, A)) is not None
    assert client.post(url, json={"discord_id": LEADER, "target_discord_id": A}, headers=HEADERS).json()["success"]
    assert run(db.get_reserved_slots(PARTY)) == {}
    assert any(c.kwargs.get("content") == svc.CANCELLED_DM_TEXT and c.kwargs["view"] is None for c in fake_bot.message.edit.await_args_list)
    again = client.post(url, json={"discord_id": LEADER, "target_discord_id": A}, headers=HEADERS).json()
    assert again["success"] is False and log_of(A) == [("cancelled", None)]
    log = client.get("/api/internal/my-invite-log", params={"discord_id": A}, headers=HEADERS).json()
    assert log[0]["status"] == "cancelled" and log[0]["leader_name"] == "리더캐릭"


def test_hold_again_moves_to_free_seat(client):
    run(db.create_invite(PARTY, A, 1))
    end_hold()
    run(db.auto_assign_slot(PARTY, B, "비캐릭", "워로드", "dps", 8))
    url = f"/api/internal/parties/{PARTY}/invite/hold"
    assert client.post(url, json={"discord_id": B, "target_discord_id": A}, headers=HEADERS).json()["success"] is False
    body = client.post(url, json={"discord_id": LEADER, "target_discord_id": A}, headers=HEADERS).json()
    assert body["success"] and body["slot_number"] == 2 and run(db.get_reserved_slots(PARTY)) == {2: A}


def test_party_invites_hides_who_from_members(client):
    run(db.create_invite(PARTY, A, 1))
    run(db.create_invite(PARTY, B, 2))
    end_hold(B)
    url = f"/api/internal/parties/{PARTY}/invites"
    mine = client.get(url, params={"discord_id": LEADER}, headers=HEADERS).json()["invites"]
    assert [(i["name"], i["held"]) for i in mine] == [("에이캐릭", True), ("비캐릭", False)]
    assert 55 <= mine[0]["hold_minutes"] <= 60
    others = client.get(url, params={"discord_id": B}, headers=HEADERS).json()["invites"]
    assert [set(i) for i in others] == [{"slot_number", "held", "hold_minutes"}]


def test_invited_user_is_not_invitable_again_after_hold(client):
    run(db.create_invite(PARTY, A, 1))
    end_hold()
    body = client.get(f"/api/internal/parties/{PARTY}/invitable-users", params={"discord_id": LEADER}, headers=HEADERS).json()
    assert A not in {u["discord_id"] for u in body["users"]} and 1 in body["available_slots"]
