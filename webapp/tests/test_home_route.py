"""홈(/main) — 숙제표·할 일·일정·로아 카드, 옛 주소 이동, 체크 토글 JSON.
봇 서버는 respx로 모킹한다. 로아 API 카드는 봇 엔드포인트가 없어도(404)·느려도·available=false여도 홈이 떠야 한다."""
from datetime import datetime, timedelta, timezone

import httpx
import respx

from webapp.tests.conftest import log_in, toast_of, without_toast

B = "http://bot-server.internal/api/internal"
KST = timezone(timedelta(hours=9))
ME = "111"
NOW = datetime.now(KST)
SOON = (NOW + timedelta(hours=3)).isoformat()
LATER = (NOW + timedelta(days=2)).isoformat()
PAST = (NOW - timedelta(hours=3)).isoformat()


def _raid(name, short, diffs, gold=None):
    return {"raid_name": name, "short_name": short, "icon": "x", "category": "카제로스",
            "difficulties": diffs, "difficulty_gold": gold or {}}


def _char(name, level, completions=(), raids=None, gold=(0, 0), visible=None, done_count=0):
    raids = raids if raids is not None else [_raid("아르모체(4막)", "4막", ["노말", "하드"], {"노말": 1000, "하드": 2000}), _raid("종막", "종막", ["노말"])]
    vis = visible if visible is not None else [r["raid_name"] for r in raids]
    return {"character_name": name, "character_class": "워로드", "item_level": level, "account_label": "a", "is_support": False,
            "completions": list(completions), "selection": {"customized": False, "selected_raids": []},
            "applicable_raids": raids, "visible_raid_names": vis, "done_count": done_count, "total_slots": len(vis),
            "gold_earned": gold[0], "gold_total": gold[1]}


EXTREME_RAID = {"is_extreme": True, "is_active": True, "short_name": "익스", "available_from": None,
                "available_until": (NOW + timedelta(days=5)).isoformat(), "difficulties": {"노말": {"min_level": 1700}, "하드": {"min_level": 1900}}}


def summary(chars=None, extreme=True, gold=None, cleared=None):
    ext = []
    if extreme:
        ext = [{"raid_name": "카멘 익스트림", "short_name": "익스", "available_from": None, "available_until": EXTREME_RAID["available_until"],
                "difficulties": EXTREME_RAID["difficulties"], "cleared": cleared is not None,
                "character_name": cleared[0] if cleared else None, "difficulty": cleared[1] if cleared else None}]
    return {"week_key": "w", "characters": chars if chars is not None else [_char("발키리", 1735.0, ["아르모체(4막)_하드"], done_count=1)],
            "raids": {"카멘 익스트림": EXTREME_RAID} if extreme else {}, "categories": [], "support_classes": [],
            "extreme": ext, **({"gold": gold} if gold else {})}


def mock_home(sm=None, parties=None, invites=None, overview=None, prices=None):
    respx.get(f"{B}/raid-check-summary").mock(return_value=httpx.Response(200, json=sm if sm is not None else summary()))
    respx.get(f"{B}/parties").mock(return_value=httpx.Response(200, json=parties or []))
    respx.get(f"{B}/my-invites").mock(return_value=httpx.Response(200, json=invites or []))
    respx.get(f"{B}/support-classes").mock(return_value=httpx.Response(200, json=["바드"]))
    respx.get(f"{B}/parties/700/eligibility").mock(return_value=httpx.Response(200, json={
        "can_join": True, "qualifying": [{"name": "발키리", "class": "워로드", "level": 1735.0}]}))
    respx.get(f"{B}/loa/overview").mock(return_value=overview or httpx.Response(404))
    respx.get(f"{B}/loa/prices").mock(return_value=prices or httpx.Response(404))


def party(mid, leader, status="recruiting", when=SOON, slots=None, raid="종막"):
    return {"message_id": mid, "raid_name": raid, "difficulty": "노말", "proficiency": "숙련", "leader_id": leader,
            "scheduled_time": "t", "scheduled_datetime": when, "total_slots": 8, "min_level": 1700, "status": status, "memo": None,
            "slots": slots if slots is not None else [{"slot_number": 1, "discord_id": leader, "character_name": "x", "character_class": "워로드", "role": "dps"}]}


INVITE = {"message_id": "700", "slot_number": 3, "invited_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S"),
          "raid_name": "카멘", "difficulty": "하드", "proficiency": "숙련", "scheduled_time": "t", "scheduled_datetime": LATER,
          "leader_id": "222", "min_level": 1700, "status": "recruiting"}


def get_home(client, **kw):
    with respx.mock:
        log_in(client)
        mock_home(**kw)
        return client.get("/main")


# ── 숙제표 ──────────────────────────────────────────────

def test_home_requires_login(client):
    resp = client.get("/main")
    assert resp.status_code in (302, 307) and resp.headers["location"] == "/login"


