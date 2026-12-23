"""bot/api/routes/internal.py의 파티장 관리(마감/재개/클리어/취소/강제퇴장/일정변경/위임) 검증."""
import os

os.environ.setdefault("DISCORD_TOKEN", "test-token")
os.environ.setdefault("ADMIN_API_KEY", "test-admin-key")
os.environ.setdefault("WEBAPP_API_KEY", "test-webapp-key")

import asyncio
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi.testclient import TestClient

import bot.data.raids as raids_module
import bot.database.manager as db
from bot.api import bot_ref

HEADERS = {"X-Webapp-Key": "test-webapp-key"}
LEADER_ID = "222"
MEMBER_ID = "333"


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "test.db"))
    asyncio.run(db.init_db())
    asyncio.run(raids_module.reload())

    asyncio.run(db.set_user_api_key(LEADER_ID, "dummy-key"))
    asyncio.run(db.add_character(LEADER_ID, "워로드캐릭"))
    asyncio.run(db.update_character_cache(LEADER_ID, "워로드캐릭", item_level=1710.0, character_class="워로드"))
    asyncio.run(db.set_user_api_key(MEMBER_ID, "dummy-key-2"))
    asyncio.run(db.add_character(MEMBER_ID, "발키리"))
    asyncio.run(db.update_character_cache(MEMBER_ID, "발키리", item_level=1710.0, character_class="홀리나이트"))

    asyncio.run(
        db.create_party(
            message_id="999", channel_id="555", guild_id="1", leader_id=LEADER_ID,
            raid_name="아르모체(4막)", difficulty="노말", proficiency="숙련",
            scheduled_time="05/20 20:00", scheduled_datetime="2026-05-20T20:00:00+09:00",
            total_slots=8, min_level=1700,
        )
    )
    asyncio.run(db.auto_assign_slot("999", LEADER_ID, "워로드캐릭", "워로드", "dps", 8))
    asyncio.run(db.auto_assign_slot("999", MEMBER_ID, "발키리", "홀리나이트", "support", 8))

    from bot.api.server import app

    return TestClient(app)


@pytest.fixture()
def fake_bot(monkeypatch):
    fake_message = AsyncMock()
    fake_channel = MagicMock()
    fake_channel.fetch_message = AsyncMock(return_value=fake_message)
    fake_channel.edit = AsyncMock()
    fake_channel.send = AsyncMock()
    fake_channel.delete = AsyncMock()

    fake_user = AsyncMock()
    fake_bot = MagicMock()
    fake_bot.get_channel = MagicMock(return_value=fake_channel)
    fake_bot.fetch_user = AsyncMock(return_value=fake_user)

    bot_ref.set_bot(fake_bot)
    yield fake_bot, fake_channel, fake_message, fake_user
    bot_ref.set_bot(None)


# ── 권한 체크 공통 ──────────────────────────────────────────

def test_non_leader_cannot_close(client, fake_bot):
    resp = client.post(
        "/api/internal/parties/999/close", json={"discord_id": MEMBER_ID}, headers=HEADERS
    )
    body = resp.json()
    assert body["success"] is False
    assert "파티장만" in body["reason"]


# ── 마감/재개 ───────────────────────────────────────────────

def test_close_then_reopen(client, fake_bot):
    resp = client.post(
        "/api/internal/parties/999/close", json={"discord_id": LEADER_ID}, headers=HEADERS
    )
    assert resp.json()["success"] is True
    assert (asyncio.run(db.get_party("999")))["status"] == "closed"

    resp2 = client.post(
        "/api/internal/parties/999/reopen", json={"discord_id": LEADER_ID}, headers=HEADERS
    )
    assert resp2.json()["success"] is True
    assert (asyncio.run(db.get_party("999")))["status"] == "recruiting"


def test_reopen_rejected_when_not_closed(client, fake_bot):
    resp = client.post(
        "/api/internal/parties/999/reopen", json={"discord_id": LEADER_ID}, headers=HEADERS
    )
    assert resp.json()["success"] is False


# ── 클리어 ─────────────────────────────────────────────────

def test_clear_completes_raid_and_disbands(client, fake_bot):
    resp = client.post(
        "/api/internal/parties/999/clear", json={"discord_id": LEADER_ID}, headers=HEADERS
    )
    body = resp.json()
    assert body["success"] is True
    assert body["cleared_count"] == 2
    assert (asyncio.run(db.get_party("999")))["status"] == "disbanded"

    week = db.get_week_key_for_dt("2026-05-20T20:00:00+09:00")
    done = asyncio.run(db.get_completions(LEADER_ID, "워로드캐릭", week))
    assert "아르모체(4막)_노말" in done


