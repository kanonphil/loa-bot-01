"""F4 레이드 초안 카드(관리 › 레이드) — 화면 렌더, 폼 → 봇 payload, 303 + 토스트, 관리자 검사. 봇은 respx."""
import json

import httpx
import respx

from webapp import config
from webapp.tests.conftest import log_in, toast_of, without_toast

BASE = "http://bot-server.internal/api/internal"
DRAFTS_URL = f"{BASE}/admin/raid-drafts"
CATEGORIES_URL = f"{BASE}/raid-categories"
RAIDS_URL = f"{BASE}/raids"

CATEGORIES = [{"name": "카제로스", "sort_order": 0, "is_extreme": False}, {"name": "그림자", "sort_order": 1, "is_extreme": False}]
NEW_DRAFT = {
    "id": 7, "notice_link": "https://lostark.game.onstove.com/News/Notice/Views/1", "notice_title": "1월 7일(수) 업데이트 내역 안내",
    "kind": "new", "raid_name": "잊힌 왕좌", "status": "pending", "created_at": "2026-11-28 10:00:00",
    "payload": {
        "name": "잊힌 왕좌", "short_name": "잊힌 왕좌", "icon": "⚔️", "category": "심연", "category_is_new": True,
        "gates": 2, "total_slots": 8, "party_split": 4, "available_until": None,
        "difficulties": [
            {"difficulty": "노말", "min_level": 1750, "clear_gold": 32000},
            {"difficulty": "나이트메어", "min_level": None, "clear_gold": None},
        ],
    },
    "evidence": {"name": "심연 레이드 '잊힌 왕좌'가 추가됩니다.", "level:노말": "노말 난이도 입장 아이템 레벨 1750",
                 "gold:노말": "노말 | 1750 | 32,000 골드", "gates": "총 2관문"},
}
END_DRAFT = {
    "id": 8, "notice_link": "https://lostark.game.onstove.com/News/Notice/Views/2", "notice_title": "익스트림 종료",
    "kind": "end", "raid_name": "혹한의 군주", "status": "pending", "created_at": "2026-11-28 10:00:00",
    "payload": {"name": "혹한의 군주", "available_from": None, "available_until": "2026-12-10T06:00:00+09:00", "current_until": None},
    "evidence": {"name": "익스트림 레이드 '혹한의 군주' 운영이 종료됩니다.", "until": "12월 10일(수) 오전 6:00까지"},
}


def _admin(client, monkeypatch):
    monkeypatch.setattr(config, "ADMIN_DISCORD_IDS", {"111"})
    log_in(client, discord_id="111")


def test_raids_page_has_lazy_draft_area(client, monkeypatch):
    with respx.mock:
        _admin(client, monkeypatch)
        respx.get(RAIDS_URL).mock(return_value=httpx.Response(200, json={}))
        respx.get(CATEGORIES_URL).mock(return_value=httpx.Response(200, json=CATEGORIES))
        resp = client.get("/admin/raids")
    assert resp.status_code == 200
    assert 'hx-get="/admin/raids/drafts/panel"' in resp.text
    assert 'action="/admin/raids/drafts/from-link"' in resp.text
    assert "/static/admin-raid-drafts.js" in resp.text


def test_panel_renders_cards_with_evidence_and_missing_marks(client, monkeypatch):
    with respx.mock:
        _admin(client, monkeypatch)
        respx.get(DRAFTS_URL).mock(return_value=httpx.Response(200, json={"items": [NEW_DRAFT, END_DRAFT]}))
        respx.get(CATEGORIES_URL).mock(return_value=httpx.Response(200, json=CATEGORIES))
        resp = client.get("/admin/raids/drafts/panel", headers={"HX-Request": "true"})
    html = resp.text
    assert resp.status_code == 200
    assert "새 레이드 초안 · 잊힌 왕좌" in html and "익스트림 종료 초안 · 혹한의 군주" in html
    assert "근거: 심연 레이드 &#39;잊힌 왕좌&#39;가 추가됩니다." in html
    assert "지금 카테고리 목록에 없습니다" in html
    assert '<option value="__new__" selected>새 카테고리 만들기</option>' in html
    assert '<option value="그림자">그림자</option>' in html  # 기존 카테고리로 바꿀 수 있다
    assert 'value="32,000"' in html
    assert "나이트메어 레벨은 공지에서 찾지 못했습니다" in html
    assert html.count("is-miss") >= 3  # 새 카테고리 · 나이트메어 레벨 · 나이트메어 골드
    assert 'value="2026-12-10T06:00"' in html
    assert "hx-get" not in html  # 다시 불러오지 않는다
    assert "<html" not in html  # 조각만


def test_panel_when_bot_lacks_feature(client, monkeypatch):
    with respx.mock:
        _admin(client, monkeypatch)
        respx.get(DRAFTS_URL).mock(return_value=httpx.Response(404))
        respx.get(CATEGORIES_URL).mock(return_value=httpx.Response(200, json=CATEGORIES))
        resp = client.get("/admin/raids/drafts/panel")
    assert resp.status_code == 200 and "초안을 불러오지 못했습니다" in resp.text


