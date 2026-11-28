"""캘린더에서 일정 옮기기 — 파티장 표시, 옮기기 엔드포인트(기존 일정 변경 호출), 리셋 경고 계산."""
import datetime as dt_module
import json
from datetime import datetime

import httpx
import respx

import webapp.routes.calendar as calendar_route
from webapp.format import KST
from webapp.routes.feat_calendar_move import reset_crossing, week_start_of
from webapp.tests.conftest import log_in

BOT = "http://bot-server.internal/api/internal"
CALENDAR_URL = f"{BOT}/parties/calendar"
MOVABLE_URL = f"{BOT}/calendar-move/movable"

PARTIES = [
    {"message_id": "mine", "raid_name": "카멘", "difficulty": "노말", "proficiency": "숙련",
     "scheduled_time": "05/16 20:00", "scheduled_datetime": "2026-05-16T20:00:00+09:00",
     "status": "recruiting", "total_slots": 8, "slot_count": 3},
    {"message_id": "theirs", "raid_name": "종막", "difficulty": "하드", "proficiency": "숙련",
     "scheduled_time": "05/17 21:00", "scheduled_datetime": "2026-05-17T21:00:00+09:00",
     "status": "recruiting", "total_slots": 8, "slot_count": 5},
]


class _FrozenDateTime(dt_module.datetime):
    @classmethod
    def now(cls, tz=None):
        return cls(2026, 5, 15, 12, 0, tzinfo=tz)


def _render(client, monkeypatch, movable, view="month"):
    monkeypatch.setattr(calendar_route, "datetime", _FrozenDateTime)
    with respx.mock:
        log_in(client)
        respx.get(CALENDAR_URL).mock(return_value=httpx.Response(200, json=PARTIES))
        route = respx.get(MOVABLE_URL).mock(return_value=movable)
        resp = client.get(f"/calendar?view={view}")
    return resp, route


def test_calendar_marks_only_my_parties_as_movable(client, monkeypatch):
    resp, route = _render(client, monkeypatch, httpx.Response(200, json=[{"message_id": "mine", "member_count": 2}]))
    assert resp.status_code == 200
    assert route.calls.last.request.url.params["discord_id"] == "111"
    body = resp.text
    assert body.count('data-move-id=') == 1
    assert 'data-move-id="mine"' in body and 'data-move-members="2"' in body
    assert 'data-move-date="2026-05-16"' in body and 'data-move-time="20:00"' in body
    assert 'data-move-id="theirs"' not in body  # 남의 공대는 끌 수 없음
    assert body.count('draggable="true"') == 1
    assert "/static/pages/calendar-move.js" in body
    assert 'data-date="2026-05-16"' in body  # 놓을 칸에 날짜


def test_calendar_week_view_marks_movable_too(client, monkeypatch):
    resp, _ = _render(client, monkeypatch, httpx.Response(200, json=[{"message_id": "mine", "member_count": 0}]), view="week")
    assert 'data-move-id="mine"' in resp.text
    assert 'data-date="2026-05-16"' in resp.text


def test_calendar_without_my_parties_has_no_move_ui(client, monkeypatch):
    resp, _ = _render(client, monkeypatch, httpx.Response(200, json=[]))
    assert "data-move-id" not in resp.text
    assert "calendar-move.js" not in resp.text


def test_calendar_still_renders_when_movable_lookup_fails(client, monkeypatch):
    resp, _ = _render(client, monkeypatch, httpx.Response(500, text="boom"))
    assert resp.status_code == 200
    assert "카멘 노말" in resp.text
    assert "data-move-id" not in resp.text


# ── POST /calendar/move ─────────────────────────────────

def _party(leader="111"):
    return {"message_id": "mine", "leader_id": leader, "status": "recruiting",
            "scheduled_datetime": "2026-05-16T20:00:00+09:00", "raid_name": "카멘", "difficulty": "노말"}