def test_clear_rejected_when_no_one_joined(client, fake_bot):
    """아무도 참여하지 않은 공격대는 클리어할 수 없어야 한다 — 파티장조차 슬롯에 없는
    상태(예: 웹에서 캐릭터 선택 없이 개설)로 클리어를 시도하면 거부돼야 한다."""
    asyncio.run(
        db.create_party(
            message_id="1000", channel_id="556", guild_id="1", leader_id=LEADER_ID,
            raid_name="아르모체(4막)", difficulty="노말", proficiency="숙련",
            scheduled_time="05/21 20:00", scheduled_datetime="2026-05-21T20:00:00+09:00",
            total_slots=8, min_level=1700,
        )
    )
    resp = client.post(
        "/api/internal/parties/1000/clear", json={"discord_id": LEADER_ID}, headers=HEADERS
    )
    body = resp.json()
    assert body["success"] is False
    assert "파티원이 없" in body["reason"]
    assert (asyncio.run(db.get_party("1000")))["status"] == "recruiting"  # 상태 그대로 유지


# ── 파티 취소 ───────────────────────────────────────────────

def test_cancel_purges_party_and_dms_members(client, fake_bot):
    _, fake_channel, _, fake_user = fake_bot
    resp = client.post(
        "/api/internal/parties/999/cancel",
        json={"discord_id": LEADER_ID, "reason": "인원 부족"},
        headers=HEADERS,
    )
    assert resp.json()["success"] is True
    assert asyncio.run(db.get_party("999")) is None
    assert fake_channel.delete.called
    fake_user.send.assert_awaited()


# ── 강제 퇴장 ───────────────────────────────────────────────

def test_kick_removes_member(client, fake_bot):
    resp = client.post(
        "/api/internal/parties/999/kick",
        json={"discord_id": LEADER_ID, "target_discord_id": MEMBER_ID},
        headers=HEADERS,
    )
    assert resp.json()["success"] is True
    slots = asyncio.run(db.get_party_slots("999"))
    assert MEMBER_ID not in {s["discord_id"] for s in slots}


def test_leader_cannot_kick_self(client, fake_bot):
    resp = client.post(
        "/api/internal/parties/999/kick",
        json={"discord_id": LEADER_ID, "target_discord_id": LEADER_ID},
        headers=HEADERS,
    )
    body = resp.json()
    assert body["success"] is False
    assert "본인" in body["reason"]


def test_kick_rejected_when_party_disbanded(client, fake_bot):
    """디스코드 쪽엔 이미 있던 체크인데 웹엔 없었다 — 통합하면서 같이 맞춤."""
    asyncio.run(db.disband_party("999"))
    resp = client.post(
        "/api/internal/parties/999/kick",
        json={"discord_id": LEADER_ID, "target_discord_id": MEMBER_ID},
        headers=HEADERS,
    )
    body = resp.json()
    assert body["success"] is False
    assert "종료된 파티" in body["reason"]


def test_kick_notifies_waitlist_when_party_was_full(client, fake_bot):
    """통합 전엔 웹에서 강제 퇴장시키면(_refresh_party_embed_with_reserved만 씀) 대기열
    알림이 안 갔다 — 디스코드는 만석→모집중 전환 시 대기열에 알림을 보내고 있었음.
    이제 leave와 동일한 _refresh_party_embed_and_announce를 써서 양쪽 다 알림이 간다."""
    _, _, _, fake_user = fake_bot
    asyncio.run(
        db.create_party(
            message_id="777", channel_id="700", guild_id="1", leader_id=LEADER_ID,
            raid_name="아르모체(4막)", difficulty="노말", proficiency="숙련",
            scheduled_time="05/22 20:00", scheduled_datetime="2026-05-22T20:00:00+09:00",
            total_slots=2, min_level=1700,
        )
    )
    asyncio.run(db.auto_assign_slot("777", LEADER_ID, "워로드캐릭", "워로드", "dps", 2))
    asyncio.run(db.auto_assign_slot("777", MEMBER_ID, "발키리", "홀리나이트", "support", 2))
    assert (asyncio.run(db.get_party("777")))["status"] == "full"
    asyncio.run(db.add_waitlist("777", "999999"))

    resp = client.post(
        "/api/internal/parties/777/kick",
        json={"discord_id": LEADER_ID, "target_discord_id": MEMBER_ID},
        headers=HEADERS,
    )
    assert resp.json()["success"] is True
    assert (asyncio.run(db.get_party("777")))["status"] == "recruiting"
    # 대기열 알림을 보내면서 큐를 비운다 — clear됐다는 건 _notify_waitlist가 실제로 실행됐다는 뜻
    assert asyncio.run(db.get_waitlist("777")) == []
    assert fake_user.send.await_count >= 2  # 강제퇴장 DM + 대기열 DM