def test_home_renders_homework_tiles_with_done_state(client):
    resp = get_home(client)
    body = resp.text
    assert resp.status_code == 200
    assert "이번 주" in body and "주간 초기화까지" in body
    assert '<span data-hw-done>1</span>/<span data-hw-total>2</span>' in body
    # 칸 하나 = 캐릭터 × 레이드. 클리어한 칸은 클리어한 난이도로, ▾ 대신 "하드 클리어"
    assert 'class="hw-tile is-done" data-hw-item data-char="발키리" data-raid="아르모체(4막)" data-short="4막" data-diff="하드" data-done="하드"' in body
    assert "하드 클리어" in body
    # 난이도가 하나뿐인 레이드는 ▾ 없이 글자만
    assert '<span class="hw-dd is-static">노말</span>' in body
    assert "레이드 고르기" in body and "/raid-check/history" in body
    assert 'href="/raid-check/select/%EB%B0%9C%ED%82%A4%EB%A6%AC"' in body  # 캐릭터 1명이면 바로 이동
    assert "들어갈 수 있는" not in body and "참여 가능" in body


def test_home_choose_raid_menu_when_multiple_characters(client):
    resp = get_home(client, sm=summary([_char("발키리", 1735.0), _char("부캐", 1700.0)]))
    assert 'aria-controls="hw-select-menu"' in resp.text
    assert resp.text.count('href="/raid-check/select/') == 2 + 2  # 메뉴 2 + 레이드가 2개뿐인 캐릭터마다 빈 칸 1


def test_tiles_are_per_character_only_their_visible_raids():
    """다른 캐릭터의 레이드가 열(빈 칸 "—")로 끼어들지 않는다 — 캐릭터마다 자기 표시 레이드만, 봇 순서대로."""
    from webapp.routes.dashboard import build_homework
    a = _char("가", 1735.0, raids=[_raid("세르카", "세르카", ["노말", "하드"]), _raid("종막", "종막", ["노말"])], visible=["세르카"])
    b = _char("나", 1735.0, raids=[_raid("종막", "종막", ["노말"]), _raid("지평", "지평", ["1단계", "2단계", "3단계"])])
    hw = build_homework({"characters": [a, b]})
    assert [[t["raid_name"] for t in r["tiles"]] for r in hw["rows"]] == [["세르카"], ["종막", "지평"]]
    assert [r["ghosts"] for r in hw["rows"]] == [2, 1]
    assert (hw["done"], hw["total"]) == (0, 3)
    # 레이드별 보기: 첫 등장 순서, 레이드마다 그 레이드를 고른 캐릭터만
    assert [(r["raid_name"], [e["char"] for e in r["entries"]]) for r in hw["raids"]] == [("세르카", ["가"]), ("종막", ["나"]), ("지평", ["나"])]
    assert hw["raids"][0]["create_href"] == "/parties/create?raid=%EC%84%B8%EB%A5%B4%EC%B9%B4"


def test_shown_difficulty_prefers_saved_then_highest():
    from webapp.routes.dashboard import shown_difficulty
    r = {"difficulties": ["노말", "하드", "나이트메어"]}
    assert shown_difficulty(r) == "나이트메어"                                       # 저장값 없음 → 가장 높은 것
    assert shown_difficulty({**r, "preferred_difficulty": "하드"}) == "하드"
    assert shown_difficulty({**r, "preferred_difficulty": "헬"}) == "나이트메어"      # 이제 못 가는 값 → 가장 높은 것
    assert shown_difficulty({**r, "preferred_difficulty": None}) == "나이트메어"
    assert shown_difficulty({**r, "preferred_difficulty": "하드"}, "노말") == "노말"  # 클리어했으면 클리어한 난이도


def test_home_tile_uses_preferred_difficulty_and_menu(client):
    raid = {**_raid("세르카", "세르카", ["노말", "하드", "나이트메어"]), "preferred_difficulty": "하드"}
    body = get_home(client, sm=summary([_char("발키리", 1735.0, raids=[raid])])).text
    assert 'data-raid="세르카" data-short="세르카" data-diff="하드" data-done=""' in body
    assert 'role="menuitemradio" aria-checked="true" data-hw-pick="하드"' in body
    assert 'role="menuitemradio" aria-checked="false" data-hw-pick="나이트메어"' in body


def test_finished_characters_fold_under_summary(client):
    chars = [_char("끝", 1700.0, ["아르모체(4막)_노말", "종막_노말"], done_count=2), _char("남음", 1700.0)]
    body = get_home(client, sm=summary(chars)).text
    assert "이번 주 다 끝낸 캐릭터" in body
    fold = body.split('<details class="hw-fin">')[1].split("</details>")[0]
    assert 'data-row="끝"' in fold and 'data-row="남음"' not in fold


def test_home_hides_raid_not_visible_for_character(client):
    raids = [_raid("아르모체(4막)", "4막", ["노말"]), _raid("종막", "종막", ["노말"])]
    resp = get_home(client, sm=summary([_char("발키리", 1735.0, raids=raids, visible=["아르모체(4막)"])]))
    assert 'data-raid="종막"' not in resp.text


