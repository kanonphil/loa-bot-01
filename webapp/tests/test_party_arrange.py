"""공대 상세 "자리 배치" — 저장 라우트(feat_party_arrange)·버튼 노출·끌어서 초대가 기존 초대 API를 쓰는지."""
import json
from pathlib import Path

import httpx
import respx

from webapp import config
from webapp.tests.conftest import log_in
from webapp.tests.test_party_pages import B, _detail, party, slot

STATIC = Path(__file__).resolve().parents[1] / "static" / "pages"


def _arrange(client, discord_id="111", body=None, bot_reply=None, admin=False, admin_mode=True):
    with respx.mock:
        if admin:
            config.ADMIN_DISCORD_IDS = {discord_id}
        try:
            log_in(client, discord_id=discord_id, admin_mode=admin_mode)
            route = respx.post(f"{B}/parties/p1/arrange").mock(
                return_value=httpx.Response(200, json=bot_reply or {"success": True, "reason": None, "changed": 2})
            )
            resp = client.post("/parties/p1/arrange", json=body if body is not None else {"slots": {"1": "222", "2": None, "5": "111"}},
                               headers={"Accept": "application/json"})
            return resp, route
        finally:
            config.ADMIN_DISCORD_IDS = set()


def test_arrange_forwards_whole_table_to_bot(client):
    resp, route = _arrange(client)
    assert resp.status_code == 200
    assert resp.json() == {"success": True, "reason": None, "changed": 2}
    sent = json.loads(route.calls.last.request.content)
    assert sent == {"discord_id": "111", "slots": {"1": "222", "2": None, "5": "111"}, "admin_mode": False}


def test_arrange_passes_admin_mode_only_when_on(client):
    _, route = _arrange(client, discord_id="900", admin=True)
    assert json.loads(route.calls.last.request.content)["admin_mode"] is True
    _, route = _arrange(client, discord_id="900", admin=True, admin_mode=False)
    assert json.loads(route.calls.last.request.content)["admin_mode"] is False


def test_arrange_relays_bot_refusal(client):
    resp, _ = _arrange(client, bot_reply={"success": False, "reason": "공대 인원이 바뀌었습니다. 새로 불러온 뒤 다시 배치해 주세요."})
    assert resp.json()["success"] is False and "공대 인원이 바뀌었습니다" in resp.json()["reason"]


def test_arrange_rejects_malformed_body(client):
    for bad in ({}, {"slots": []}, {"slots": {"x": "1"}}, {"slots": {"1": 5}}):
        resp, route = _arrange(client, body=bad)
        assert resp.status_code == 400 and resp.json()["success"] is False
        assert not route.called


def test_arrange_bot_down_is_json_error(client):
    with respx.mock:
        log_in(client)
        respx.post(f"{B}/parties/p1/arrange").mock(side_effect=httpx.ConnectError("down"))
        resp = client.post("/parties/p1/arrange", json={"slots": {"1": "111"}})
    assert resp.status_code == 502 and resp.json()["success"] is False


def test_arrange_requires_login(client):
    resp = client.post("/parties/p1/arrange", json={"slots": {"1": "111"}}, follow_redirects=False)
    assert resp.status_code in (302, 303, 307, 401)


# ── 화면: 버튼은 파티장(또는 관리자 모드)에게만 ─────────────────

def _leader_party(**kw):
    p = party("p1", slots=[slot(1, "111", "내캐릭", "support", "바드"), slot(5, "333", "멤버둘")], **kw)
    p["leader_id"] = "111"
    return p


def test_leader_sees_arrange_button_panel_and_pool_data(client):
    body = _detail(client, _leader_party(), invitable={"success": True, "users": [{"discord_id": "9", "representative": "후보"}], "available_slots": [2, 3]}).text
    assert "data-pa-open" in body and 'id="pa-panel"' in body and "party-arrange.js" in body
    assert 'data-slot="5"' in body and 'data-role="support"' in body and "data-leader" in body
    data = body.split('id="pa-data">', 1)[1].split("</script>", 1)[0]
    parsed = json.loads(data)
    assert parsed["users"] == [{"discord_id": "9", "representative": "후보"}] and parsed["invitable_slots"] == [2, 3]


def test_member_does_not_see_arrange(client):
    p = party("p1", slots=[slot(1, "222", "파티장"), slot(2, "111", "나")])
    body = _detail(client, p).text
    assert "data-pa-open" not in body and 'id="pa-panel"' not in body and "party-arrange.js" not in body


def test_admin_mode_sees_arrange_on_others_party(client):
    p = party("p1", slots=[slot(1, "222", "파티장")])
    body = _detail(client, p, discord_id="900", admin=True).text
    assert "data-pa-open" in body and "party-arrange.js" in body


def test_ended_party_has_no_arrange(client):
    p = _leader_party(status="disbanded", cleared_at="2026-05-20T22:00:00+09:00")
    body = _detail(client, p).text
    assert "data-pa-open" not in body


def test_closed_party_still_has_arrange(client):
    body = _detail(client, _leader_party(status="closed")).text
    assert "data-pa-open" in body


# ── 끌어서 초대: 기존 초대 API를 그대로 부른다 ─────────────────

def test_drag_invite_uses_existing_invite_endpoint():
    js = (STATIC / "party-arrange.js").read_text(encoding="utf-8")
    assert '"/invite"' in js and "target_discord_id" in js and "slot_number" in js
    assert '"/arrange"' in js


def test_existing_invite_route_answers_fetch_with_redirect_carrying_result(client):
    """끌어서 초대는 fetch로 기존 /invite를 부르고, 303 주소의 toast / join_error로 결과를 읽는다."""
    with respx.mock:
        log_in(client)
        route = respx.post(f"{B}/parties/p1/invite").mock(return_value=httpx.Response(200, json={"success": True, "reason": None}))
        ok = client.post("/parties/p1/invite", data={"target_discord_id": "9", "slot_number": "3"},
                         headers={"X-Requested-With": "fetch"}, follow_redirects=False)
        route.mock(return_value=httpx.Response(200, json={"success": False, "reason": "이미 사용 중인 슬롯입니다."}))
        bad = client.post("/parties/p1/invite", data={"target_discord_id": "9", "slot_number": "3"},
                          headers={"X-Requested-With": "fetch"}, follow_redirects=False)
    assert json.loads(route.calls[0].request.content) == {"discord_id": "111", "target_discord_id": "9", "slot_number": 3}
    assert ok.status_code == 303 and "toast=" in ok.headers["location"]
    assert bad.status_code == 303 and "join_error=" in bad.headers["location"]
