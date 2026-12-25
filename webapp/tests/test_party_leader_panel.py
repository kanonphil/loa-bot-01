"""공대 상세 페이지의 파티장 관리 패널 노출/동작 검증 — 봇 서버는 respx로 모킹."""
import httpx
import respx

from webapp.tests.conftest import log_in, without_toast

PARTY_DETAIL_URL = "http://bot-server.internal/api/internal/parties/p1"
COMMENTS_URL = "http://bot-server.internal/api/internal/parties/p1/comments"
RAIDS_URL = "http://bot-server.internal/api/internal/raids"
PROFICIENCY_URL = "http://bot-server.internal/api/internal/parties/proficiency-options"
SUPPORT_CLASSES_URL = "http://bot-server.internal/api/internal/support-classes"
ELIGIBILITY_URL = "http://bot-server.internal/api/internal/parties/p1/eligibility"
INVITABLE_USERS_URL = "http://bot-server.internal/api/internal/parties/p1/invitable-users"
CLOSE_URL = "http://bot-server.internal/api/internal/parties/p1/close"
CLEAR_URL = "http://bot-server.internal/api/internal/parties/p1/clear"
KICK_URL = "http://bot-server.internal/api/internal/parties/p1/kick"
RESCHEDULE_URL = "http://bot-server.internal/api/internal/parties/p1/reschedule"
TRANSFER_URL = "http://bot-server.internal/api/internal/parties/p1/transfer-leader"
CANCEL_URL = "http://bot-server.internal/api/internal/parties/p1/cancel"
EDIT_DIFFICULTY_URL = "http://bot-server.internal/api/internal/parties/p1/edit-difficulty"

RAIDS = {
    "아르모체(4막)": {
        "short_name": "4막", "icon": "🗡️", "category": "카제로스",
        "is_extreme": False, "is_active": True,
        "available_from": None, "available_until": None,
        "difficulties": {"노말": {"min_level": 1700, "total_slots": 8, "party_split": 4, "gates": 2}},
    },
}

PARTY = {
    "message_id": "p1", "channel_id": "555", "guild_id": "test-guild-id",
    "leader_id": "111", "raid_name": "아르모체(4막)", "difficulty": "노말",
    "proficiency": "숙련", "scheduled_time": "05/20 20:00",
    "scheduled_datetime": "2026-05-20T20:00:00+09:00",
    "total_slots": 8, "min_level": 1700, "status": "recruiting", "memo": None,
    "slots": [
        {"slot_number": 1, "discord_id": "111", "character_name": "리더캐릭",
         "character_class": "워로드", "role": "dps"},
        {"slot_number": 2, "discord_id": "222", "character_name": "멤버캐릭",
         "character_class": "홀리나이트", "role": "support"},
    ],
}


def test_leader_sees_management_panel(client):
    with respx.mock:
        log_in(client, discord_id="111")  # 리더
        respx.get(PARTY_DETAIL_URL).mock(return_value=httpx.Response(200, json=PARTY))
        respx.get(COMMENTS_URL).mock(return_value=httpx.Response(200, json=[]))
        respx.get(RAIDS_URL).mock(return_value=httpx.Response(200, json=RAIDS))
        respx.get(PROFICIENCY_URL).mock(return_value=httpx.Response(200, json=[{"value": "숙련", "label": "숙련", "description": ""}]))
        respx.get(SUPPORT_CLASSES_URL).mock(return_value=httpx.Response(200, json=["홀리나이트"]))
        respx.get(INVITABLE_USERS_URL).mock(return_value=httpx.Response(200, json={"success": True, "users": [], "available_slots": []}))
        resp = client.get("/parties/p1")

    assert resp.status_code == 200
    assert "공대 설정" in resp.text
    assert "멤버캐릭 메뉴" in resp.text  # 멤버 줄의 ⋯ 메뉴(강제 퇴장·위임)