def test_recruit_badge_counts_joinable_parties_per_character_and_raid():
    """모집 N = 그 캐릭터가 참여 가능한(레벨·이번 주 완료·시간 겹침 판정) 그 레이드의 모집 중 공대 수."""
    from webapp.routes.dashboard import build_homework, joinable_parties
    raids = {"종막": {"difficulties": {"노말": {"min_level": 1710}}}, "세르카": {"difficulties": {"하드": {"min_level": 1730}}}}
    chars = [_char("본캐", 1740.0, raids=[_raid("종막", "종막", ["노말"]), _raid("세르카", "세르카", ["하드"])]),
             _char("부캐", 1715.0, raids=[_raid("종막", "종막", ["노말"]), _raid("세르카", "세르카", ["노말"])]),
             _char("끝캐", 1740.0, ["종막_노말"], raids=[_raid("종막", "종막", ["노말"])])]
    sm = {"characters": chars, "raids": raids, "extreme": []}

    def p(mid, raid, diff, min_level, **kw):
        return {**party(mid, "999", raid=raid, slots=[], **kw), "difficulty": diff, "min_level": min_level}
    parties = [p("a", "종막", "노말", 1710), p("b", "종막", "노말", 1710, when=LATER), p("c", "세르카", "하드", 1730),
               p("d", "종막", "노말", 1710, status="full"), p("e", "종막", "노말", 1710, when=PAST)]
    joinable = joinable_parties(parties, sm, ME)
    assert sorted(j["message_id"] for j in joinable) == ["a", "b", "c"]  # 모집 중·일정 남은 것만
    hw = build_homework(sm, joinable)
    counts = {(r["name"], t["raid_name"]): (t["recruit"], t["recruit_href"]) for r in hw["rows"] for t in r["tiles"]}
    assert counts[("본캐", "종막")] == (2, "/parties?filter=eligible")
    assert counts[("본캐", "세르카")] == (1, "/parties/c")
    assert counts[("부캐", "세르카")] == (0, None)          # 레벨 미달
    assert counts[("끝캐", "종막")] == (0, None)            # 이번 주 완료
    assert {r["raid_name"]: r["recruit"] for r in hw["raids"]} == {"종막": 2, "세르카": 1}
    assert joinable_parties(parties, None, ME) == []


def test_home_renders_recruit_badge_link(client):
    other = party("p2", "999", when=LATER, raid="종막", slots=[])
    body = get_home(client, parties=[other]).text
    assert 'class="hw-badge" href="/parties/p2"' in body and "모집 1" in body


def test_home_extreme_row_set_and_cleared(client):
    chars = [_char("발키리", 1735.0), _char("부캐", 1700.0)]
    body = get_home(client, sm=summary(chars)).text
    assert "원정대 주 1회" in body
    assert 'data-x-raid="카멘 익스트림"' in body
    # 노말(1700↑)은 둘 다 입장 가능 → 고르는 메뉴, 하드(1900↑)는 아무도 못 감 → 잠금
    assert 'data-x-pick="부캐" data-x-diff="노말"' in body
    assert 'class="hw-tile hw-xt is-locked" data-x-raid="카멘 익스트림" data-short="익스" data-diff="하드"' in body
    cleared = get_home(client, sm=summary(chars, cleared=("발키리", "노말"))).text
    assert "data-x-clear" in cleared and "발키리 클리어" in cleared and "이번 주 노말로 클리어함" in cleared


def test_home_offers_card_and_list_views_of_same_rows(client):
    """카드·목록은 같은 칸을 CSS로 바꿔 놓는다 — 칸이 두 벌이면 체크가 어긋난다."""
    body = get_home(client).text
    for v in ("card", "list", "raid"):
        assert f'data-hw-view="{v}"' in body
    assert "data-hw-more" in body and body.count('class="hw-crow" data-row="발키리"') == 1


def test_reset_label_counts_days_then_hours():
    from webapp.routes.dashboard import build_reset
    days = build_reset(datetime(2026, 11, 19, 12, 0, tzinfo=KST))  # 목 12:00 → 다음 수 06:00까지 5일 18시간
    assert days == {"left": "5일", "soon": False, "at": "11월 25일(수) 06:00"}
    soon = build_reset(datetime(2026, 11, 25, 1, 0, tzinfo=KST))
    assert soon["left"] == "5시간" and soon["soon"] is True


def test_home_title_is_inside_refreshable_content_once(client):
    """제목의 숙제 수는 실시간 갱신이 바꿔 끼우는 .page-content 안에 있어야 하고, 같은 숫자를 두 번 쓰지 않는다."""
    body = get_home(client).text
    assert body.count("<h1") == 1 and body.index('class="page-content') < body.index("<h1")
    assert body.count("data-hw-done") == 1 and "data-stat" not in body


def test_home_empty_party_card_offers_open_from_left_homework(client):
    """공대도 일정도 없으면 0뿐인 탭 대신, 남은 숙제로 공대를 여는 줄을 보여준다."""
    body = get_home(client).text
    assert "data-hp-tab" not in body
    assert 'data-need-raid="종막"' in body and "/parties/create?raid=" in body
    assert 'data-need-raid="아르모체(4막)"' not in body  # 이미 끝낸 레이드
    with_party = get_home(client, parties=[party("p2", "999", when=LATER, raid="종막", slots=[])]).text
    assert "data-hp-tab" in with_party and "data-need-raid" not in with_party


