"""F4 공지 → 레이드 초안 — 규칙 추출, 주소 검사, 저장·중복 방지, 승인·되돌리기, 관리자 검사.

테스트 자료(tests/fixtures/raid_notices/*.html)는 실제 공지 형식을 참고해 직접 쓴 축약본이다.
"""
import os

os.environ.setdefault("DISCORD_TOKEN", "test-token")
os.environ.setdefault("ADMIN_API_KEY", "test-admin-key")
os.environ.setdefault("WEBAPP_API_KEY", "test-webapp-key")

import asyncio
from datetime import datetime
from pathlib import Path

import pytest
import respx
from fastapi.testclient import TestClient

import bot.data.raids as raids_module
import bot.database.manager as db
import config
from bot.api import bot_ref
from bot.data.raids import KST
from bot.services import raid_drafts

FIX = Path(__file__).parent / "fixtures" / "raid_notices"
WEB = {"X-Webapp-Key": "test-webapp-key"}
ADMIN = "100"
OTHER = "200"
LINK = "https://lostark.game.onstove.com/News/Notice/Views/13598"
NOW = datetime(2026, 11, 28, 12, 0, tzinfo=KST)

RAIDS = {
    "세르카": {"short_name": "세르카", "category": "그림자", "difficulties": {
        "노말": {"min_level": 1700, "total_slots": 4, "party_split": None, "gates": 2, "clear_gold": None}}},
    "지평의 성당": {"short_name": "지평", "category": "어비스", "difficulties": {
        "1단계": {"min_level": 1700, "total_slots": 4, "party_split": None, "gates": 2, "clear_gold": 9000}}},
    "아르모체(4막)": {"short_name": "4막", "category": "카제로스", "difficulties": {}},
    "혹한의 군주": {"short_name": "혹한", "category": "익스트림", "is_extreme": True, "difficulties": {}},
}
CATS = [{"name": n, "sort_order": i, "is_extreme": int(n == "익스트림")}
        for i, n in enumerate(["카제로스", "그림자", "어비스", "익스트림"])]


def _drafts(name: str, raids=RAIDS, cats=CATS):
    infos, _ = raid_drafts.parse_notice((FIX / name).read_text(encoding="utf-8"), NOW)
    return raid_drafts.build_drafts(infos, raids, cats)


# ── 규칙 추출 ─────────────────────────────────────────────────

def test_new_raid_notice_extracts_name_levels_gates_gold():
    drafts = _drafts("new_raid.html")
    assert len(drafts) == 1  # 스크립트·메뉴 속 이름, 버그 수정 문단의 기존 레이드는 초안이 아니다
    d = drafts[0]
    assert d["kind"] == "new" and d["raid_name"] == "아브렐가"
    p = d["payload"]
    assert p["category"] == "그림자" and p["category_is_new"] is False
    assert p["full_name"] == "심연의 군주, 아브렐가"
    assert p["gates"] == 3
    assert p["difficulties"] == [
        {"difficulty": "노말", "min_level": 1720, "clear_gold": 32000},
        {"difficulty": "하드", "min_level": 1740, "clear_gold": 41500},
    ]
    assert (p["total_slots"], p["party_split"]) == (4, None)  # 같은 카테고리(세르카) 기본값
    assert "입장 가능 아이템 레벨" in d["evidence"]["level:노말"]
    assert "41,500 골드" in d["evidence"]["gold:하드"]


def test_new_category_notice_marks_new_category_and_missing_level():
    drafts = _drafts("new_category.html")
    assert len(drafts) == 1
    p = drafts[0]["payload"]
    assert p["category"] == "심연" and p["category_is_new"] is True and p["category_is_extreme"] is False
    levels = {r["difficulty"]: r["min_level"] for r in p["difficulties"]}
    assert levels == {"노말": 1750, "하드": 1770, "나이트메어": None}  # 못 찾은 칸은 비워 둔다
    assert p["gates"] == 2
    assert (p["total_slots"], p["party_split"]) == (8, 4)