def test_leader_sees_invite_form_with_candidates(client):
    with respx.mock:
        log_in(client, discord_id="111")
        respx.get(PARTY_DETAIL_URL).mock(return_value=httpx.Response(200, json=PARTY))
        respx.get(COMMENTS_URL).mock(return_value=httpx.Response(200, json=[]))
        respx.get(RAIDS_URL).mock(return_value=httpx.Response(200, json=RAIDS))
        respx.get(PROFICIENCY_URL).mock(return_value=httpx.Response(200, json=[{"value": "숙련", "label": "숙련", "description": ""}]))
        respx.get(SUPPORT_CLASSES_URL).mock(return_value=httpx.Response(200, json=["홀리나이트"]))
        respx.get(INVITABLE_USERS_URL).mock(return_value=httpx.Response(
            200, json={"success": True, "users": [{"discord_id": "333", "representative": "초대후보"}], "available_slots": [3, 4]}
        ))
        resp = client.get("/parties/p1")

    assert resp.status_code == 200
    assert "초대후보" in resp.text
    assert "/parties/p1/invite" in resp.text
    assert 'data-invite-slot="3"' in resp.text  # 빈 자리의 초대 버튼


def test_leader_invite_form_hidden_when_no_candidates(client):
    with respx.mock:
        log_in(client, discord_id="111")
        respx.get(PARTY_DETAIL_URL).mock(return_value=httpx.Response(200, json=PARTY))
        respx.get(COMMENTS_URL).mock(return_value=httpx.Response(200, json=[]))
        respx.get(RAIDS_URL).mock(return_value=httpx.Response(200, json=RAIDS))
        respx.get(PROFICIENCY_URL).mock(return_value=httpx.Response(200, json=[{"value": "숙련", "label": "숙련", "description": ""}]))
        respx.get(SUPPORT_CLASSES_URL).mock(return_value=httpx.Response(200, json=["홀리나이트"]))
        respx.get(INVITABLE_USERS_URL).mock(return_value=httpx.Response(200, json={"success": True, "users": [], "available_slots": []}))
        resp = client.get("/parties/p1")

    assert resp.status_code == 200
    assert "/parties/p1/invite" not in resp.text


def test_invite_submit_posts_to_bot_and_redirects(client):
    INVITE_URL = "http://bot-server.internal/api/internal/parties/p1/invite"
    with respx.mock:
        log_in(client, discord_id="111")
        invite_route = respx.post(INVITE_URL).mock(return_value=httpx.Response(200, json={"success": True}))
        resp = client.post("/parties/p1/invite", data={"target_discord_id": "333", "slot_number": "3"})

    assert resp.status_code == 303
    assert without_toast(resp.headers["location"]) == "/parties/p1"
    assert invite_route.called
    import json as _json
    payload = _json.loads(invite_route.calls[0].request.content)
    assert payload == {"discord_id": "111", "target_discord_id": "333", "slot_number": 3}


def test_invite_submit_shows_error_on_failure(client):
    INVITE_URL = "http://bot-server.internal/api/internal/parties/p1/invite"
    with respx.mock:
        log_in(client, discord_id="111")
        respx.post(INVITE_URL).mock(
            return_value=httpx.Response(200, json={"success": False, "reason": "이미 초대된 유저입니다."})
        )
        resp = client.post("/parties/p1/invite", data={"target_discord_id": "333", "slot_number": "3"})

    assert resp.status_code == 303
    assert "join_error=" in resp.headers["location"]


def test_non_leader_does_not_see_management_panel(client):
    with respx.mock:
        log_in(client, discord_id="222")  # 일반 멤버
        respx.get(PARTY_DETAIL_URL).mock(return_value=httpx.Response(200, json=PARTY))
        respx.get(COMMENTS_URL).mock(return_value=httpx.Response(200, json=[]))
        respx.get(RAIDS_URL).mock(return_value=httpx.Response(200, json=RAIDS))
        resp = client.get("/parties/p1")

    assert resp.status_code == 200
    assert "파티장 관리" not in resp.text


