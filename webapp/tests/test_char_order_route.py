"""원정대 '순서·골드 캐릭터 정하기' — 화면 렌더, 저장 리다이렉트, 홈 골드 카드 안내 줄."""
import json

import httpx
import respx

from webapp.routes.expedition import order_edit_items
from webapp.tests.conftest import log_in, toast_of, without_toast

B = "http://bot-server.internal/api/internal"

CHARS = [
    {"character_name": "부캐하나", "character_class": "워로드", "item_level": 1700.0, "account_label": "본계정", "is_gold": 0},
    {"character_name": "본캐", "character_class": "바드", "item_level": 1740.0, "account_label": "본계정", "is_gold": 1},
    {"character_name": "부계정캐", "character_class": "소서리스", "item_level": 1690.0, "account_label": "부계정", "is_gold": 0},
]


def _state(saved=False, rep="본캐", gold=("본캐",)):
    return {"saved": saved, "representative": rep, "gold_count": len(gold), "gold_limit": 6,
            "characters": [{"character_name": c["character_name"], "is_gold": c["character_name"] in gold} for c in CHARS]}


def _mock_page(state):
    respx.get(f"{B}/user-characters-grouped").mock(return_value=httpx.Response(200, json=CHARS))
    respx.get(f"{B}/accounts/list").mock(return_value=httpx.Response(200, json=[]))
    if state is None:
        respx.get(f"{B}/char-order").mock(return_value=httpx.Response(404))
    else:
        respx.get(f"{B}/char-order").mock(return_value=httpx.Response(200, json=state))


def _order_data(html: str) -> list[dict]:
    start = html.index('id="exp-order-data">') + len('id="exp-order-data">')
    return json.loads(html[start:html.index("</script>", start)])


def test_page_renders_order_mode_with_gold_first_and_groups_kept(client):
    with respx.mock:
        log_in(client)
        _mock_page(_state())
        resp = client.get("/expedition")
    assert resp.status_code == 200
    html = resp.text
    assert "순서·골드 캐릭터 정하기" in html and 'id="exp-order"' in html
    assert "/static/pages/exp-order.js" in html
    assert "expedition-account-title" in html  # 일반 모드의 계정별 묶음은 그대로
    items = _order_data(html)
    assert [i["name"] for i in items] == ["본캐", "부캐하나", "부계정캐"]
    assert [i["gold"] for i in items] == [True, False, False]
    assert 'class="exp-order-tag is-gold">골드' in html and 'class="exp-order-tag">대표' in html


def test_page_hides_order_mode_when_bot_lacks_endpoint(client):
    with respx.mock:
        log_in(client)
        _mock_page(None)
        resp = client.get("/expedition")
    assert resp.status_code == 200
    assert 'id="exp-order"' not in resp.text and "exp-order.js" not in resp.text


def test_unsaved_order_puts_current_representative_first():
    chars = [dict(c, item_level=c["item_level"]) for c in CHARS]
    out = order_edit_items(chars, _state(saved=False, rep="부계정캐", gold=()))
    assert [i["name"] for i in out["items"]] == ["부계정캐", "부캐하나", "본캐"]
    saved = order_edit_items(chars, _state(saved=True, rep="부캐하나", gold=()))
    assert [i["name"] for i in saved["items"]] == ["부캐하나", "본캐", "부계정캐"]


def test_save_sends_full_order_and_redirects_with_toast(client):
    with respx.mock:
        log_in(client)
        route = respx.put(f"{B}/char-order").mock(return_value=httpx.Response(200, json={"success": True}))
        resp = client.post("/expedition/order", data={
            "order": json.dumps(["본캐", "부캐하나", "부계정캐"]), "gold": json.dumps(["본캐"])}, follow_redirects=False)
    assert resp.status_code == 303
    assert without_toast(resp.headers["location"]) == "/expedition"
    msg, kind = toast_of(resp.headers["location"])
    assert kind == "success" and "대표 본캐" in msg and "골드 캐릭터 1개" in msg
    body = json.loads(route.calls[0].request.content)
    assert body == {"discord_id": "111", "order": ["본캐", "부캐하나", "부계정캐"], "gold": ["본캐"]}


def test_save_failure_shows_bot_reason(client):
    with respx.mock:
        log_in(client)
        respx.put(f"{B}/char-order").mock(return_value=httpx.Response(200, json={"success": False, "reason": "골드 캐릭터는 6개까지 정할 수 있습니다."}))
        resp = client.post("/expedition/order", data={"order": json.dumps(["a"]), "gold": "[]"}, follow_redirects=False)
    assert resp.status_code == 303
    assert toast_of(resp.headers["location"]) == ("골드 캐릭터는 6개까지 정할 수 있습니다.", "error")


def test_save_rejects_broken_payload_without_calling_bot(client):
    with respx.mock:
        log_in(client)
        route = respx.put(f"{B}/char-order").mock(return_value=httpx.Response(200, json={"success": True}))
        resp = client.post("/expedition/order", data={"order": "not json"}, follow_redirects=False)
    assert resp.status_code == 303 and toast_of(resp.headers["location"])[1] == "error"
    assert not route.called


def test_save_requires_login(client):
    resp = client.post("/expedition/order", data={"order": "[]"}, follow_redirects=False)
    assert resp.status_code in (302, 303, 307, 401)


# ── 홈 '이번 주 골드' 안내 줄 ──

def _home_gold(client, designated):
    from webapp.tests.test_home_route import _char, mock_home, summary

    sm = summary([_char("발키리", 1735.0, gold=(1000, 3000))], gold={"earned": 1000, "total": 3000})
    if designated is not None:
        sm["gold_designated"] = designated
        sm["gold_limit"] = 6
    with respx.mock:
        log_in(client)
        mock_home(sm=sm)
        return client.get("/main/gold").text


def test_home_gold_hint_when_not_designated(client):
    html = _home_gold(client, 0)
    assert "원정대에서 골드 캐릭터를 정하면 그 6개만 계산합니다" in html and 'href="/expedition#order"' in html


def test_home_gold_hint_when_designated(client):
    assert "골드 캐릭터 2개만 계산합니다" in _home_gold(client, 2)


def test_home_gold_no_hint_when_bot_does_not_say(client):
    assert "/expedition#order" not in _home_gold(client, None)