def test_bound_only_character_tile_counts_bound_gold_only():
    from webapp.routes.dashboard import add_tile_gold
    raids = {"세르카": {"difficulties": {"하드": {"clear_gold": 42000, "bound_gold": 31500, "party_mode": True}}}}
    sm = summary([{**_char("일곱째", 1740, raids=[_raid("세르카", "세르카", ["하드"])]), "gold_role": "bound"}], extreme=False)
    hw = build_homework(sm)
    add_tile_gold(hw, sm, raids)
    assert hw["rows"][0]["tiles"][0]["gold"] == {"하드": [0, 31500]}


def test_home_without_characters_shows_next_action(client):
    resp = get_home(client, sm=summary([], extreme=False))
    assert "등록된 캐릭터가 없습니다" in resp.text and "/expedition" in resp.text


def test_home_survives_summary_failure(client):
    with respx.mock:
        log_in(client)
        mock_home()
        respx.get(f"{B}/raid-check-summary").mock(return_value=httpx.Response(500))
        resp = client.get("/main")
    assert resp.status_code == 200 and "숙제표를 불러오지 못했습니다" in resp.text


# ── 골드 ────────────────────────────────────────────────

def test_home_gold_card_only_when_gold_set(client):
    assert "이번 주 골드" not in get_home(client).text
    chars = [_char("발키리", 1735.0, gold=(1000, 3000))]
    body = get_home(client, sm=summary(chars, gold={"earned": 1000, "total": 3000})).text
    assert "이번 주 골드" in body and "1,000" in body and "3,000" in body


def test_gold_fragment_route(client):
    with respx.mock:
        log_in(client)
        mock_home(sm=summary(gold={"earned": 5, "total": 10}))
        resp = client.get("/main/gold")
    assert resp.status_code == 200 and 'id="home-gold"' in resp.text


# ── 할 일·일정·들어갈 만한 공대 ───────────────────────────

def test_home_todo_has_invite_accept_and_overdue_actions(client):
    overdue = party("p9", ME, status="full", when=PAST)
    resp = get_home(client, invites=[INVITE], parties=[overdue])
    body = resp.text
    # 받은 초대는 옆 칸의 전용 카드, 할 일에는 일정이 지난 내 공대만
    assert 'id="todo"' in body and "1건" in body and "대기 1" in body
    assert body.index('id="todo"') < body.index('id="hw"') < body.index('id="invites"')
    assert 'action="/invites/700/accept"' in body and 'id="decline-700"' in body
    assert 'action="/parties/p9/clear"' in body and 'action="/parties/p9/cancel"' in body
    assert "data-confirm-title" in body


def test_home_overdue_only_for_my_parties(client):
    body = get_home(client, parties=[party("p9", "999", status="full", when=PAST)]).text
    assert 'id="todo"' not in body


def test_home_schedule_and_opportunities(client):
    mine = party("p1", ME, when=SOON, raid="아르모체(4막)")
    other = party("p2", "999", when=LATER, raid="종막", slots=[])
    body = get_home(client, parties=[mine, other], invites=[INVITE]).text
    assert "내 일정" in body and "/parties/p1" in body and "초대 대기 중" in body
    # 공대 카드: 참여 가능 탭이 기본(있을 때), 참여 가능한 캐릭터 하나면 바로 참여 폼
    assert 'data-hp-tab="open" aria-pressed="true">참여 가능 <span class="num">1</span>' in body
    assert 'data-hp-tab="mine" aria-pressed="false">내 일정 <span class="num">2</span>' in body
    assert 'action="/parties/p2/join"' in body and 'name="character_name" value="발키리"' in body
    assert "참여 가능: 발키리" in body


def test_home_party_join_menu_when_several_characters(client):
    chars = [_char("발키리", 1735.0), _char("부캐", 1720.0)]
    other = party("p2", "999", when=LATER, raid="종막", slots=[])
    body = get_home(client, sm=summary(chars), parties=[other]).text
    assert 'aria-controls="hpj-0"' in body and body.count('action="/parties/p2/join"') == 2


def test_home_party_tab_defaults_to_mine_when_nothing_joinable(client):
    body = get_home(client, parties=[party("p1", ME, when=SOON, raid="아르모체(4막)")]).text
    assert 'data-hp-tab="mine" aria-pressed="true"' in body
    assert "지금 참여 가능한 공대가 없습니다" in body


def test_home_invite_without_eligible_character_shows_reason(client):
    with respx.mock:
        log_in(client)
        mock_home(invites=[INVITE])
        respx.get(f"{B}/parties/700/eligibility").mock(return_value=httpx.Response(200, json={"can_join": False, "qualifying": [], "reason": "레벨이 부족합니다."}))
        body = client.get("/main").text
    assert "레벨이 부족합니다." in body and 'id="decline-700"' in body


# ── 로아 API 카드 ─────────────────────────────────────────