def test_close_action_calls_bot(client):
    with respx.mock:
        log_in(client, discord_id="111")
        close_route = respx.post(CLOSE_URL).mock(return_value=httpx.Response(200, json={"success": True}))
        respx.get(PARTY_DETAIL_URL).mock(return_value=httpx.Response(200, json={**PARTY, "status": "closed"}))
        respx.get(COMMENTS_URL).mock(return_value=httpx.Response(200, json=[]))
        respx.get(RAIDS_URL).mock(return_value=httpx.Response(200, json=RAIDS))

        resp = client.post("/parties/p1/close")

    assert resp.status_code == 303  # redirect-after-POST — 뒤로가기 시 폼 재제출 방지
    assert without_toast(resp.headers["location"]) == "/parties/p1"
    assert close_route.called


def test_clear_action_shows_success(client):
    with respx.mock:
        log_in(client, discord_id="111")
        respx.post(CLEAR_URL).mock(return_value=httpx.Response(200, json={"success": True, "cleared_count": 2}))
        respx.get(PARTY_DETAIL_URL).mock(return_value=httpx.Response(200, json={**PARTY, "status": "disbanded"}))
        respx.get(COMMENTS_URL).mock(return_value=httpx.Response(200, json=[]))
        respx.get(RAIDS_URL).mock(return_value=httpx.Response(200, json=RAIDS))

        resp = client.post("/parties/p1/clear")

    assert resp.status_code == 303
    assert without_toast(resp.headers["location"]) == "/parties/p1"


def test_kick_action_shows_error_reason(client):
    with respx.mock:
        log_in(client, discord_id="111")
        respx.post(KICK_URL).mock(
            return_value=httpx.Response(200, json={"success": False, "reason": "파티원을 찾을 수 없습니다."})
        )
        respx.get(PARTY_DETAIL_URL).mock(return_value=httpx.Response(200, json=PARTY))
        respx.get(COMMENTS_URL).mock(return_value=httpx.Response(200, json=[]))
        respx.get(RAIDS_URL).mock(return_value=httpx.Response(200, json=RAIDS))
        respx.get(PROFICIENCY_URL).mock(return_value=httpx.Response(200, json=[{"value": "숙련", "label": "숙련", "description": ""}]))
        respx.get(SUPPORT_CLASSES_URL).mock(return_value=httpx.Response(200, json=["홀리나이트"]))

        resp = client.post("/parties/p1/kick", data={"target_discord_id": "222"})

    assert resp.status_code == 303  # 실패도 렌더하지 않고 에러 사유를 쿼리파라미터로 redirect
    assert "join_error=" in resp.headers["location"]

    with respx.mock:
        respx.get(PARTY_DETAIL_URL).mock(return_value=httpx.Response(200, json=PARTY))
        respx.get(COMMENTS_URL).mock(return_value=httpx.Response(200, json=[]))
        respx.get(RAIDS_URL).mock(return_value=httpx.Response(200, json=RAIDS))
        respx.get(PROFICIENCY_URL).mock(return_value=httpx.Response(200, json=[{"value": "숙련", "label": "숙련", "description": ""}]))
        respx.get(SUPPORT_CLASSES_URL).mock(return_value=httpx.Response(200, json=["홀리나이트"]))
        respx.get(INVITABLE_USERS_URL).mock(return_value=httpx.Response(200, json={"success": True, "users": [], "available_slots": []}))
        resp2 = client.get(resp.headers["location"])
    assert "파티원을 찾을 수 없습니다" in resp2.text


