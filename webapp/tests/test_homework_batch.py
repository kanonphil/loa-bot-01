"""숙제 묶음 저장 웹 라우트 — 홈 문지르기(POST /raid-check/batch)와 관리자 숙제 격자(/admin/completions).
봇 서버는 respx로 모킹."""
import json

import httpx
import respx

from webapp import config
from webapp.tests.conftest import log_in
from webapp.tests.test_home_route import get_home

B = "http://bot-server.internal/api/internal"
BATCH = f"{B}/homework/batch"

RAIDS = {
    "종막": {
        "short_name": "종막", "icon": "x", "category": "카제로스", "is_extreme": False, "is_active": True,
        "available_from": None, "available_until": None,
        "difficulties": {"노말": {"min_level": 1690}, "하드": {"min_level": 1710}},
    },
    "아르모체(4막)": {
        "short_name": "4막", "icon": "x", "category": "카제로스", "is_extreme": False, "is_active": True,
        "available_from": None, "available_until": None,
        "difficulties": {"노말": {"min_level": 1700}, "하드": {"min_level": 1720}},
    },
    "카멘 익스트림": {
        "short_name": "익스", "icon": "x", "category": "익스", "is_extreme": True, "is_active": True,
        "available_from": None, "available_until": None, "difficulties": {"노말": {"min_level": 1700}},
    },
}
CHARS = [
    {"character_name": "발키리", "character_class": "워로드", "item_level": 1725.0},
    {"character_name": "바드", "character_class": "바드", "item_level": 1705.0},
]


def _mock_self(bot_results=None):
    respx.get(f"{B}/user-characters-grouped").mock(return_value=httpx.Response(200, json=CHARS))
    respx.get(f"{B}/raids").mock(return_value=httpx.Response(200, json=RAIDS))
    respx.get(f"{B}/raid-categories").mock(return_value=httpx.Response(200, json=[{"name": "카제로스", "sort_order": 0, "is_extreme": 0}]))
    respx.get(f"{B}/completions").mock(return_value=httpx.Response(200, json={"week_key": "w", "completions": ["종막_노말"]}))
    respx.get(f"{B}/raid-selection").mock(return_value=httpx.Response(200, json={"customized": False, "selected_raids": []}))
    return respx.post(BATCH).mock(return_value=httpx.Response(200, json=bot_results))


def _it(char, raid="종막", diff="노말", done=True):
    return {"character_name": char, "raid_name": raid, "difficulty": diff, "done": done}


def _ok(item, changed=True):
    return {**item, "success": True, "changed": changed, "reason": None}


# ── 홈 문지르기 ───────────────────────────────────────────

def test_home_tiles_and_chips_are_scrubbable(client):
    body = get_home(client).text
    # 캐릭터별 칸 묶음과 레이드별 칩 묶음 둘 다 문지르기 대상, 익스트림 줄은 아님
    assert body.count('<div class="hw-tiles" data-hw-scrub>') == 1
    assert body.count('<div class="hw-chips" data-hw-scrub>') >= 1
    assert 'data-hw-item data-char="발키리"' in body and "data-hw-hit" in body


def test_batch_sends_one_request_and_returns_progress(client):
    items = [_it("발키리"), _it("바드"), _it("발키리", "아르모체(4막)", "하드")]
    with respx.mock:
        log_in(client)
        route = _mock_self({"success": True, "results": [_ok(i) for i in items], "saved": 3, "failed": 0})
        resp = client.post("/raid-check/batch", json={"items": items}, headers={"Accept": "application/json"})
    data = resp.json()
    assert resp.status_code == 200 and data["success"] is True and data["saved"] == 3 and data["failed"] == 0
    assert route.call_count == 1
    sent = json.loads(route.calls[0].request.content)
    assert sent == {"discord_id": "111", "items": items}
    assert set(data["characters"]) == {"발키리", "바드"}
    assert data["characters"]["발키리"]["completions"] == ["종막_노말"]
    assert isinstance(data["characters"]["발키리"]["total"], int)