def test_apply_new_builds_payload_and_redirects_with_toast(client, monkeypatch):
    with respx.mock:
        _admin(client, monkeypatch)
        route = respx.post(f"{DRAFTS_URL}/7/apply").mock(
            return_value=httpx.Response(200, json={"success": True, "reason": None, "raid": "잊힌 왕좌"}))
        resp = client.post("/admin/raids/drafts/7/apply", data={
            "kind": "new", "name": "잊힌 왕좌", "short_name": "왕좌", "icon": "👑",
            "category": "__new__", "new_category": "심연",
            "diff_count": "2", "d0_on": "1", "d0_name": "노말", "d0_level": "1750", "d0_gold": "32,000",
            "d1_name": "나이트메어", "d1_level": "", "d1_gold": "",
            "gates": "2", "total_slots": "8", "party_split": "4",
        })
    assert resp.status_code == 303
    assert without_toast(resp.headers["location"]) == "/admin/raids?raid=%EC%9E%8A%ED%9E%8C%20%EC%99%95%EC%A2%8C"
    assert toast_of(resp.headers["location"])[1] == "success"
    sent = json.loads(route.calls.last.request.content)
    assert sent["discord_id"] == "111"
    p = sent["payload"]
    assert p["category"] == "심연" and p["category_is_new"] is True
    assert p["difficulties"] == [{"difficulty": "노말", "min_level": "1750", "clear_gold": "32,000"}]  # 포함 끈 줄은 뺀다


def test_apply_existing_category_choice(client, monkeypatch):
    with respx.mock:
        _admin(client, monkeypatch)
        route = respx.post(f"{DRAFTS_URL}/7/apply").mock(
            return_value=httpx.Response(200, json={"success": False, "reason": "노말 입장 레벨을 입력하거나 그 난이도를 빼주세요."}))
        resp = client.post("/admin/raids/drafts/7/apply", data={
            "kind": "new", "name": "잊힌 왕좌", "short_name": "왕좌", "category": "그림자", "new_category": "심연",
            "diff_count": "1", "d0_on": "1", "d0_name": "노말", "d0_level": "",
        })
    p = json.loads(route.calls.last.request.content)["payload"]
    assert p["category"] == "그림자" and p["category_is_new"] is False
    assert without_toast(resp.headers["location"]) == "/admin/raids"
    msg, kind = toast_of(resp.headers["location"])
    assert kind == "error" and "노말" in msg


def test_apply_end_sends_kst_until(client, monkeypatch):
    with respx.mock:
        _admin(client, monkeypatch)
        route = respx.post(f"{DRAFTS_URL}/8/apply").mock(
            return_value=httpx.Response(200, json={"success": True, "raid": "혹한의 군주"}))
        client.post("/admin/raids/drafts/8/apply", data={"kind": "end", "available_until": "2026-12-10T06:00"})
    assert json.loads(route.calls.last.request.content)["payload"] == {"available_until": "2026-12-10T06:00:00+09:00"}


def test_dismiss_and_from_link(client, monkeypatch):
    with respx.mock:
        _admin(client, monkeypatch)
        respx.post(f"{DRAFTS_URL}/7/dismiss").mock(return_value=httpx.Response(200, json={"success": True}))
        link_route = respx.post(f"{DRAFTS_URL}/from-link").mock(
            return_value=httpx.Response(200, json={"success": True, "found": 2, "created": 2}))
        d = client.post("/admin/raids/drafts/7/dismiss")
        f = client.post("/admin/raids/drafts/from-link", data={"link": "https://lostark.game.onstove.com/News/Notice/Views/5"})
        link_route.mock(return_value=httpx.Response(200, json={"success": True, "found": 0, "created": 0}))
        f0 = client.post("/admin/raids/drafts/from-link", data={"link": "https://lostark.game.onstove.com/News/Notice/Views/5"})
        link_route.mock(return_value=httpx.Response(200, json={"success": False, "reason": "로스트아크 공식 공지 주소만 읽을 수 있습니다."}))
        bad = client.post("/admin/raids/drafts/from-link", data={"link": "https://evil.example/"})
    assert d.status_code == 303 and toast_of(d.headers["location"])[1] == "success"
    assert toast_of(f.headers["location"]) == ("레이드 초안 2개를 만들었습니다.", "success")
    assert toast_of(f0.headers["location"])[1] == "info"
    assert toast_of(bad.headers["location"]) == ("로스트아크 공식 공지 주소만 읽을 수 있습니다.", "error")


def test_bot_403_reason_shown(client, monkeypatch):
    with respx.mock:
        _admin(client, monkeypatch)
        respx.post(f"{DRAFTS_URL}/7/dismiss").mock(
            return_value=httpx.Response(403, json={"success": False, "reason": "관리자 권한이 없습니다."}))
        resp = client.post("/admin/raids/drafts/7/dismiss")
    assert toast_of(resp.headers["location"]) == ("관리자 권한이 없습니다.", "error")


def test_non_admin_gets_403_and_no_bot_call(client, monkeypatch):
    monkeypatch.setattr(config, "ADMIN_DISCORD_IDS", {"999-someone-else"})
    # 초안 API는 목킹하지 않는다 — 봇을 불렀다면 respx가 "not mocked"로 막아 403이 나올 수 없다
    with respx.mock:
        log_in(client, discord_id="111")
        r1 = client.get("/admin/raids/drafts/panel")
        r2 = client.post("/admin/raids/drafts/7/apply", data={"kind": "new"})
        r3 = client.post("/admin/raids/drafts/from-link", data={"link": "https://lostark.game.onstove.com/News/Notice/Views/5"})
        r4 = client.post("/admin/raids/drafts/7/dismiss")
    assert [r.status_code for r in (r1, r2, r3, r4)] == [403, 403, 403, 403]


def test_admin_mode_off_blocked(client, monkeypatch):
    monkeypatch.setattr(config, "ADMIN_DISCORD_IDS", {"111"})
    with respx.mock:
        log_in(client, discord_id="111", admin_mode=False)
        resp = client.post("/admin/raids/drafts/7/dismiss")
    assert resp.status_code in (303, 403)
    assert "/admin/raids" not in resp.headers.get("location", "")