def test_abyss_dungeon_form_is_caught():
    drafts = _drafts("abyss_dungeon.html")
    assert [(d["kind"], d["raid_name"]) for d in drafts] == [("new", "지평의 회랑")]
    p = drafts[0]["payload"]
    assert p["category"] == "어비스" and not p["category_is_new"]
    assert [(r["difficulty"], r["min_level"], r["clear_gold"]) for r in p["difficulties"]] == [
        ("노말", 1700, 13500), ("하드", 1720, 16000)]


def test_bugfix_only_notice_makes_no_drafts():
    assert _drafts("bugfix_only.html") == []


def test_extreme_end_notice_makes_end_draft_with_until():
    drafts = _drafts("extreme_end.html")
    assert len(drafts) == 1
    d = drafts[0]
    assert d["kind"] == "end" and d["raid_name"] == "혹한의 군주"
    assert d["payload"]["available_until"] == "2026-12-10T06:00:00+09:00"
    assert "12월 10일" in d["evidence"]["until"]


def test_existing_raid_only_changes_when_numbers_differ():
    same = "<div class='fr-view'><p>어비스 던전 '지평의 성당' 보상이 개선됩니다.</p><table><tr><td>1단계</td><td>1700</td><td>9,000 골드</td></tr></table></div>"
    diff = same.replace("9,000", "12,000")
    mention = "<div class='fr-view'><p>그림자 레이드 '고통의 마녀, 세르카'의 보상 상자 연출이 바뀝니다.</p></div>"
    for html, expect in ((same, []), (mention, [])):
        infos, _ = raid_drafts.parse_notice(html, NOW)
        assert raid_drafts.build_drafts(infos, RAIDS, CATS) == expect
    infos, _ = raid_drafts.parse_notice(diff, NOW)
    drafts = raid_drafts.build_drafts(infos, RAIDS, CATS)
    assert [(d["kind"], d["raid_name"]) for d in drafts] == [("change", "지평의 성당")]
    assert drafts[0]["payload"]["changes"] == [{
        "difficulty": "1단계", "add": False, "min_level": 1700, "clear_gold": 12000,
        "current_level": 1700, "current_gold": 9000,
    }]


def test_prefix_words_are_not_categories():
    html = "<article><p>신규 레이드 '별의 무덤'이 오픈됩니다. 입장 레벨 1760</p></article>"
    infos, _ = raid_drafts.parse_notice(html, NOW)
    d = raid_drafts.build_drafts(infos, RAIDS, CATS)[0]
    assert d["payload"]["category"] == "" and d["payload"]["category_is_new"] is False
    assert d["payload"]["difficulties"] == [{"difficulty": "노말", "min_level": 1760, "clear_gold": None}]


# ── 주소 검사(요청 전에 거절) ─────────────────────────────────

@pytest.mark.parametrize("link", [
    "http://lostark.game.onstove.com/News/Notice/Views/1",
    "https://lostark.game.onstove.com.evil.com/News/Notice/Views/1",
    "https://evil.com/News/Notice/Views/1",
    "https://lostark.game.onstove.com/News/Notice/List",
    "https://lostark.game.onstove.com/News/Notice/Views/1/../../x",
    "https://lostark.game.onstove.com:8443/News/Notice/Views/1",
    "https://user@lostark.game.onstove.com/News/Notice/Views/1",
    "https://127.0.0.1/News/Notice/Views/1",
    "https://lostark.game.onstove.com/News/Notice/Views/abc",
    "file:///etc/passwd",
    "",
])
def test_disallowed_links_rejected(link):
    assert raid_drafts.normalize_notice_link(link) is None


def test_allowed_link_normalized_with_query():
    assert raid_drafts.normalize_notice_link(LINK + "?noticetype=all&page=2#top") == LINK


def test_disallowed_link_sends_no_request(monkeypatch):
    import aiohttp

    def boom(*a, **k):
        raise AssertionError("요청을 보내면 안 된다")

    monkeypatch.setattr(aiohttp, "ClientSession", boom)
    monkeypatch.setattr(raid_drafts, "_http_get", boom)
    with respx.mock(assert_all_called=False) as router:
        result = asyncio.run(raid_drafts.build_from_link("https://evil.example/News/Notice/Views/1"))
        n = asyncio.run(raid_drafts.create_drafts_from_notice("https://169.254.169.254/latest", "x"))
    assert result["success"] is False and "공식 공지" in result["reason"]
    assert n == 0
    assert router.calls.call_count == 0