def test_reschedule_action_calls_bot_with_datetime(client):
    with respx.mock:
        log_in(client, discord_id="111")
        reschedule_route = respx.post(RESCHEDULE_URL).mock(
            return_value=httpx.Response(200, json={"success": True, "scheduled_time": "05/21 21:00"})
        )
        respx.get(PARTY_DETAIL_URL).mock(return_value=httpx.Response(200, json=PARTY))
        respx.get(COMMENTS_URL).mock(return_value=httpx.Response(200, json=[]))
        respx.get(RAIDS_URL).mock(return_value=httpx.Response(200, json=RAIDS))

        resp = client.post(
            "/parties/p1/reschedule",
            data={"scheduled_datetime": "2026-05-21T21:00", "memo": "새 공지"},
        )

    assert resp.status_code == 303
    assert without_toast(resp.headers["location"]) == "/parties/p1"
    assert reschedule_route.called
    import json as _json
    assert _json.loads(reschedule_route.calls[0].request.content)["memo"] == "새 공지"  # 예전 폼 하위호환


def test_reschedule_without_memo_field_omits_memo_so_bot_keeps_it(client):
    import json as _json
    with respx.mock:
        log_in(client, discord_id="111")
        route = respx.post(RESCHEDULE_URL).mock(return_value=httpx.Response(200, json={"success": True}))
        client.post("/parties/p1/reschedule", data={"scheduled_datetime": "2026-05-21T21:00"})
    payload = _json.loads(route.calls[0].request.content)
    assert payload == {"discord_id": "111", "scheduled_datetime": "2026-05-21T21:00"}


MEMO_URL = "http://bot-server.internal/api/internal/parties/p1/memo"


def test_memo_submit_posts_to_bot_and_toasts(client):
    import json as _json
    from webapp.tests.conftest import toast_of
    with respx.mock:
        log_in(client, discord_id="111")
        route = respx.post(MEMO_URL).mock(return_value=httpx.Response(200, json={"success": True, "memo": "음성 필수"}))
        resp = client.post("/parties/p1/memo", data={"memo": "  음성 필수 "})
    assert resp.status_code == 303
    assert without_toast(resp.headers["location"]) == "/parties/p1"
    assert toast_of(resp.headers["location"]) == ("메모를 저장했습니다.", "success")
    assert _json.loads(route.calls[0].request.content) == {"discord_id": "111", "memo": "음성 필수"}


def test_memo_submit_empty_clears_and_failure_shows_reason(client):
    import json as _json
    with respx.mock:
        log_in(client, discord_id="111")
        route = respx.post(MEMO_URL).mock(return_value=httpx.Response(200, json={"success": False, "reason": "파티장만 사용할 수 있습니다."}))
        resp = client.post("/parties/p1/memo", data={"memo": ""})
    assert _json.loads(route.calls[0].request.content)["memo"] is None
    assert "join_error=" in resp.headers["location"]


def test_leader_sees_separate_memo_form_and_reschedule_pop_without_memo(client):
    with respx.mock:
        log_in(client, discord_id="111")
        respx.get(PARTY_DETAIL_URL).mock(return_value=httpx.Response(200, json={**PARTY, "memo": "기존 메모"}))
        respx.get(COMMENTS_URL).mock(return_value=httpx.Response(200, json=[]))
        respx.get(RAIDS_URL).mock(return_value=httpx.Response(200, json=RAIDS))
        respx.get(PROFICIENCY_URL).mock(return_value=httpx.Response(200, json=[{"value": "숙련", "label": "숙련", "description": ""}]))
        respx.get(SUPPORT_CLASSES_URL).mock(return_value=httpx.Response(200, json=["홀리나이트"]))
        respx.get(INVITABLE_USERS_URL).mock(return_value=httpx.Response(200, json={"success": True, "users": [], "available_slots": []}))
        resp = client.get("/parties/p1")
    body = resp.text
    assert 'action="/parties/p1/memo"' in body and 'value="기존 메모"' in body
    assert "일정·메모 변경" not in body
    pop = body[body.index('id="reschedule-pop"'):]
    pop = pop[:pop.index("</form>")]
    assert 'name="memo"' not in pop