# ── 일정 변경 ───────────────────────────────────────────────

def test_reschedule_updates_time_and_memo(client, fake_bot):
    resp = client.post(
        "/api/internal/parties/999/reschedule",
        json={"discord_id": LEADER_ID, "scheduled_datetime": "2099-05-20T20:00", "memo": "새 공지"},
        headers=HEADERS,
    )
    body = resp.json()
    assert body["success"] is True
    party = asyncio.run(db.get_party("999"))
    assert party["memo"] == "새 공지"
    assert "2099" in party["scheduled_datetime"]


def test_reschedule_rejects_past_date(client, fake_bot):
    resp = client.post(
        "/api/internal/parties/999/reschedule",
        json={"discord_id": LEADER_ID, "scheduled_datetime": "2020-01-01T10:00"},
        headers=HEADERS,
    )
    body = resp.json()
    assert body["success"] is False
    assert "과거" in body["reason"]


def test_reschedule_without_memo_keeps_existing_memo(client, fake_bot):
    """웹이 메모를 /memo로 따로 저장하게 되면서 일정 변경 요청엔 memo가 빠져 온다 — 지우면 안 된다."""
    asyncio.run(db.update_party_memo("999", "기존 메모"))
    resp = client.post(
        "/api/internal/parties/999/reschedule",
        json={"discord_id": LEADER_ID, "scheduled_datetime": "2099-05-20T21:00"},
        headers=HEADERS,
    )
    assert resp.json()["success"] is True
    assert asyncio.run(db.get_party("999"))["memo"] == "기존 메모"
    # 사유 줄에 기존 메모를 다시 실어 보내지 않는다
    _, _, _, fake_user = fake_bot
    sent = [c.args[0] for c in fake_user.send.await_args_list]
    assert sent and all("기존 메모" not in s for s in sent)


def test_reschedule_with_explicit_null_memo_clears_it(client, fake_bot):
    asyncio.run(db.update_party_memo("999", "기존 메모"))
    resp = client.post(
        "/api/internal/parties/999/reschedule",
        json={"discord_id": LEADER_ID, "scheduled_datetime": "2099-05-20T21:00", "memo": None},
        headers=HEADERS,
    )
    assert resp.json()["success"] is True
    assert asyncio.run(db.get_party("999"))["memo"] is None


# ── 메모만 변경 ─────────────────────────────────────────────

def test_memo_update_by_leader_refreshes_embed_without_dm(client, fake_bot, monkeypatch):
    import bot.ui.views as views

    _, fake_channel, fake_message, fake_user = fake_bot
    send_dm = AsyncMock()
    monkeypatch.setattr(views, "_send_dm", send_dm)
    resp = client.post(
        "/api/internal/parties/999/memo",
        json={"discord_id": LEADER_ID, "memo": "  디코 음성 필수  "},
        headers=HEADERS,
    )
    body = resp.json()
    assert body["success"] is True and body["memo"] == "디코 음성 필수"
    assert asyncio.run(db.get_party("999"))["memo"] == "디코 음성 필수"
    fake_message.edit.assert_awaited()       # 디스코드 임베드 갱신
    send_dm.assert_not_awaited()             # DM 없음
    fake_user.send.assert_not_awaited()
    fake_channel.send.assert_not_awaited()   # 스레드 공지도 없음


def test_memo_empty_clears_memo(client, fake_bot):
    asyncio.run(db.update_party_memo("999", "기존 메모"))
    resp = client.post(
        "/api/internal/parties/999/memo", json={"discord_id": LEADER_ID, "memo": "  "}, headers=HEADERS
    )
    assert resp.json()["success"] is True
    assert asyncio.run(db.get_party("999"))["memo"] is None