def test_contract_function_never_raises(monkeypatch):
    async def explode(url):
        raise RuntimeError("network down")

    monkeypatch.setattr(raid_drafts, "_http_get", explode)
    assert asyncio.run(raid_drafts.create_drafts_from_notice(LINK, "제목")) == 0


# ── 저장 · 승인 · 되돌리기 (봇 내부 API) ──────────────────────

@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "test.db"))
    monkeypatch.setattr(config, "ADMIN_DISCORD_IDS", {ADMIN})
    asyncio.run(db.init_db())
    asyncio.run(raids_module.reload())
    bot_ref.set_bot(None)
    pages = {"html": ""}

    async def fake_get(url, max_bytes=None):
        assert url == LINK
        return pages["html"]

    monkeypatch.setattr(raid_drafts, "_http_get", fake_get)
    from bot.api.server import app

    c = TestClient(app)
    c.pages = pages
    yield c
    asyncio.run(raids_module.reload())


def _from_link(client, fixture, uid=ADMIN):
    client.pages["html"] = (FIX / fixture).read_text(encoding="utf-8")
    return client.post("/api/internal/admin/raid-drafts/from-link", json={"discord_id": uid, "link": LINK + "?x=1"}, headers=WEB)


def _pending(client):
    resp = client.get(f"/api/internal/admin/raid-drafts?discord_id={ADMIN}", headers=WEB)
    assert resp.status_code == 200
    return resp.json()["items"]


def _last_action_id():
    rows = asyncio.run(db.list_admin_actions(None, 5))
    return rows[0]["id"], rows[0]


def test_duplicate_drafts_prevented_and_dismiss_sticks(client):
    assert _from_link(client, "new_raid.html").json() == {"success": True, "found": 1, "created": 1, "reason": None}
    assert _from_link(client, "new_raid.html").json()["created"] == 0  # 같은 공지 다시 → 0
    items = _pending(client)
    assert len(items) == 1 and items[0]["notice_link"] == LINK  # 쿼리는 떼고 저장
    assert items[0]["notice_title"].startswith("12월 2일(수) 업데이트 내역 안내")

    r = client.post(f"/api/internal/admin/raid-drafts/{items[0]['id']}/dismiss", json={"discord_id": ADMIN}, headers=WEB)
    assert r.json()["success"] is True
    assert _pending(client) == []
    assert _from_link(client, "new_raid.html").json()["created"] == 0  # 무시한 초안은 다시 안 뜬다
    assert _pending(client) == []


def test_bugfix_notice_creates_nothing(client):
    assert _from_link(client, "bugfix_only.html").json()["created"] == 0
    assert _pending(client) == []


def test_apply_new_category_creates_both_and_undo_removes_both(client):
    _from_link(client, "new_category.html")
    draft = _pending(client)[0]
    payload = {
        "name": "잊힌 왕좌", "short_name": "왕좌", "icon": "👑", "category": "심연", "category_is_new": True,
        "gates": "2", "total_slots": "8", "party_split": "4",
        "difficulties": [
            {"difficulty": "노말", "min_level": "1750", "clear_gold": "30,000"},
            {"difficulty": "하드", "min_level": "1770", "clear_gold": ""},
        ],
    }
    r = client.post(f"/api/internal/admin/raid-drafts/{draft['id']}/apply",
                    json={"discord_id": ADMIN, "payload": payload}, headers=WEB)
    assert r.json()["success"] is True, r.json()
    assert "심연" in {c["name"] for c in asyncio.run(db.get_categories())}
    info = raids_module.RAIDS["잊힌 왕좌"]  # reload()로 캐시가 갱신됐다
    assert info["category"] == "심연" and info["short_name"] == "왕좌"
    assert info["difficulties"]["노말"]["min_level"] == 1750 and info["difficulties"]["노말"]["clear_gold"] == 30000
    assert info["difficulties"]["하드"]["clear_gold"] is None
    assert info["difficulties"]["노말"]["gates"] == 2
    assert _pending(client) == []

    # 다시 승인해도 두 번 만들지 않는다
    again = client.post(f"/api/internal/admin/raid-drafts/{draft['id']}/apply",
                        json={"discord_id": ADMIN, "payload": payload}, headers=WEB)
    assert again.json()["success"] is False

    action_id, row = _last_action_id()
    assert row["action"] == "raid.create" and row["undo_json"]
    u = client.post(f"/api/internal/admin/actions/{action_id}/undo", json={"discord_id": ADMIN}, headers=WEB)
    assert u.json()["success"] is True, u.json()
    assert "잊힌 왕좌" not in raids_module.RAIDS
    assert not asyncio.run(db.raid_exists("잊힌 왕좌"))
    assert "심연" not in {c["name"] for c in asyncio.run(db.get_categories())}