def test_leader_sees_edit_difficulty_form(client):
    with respx.mock:
        log_in(client, discord_id="111")
        respx.get(PARTY_DETAIL_URL).mock(return_value=httpx.Response(200, json=PARTY))
        respx.get(COMMENTS_URL).mock(return_value=httpx.Response(200, json=[]))
        respx.get(RAIDS_URL).mock(return_value=httpx.Response(200, json=RAIDS))
        respx.get(PROFICIENCY_URL).mock(return_value=httpx.Response(200, json=[{"value": "숙련", "label": "숙련", "description": ""}]))
        respx.get(SUPPORT_CLASSES_URL).mock(return_value=httpx.Response(200, json=["홀리나이트"]))
        respx.get(INVITABLE_USERS_URL).mock(return_value=httpx.Response(200, json={"success": True, "users": [], "available_slots": []}))
        resp = client.get("/parties/p1")

    assert resp.status_code == 200
    assert 'action="/parties/p1/edit-difficulty"' in resp.text


def test_edit_difficulty_action_calls_bot(client):
    with respx.mock:
        log_in(client, discord_id="111")
        edit_route = respx.post(EDIT_DIFFICULTY_URL).mock(return_value=httpx.Response(200, json={"success": True}))
        respx.get(PARTY_DETAIL_URL).mock(return_value=httpx.Response(200, json={**PARTY, "difficulty": "하드"}))
        respx.get(COMMENTS_URL).mock(return_value=httpx.Response(200, json=[]))
        respx.get(RAIDS_URL).mock(return_value=httpx.Response(200, json=RAIDS))

        resp = client.post(
            "/parties/p1/edit-difficulty", data={"difficulty": "하드", "proficiency": "트라이"}
        )

    assert resp.status_code == 303
    assert without_toast(resp.headers["location"]) == "/parties/p1"
    assert edit_route.called
    import json as _json
    payload = _json.loads(edit_route.calls[0].request.content)
    assert payload == {"discord_id": "111", "difficulty": "하드", "proficiency": "트라이"}


def test_edit_difficulty_action_shows_error_reason(client):
    with respx.mock:
        log_in(client, discord_id="111")
        respx.post(EDIT_DIFFICULTY_URL).mock(
            return_value=httpx.Response(200, json={"success": False, "reason": "리더캐릭님이 새 난이도의 요구 레벨(1720)에 못 미칩니다."})
        )
        resp = client.post(
            "/parties/p1/edit-difficulty", data={"difficulty": "하드", "proficiency": "숙련"}
        )

    assert resp.status_code == 303
    assert "join_error=" in resp.headers["location"]


def test_transfer_leader_action_calls_bot(client):
    with respx.mock:
        log_in(client, discord_id="111")
        transfer_route = respx.post(TRANSFER_URL).mock(return_value=httpx.Response(200, json={"success": True}))
        respx.get(PARTY_DETAIL_URL).mock(return_value=httpx.Response(200, json={**PARTY, "leader_id": "222"}))
        respx.get(COMMENTS_URL).mock(return_value=httpx.Response(200, json=[]))
        respx.get(RAIDS_URL).mock(return_value=httpx.Response(200, json=RAIDS))

        resp = client.post("/parties/p1/transfer-leader", data={"new_leader_discord_id": "222"})

    assert resp.status_code == 303
    assert without_toast(resp.headers["location"]) == "/parties/p1"
    assert transfer_route.called


def test_cancel_action_calls_bot_with_reason(client):
    with respx.mock:
        log_in(client, discord_id="111")
        cancel_route = respx.post(CANCEL_URL).mock(return_value=httpx.Response(200, json={"success": True}))
        respx.get(PARTY_DETAIL_URL).mock(return_value=httpx.Response(200, json={**PARTY, "status": "disbanded"}))
        respx.get(COMMENTS_URL).mock(return_value=httpx.Response(200, json=[]))
        respx.get(RAIDS_URL).mock(return_value=httpx.Response(200, json=RAIDS))

        resp = client.post("/parties/p1/cancel", data={"reason": "인원 부족"})

    assert resp.status_code == 303
    assert without_toast(resp.headers["location"]) == "/parties/p1?cancelled=1"