OVERVIEW = {
    "available": True, "reason": None, "fetched_at": NOW.isoformat(),
    "maintenance": {"active": True, "title": "정기 점검 안내", "starts_at": NOW.replace(hour=6, minute=0).isoformat(),
                    "ends_at": NOW.replace(hour=10, minute=0).isoformat(), "link": "https://example.com/n"},
    "notices": [], "gold_island_subscribed": True,
    "events": [{"title": "이벤트 A", "link": "https://example.com/e", "end": (NOW + timedelta(days=2)).isoformat()},
               {"title": "끝난 이벤트", "link": "", "end": (NOW - timedelta(days=1)).isoformat()}],
    "today": [{"category": "모험 섬", "name": "섬 A", "icon": "", "times": [(NOW + timedelta(hours=2, minutes=14)).isoformat()],
               "rewards": [{"name": "골드"}], "is_gold": True},
              {"category": "필드보스", "name": "보스 A", "icon": "", "times": [], "rewards": [], "is_gold": False}],
}
PRICES = {"available": True, "items": [{"id": 1, "name": "재료 A", "change_pct": 13.6, "history": [{"date": "d", "avg": 1}, {"date": "e", "avg": 2}]}]}


def test_home_loa_cards_render_when_available(client):
    body = get_home(client, overview=httpx.Response(200, json=OVERVIEW), prices=httpx.Response(200, json=PRICES)).text
    assert "정기 점검 안내" in body and "공지 보기" in body
    assert "오늘의 콘텐츠" not in body and "섬 A" not in body and "골드섬" not in body  # 옛 봇이 아직 보내도 그리지 않는다
    assert "진행 중 이벤트" in body and "이벤트 A" in body and "끝난 이벤트" not in body
    assert "시세" in body and "+13.6%" in body and "/tools/auction-calculator" in body


def test_home_loa_cards_vanish_when_bot_endpoint_missing(client):
    resp = get_home(client)  # 404
    body = resp.text
    assert resp.status_code == 200
    for label in ("오늘의 콘텐츠", "진행 중 이벤트", "시세", "점검"):
        assert label not in body


def test_home_survives_loa_timeout(client):
    with respx.mock:
        log_in(client)
        mock_home()
        respx.get(f"{B}/loa/overview").mock(side_effect=httpx.ReadTimeout("slow"))
        respx.get(f"{B}/loa/prices").mock(side_effect=httpx.ConnectError("down"))
        resp = client.get("/main")
    assert resp.status_code == 200 and "숙제" in resp.text


def test_prices_card_hidden_when_no_items(client):
    body = get_home(client, prices=httpx.Response(200, json={"available": True, "items": []})).text
    assert 'id="price-title"' not in body


# ── 옛 주소 ───────────────────────────────────────────────

def test_old_pages_redirect_to_home(client):
    with respx.mock:
        log_in(client)
        raid_check = client.get("/raid-check")
        invites = client.get("/invites")
    assert raid_check.status_code == 303 and raid_check.headers["location"] == "/main"
    assert invites.status_code == 303 and invites.headers["location"] == "/main#invites"


def test_home_has_no_temporary_link_row(client):
    assert "home-links" not in get_home(client).text


# ── 체크 토글 ─────────────────────────────────────────────

RAIDS = {"아르모체(4막)": {"short_name": "4막", "icon": "x", "category": "카제로스", "is_extreme": False, "is_active": True,
                           "available_from": None, "available_until": None,
                           "difficulties": {"노말": {"min_level": 1700, "total_slots": 8, "party_split": 4, "gates": 2},
                                            "하드": {"min_level": 1720, "total_slots": 8, "party_split": 4, "gates": 2}}}}


def mock_toggle_env(toggle_json, completions=("아르모체(4막)_하드",)):
    respx.get(f"{B}/user-characters-grouped").mock(return_value=httpx.Response(200, json=[
        {"character_name": "발키리", "character_class": "워로드", "item_level": 1735.0, "account_label": "a"}]))
    respx.get(f"{B}/raids").mock(return_value=httpx.Response(200, json=RAIDS))
    respx.get(f"{B}/raid-categories").mock(return_value=httpx.Response(200, json=[{"name": "카제로스", "sort_order": 0, "is_extreme": 0}]))
    respx.get(f"{B}/completions").mock(return_value=httpx.Response(200, json={"week_key": "w", "completions": list(completions)}))
    respx.get(f"{B}/raid-selection").mock(return_value=httpx.Response(200, json={"customized": False, "selected_raids": []}))
    return respx.post(f"{B}/completions/toggle").mock(return_value=httpx.Response(200, json=toggle_json))


FORM = {"raid_name": "아르모체(4막)", "difficulty": "하드", "character_name": "발키리"}
JSON_HDR = {"Accept": "application/json"}


def test_toggle_json_success_returns_progress(client):
    with respx.mock:
        log_in(client)
        route = mock_toggle_env({"success": True, "completed": True})
        resp = client.post("/raid-check/toggle", data=FORM, headers=JSON_HDR)
    assert resp.status_code == 200
    assert resp.json() == {"success": True, "completed": True, "reason": None, "done": 1, "total": 1,
                           "completions": ["아르모체(4막)_하드"]}
    assert route.called