def test_memo_rejected_for_non_leader(client, fake_bot):
    resp = client.post(
        "/api/internal/parties/999/memo", json={"discord_id": MEMBER_ID, "memo": "x"}, headers=HEADERS
    )
    body = resp.json()
    assert body["success"] is False and "파티장만" in body["reason"]
    assert asyncio.run(db.get_party("999"))["memo"] is None


def test_memo_rejected_when_party_ended(client, fake_bot):
    asyncio.run(db.disband_party("999"))
    resp = client.post(
        "/api/internal/parties/999/memo", json={"discord_id": LEADER_ID, "memo": "x"}, headers=HEADERS
    )
    assert resp.json()["success"] is False


def test_memo_by_admin_is_logged_leader_is_not(client, fake_bot, monkeypatch):
    import aiosqlite
    import config

    monkeypatch.setattr(config, "ADMIN_DISCORD_IDS", {"111"})
    client.post("/api/internal/parties/999/memo", json={"discord_id": LEADER_ID, "memo": "파티장"}, headers=HEADERS)
    resp = client.post("/api/internal/parties/999/memo", json={"discord_id": "111", "memo": "관리자"}, headers=HEADERS)
    assert resp.json()["success"] is True
    assert asyncio.run(db.get_party("999"))["memo"] == "관리자"

    async def actions():
        async with aiosqlite.connect(db.DB_PATH) as conn:
            cur = await conn.execute("SELECT actor_discord_id, action, source FROM admin_actions")
            return await cur.fetchall()

    rows = asyncio.run(actions())
    assert [(r[0], r[1]) for r in rows] == [("111", "party.memo")]
    assert rows[0][2] == "web"


# ── 파티장 위임 ─────────────────────────────────────────────

def test_transfer_leader_to_member(client, fake_bot):
    resp = client.post(
        "/api/internal/parties/999/transfer-leader",
        json={"discord_id": LEADER_ID, "new_leader_discord_id": MEMBER_ID},
        headers=HEADERS,
    )
    assert resp.json()["success"] is True
    party = asyncio.run(db.get_party("999"))
    assert party["leader_id"] == MEMBER_ID


def test_transfer_leader_rejects_non_member(client, fake_bot):
    resp = client.post(
        "/api/internal/parties/999/transfer-leader",
        json={"discord_id": LEADER_ID, "new_leader_discord_id": "999999"},
        headers=HEADERS,
    )
    body = resp.json()
    assert body["success"] is False
    assert "참여 중인 인원" in body["reason"]


# ── 난이도/숙련도 수정 ───────────────────────────────────────
# 아르모체(4막): 노말(min_level=1700, total_slots=8), 하드(min_level=1720, total_slots=8)
# 픽스처의 두 캐릭터는 둘 다 item_level=1710.0 — 노말은 통과하지만 하드는 미달.

def test_edit_proficiency_only_always_allowed_even_with_members_below_new_difficulty_level(client, fake_bot):
    """숙련도만 바꾸는 건 레벨/정원과 무관하게 항상 가능해야 한다(트라이→숙련 전환)."""
    resp = client.post(
        "/api/internal/parties/999/edit-difficulty",
        json={"discord_id": LEADER_ID, "difficulty": "노말", "proficiency": "트라이"},
        headers=HEADERS,
    )
    body = resp.json()
    assert body["success"] is True
    party = asyncio.run(db.get_party("999"))
    assert party["difficulty"] == "노말"
    assert party["proficiency"] == "트라이"


def test_edit_difficulty_blocks_when_member_under_new_min_level(client, fake_bot):
    resp = client.post(
        "/api/internal/parties/999/edit-difficulty",
        json={"discord_id": LEADER_ID, "difficulty": "하드", "proficiency": "숙련"},
        headers=HEADERS,
    )
    body = resp.json()
    assert body["success"] is False
    assert "입장 조건" in body["reason"] and "레벨 1720 필요" in body["reason"]
    party = asyncio.run(db.get_party("999"))
    assert party["difficulty"] == "노말"  # 변경 안 됨


def test_edit_difficulty_succeeds_when_all_members_meet_new_level(client, fake_bot):
    asyncio.run(db.update_character_cache(LEADER_ID, "워로드캐릭", item_level=1730.0, character_class="워로드"))
    asyncio.run(db.update_character_cache(MEMBER_ID, "발키리", item_level=1730.0, character_class="홀리나이트"))

    resp = client.post(
        "/api/internal/parties/999/edit-difficulty",
        json={"discord_id": LEADER_ID, "difficulty": "하드", "proficiency": "숙련"},
        headers=HEADERS,
    )
    body = resp.json()
    assert body["success"] is True
    party = asyncio.run(db.get_party("999"))
    assert party["difficulty"] == "하드"
    assert party["min_level"] == 1720