def _move(client, party, reschedule=None, body=None):
    with respx.mock:
        log_in(client)
        respx.get(f"{BOT}/parties/mine").mock(return_value=httpx.Response(200, json=party))
        resched = respx.post(f"{BOT}/parties/mine/reschedule").mock(
            return_value=reschedule or httpx.Response(200, json={"success": True, "reason": None, "scheduled_time": "05/19(화) 21:00"})
        )
        resp = client.post("/calendar/move", json=body or {"message_id": "mine", "date": "2026-05-19", "time": "21:00"},
                           headers={"Accept": "application/json"})
    return resp, resched


def test_move_calls_existing_reschedule(client):
    resp, resched = _move(client, _party())
    assert resp.status_code == 200
    data = resp.json()
    assert data["success"] is True and "05/19(화) 21:00" in data["message"]
    assert resched.called
    sent = json.loads(resched.calls.last.request.content)
    assert sent == {"discord_id": "111", "scheduled_datetime": "2026-05-19T21:00:00"}  # memo는 빼서 기존 메모 유지
    assert data["reset_warning"] is None  # 토(16일) → 화(19일)는 같은 주


def test_move_across_reset_returns_warning(client):
    resp, resched = _move(client, _party(), body={"message_id": "mine", "date": "2026-05-20", "time": "21:00"})
    assert resched.called  # 막지는 않는다(기존 일정 변경과 같은 규칙) — 경고만
    assert "다음 주" in resp.json()["reset_warning"]


def test_move_rejects_non_leader(client):
    resp, resched = _move(client, _party(leader="999"))
    assert resp.status_code == 403
    assert resp.json() == {"success": False, "reason": "파티장만 일정을 옮길 수 있습니다."}
    assert not resched.called


def test_move_passes_through_bot_failure(client):
    resp, _ = _move(client, _party(), reschedule=httpx.Response(200, json={"success": False, "reason": "과거 날짜로는 변경할 수 없습니다."}))
    assert resp.json() == {"success": False, "reason": "과거 날짜로는 변경할 수 없습니다."}


def test_move_rejects_bad_input(client):
    resp, resched = _move(client, _party(), body={"message_id": "mine", "date": "05/19", "time": "21:00"})
    assert resp.status_code == 400 and resp.json()["success"] is False
    assert not resched.called


def test_move_form_post_redirects_with_toast(client):
    with respx.mock:
        log_in(client)
        respx.get(f"{BOT}/parties/mine").mock(return_value=httpx.Response(200, json=_party()))
        respx.post(f"{BOT}/parties/mine/reschedule").mock(
            return_value=httpx.Response(200, json={"success": True, "scheduled_time": "05/19 21:00"}))
        resp = client.post("/calendar/move", data={"message_id": "mine", "date": "2026-05-19", "time": "21:00",
                                                   "back": "/calendar?view=week"})
    assert resp.status_code == 303
    assert resp.headers["location"].startswith("/calendar?view=week&toast=")


# ── 주간 리셋(수요일 06:00 KST) ─────────────────────────

def _k(*a):
    return datetime(*a, tzinfo=KST)


def test_week_start_is_wednesday_0600():
    assert week_start_of(_k(2026, 5, 20, 5, 59)) == _k(2026, 5, 13, 6, 0)  # 수요일 06시 전은 지난 주
    assert week_start_of(_k(2026, 5, 20, 6, 0)) == _k(2026, 5, 20, 6, 0)
    assert week_start_of(_k(2026, 5, 16, 20, 0)) == _k(2026, 5, 13, 6, 0)


def test_reset_crossing():
    sat = _k(2026, 5, 16, 20, 0)
    assert reset_crossing(sat, _k(2026, 5, 19, 21, 0)) is None  # 같은 주(화요일)
    assert reset_crossing(sat, _k(2026, 5, 20, 5, 0)) is None  # 수요일 06시 전까지는 같은 주
    assert "다음 주" in reset_crossing(sat, _k(2026, 5, 20, 21, 0))
    assert "지난 주" in reset_crossing(sat, _k(2026, 5, 13, 5, 0))
