"""관리자 모드가 꺼진 관리자는 남의 공대에 파티장 동작을 할 수 없다(켜면 된다, 본인 공대는 항상 된다)."""
import httpx
import pytest
import respx

from webapp import config
from webapp.tests.conftest import log_in, toast_of

BOT = "http://bot-server.internal/api/internal"
ACTIONS = [
    ("close", {}),
    ("reopen", {}),
    ("clear", {}),
    ("cancel", {"reason": "x"}),
    ("kick", {"target_discord_id": "222"}),
    ("reschedule", {"scheduled_datetime": "2026-12-30T21:00"}),
    ("memo", {"memo": "x"}),
    ("transfer-leader", {"new_leader_discord_id": "222"}),
    ("edit-difficulty", {"difficulty": "하드", "proficiency": "숙련"}),
    ("invite", {"target_discord_id": "222", "slot_number": "2"}),
    ("invite-guest", {"target_discord_id": "222", "slot_number": "2"}),
    ("invite/cancel", {"target_discord_id": "222"}),
    ("invite/hold", {"target_discord_id": "222"}),
]


def _party(leader_id: str) -> dict:
    return {"message_id": "m1", "leader_id": leader_id, "status": "recruiting", "slots": []}


def _mock_bot(leader_id: str):
    respx.get(f"{BOT}/parties/m1").mock(return_value=httpx.Response(200, json=_party(leader_id)))
    return respx.post(url__startswith=f"{BOT}/parties/m1/").mock(
        return_value=httpx.Response(200, json={"success": True})
    )


@pytest.mark.parametrize("action,form", ACTIONS)
def test_admin_with_mode_off_cannot_act_on_others_party(client, monkeypatch, action, form):
    monkeypatch.setattr(config, "ADMIN_DISCORD_IDS", {"900"})
    with respx.mock:
        log_in(client, discord_id="900", admin_mode=False)
        bot_action = _mock_bot(leader_id="555")
        resp = client.post(f"/parties/m1/{action}", data=form, headers={"Accept": "text/html"})
    assert bot_action.call_count == 0
    assert resp.status_code == 303 and resp.headers["location"].startswith("/main")
    assert "관리자 모드" in toast_of(resp.headers["location"])[0]


def test_admin_with_mode_off_cannot_open_guest_invite_form(client, monkeypatch):
    monkeypatch.setattr(config, "ADMIN_DISCORD_IDS", {"900"})
    with respx.mock:
        log_in(client, discord_id="900", admin_mode=False)
        respx.get(f"{BOT}/parties/m1").mock(return_value=httpx.Response(200, json=_party("555")))
        candidates = respx.get(url__startswith=f"{BOT}/parties/m1/guest").mock(
            return_value=httpx.Response(200, json={"success": True, "candidates": [], "available_slots": []})
        )
        resp = client.get("/parties/m1/guest-invite", headers={"HX-Request": "true"})
    assert resp.status_code == 403 and candidates.call_count == 0


def test_admin_with_mode_off_still_manages_own_party(client, monkeypatch):
    monkeypatch.setattr(config, "ADMIN_DISCORD_IDS", {"900"})
    with respx.mock:
        log_in(client, discord_id="900", admin_mode=False)
        bot_action = _mock_bot(leader_id="900")
        resp = client.post("/parties/m1/close")
    assert bot_action.call_count == 1
    assert resp.headers["location"].startswith("/parties/m1")


def test_admin_with_mode_on_can_act_on_others_party(client, monkeypatch):
    monkeypatch.setattr(config, "ADMIN_DISCORD_IDS", {"900"})
    with respx.mock:
        log_in(client, discord_id="900", admin_mode=True)
        bot_action = _mock_bot(leader_id="555")
        client.post("/parties/m1/close")
    assert bot_action.call_count == 1


def test_member_is_not_slowed_by_extra_party_lookup(client):
    """관리자가 아닌 유저는 예전과 같이 봇이 판정한다(추가 조회 없음)."""
    with respx.mock:
        log_in(client, discord_id="111")
        lookup = respx.get(f"{BOT}/parties/m1").mock(return_value=httpx.Response(200, json=_party("555")))
        bot_action = respx.post(f"{BOT}/parties/m1/close").mock(
            return_value=httpx.Response(200, json={"success": False, "reason": "파티장만 사용할 수 있습니다."})
        )
        client.post("/parties/m1/close")
    assert lookup.call_count == 0 and bot_action.call_count == 1