def test_cancel_success_shows_styled_confirmation_when_party_purged(client):
    """실제 취소 처리(db.purge_party)는 파티를 통째로 지우므로, 조회 시 null이 온다.
    이때 밋밋한 "찾을 수 없습니다"가 아니라 취소 완료를 알리는 카드가 떠야 한다."""
    with respx.mock:
        log_in(client, discord_id="111")
        respx.post(CANCEL_URL).mock(return_value=httpx.Response(200, json={"success": True}))
        respx.get(PARTY_DETAIL_URL).mock(return_value=httpx.Response(200, text="null"))

        respx.get(COMMENTS_URL).mock(return_value=httpx.Response(200, json=[]))
        resp = client.post("/parties/p1/cancel", data={"reason": "인원 부족"})
        assert resp.status_code == 303
        assert without_toast(resp.headers["location"]) == "/parties/p1?cancelled=1"

        resp2 = client.get(resp.headers["location"])

    assert resp2.status_code == 200
    assert "공대가 취소되었습니다" in resp2.text
    assert "공대 목록으로" in resp2.text


def test_visiting_unknown_party_shows_not_found_not_cancelled_message(client):
    with respx.mock:
        log_in(client, discord_id="111")
        respx.get(PARTY_DETAIL_URL).mock(return_value=httpx.Response(200, text="null"))

        respx.get(COMMENTS_URL).mock(return_value=httpx.Response(200, json=[]))
        resp = client.get("/parties/p1")

    assert resp.status_code == 200
    assert "공대를 찾을 수 없습니다" in resp.text
    assert "취소되었습니다" not in resp.text


# ── 게스트 초대(API 미등록 서버 멤버) ─────────────────────────

GUEST_CANDIDATES_URL = "http://bot-server.internal/api/internal/parties/p1/guest-candidates"


def test_leader_sees_guest_invite_button(client):
    with respx.mock:
        log_in(client, discord_id="111")
        respx.get(PARTY_DETAIL_URL).mock(return_value=httpx.Response(200, json=PARTY))
        respx.get(COMMENTS_URL).mock(return_value=httpx.Response(200, json=[]))
        respx.get(RAIDS_URL).mock(return_value=httpx.Response(200, json=RAIDS))
        respx.get(PROFICIENCY_URL).mock(return_value=httpx.Response(200, json=[{"value": "숙련", "label": "숙련", "description": ""}]))
        respx.get(SUPPORT_CLASSES_URL).mock(return_value=httpx.Response(200, json=["홀리나이트"]))
        respx.get(INVITABLE_USERS_URL).mock(return_value=httpx.Response(200, json={"success": True, "users": [], "available_slots": []}))
        resp = client.get("/parties/p1")

    assert 'hx-get="/parties/p1/guest-invite"' in resp.text


def test_guest_invite_partial_lists_candidates(client):
    with respx.mock:
        log_in(client, discord_id="111")
        route = respx.get(GUEST_CANDIDATES_URL).mock(return_value=httpx.Response(
            200, json={"success": True, "members": [{"discord_id": "555", "display_name": "게스트후보"}], "available_slots": [2, 3]}
        ))
        resp = client.get("/parties/p1/guest-invite")

    assert resp.status_code == 200
    assert "게스트후보" in resp.text
    assert 'action="/parties/p1/invite-guest"' in resp.text
    assert "3번 슬롯" in resp.text
    assert route.calls[0].request.url.params["guild_id"] == "test-guild-id"


def test_guest_invite_partial_explains_when_nobody_to_invite(client):
    with respx.mock:
        log_in(client, discord_id="111")
        respx.get(GUEST_CANDIDATES_URL).mock(return_value=httpx.Response(200, json={"success": True, "members": [], "available_slots": [2]}))
        resp = client.get("/parties/p1/guest-invite")

    assert "초대할 수 있는 미등록 서버 멤버가 없습니다" in resp.text
    assert "invite-guest" not in resp.text