def test_batch_filters_invalid_cells_before_bot(client):
    items = [
        _it("발키리"),
        _it("남의캐릭"),                        # 남의 캐릭터
        _it("바드", "아르모체(4막)", "하드"),     # 1705 < 1720 입장 불가
        _it("발키리", "카멘 익스트림", "노말"),    # 익스트림은 원정대 단위 — 묶음으로 못 켠다
    ]
    with respx.mock:
        log_in(client)
        route = _mock_self({"success": True, "results": [_ok(items[0])], "saved": 1, "failed": 0})
        data = client.post("/raid-check/batch", json={"items": items}).json()
    sent = json.loads(route.calls[0].request.content)["items"]
    assert sent == [items[0]]  # 걸러진 칸은 봇까지 가지 않는다
    assert [r["success"] for r in data["results"]] == [True, False, False, False]
    assert "본인" in data["results"][1]["reason"]
    assert data["results"][2]["reason"] == data["results"][3]["reason"] == "체크할 수 없는 레이드입니다."
    assert data["success"] is True and data["failed"] == 3


def test_batch_all_invalid_skips_bot(client):
    with respx.mock:
        log_in(client)
        route = _mock_self({})
        data = client.post("/raid-check/batch", json={"items": [_it("남의캐릭")]}).json()
    assert route.call_count == 0
    assert data["success"] is False and "본인" in data["reason"]


def test_batch_bot_partial_failure_passes_through(client):
    items = [_it("발키리"), _it("바드")]
    bot = {"success": True, "results": [_ok(items[0]), {**items[1], "success": False, "changed": False, "reason": "저장하지 못했습니다."}]}
    with respx.mock:
        log_in(client)
        _mock_self(bot)
        data = client.post("/raid-check/batch", json={"items": items}).json()
    assert [r["success"] for r in data["results"]] == [True, False]
    assert list(data["characters"]) == ["발키리"]


def test_batch_rejects_bad_body(client):
    with respx.mock:
        log_in(client)
        for body in ({}, {"items": []}, {"items": [{"character_name": "발키리"}]}, {"items": [_it("발키리")] * 121},
                     {"items": [{**_it("발키리"), "done": "yes"}]}):
            assert client.post("/raid-check/batch", json=body).status_code == 400


def test_batch_bot_down_is_json_502(client):
    with respx.mock:
        log_in(client)
        _mock_self()
        respx.post(BATCH).mock(side_effect=httpx.ConnectError("down"))
        resp = client.post("/raid-check/batch", json={"items": [_it("발키리")]})
    assert resp.status_code == 502 and resp.json()["success"] is False


def test_batch_requires_login(client):
    resp = client.post("/raid-check/batch", json={"items": [_it("발키리")]}, headers={"Accept": "application/json"})
    assert resp.status_code in (302, 303, 307, 401)


# ── 관리자 숙제 격자 ──────────────────────────────────────

A = f"{B}/admin"
WEEKS = {"current": "2026-09-16", "weeks": ["2026-09-16", "2026-09-09"]}
USERS = [{"discord_id": "222", "representative": "메인캐릭", "registered_at": "2026-05-01T00:00:00", "last_sync": None}]


def _admin(client, monkeypatch):
    monkeypatch.setattr(config, "ADMIN_DISCORD_IDS", {"111"})
    log_in(client, discord_id="111")


def _mock_admin_page(chars=None, completions=None):
    respx.get(f"{A}/users").mock(return_value=httpx.Response(200, json=USERS))
    respx.get(f"{A}/users/222/characters").mock(return_value=httpx.Response(200, json=chars if chars is not None else CHARS))
    respx.get(f"{A}/stats/weeks").mock(return_value=httpx.Response(200, json=WEEKS))
    respx.get(f"{A}/status").mock(return_value=httpx.Response(200, json={"is_online": True}))
    respx.get(f"{B}/raids").mock(return_value=httpx.Response(200, json=RAIDS))
    return respx.get(f"{B}/homework/admin-week").mock(return_value=httpx.Response(200, json={
        "success": True, "week_key": "2026-09-09",
        "completions": completions if completions is not None else {"발키리": ["종막_하드"], "바드": ["종막_노말", "종막_하드"]},
    }))


