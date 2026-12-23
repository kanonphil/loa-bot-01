"""로그아웃하면 그 세션의 쿠키는 복사해 둔 것까지 더 통하지 않는다."""
import asyncio

import respx
from fastapi.testclient import TestClient

from webapp.auth import session_revocation
from webapp.main import app
from webapp.tests.conftest import log_in

PAGE = "/tools/auction-calculator"


def _with_cookie(cookie: str) -> TestClient:
    return TestClient(app, follow_redirects=False, cookies={"session": cookie}, headers={"Origin": "http://testserver"})


def test_copied_cookie_stops_working_after_logout(client):
    with respx.mock:
        log_in(client)
        copied = client.cookies.get("session")
        assert _with_cookie(copied).get(PAGE).status_code == 200
        assert client.post("/logout").status_code == 303
        replay = _with_cookie(copied).get(PAGE)
    assert replay.status_code in (302, 307) and replay.headers["location"] == "/login"


def test_other_sessions_of_the_same_user_stay_logged_in(client):
    with respx.mock:
        log_in(client)
        other = TestClient(app, follow_redirects=False, headers={"Origin": "http://testserver"})
        log_in(other)
        client.post("/logout")
        assert other.get(PAGE).status_code == 200


def test_logging_in_again_after_logout_works(client):
    with respx.mock:
        log_in(client)
        client.post("/logout")
        log_in(client)
        assert client.get(PAGE).status_code == 200


def test_revoked_sessions_survive_restart(client):
    with respx.mock:
        log_in(client)
        copied = client.cookies.get("session")
        client.post("/logout")
        session_revocation.reset()          # 프로세스 재시작 — 메모리 목록이 사라진다
        asyncio.run(session_revocation.load())
        assert _with_cookie(copied).get(PAGE).headers.get("location") == "/login"


def test_logout_without_login_records_nothing(client):
    assert client.post("/logout").status_code == 303
    assert session_revocation._revoked == {}