def test_apply_into_existing_category_keeps_category_on_undo(client):
    _from_link(client, "new_raid.html")
    draft = _pending(client)[0]
    r = client.post(f"/api/internal/admin/raid-drafts/{draft['id']}/apply", json={"discord_id": ADMIN}, headers=WEB)
    assert r.json()["success"] is True
    assert raids_module.RAIDS["아브렐가"]["category"] == "그림자"
    action_id, _ = _last_action_id()
    client.post(f"/api/internal/admin/actions/{action_id}/undo", json={"discord_id": ADMIN}, headers=WEB)
    assert "아브렐가" not in raids_module.RAIDS
    assert "그림자" in {c["name"] for c in asyncio.run(db.get_categories())}


def test_apply_with_missing_level_fails_and_stays_pending(client):
    _from_link(client, "new_category.html")
    draft = _pending(client)[0]
    r = client.post(f"/api/internal/admin/raid-drafts/{draft['id']}/apply", json={"discord_id": ADMIN}, headers=WEB)
    assert r.json()["success"] is False and "나이트메어" in r.json()["reason"]
    assert [d["id"] for d in _pending(client)] == [draft["id"]]
    assert not asyncio.run(db.raid_exists("잊힌 왕좌"))
    assert "심연" not in {c["name"] for c in asyncio.run(db.get_categories())}


def test_apply_change_and_undo_restores(client):
    client.pages["html"] = ("<div class='fr-view'><p>어비스 던전 '지평의 성당' 입장 레벨이 조정됩니다.</p>"
                            "<table><tr><td>하드</td><td>1690</td><td>9,500 골드</td></tr></table></div>")
    client.post("/api/internal/admin/raid-drafts/from-link", json={"discord_id": ADMIN, "link": LINK}, headers=WEB)
    draft = _pending(client)[0]
    assert draft["kind"] == "change"
    r = client.post(f"/api/internal/admin/raid-drafts/{draft['id']}/apply", json={"discord_id": ADMIN}, headers=WEB)
    assert r.json()["success"] is True
    d = raids_module.RAIDS["지평의 성당"]["difficulties"]["하드"]
    assert (d["min_level"], d["clear_gold"]) == (1690, 9500)
    action_id, _ = _last_action_id()
    client.post(f"/api/internal/admin/actions/{action_id}/undo", json={"discord_id": ADMIN}, headers=WEB)
    d = raids_module.RAIDS["지평의 성당"]["difficulties"]["하드"]
    assert (d["min_level"], d["clear_gold"]) == (1715, 40000)


def test_apply_end_sets_until(client):
    asyncio.run(db.add_category("익스트림", 9))
    asyncio.run(db.update_category_extreme("익스트림", True))
    asyncio.run(db.add_raid("혹한의 군주", "혹한", "❄️", "익스트림"))
    _from_link(client, "extreme_end.html")
    draft = _pending(client)[0]
    assert draft["kind"] == "end"
    r = client.post(f"/api/internal/admin/raid-drafts/{draft['id']}/apply",
                    json={"discord_id": ADMIN, "payload": {"available_until": "2026-12-10T06:00:00+09:00"}}, headers=WEB)
    assert r.json()["success"] is True
    assert raids_module.RAIDS["혹한의 군주"]["available_until"] == "2026-12-10T06:00:00+09:00"