def test_admin_can_edit_difficulty_without_being_leader(client, fake_bot, monkeypatch):
    import config
    monkeypatch.setattr(config, "ADMIN_DISCORD_IDS", {"777"})

    resp = client.post(
        "/api/internal/parties/999/edit-difficulty",
        json={"discord_id": "777", "difficulty": "노말", "proficiency": "트라이"},
        headers=HEADERS,
    )
    assert resp.json()["success"] is True


def test_non_leader_cannot_edit_difficulty(client, fake_bot):
    resp = client.post(
        "/api/internal/parties/999/edit-difficulty",
        json={"discord_id": MEMBER_ID, "difficulty": "노말", "proficiency": "트라이"},
        headers=HEADERS,
    )
    body = resp.json()
    assert body["success"] is False
    assert "파티장만" in body["reason"]


def test_edit_difficulty_rejected_when_party_disbanded(client, fake_bot):
    asyncio.run(db.disband_party("999"))
    resp = client.post(
        "/api/internal/parties/999/edit-difficulty",
        json={"discord_id": LEADER_ID, "difficulty": "하드", "proficiency": "숙련"},
        headers=HEADERS,
    )
    body = resp.json()
    assert body["success"] is False
    assert "종료된 파티" in body["reason"]


# ── 난이도 수정 — 정원 변경 연쇄 결함 회귀 (A1~A4) ───────────────────
# 아르모체(4막)에 정원이 다른 난이도를 테스트 안에서 추가해 정원 확대/축소를 재현한다.

def _add_difficulty(name: str, total_slots: int, min_level: int = 1700):
    asyncio.run(db.add_difficulty("아르모체(4막)", name, min_level, total_slots, None, 2, 99))
    asyncio.run(raids_module.reload())


def _insert_slot(message_id: str, slot_number: int, discord_id: str, name: str):
    import aiosqlite

    async def run():
        async with aiosqlite.connect(db.DB_PATH) as conn:
            await conn.execute(
                "INSERT INTO party_slots (party_message_id, slot_number, discord_id, character_name, character_class, role) "
                "VALUES (?, ?, ?, ?, '워로드', 'dps')",
                (message_id, slot_number, discord_id, name),
            )
            await conn.commit()

    asyncio.run(run())


def test_edit_difficulty_reopens_full_party_when_capacity_grows(client, fake_bot):
    """2/2 완성 파티를 더 큰 정원으로 바꾸면 'full'이 풀려 다시 참여할 수 있어야 한다."""
    _add_difficulty("확장", total_slots=4)
    asyncio.run(
        db.create_party(
            message_id="1001", channel_id="557", guild_id="1", leader_id=LEADER_ID,
            raid_name="아르모체(4막)", difficulty="노말", proficiency="숙련",
            scheduled_time="05/20 20:00", scheduled_datetime="2026-05-20T20:00:00+09:00",
            total_slots=2, min_level=1700,
        )
    )
    asyncio.run(db.auto_assign_slot("1001", LEADER_ID, "워로드캐릭", "워로드", "dps", 2))
    asyncio.run(db.auto_assign_slot("1001", MEMBER_ID, "발키리", "홀리나이트", "support", 2))
    assert (asyncio.run(db.get_party("1001")))["status"] == "full"

    resp = client.post(
        "/api/internal/parties/1001/edit-difficulty",
        json={"discord_id": LEADER_ID, "difficulty": "확장", "proficiency": "숙련"},
        headers=HEADERS,
    )
    assert resp.json()["success"] is True
    party = asyncio.run(db.get_party("1001"))
    assert party["total_slots"] == 4
    assert party["status"] == "recruiting"


def test_edit_difficulty_marks_full_when_capacity_shrinks_to_member_count(client, fake_bot):
    _add_difficulty("소형", total_slots=2)
    resp = client.post(
        "/api/internal/parties/999/edit-difficulty",
        json={"discord_id": LEADER_ID, "difficulty": "소형", "proficiency": "숙련"},
        headers=HEADERS,
    )
    assert resp.json()["success"] is True
    assert (asyncio.run(db.get_party("999")))["status"] == "full"