def test_toggle_json_counts_by_raid_not_difficulty(client):
    with respx.mock:
        log_in(client)
        mock_toggle_env({"completed": True}, completions=["아르모체(4막)_노말", "아르모체(4막)_하드"])
        data = client.post("/raid-check/toggle", data=FORM, headers=JSON_HDR).json()
    assert (data["done"], data["total"]) == (1, 1)  # 레이드 단위


def test_toggle_json_honors_bot_rejection(client):
    with respx.mock:
        log_in(client)
        mock_toggle_env({"success": False, "reason": "체크할 수 없는 난이도입니다.", "completed": False})
        resp = client.post("/raid-check/toggle", data=FORM, headers=JSON_HDR)
    assert resp.json()["success"] is False and resp.json()["reason"] == "체크할 수 없는 난이도입니다."


def test_toggle_json_rejects_foreign_character_without_calling_bot(client):
    with respx.mock:
        log_in(client)
        route = mock_toggle_env({"completed": True})
        resp = client.post("/raid-check/toggle", data={**FORM, "character_name": "남의캐릭터"}, headers=JSON_HDR)
    assert resp.status_code == 403 and resp.json()["success"] is False and not route.called


def test_toggle_json_bot_down_is_json_502(client):
    with respx.mock:
        log_in(client)
        route = mock_toggle_env({})
        route.mock(return_value=httpx.Response(500))
        resp = client.post("/raid-check/toggle", data=FORM, headers=JSON_HDR)
    assert resp.status_code == 502 and resp.json()["success"] is False


def test_toggle_without_json_redirects_home_with_toast(client):
    with respx.mock:
        log_in(client)
        mock_toggle_env({"success": True, "completed": True})
        resp = client.post("/raid-check/toggle", data=FORM)
    assert resp.status_code == 303 and without_toast(resp.headers["location"]) == "/main"
    assert toast_of(resp.headers["location"]) == ("발키리 · 4막 하드 완료 체크", "success")


def test_toggle_without_json_failure_is_error_toast(client):
    with respx.mock:
        log_in(client)
        mock_toggle_env({"success": False, "reason": "안 됩니다."})
        resp = client.post("/raid-check/toggle", data=FORM)
    assert toast_of(resp.headers["location"]) == ("안 됩니다.", "error")


def test_extreme_set_and_clear_json(client):
    with respx.mock:
        log_in(client)
        mock_toggle_env({})
        extreme_raids = {**RAIDS, "카멘익스": {**EXTREME_RAID, "short_name": "익스", "icon": "x", "category": "익스트림"}}
        respx.get(f"{B}/raids").mock(return_value=httpx.Response(200, json=extreme_raids))
        set_route = respx.post(f"{B}/completions/extreme/set").mock(return_value=httpx.Response(200, json={"success": True}))
        clear_route = respx.post(f"{B}/completions/extreme/clear").mock(return_value=httpx.Response(200, json={"success": False, "reason": "못 합니다."}))
        ok = client.post("/raid-check/extreme/set", data={"raid_name": "카멘익스", "difficulty": "노말", "character_name": "발키리"}, headers=JSON_HDR)
        bad_diff = client.post("/raid-check/extreme/set", data={"raid_name": "카멘익스", "difficulty": "없는난이도", "character_name": "발키리"}, headers=JSON_HDR)
        cleared = client.post("/raid-check/extreme/clear", data={"raid_name": "카멘익스"}, headers=JSON_HDR)
    assert ok.json() == {"success": True, "reason": None} and set_route.called
    assert bad_diff.status_code == 400 and bad_diff.json()["success"] is False
    assert cleared.json() == {"success": False, "reason": "못 합니다."} and clear_route.called


def test_extreme_clear_redirects_home_without_json(client):
    with respx.mock:
        log_in(client)
        respx.post(f"{B}/completions/extreme/clear").mock(return_value=httpx.Response(200, json={"success": True}))
        resp = client.post("/raid-check/extreme/clear", data={"raid_name": "카멘익스"})
    assert resp.status_code == 303 and without_toast(resp.headers["location"]) == "/main"


# ── 사이드바 숫자 ─────────────────────────────────────────

def test_nav_badges_home_counts_invites_and_overdue(client):
    with respx.mock:
        log_in(client)
        respx.get(f"{B}/parties").mock(return_value=httpx.Response(200, json=[party("a", "999"), party("b", ME, status="full", when=PAST)]))
        respx.get(f"{B}/my-invites").mock(return_value=httpx.Response(200, json=[INVITE]))
        resp = client.get("/nav-badges")
    assert resp.json() == {"parties": 1, "invites": 1, "home": 2}


def test_upcoming_maintenance_notice_shows_info_banner():
    """시각 없는 임시 점검 공지(active=False)도 당일엔 안내 배너로 보여야 한다 — 실제 공지 형식."""
    from webapp.routes.dashboard import build_maintenance

    m = build_maintenance({"maintenance": {"active": False, "title": "11월 19일(목) 로스트아크 임시 점검 안내",
                                           "starts_at": None, "ends_at": None,
                                           "link": "https://lostark.game.onstove.com/News/Notice/Views/13600"}})
    assert m and m["active"] is False and "임시 점검" in m["title"] and m["period"] == ""
    assert build_maintenance({"maintenance": None}) is None
    assert build_maintenance({"maintenance": {"active": False, "title": "12월 24일(목) 로스트아크 임시 점검 완료 안내"}}) is None
    active = build_maintenance({"maintenance": {"active": True, "title": "점검 중"}})
    assert active["active"] is True