def test_non_admin_gets_403_everywhere(client):
    _from_link(client, "new_raid.html")
    draft_id = _pending(client)[0]["id"]
    calls = [
        client.get(f"/api/internal/admin/raid-drafts?discord_id={OTHER}", headers=WEB),
        _from_link(client, "new_raid.html", uid=OTHER),
        client.post(f"/api/internal/admin/raid-drafts/{draft_id}/apply", json={"discord_id": OTHER}, headers=WEB),
        client.post(f"/api/internal/admin/raid-drafts/{draft_id}/dismiss", json={"discord_id": OTHER}, headers=WEB),
    ]
    for resp in calls:
        assert resp.status_code == 403
        assert resp.json()["success"] is False
    assert len(_pending(client)) == 1
    assert not asyncio.run(db.raid_exists("아브렐가"))


def test_requires_webapp_key(client):
    assert client.get(f"/api/internal/admin/raid-drafts?discord_id={ADMIN}").status_code in (401, 403)


def test_count_pending_drafts_is_visible_to_part2_report(tmp_path, monkeypatch):
    import asyncio
    import bot.database.manager as dbm
    from bot.services import part2_watch, raid_drafts

    monkeypatch.setattr(dbm, "DB_PATH", str(tmp_path / "c.db"))
    asyncio.run(dbm.init_db())
    assert asyncio.run(raid_drafts.count_pending_drafts()) == 0
    assert asyncio.run(part2_watch._pending_draft_count()) == 0


# ── 2부 업데이트 공지(13623)에서 틀렸던 것 ─────────────────────

def test_reward_section_naming_old_content_is_not_a_new_raid():
    """카양겔 사례 — 보상 개편 문단이 옛 콘텐츠 이름을 부르고, 그 뒤 다른 소식에 '신규'·'추가되었습니다'가 이어진다."""
    assert _drafts("part2_update.html") == []


def test_old_content_with_low_level_is_not_a_new_raid():
    html = "<div class='fr-view'><p>에픽 레이드 '옛 거인' 보상이 바뀝니다. 노말 입장 레벨 1460, 신규 보상 추가</p></div>"
    infos, _ = raid_drafts.parse_notice(html, NOW)
    assert raid_drafts.build_drafts(infos, RAIDS, CATS) == []


def test_master_difficulty_but_not_class_names():
    html = ("<div class='fr-view'><p>신규 레이드 '별의 무덤'이 오픈됩니다.</p><p>배틀마스터 스킬이 바뀝니다.</p>"
            "<p>하드 입장 레벨 1740, 마스터 입장 레벨 1765</p></div>")
    infos, _ = raid_drafts.parse_notice(html, NOW)
    assert infos[0]["levels"] == {"하드": 1740, "마스터": 1765}
    no_diff = "<div class='fr-view'><p>신규 레이드 '별의 무덤'이 오픈됩니다.</p><p>배틀마스터 스킬이 바뀝니다.</p></div>"
    assert raid_drafts.parse_notice(no_diff, NOW)[0][0]["difficulties"] == []


TABLE_LINK = "https://cdn-lostark.game.onstove.com/uploadfiles/" + "ab" * 16 + ".html"


def test_linked_table_page_gives_power_gold_and_mode(monkeypatch):
    infos, _ = raid_drafts.parse_notice((FIX / "part2_table.html").read_text(encoding="utf-8"), NOW)
    assert len(infos) == 1
    i = infos[0]
    assert i["levels"] == {"노말": 1700, "하드": 1715, "마스터": 1740}
    assert i["golds"] == {"노말": 30000, "하드": 42000, "마스터": 50000}  # 관문별 합, "더보기 소모 골드"는 빼고
    assert i["powers"] == {"노말": 1250, "하드": 2650, "마스터": 4400}
    assert i["bounds"] == {"노말": None, "하드": 31500, "마스터": 25000}
    assert i["party_modes"] == {"노말": False, "하드": True, "마스터": True}
    assert i["gates"] == 2