def test_edit_difficulty_rejects_when_member_sits_outside_new_capacity(client, fake_bot):
    """인원 수는 맞아도 슬롯 번호가 새 정원을 넘으면(화면에서 사라지므로) 거부하고 누구인지 알려준다."""
    _add_difficulty("소형", total_slots=2)
    asyncio.run(db.leave_slot("999", MEMBER_ID))
    _insert_slot("999", 7, MEMBER_ID, "발키리")

    resp = client.post(
        "/api/internal/parties/999/edit-difficulty",
        json={"discord_id": LEADER_ID, "difficulty": "소형", "proficiency": "숙련"},
        headers=HEADERS,
    )
    body = resp.json()
    assert body["success"] is False
    assert "7번 슬롯 발키리" in body["reason"]
    assert (asyncio.run(db.get_party("999")))["difficulty"] == "노말"


def test_edit_difficulty_rejects_when_pending_invite_sits_outside_new_capacity(client, fake_bot):
    _add_difficulty("소형", total_slots=2)
    asyncio.run(db.leave_slot("999", MEMBER_ID))
    asyncio.run(db.create_invite("999", "444", 6))

    resp = client.post(
        "/api/internal/parties/999/edit-difficulty",
        json={"discord_id": LEADER_ID, "difficulty": "소형", "proficiency": "숙련"},
        headers=HEADERS,
    )
    body = resp.json()
    assert body["success"] is False
    assert "6번 슬롯 초대 대기" in body["reason"]


def test_invite_rejects_slot_number_outside_capacity(client, fake_bot):
    asyncio.run(db.set_user_api_key("444", "dummy-key-3"))
    resp = client.post(
        "/api/internal/parties/999/invite",
        json={"discord_id": LEADER_ID, "target_discord_id": "444", "slot_number": 99},
        headers=HEADERS,
    )
    body = resp.json()
    assert body["success"] is False
    assert "슬롯 번호는 1~8" in body["reason"]
    assert asyncio.run(db.get_reserved_slots("999")) == {}


# ── 관리자 전용: 파티 종료(스레드 유지) / 스레드 잠금 해제 / 파티원 DM ─────

@pytest.fixture()
def admin(monkeypatch):
    import config
    monkeypatch.setattr(config, "ADMIN_DISCORD_IDS", {"777"})
    return "777"


def test_admin_disband_keeps_party_row_and_marks_disbanded(client, fake_bot, admin):
    _, fake_channel, _, _ = fake_bot
    resp = client.post("/api/internal/admin/parties/999/disband", json={"discord_id": admin}, headers=HEADERS)
    assert resp.json()["success"] is True
    party = asyncio.run(db.get_party("999"))
    assert party is not None and party["status"] == "disbanded"
    assert not fake_channel.delete.called  # 취소와 달리 스레드는 남긴다
    week = db.get_week_key_for_dt("2026-05-20T20:00:00+09:00")
    assert asyncio.run(db.get_completions(LEADER_ID, "워로드캐릭", week)) == set()  # 클리어 체크 없음


def test_admin_disband_rejects_leader_who_is_not_admin(client, fake_bot, admin):
    resp = client.post("/api/internal/admin/parties/999/disband", json={"discord_id": LEADER_ID}, headers=HEADERS)
    assert resp.json()["success"] is False
    assert (asyncio.run(db.get_party("999")))["status"] == "recruiting"


def test_admin_unlock_reopens_thread(client, fake_bot, admin):
    _, fake_channel, _, _ = fake_bot
    resp = client.post("/api/internal/admin/parties/999/unlock", json={"discord_id": admin}, headers=HEADERS)
    assert resp.json()["success"] is True
    fake_channel.edit.assert_awaited_with(archived=False, locked=False)


def test_admin_notify_dms_every_member(client, fake_bot, admin):
    _, _, _, fake_user = fake_bot
    resp = client.post(
        "/api/internal/admin/parties/999/notify",
        json={"discord_id": admin, "content": "오늘 8시 집합"}, headers=HEADERS,
    )
    body = resp.json()
    assert body["success"] is True
    assert body["sent"] == 2 and body["total"] == 2
    assert fake_user.send.await_count == 2


def test_admin_notify_rejects_empty_content(client, fake_bot, admin):
    resp = client.post(
        "/api/internal/admin/parties/999/notify",
        json={"discord_id": admin, "content": "   "}, headers=HEADERS,
    )
    assert resp.json()["success"] is False