def test_latest_notice_shows_when_no_maintenance():
    """끝난 점검의 완료 안내도 일반 공지로는 보인다. 오래된 공지·날짜 없는 공지는 빼고 가장 새것 하나."""
    from webapp.routes.dashboard import build_notice
    now = datetime(2026, 12, 24, 19, 0, tzinfo=KST)
    items = [{"title": "옛 공지", "date": "2026-12-10T10:00:00+09:00", "link": "https://a/1"},
             {"title": "임시 점검 완료 안내", "date": "2026-12-24T12:00:00+09:00", "link": "https://a/3"},
             {"title": "상점 안내", "date": "2026-12-23T12:00:00+09:00", "link": "javascript:alert(1)"},
             {"title": "날짜 없음", "date": None}, "깨진 값"]
    assert build_notice({"notices": items}, now) == {"title": "임시 점검 완료 안내", "link": "https://a/3", "date": "12/24", "key": "https://a/3"}
    assert build_notice({"notices": [items[2]]}, now)["link"] is None  # http(s)가 아닌 주소는 버린다
    assert build_notice({"notices": items[:1]}, now) is None and build_notice({}, now) is None


def test_home_notice_yields_to_maintenance(client):
    notice = {"title": "새 공지 <b>", "date": NOW.isoformat(), "link": "https://a/1"}
    ov = {**OVERVIEW, "notices": [notice]}
    assert "data-notice=" not in get_home(client, overview=httpx.Response(200, json=ov)).text  # 점검 배너가 우선
    body = get_home(client, overview=httpx.Response(200, json={**ov, "maintenance": None}), invites=[INVITE]).text
    assert 'data-notice="https://a/1"' in body and "새 공지 &lt;b&gt;" in body


# ── 받은 초대 ─────────────────────────────────────────────

def test_home_invite_card_shows_hold_then_open_seats(client):
    held = get_home(client, invites=[{**INVITE, "held": True, "hold_minutes": 42, "free_slots": 3, "leader_name": "리퍼짱"}]).text
    assert "자리 보장 42분" in held and "--p: 70%" in held and "리퍼짱" in held and "hc-inv is-wait" in held
    after = get_home(client, invites=[{**INVITE, "held": False, "hold_minutes": 0, "free_slots": 2}]).text
    assert "빈 자리 2" in after and "시작 전까지 수락할 수 있습니다" in after
    assert 'action="/invites/700/accept"' in after


def test_home_invite_log_shows_three_then_folds(client):
    rows = [{"message_id": str(i), "raid_name": "세르카", "difficulty": "하드", "scheduled_datetime": "2026-12-27T21:00:00+09:00",
             "status": s, "character_name": None, "leader_name": "리퍼짱"} for i, s in enumerate(["accepted", "declined", "cancelled", "expired"])]
    with respx.mock:
        log_in(client)
        mock_home()
        respx.get(f"{B}/my-invite-log").mock(return_value=httpx.Response(200, json=rows))
        body = client.get("/main").text
    assert all(f">{label}<" in body for label in ("수락", "거절", "취소됨", "시간 지남"))
    assert "1건 더 보기" in body and "12/27" in body and "hc-inv is-wait" not in body


def test_home_invite_card_survives_old_bot_without_log(client):
    assert "최근 30일 동안 받은 초대가 없습니다." in get_home(client).text


def test_events_carry_period_progress():
    from webapp.routes.dashboard import build_events
    now = datetime(2026, 12, 25, 12, 0, tzinfo=NOW.tzinfo)
    ev = {"title": "출석", "start": (now - timedelta(days=9)).isoformat(), "end": (now + timedelta(days=3)).isoformat()}
    row = build_events({"events": [ev, {"title": "기간 없음"}]}, now)["rows"]
    assert (row[0]["start_md"], row[0]["pct"], row[0]["soon"]) == ("12/16", 75, True)
    assert row[1]["pct"] is None


# ── 난이도 저장(▾) ────────────────────────────────────────

def _pref(client, body, bot=None):
    with respx.mock:
        log_in(client)
        route = respx.post(f"{B}/raid-difficulty-pref").mock(return_value=bot or httpx.Response(200, json={"success": True, "difficulty": "하드"}))
        resp = client.post("/raid-check/difficulty-pref", json=body, headers={"Accept": "application/json"})
    return resp, route


def test_difficulty_pref_forwards_to_bot(client):
    resp, route = _pref(client, {"character_name": "발키리", "raid_name": "세르카", "difficulty": "하드"})
    assert resp.status_code == 200 and resp.json() == {"success": True, "difficulty": "하드", "reason": None}
    sent = __import__("json").loads(route.calls[0].request.content)
    assert sent == {"discord_id": ME, "character_name": "발키리", "raid_name": "세르카", "difficulty": "하드"}