@pytest.mark.parametrize("href,ok", [
    ("//cdn-lostark.game.onstove.com/uploadfiles/" + "ab" * 16 + ".html", True),
    (TABLE_LINK, True),
    (TABLE_LINK + "?x=1", True),  # 쿼리는 떼고 읽는다
    ("http://cdn-lostark.game.onstove.com/uploadfiles/" + "ab" * 16 + ".html", False),
    ("https://cdn-lostark.game.onstove.com.evil.com/uploadfiles/" + "ab" * 16 + ".html", False),
    ("https://evil@cdn-lostark.game.onstove.com/uploadfiles/" + "ab" * 16 + ".html", False),
    ("https://cdn-lostark.game.onstove.com:8443/uploadfiles/" + "ab" * 16 + ".html", False),
    ("https://cdn-lostark.game.onstove.com/uploadfiles/../secret.html", False),
    ("https://cdn-lostark.game.onstove.com/other/" + "ab" * 16 + ".html", False),
    ("https://127.0.0.1/uploadfiles/" + "ab" * 16 + ".html", False),
])
def test_only_official_cdn_page_is_followed(href, ok):
    html = f'<p><a href="{href}">[엔드 콘텐츠 입장 조건 및 골드 보상 안내] 페이지</a></p>'
    assert raid_drafts.linked_table_url(html) == (TABLE_LINK if ok else None)


def test_unrelated_cdn_links_are_ignored():
    assert raid_drafts.linked_table_url(f'<a href="{TABLE_LINK}">[아이템 교체 지급 기준] 페이지</a>') is None


def test_notice_reads_linked_table_once_and_survives_failure(client, monkeypatch):
    body = f"<div class='fr-view'><p>그림자 레이드 '고통의 마녀, 세르카' 입장 조건이 바뀝니다. <a href='x'></a><a href=\"{TABLE_LINK}\">[입장 조건 및 골드 보상] 페이지</a></p></div>"
    calls = []

    async def fake(url, max_bytes=raid_drafts.MAX_BYTES):
        calls.append((url, max_bytes))
        if url == LINK:
            return body
        return (FIX / "part2_table.html").read_text(encoding="utf-8").replace("2650", "2700")

    monkeypatch.setattr(raid_drafts, "_http_get", fake)
    assert asyncio.run(raid_drafts.create_drafts_from_notice(LINK, "t")) == 1
    assert calls == [(LINK, raid_drafts.MAX_BYTES), (TABLE_LINK, raid_drafts.CDN_MAX_BYTES)]
    draft = _pending(client)[0]
    assert [(c["difficulty"], c["min_combat_power"]) for c in draft["payload"]["changes"]] == [("하드", 2700)]
    # 화면 폼은 레벨·골드만 보내도 전투력은 초안 값이 들어간다
    r = client.post(f"/api/internal/admin/raid-drafts/{draft['id']}/apply", json={"discord_id": ADMIN, "payload": {
        "changes": [{"difficulty": "하드", "min_level": 1715, "clear_gold": 42000}]}}, headers=WEB)
    assert r.json()["success"] is True
    d = raids_module.RAIDS["세르카"]["difficulties"]["하드"]
    assert (d["min_combat_power"], d["bound_gold"], d["party_mode"]) == (2700, 31500, True)
    action_id, _ = _last_action_id()
    client.post(f"/api/internal/admin/actions/{action_id}/undo", json={"discord_id": ADMIN}, headers=WEB)
    assert raids_module.RAIDS["세르카"]["difficulties"]["하드"]["min_combat_power"] == 2650

    async def broken(url, max_bytes=raid_drafts.MAX_BYTES):
        if url == LINK:
            return body
        raise raid_drafts.FetchError("down")

    monkeypatch.setattr(raid_drafts, "_http_get", broken)
    assert asyncio.run(raid_drafts.build_from_link(LINK))["success"] is True
