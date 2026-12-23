"""알림 설정 격자 — 렌더(없는 난이도 빈칸), 켜기/끄기가 기존 추가/삭제를 부르는지, 실패 응답 모양."""
import asyncio
import json

import httpx
import respx

from webapp import notification_store
from webapp.routes.feat_alert_grid import build_grid, plan_change
from webapp.tests.conftest import log_in

BOT = "http://bot-server.internal/api/internal"
RAIDS = {
    "세르카": {"is_active": True, "difficulties": {"노말": {}, "하드": {}, "나이트메어": {}}},
    "종막": {"is_active": True, "difficulties": {"노말": {}, "하드": {}}},
    "옛 레이드": {"is_active": False, "difficulties": {"노말": {}}},
}


def _mock_settings(subs=None):
    respx.get(f"{BOT}/raids").mock(return_value=httpx.Response(200, json=RAIDS))
    respx.get(f"{BOT}/subscriptions").mock(return_value=httpx.Response(200, json=subs or []))
    respx.get(f"{BOT}/preferences").mock(return_value=httpx.Response(200, json={"pre_notify_hours": 0.0, "choices": [0.0]}))


# ── 격자 만들기 ──────────────────────────────────────────

def test_build_grid_blank_for_missing_difficulty_and_all_entry():
    g = build_grid(RAIDS, [{"raid_name": "종막", "difficulty": "전체"}, {"raid_name": "옛 레이드", "difficulty": "노말"}], "dm")
    assert g["columns"] == ["노말", "하드", "나이트메어"]
    rows = {r["raid"]: r for r in g["rows"]}
    assert "옛 레이드" not in rows  # 비활성은 격자에서 빠지고
    assert [e["raid_name"] for e in g["others"]] == ["옛 레이드"]  # 따로 삭제 버튼으로
    jong = rows["종막"]
    assert [c["available"] for c in jong["cells"]] == [True, True, False]  # 나이트메어 없음 → 빈칸
    assert jong["all_on"] and all(c["on"] for c in jong["cells"] if c["available"])
    assert not rows["세르카"]["all_on"]


def test_plan_change_rules():
    diffs = ["노말", "하드"]
    assert plan_change(set(), diffs, "dm", None, True) == (["전체"], [])  # 줄 켜기 = 전체 하나
    assert plan_change({"노말"}, diffs, "dm", None, True) == (["전체"], ["노말"])
    assert plan_change({"전체"}, diffs, "dm", None, False) == ([], ["전체"])
    assert plan_change({"전체"}, diffs, "dm", "하드", False) == (["노말"], ["전체"])  # 전체를 풀어 남은 것만
    assert plan_change({"노말"}, diffs, "dm", "하드", True) == (["하드"], [])
    assert plan_change({""}, diffs, "web", "노말", False) == (["하드"], [""])  # 웹은 ""가 모든 난이도


# ── 렌더 ─────────────────────────────────────────────────

def test_settings_renders_grids_with_blank_cells(client):
    with respx.mock:
        log_in(client)
        _mock_settings(subs=[{"raid_name": "세르카", "difficulty": "하드", "created_at": "x"}])
        resp = client.get("/settings")
    body = resp.text
    assert resp.status_code == 200
    assert 'data-agrid="web"' in body and 'data-agrid="dm"' in body
    assert body.count('class="agrid-na"') == 2  # 종막 나이트메어 × (웹, DM)
    assert 'value="0:하드:세르카"' in body  # DM 세르카 하드 켜짐(누르면 끔)
    assert 'value="1::종막"' in body  # 줄 전체 켜기 버튼
    assert "/static/pages/alert-grid.js" in body
    assert "지금은 전체 레이드의 알림을 받고 있습니다" in body  # 웹 필터가 비어 있음


# ── 켜기/끄기 ───────────────────────────────────────────

def _toggle(client, payload, subs_sequence=None, add=None, remove=None):
    with respx.mock:
        log_in(client)
        respx.get(f"{BOT}/raids").mock(return_value=httpx.Response(200, json=RAIDS))
        respx.get(f"{BOT}/subscriptions").mock(side_effect=[httpx.Response(200, json=s) for s in (subs_sequence or [[], []])])
        add_r = respx.post(f"{BOT}/subscriptions").mock(return_value=add or httpx.Response(200, json={"success": True}))
        rem_r = respx.post(f"{BOT}/subscriptions/remove").mock(return_value=remove or httpx.Response(200, json={"success": True}))
        resp = client.post("/settings/alert-grid/toggle", json=payload, headers={"Accept": "application/json"})
    return resp, add_r, rem_r