def test_guest_invite_submit_uses_same_invite_endpoint(client):
    INVITE_URL = "http://bot-server.internal/api/internal/parties/p1/invite"
    with respx.mock:
        log_in(client, discord_id="111")
        invite_route = respx.post(INVITE_URL).mock(return_value=httpx.Response(200, json={"success": True}))
        resp = client.post("/parties/p1/invite-guest", data={"target_discord_id": "555", "slot_number": "2"})

    assert resp.status_code == 303
    assert without_toast(resp.headers["location"]) == "/parties/p1"
    import json as _json
    assert _json.loads(invite_route.calls[0].request.content) == {"discord_id": "111", "target_discord_id": "555", "slot_number": 2}


# ── 초대로 맡아 둔 자리 · 취소 · 다시 맡기 ─────────────────────

INVITES_URL = "http://bot-server.internal/api/internal/parties/p1/invites"


def _detail_with_invites(client, invites, discord_id="111"):
    with respx.mock:
        log_in(client, discord_id=discord_id)
        respx.get(PARTY_DETAIL_URL).mock(return_value=httpx.Response(200, json=PARTY))
        respx.get(COMMENTS_URL).mock(return_value=httpx.Response(200, json=[]))
        respx.get(RAIDS_URL).mock(return_value=httpx.Response(200, json=RAIDS))
        respx.get(PROFICIENCY_URL).mock(return_value=httpx.Response(200, json=[]))
        respx.get(SUPPORT_CLASSES_URL).mock(return_value=httpx.Response(200, json=["홀리나이트"]))
        respx.get(INVITABLE_USERS_URL).mock(return_value=httpx.Response(200, json={"success": True, "users": [], "available_slots": [4]}))
        respx.get(INVITES_URL).mock(return_value=httpx.Response(200, json={"invites": invites}))
        return client.get("/parties/p1").text


def test_leader_sees_held_seat_with_cancel_and_waiting_invites(client):
    body = _detail_with_invites(client, [
        {"slot_number": 3, "held": True, "hold_minutes": 42, "discord_id": "333", "name": "건슬"},
        {"slot_number": 4, "held": False, "hold_minutes": 0, "discord_id": "444", "name": "스카"},
    ])
    assert 'class="pt-slot is-held" data-slot="3"' in body and "자리 보장 42분 남음" in body and "건슬" in body
    assert body.count('action="/parties/p1/invite/cancel"') == 2 and body.count('action="/parties/p1/invite/hold"') == 1
    assert "답을 기다리는 초대" in body and "스카" in body
    assert 'data-invite-slot="4"' in body  # 보장이 끝난 자리는 다시 초대할 수 있다


def test_member_sees_held_seat_without_name_or_cancel(client):
    body = _detail_with_invites(client, [{"slot_number": 3, "held": True, "hold_minutes": 42}], discord_id="222")
    assert "맡아 둔 자리" in body and "invite/cancel" not in body


def test_cancel_and_hold_again_post_to_bot(client):
    for action in ("cancel", "hold"):
        with respx.mock:
            log_in(client, discord_id="111")
            route = respx.post(f"http://bot-server.internal/api/internal/parties/p1/invite/{action}").mock(
                return_value=httpx.Response(200, json={"success": True}))
            resp = client.post(f"/parties/p1/invite/{action}", data={"target_discord_id": "333"})
        assert resp.status_code == 303 and without_toast(resp.headers["location"]) == "/parties/p1"
        import json as _json
        assert _json.loads(route.calls[0].request.content) == {"discord_id": "111", "target_discord_id": "333"}


def test_held_seat_is_not_counted_as_free():
    from webapp.party_logic import group_layout, mark_held
    groups = group_layout(PARTY, 4)
    rest = mark_held(groups, [{"slot_number": 3, "held": True, "hold_minutes": 60}, {"slot_number": 4, "held": False}])
    assert groups[0]["free"] == 1 and [i["slot_number"] for i in rest] == [4]
