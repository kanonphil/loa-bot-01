"""관리 › 2부 대비(/admin/part2) — 권한·렌더·POST 리다이렉트. 봇 서버는 respx로 모킹."""
import json
from urllib.parse import unquote

import httpx
import respx

from webapp import config
from webapp.tests.conftest import log_in

B = "http://bot-server.internal/api/internal/admin/part2"

OVERVIEW = {
    "mode": False,
    "prompt": {"status": "snoozed", "created_at": "2026-12-09T10:05:00+09:00", "snoozes": 1,
               "lines": ["새 장비 부위: 완갑, 성물"]},
    "samples": {
        "before": {"count": 2, "captured_at": "2026-11-28 12:00:00", "items": [
            {"sample_key": "dealer_high", "label": "딜러 · 높음", "character_name": "샘플딜러", "captured_at": "2026-11-28 12:00:00"},
            {"sample_key": "support_high", "label": "서포터 · 높음", "character_name": "샘플바드", "captured_at": "2026-11-28 12:00:00"},
        ]},
        "after": {"count": 0, "captured_at": None, "items": []},
    },
    "report": {"available": False, "reason": "개편 후 기준 샘플이 아직 없습니다.", "changes": [], "lines": []},
    "alerts": [{"signature": "shape:equipment_types+완갑", "kind": "shape", "detail": "새 장비 부위: 완갑",
                "example": "샘플딜러", "count": 3, "first_seen": "2026-12-09 01:00:00",
                "last_seen": "2026-12-09 02:00:00", "notified_at": None}],
    "notices": [{"title": "12월 업데이트 내역 안내", "link": "https://lostark.game.onstove.com/News/Notice/Views/1",
                 "date": None, "category": "raid", "seen_at": "2026-12-09T10:02:00+09:00"}],
    "notices_started": True,
    "keywords": {"raid": ["레이드", "업데이트 내역"], "alert": ["2부", "API"]},
    "changelog_version": "V1.4.0",
}


def _admin(client, monkeypatch):
    monkeypatch.setattr(config, "ADMIN_DISCORD_IDS", {"111"})
    log_in(client, discord_id="111")


def _toast(resp) -> str:
    return unquote(resp.headers["location"])


def test_part2_requires_admin(client, monkeypatch):
    monkeypatch.setattr(config, "ADMIN_DISCORD_IDS", {"999"})
    with respx.mock:
        log_in(client, discord_id="111")
        assert client.get("/admin/part2").status_code == 403
        assert client.post("/admin/part2/mode", data={"on": "1"}).status_code == 403


def test_part2_page_renders_all_sections(client, monkeypatch):
    with respx.mock:
        _admin(client, monkeypatch)
        respx.get(B).mock(return_value=httpx.Response(200, json=OVERVIEW))
        resp = client.get("/admin/part2")
    body = resp.text
    assert resp.status_code == 200
    assert "개편 스위치" in body and "꺼짐" in body and "1시간 뒤 다시 묻기" in body
    assert "새 장비 부위: 완갑, 성물" in body
    assert "샘플딜러" in body and "딜러 · 높음" in body
    assert 'data-confirm-title="개편 전 샘플을 덮어쓸까요?"' in body and 'name="confirm" value="1"' in body
    assert "개편 후 기준 샘플이 아직 없습니다." in body
    assert "응답 변화 기록" in body and "대기" in body
    assert "12월 업데이트 내역 안내" in body and "레이드 · DM" in body
    assert 'value="레이드, 업데이트 내역"' in body and "V1.4.0" in body
    # 관리 메뉴에 '2부 대비'가 붙고 현재 화면으로 표시된다
    assert '<a href="/admin/part2" class="on" aria-current="page">2부 대비</a></nav>' in body
    assert "&lt;/nav&gt;" not in body and "&lt;a href" not in body


def test_part2_link_on_other_admin_tabs_not_marked(client, monkeypatch):
    with respx.mock:
        _admin(client, monkeypatch)
        respx.get("http://bot-server.internal/api/internal/admin/actions").mock(
            return_value=httpx.Response(200, json={"items": []}))
        body = client.get("/admin/actions").text
    assert '<a href="/admin/part2">2부 대비</a></nav>' in body


def test_part2_page_when_bot_unavailable(client, monkeypatch):
    with respx.mock:
        _admin(client, monkeypatch)
        respx.get(B).mock(return_value=httpx.Response(404))
        resp = client.get("/admin/part2")
    assert resp.status_code == 200 and "2부 대비 정보를 불러오지 못했습니다" in resp.text


def test_part2_mode_post_redirects_with_toast(client, monkeypatch):
    with respx.mock:
        _admin(client, monkeypatch)
        route = respx.post(f"{B}/mode").mock(return_value=httpx.Response(200, json={"success": True, "changed": True, "mode": True}))
        resp = client.post("/admin/part2/mode", data={"on": "1"})
    assert resp.status_code == 303
    assert json.loads(route.calls[0].request.content) == {"discord_id": "111", "on": True}
    assert "개편 스위치를 켰습니다" in _toast(resp) and "toast_type=success" in resp.headers["location"]


def test_part2_samples_needs_confirm_is_info_toast(client, monkeypatch):
    with respx.mock:
        _admin(client, monkeypatch)
        route = respx.post(f"{B}/samples").mock(return_value=httpx.Response(200, json={
            "success": False, "needs_confirm": True, "reason": "이미 개편 전 기준 샘플이 있습니다."}))
        resp = client.post("/admin/part2/samples", data={"phase": "before"})
    assert json.loads(route.calls[0].request.content)["confirm"] is False
    assert "toast_type=info" in resp.headers["location"] and "이미 개편 전" in _toast(resp)


def test_part2_samples_saved_toast(client, monkeypatch):
    with respx.mock:
        _admin(client, monkeypatch)
        route = respx.post(f"{B}/samples").mock(return_value=httpx.Response(200, json={
            "success": True, "saved": [{"sample_key": "dealer_high", "character_name": "x"}] * 6, "failed": []}))
        resp = client.post("/admin/part2/samples", data={"phase": "before", "confirm": "1"})
    assert json.loads(route.calls[0].request.content)["confirm"] is True
    assert "개편 전 기준 샘플 6개를 저장했습니다." in _toast(resp)


def test_part2_keywords_split_by_comma(client, monkeypatch):
    with respx.mock:
        _admin(client, monkeypatch)
        route = respx.post(f"{B}/keywords").mock(return_value=httpx.Response(200, json={"success": True}))
        resp = client.post("/admin/part2/keywords", data={"raid": "레이드, 신규 ,", "alert": "2부,점검 연장"})
    assert json.loads(route.calls[0].request.content) == {"discord_id": "111", "raid": ["레이드", "신규"], "alert": ["2부", "점검 연장"]}
    assert "키워드를 저장했습니다." in _toast(resp)