def test_dm_chip_on_calls_existing_add(client):
    resp, add_r, rem_r = _toggle(
        client, {"kind": "dm", "raid_name": "세르카", "difficulty": "하드", "on": True},
        subs_sequence=[[], [{"raid_name": "세르카", "difficulty": "하드"}]],
    )
    data = resp.json()
    assert data["success"] is True and data["on"] == ["하드"] and data["count"] == 1
    assert json.loads(add_r.calls.last.request.content) == {"discord_id": "111", "raid_name": "세르카", "difficulty": "하드"}
    assert not rem_r.called


def test_dm_row_off_calls_existing_remove(client):
    resp, add_r, rem_r = _toggle(
        client, {"kind": "dm", "raid_name": "종막", "difficulty": None, "on": False},
        subs_sequence=[[{"raid_name": "종막", "difficulty": "전체"}], []],
    )
    assert resp.json()["success"] is True and resp.json()["on"] == []
    assert json.loads(rem_r.calls.last.request.content)["difficulty"] == "전체"
    assert not add_r.called


def test_dm_failure_returns_reason_and_actual_state(client):
    resp, _, _ = _toggle(
        client, {"kind": "dm", "raid_name": "세르카", "difficulty": "노말", "on": True},
        subs_sequence=[[], []], add=httpx.Response(200, json={"success": False, "reason": "존재하지 않는 난이도입니다."}),
    )
    data = resp.json()
    assert data["success"] is False and data["reason"] == "존재하지 않는 난이도입니다."
    assert data["on"] == [] and data["raid_name"] == "세르카"  # 화면은 이 상태로 되돌린다


def test_unknown_difficulty_rejected(client):
    resp, add_r, _ = _toggle(client, {"kind": "dm", "raid_name": "종막", "difficulty": "나이트메어", "on": True})
    assert resp.status_code == 400
    assert resp.json()["success"] is False and resp.json()["reason"]
    assert not add_r.called


def test_bot_down_returns_json_failure(client):
    with respx.mock:
        log_in(client)
        respx.get(f"{BOT}/raids").mock(return_value=httpx.Response(200, json=RAIDS))
        respx.get(f"{BOT}/subscriptions").mock(side_effect=httpx.ConnectError("down"))
        resp = client.post("/settings/alert-grid/toggle", json={"kind": "dm", "raid_name": "종막", "difficulty": "노말", "on": True},
                           headers={"Accept": "application/json"})
    assert resp.status_code == 502
    assert resp.json()["success"] is False and "봇 서버" in resp.json()["reason"]


def test_web_filter_toggle_uses_notification_store(client):
    with respx.mock:
        log_in(client)
        respx.get(f"{BOT}/raids").mock(return_value=httpx.Response(200, json=RAIDS))
        on = client.post("/settings/alert-grid/toggle", json={"kind": "web", "raid_name": "세르카", "difficulty": None, "on": True},
                         headers={"Accept": "application/json"}).json()
        off = client.post("/settings/alert-grid/toggle", json={"kind": "web", "raid_name": "세르카", "difficulty": "하드", "on": False},
                          headers={"Accept": "application/json"}).json()
    assert on["success"] and on["on"] == ["노말", "하드", "나이트메어"]
    assert off["success"] and off["on"] == ["노말", "나이트메어"]
    filters = asyncio.run(notification_store.get_preferences("111"))["raid_filters"]
    assert sorted(f["difficulty"] for f in filters) == ["나이트메어", "노말"]


def test_form_post_without_js_redirects_with_toast(client):
    with respx.mock:
        log_in(client)
        respx.get(f"{BOT}/raids").mock(return_value=httpx.Response(200, json=RAIDS))
        resp = client.post("/settings/alert-grid/toggle", data={"kind": "web", "cell": "1:하드:종막"})
    assert resp.status_code == 303
    assert resp.headers["location"].startswith("/settings?toast=")
    filters = asyncio.run(notification_store.get_preferences("111"))["raid_filters"]
    assert filters == [{"raid_name": "종막", "difficulty": "하드"}]


def test_companion_only_difficulty_has_no_cell_but_saved_entry_can_be_removed():
    raids = {"세르카": {"is_active": True, "difficulties": {"노말": {"party_mode": False}, "하드": {"party_mode": True}}}}
    g = build_grid(raids, [{"raid_name": "세르카", "difficulty": "노말"}, {"raid_name": "세르카", "difficulty": "하드"}], "dm")
    assert g["columns"] == ["하드"]
    assert [e["difficulty"] for e in g["others"]] == ["노말"]
    assert build_grid(raids, [{"raid_name": "세르카", "difficulty": None}], "web")["others"] == []  # 모든 난이도