def test_difficulty_pref_bot_rejection_is_reported(client):
    bot = httpx.Response(400, json={"success": False, "reason": "그 캐릭터는 이 난이도에 갈 수 없습니다."})
    resp, _ = _pref(client, {"character_name": "발키리", "raid_name": "세르카", "difficulty": "헬"}, bot)
    assert resp.status_code == 400 and resp.json()["reason"] == "그 캐릭터는 이 난이도에 갈 수 없습니다."


def test_difficulty_pref_validates_body_and_bot_down(client):
    resp, route = _pref(client, {"character_name": "", "raid_name": "세르카", "difficulty": "하드"})
    assert resp.status_code == 400 and not route.called
    null_ok, _ = _pref(client, {"character_name": "발키리", "raid_name": "세르카", "difficulty": None}, httpx.Response(200, json={"success": True, "difficulty": None}))
    assert null_ok.json()["success"] is True and null_ok.json()["difficulty"] is None
    down, _ = _pref(client, {"character_name": "발키리", "raid_name": "세르카", "difficulty": "하드"}, httpx.Response(500))
    assert down.status_code == 502 and down.json()["success"] is False


def test_difficulty_pref_requires_login(client):
    assert client.post("/raid-check/difficulty-pref", json={}).status_code in (302, 303, 307, 401)


# ── 2부: 전투력 조건과 골드 ────────────────────────────────

from webapp.routes.dashboard import build_homework  # noqa: E402


def test_home_shows_locked_difficulty_reason_and_power_note(client):
    a = {**_char("모자람", 1740, raids=[_raid("세르카", "세르카", ["노말", "하드"])]), "combat_power": 4080.4,
         "power_locked": [{"raid_name": "세르카", "difficulty": "마스터", "reason": "전투력 320 부족"},
                          {"raid_name": "벨가르딘", "difficulty": "하드", "reason": "전투력 1,020 부족"}]}
    b = {**_char("옛값", 1740), "combat_power": 4080.4, "power_note": "전투력 확인 필요 · 동기화"}
    body = get_home(client, sm=summary([a, b], extreme=False)).text
    assert "전투력 320 부족" in body and "하드 · 전투력 1,020 부족" in body
    assert body.count("전투력 확인 필요 · 동기화") == 1 and "4,080" in body
    row = build_homework(summary([a], extreme=False))["rows"][0]
    assert (row["total"], [t["raid_name"] for t in row["locked_tiles"]]) == (1, ["벨가르딘"])


def test_home_gold_card_splits_bound_gold(client):
    c = {**_char("발키리", 1740, gold=(30000, 80000)), "gold_earned_bound": 30000, "gold_total_bound": 55000, "gold_left": 1, "gold_role": "gold"}
    d = {**_char("일곱째", 1715, gold=(0, 31500)), "gold_earned_bound": 0, "gold_total_bound": 31500, "gold_left": 1, "gold_role": "bound"}
    sm = summary([c, d], extreme=False, gold={"earned": 30000, "total": 111500, "earned_bound": 30000, "total_bound": 86500})
    sm.update(gold_designated=6, gold_limit=6, gold_raids_per_week=2)
    body = get_home(client, sm=sm).text
    assert "캐릭터당 주 2회" in body and "남은 횟수 2회" in body and "111,500" in body and "86,500" in body
    assert "귀속만" in body and "나머지 캐릭터는 귀속 골드만" in body and "파티 모드 기준" in body


def test_home_tiles_show_gold_and_fragment_carries_unpaid_rows(client):
    """칸에 고른 난이도의 일반/귀속, /main/gold 조각에는 캐릭터별 합계와 골드 없는 칸(home.js가 읽는다)."""
    raids = {name: {"difficulties": {"하드": {"clear_gold": g, "bound_gold": b, "party_mode": True}}}
             for name, g, b in (("가", 50000, 25000), ("나", 42000, 31500), ("다", 40000, 40000))}
    char = _char("발키리", 1750, raids=[_raid(n, n, ["하드"]) for n in raids], gold=(0, 92000))
    sm = summary([char], extreme=False, gold={"earned": 0, "total": 92000})
    with respx.mock:
        log_in(client)
        mock_home(sm=sm)
        respx.get(f"{B}/raids").mock(return_value=httpx.Response(200, json=raids))
        home = client.get("/main").text
        part = client.get("/main/gold").text
    assert "50,000" in home and "귀속 25,000" in home and "귀속 31,500" in home and "골드 없음" in home
    assert 'data-gold-char="발키리"' in part and 'data-total="92000"' in part and 'data-unpaid="다|"' in part


def test_css_tokens_never_reference_themselves():
    """--c-relic: var(--c-relic) 처럼 자기 자신을 가리키면 값이 없어져 다크 테마에서 등급 색이 통째로 빠졌다."""
    import re
    from pathlib import Path
    css = (Path(__file__).parents[1] / "static" / "style.css").read_text(encoding="utf-8")
    assert re.findall(r"(--[\w-]+)\s*:\s*var\(\1\s*\)", css) == []