def test_admin_grid_shows_all_characters_by_raids(client, monkeypatch):
    with respx.mock:
        _admin(client, monkeypatch)
        week_route = _mock_admin_page()
        resp = client.get("/admin/completions?target_discord_id=222&week_key=2026-09-09")
    body = resp.text
    assert resp.status_code == 200
    assert week_route.calls[0].request.url.params["week_key"] == "2026-09-09"
    grid = body.split('id="completion-grid"')[1]
    assert 'data-target="222" data-week="2026-09-09"' in grid
    # 캐릭터 2명 × 레이드 3개(익스트림 포함) = 6칸, 캐릭터 선택 드롭다운은 없다
    assert grid.count("data-acg-cell") == 6
    assert 'name="character_name"' not in body
    assert 'data-char="발키리" data-raid="종막" data-short="종막" data-diffs="노말|하드" data-base="하드" data-cur="하드"' in grid
    assert 'data-base="노말|하드"' in grid and "노말+하드" in grid  # 옛 기록처럼 두 난이도가 겹쳐 있어도 보인다
    assert grid.count('aria-pressed="true"') == 2
    assert "원정대 1회" in grid and "바뀐 칸 저장" in grid
    assert 'value="2026-09-09" selected' in body
    assert "/static/pages/admin-completions.js" in body and "/static/pages/admin-completions.css" in body
    assert "is-low" not in grid  # 둘 다 모든 레이드의 가장 낮은 입장 레벨 이상



def test_admin_grid_empty_states(client, monkeypatch):
    with respx.mock:
        _admin(client, monkeypatch)
        _mock_admin_page(chars=[])
        no_chars = client.get("/admin/completions?target_discord_id=222").text
        pick = client.get("/admin/completions").text
    assert "등록된 캐릭터가 없습니다" in no_chars and "data-acg" not in no_chars
    assert "유저를 먼저 선택하세요" in pick


def test_admin_grid_requires_admin_mode(client, monkeypatch):
    with respx.mock:
        log_in(client)  # 관리자 아님
        resp = client.get("/admin/completions?target_discord_id=222")
    assert resp.status_code in (302, 303, 403)


def test_admin_batch_save_uses_admin_mode(client, monkeypatch):
    items = [_it("발키리", diff="하드", done=False), _it("발키리", diff="노말")]
    with respx.mock:
        _admin(client, monkeypatch)
        route = respx.post(BATCH).mock(return_value=httpx.Response(200, json={
            "success": True, "saved": 2, "failed": 0, "results": [_ok(i) for i in items], "week_key": "2026-09-09"}))
        resp = client.post("/admin/completions/batch", json={"target_discord_id": "222", "week_key": "2026-09-09", "items": items})
    assert resp.status_code == 200 and resp.json()["saved"] == 2
    sent = json.loads(route.calls[0].request.content)
    assert sent == {"discord_id": "111", "items": items, "target_discord_id": "222", "week_key": "2026-09-09"}


def test_admin_batch_save_denied_by_bot(client, monkeypatch):
    with respx.mock:
        _admin(client, monkeypatch)
        respx.post(BATCH).mock(return_value=httpx.Response(200, json={"success": False, "reason": "관리자 권한이 없습니다.", "results": []}))
        resp = client.post("/admin/completions/batch", json={"target_discord_id": "222", "week_key": "2026-09-09", "items": [_it("발키리")]})
    assert resp.status_code == 403 and "관리자" in resp.json()["reason"]


def test_admin_batch_save_needs_admin_and_target(client, monkeypatch):
    with respx.mock:
        log_in(client)
        denied = client.post("/admin/completions/batch", json={"target_discord_id": "222", "week_key": "w", "items": [_it("발키리")]},
                             headers={"Accept": "application/json"})
    assert denied.status_code in (302, 303, 403)
    with respx.mock:
        _admin(client, monkeypatch)
        bad = client.post("/admin/completions/batch", json={"week_key": "w", "items": [_it("발키리")]})
    assert bad.status_code == 400
