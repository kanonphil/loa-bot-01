import os

os.environ.setdefault("DISCORD_CLIENT_ID", "test-client-id")
os.environ.setdefault("DISCORD_CLIENT_SECRET", "test-client-secret")
os.environ.setdefault("DISCORD_REDIRECT_URI", "http://localhost:8001/callback")
os.environ.setdefault("BOT_API_BASE_URL", "http://bot-server.internal")
os.environ.setdefault("BOT_API_WEBAPP_KEY", "test-webapp-key")
os.environ.setdefault("DISCORD_GUILD_ID", "test-guild-id")
os.environ.setdefault("SESSION_SECRET", "test-session-secret")
# 로컬 실제 .env에 SESSION_HTTPS_ONLY=true가 있어도 테스트는 항상 http로 도니 강제로 false —
# 안 그러면 세션 쿠키에 Secure가 붙어서 TestClient가 로그인 쿠키를 안 돌려보내 전부 로그아웃 상태로 보인다.
os.environ["SESSION_HTTPS_ONLY"] = "false"

import asyncio
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
import respx
from fastapi.testclient import TestClient

from webapp import config, notification_store
from webapp.main import app

TOKEN_URL = "https://discord.com/api/v10/oauth2/token"
USER_URL = "https://discord.com/api/v10/users/@me"
VERIFY_URL = "http://bot-server.internal/api/internal/verify-user"
USER_CHARACTERS_URL = "http://bot-server.internal/api/internal/user-characters"


@pytest.fixture(autouse=True)
def _reset_bot_client_cache():
    """bot_client.get_raids/get_raid_categories/get_support_classes에 붙은 TTL 캐시가
    테스트 간에 새어나가면, 어떤 테스트가 먼저 캐시를 채우느냐에 따라 respx 목킹값이
    무시되고 다른 테스트의 값이 튀어나올 수 있다 — 매 테스트 전후로 비운다."""
    from webapp.clients import bot_client

    bot_client._cache.clear()
    yield
    bot_client._cache.clear()


@pytest.fixture(autouse=True)
def _reset_auth_and_guild_state():
    """등록 여부 TTL 캐시가 테스트 간에 새면 '삭제된 유저' 시나리오가 앞 테스트 값에 가려진다.
    길드 아이콘 재시도는 렌더마다 백그라운드 태스크를 띄우므로 테스트에서는 기본으로 끈다
    (재시도 자체를 검증하는 테스트가 _next_attempt_at을 직접 0으로 되돌린다)."""
    from webapp import guild_info
    from webapp.auth import dependencies

    from webapp import party_events

    def _reset_party_events():
        party_events._seen_ids.clear()
        party_events._pending_vanished.clear()
        party_events._pending_events.clear()
        party_events._admin_hints.clear()

    from webapp import rate_limit

    from webapp.auth import session_revocation

    session_revocation.reset()
    dependencies.clear_registration_cache()
    _reset_party_events()
    rate_limit.reset()  # 테스트끼리 IP("testclient")가 같아 횟수가 쌓이지 않게
    guild_info._next_attempt_at = float("inf")
    yield
    dependencies.clear_registration_cache()
    _reset_party_events()
    guild_info._next_attempt_at = 0.0


@pytest.fixture()
def notification_db(tmp_path, monkeypatch):
    """앱의 lifespan(startup)에 기대지 않고, 테스트가 직접 알림 DB를 준비한다."""
    path = str(tmp_path / "notification_test.db")
    monkeypatch.setattr(config, "NOTIFICATION_DB_PATH", path)
    asyncio.run(notification_store.init_db())
    return path


@pytest.fixture()
def client(notification_db):
    # 브라우저는 POST에 항상 Origin을 보낸다 — CSRF 미들웨어(webapp/csrf.py)가 같은 호스트만 통과시키므로
    # 테스트 클라이언트도 TestClient 기본 호스트(testserver)를 Origin으로 보낸다.
    return TestClient(app, follow_redirects=False, headers={"Origin": "http://testserver"})


def extract_state(location: str) -> str:
    return parse_qs(urlparse(location).query)["state"][0]


def log_in(client: TestClient, discord_id: str = "111", username: str = "tester", admin_mode: bool = True):
    """respx.mock 컨텍스트 안에서 호출 — Discord/봇서버를 모킹해 로그인 상태로 만든다.
    관리자 목록에 있는 유저면 관리자 모드도 켠다(꺼져 있으면 관리 화면·액션이 막힌다) — 꺼진 상태를
    보는 테스트는 admin_mode=False."""
    login_resp = client.get("/login")
    state = extract_state(login_resp.headers["location"])

    respx.post(TOKEN_URL).mock(
        return_value=httpx.Response(200, json={"access_token": "fake-token"})
    )
    respx.get(USER_URL).mock(
        return_value=httpx.Response(200, json={"id": discord_id, "username": username})
    )
    respx.get(VERIFY_URL).mock(
        return_value=httpx.Response(200, json={"discord_id": discord_id, "registered": True})
    )
    respx.get(USER_CHARACTERS_URL).mock(return_value=httpx.Response(200, json=[]))
    resp = client.get("/callback", params={"code": "abc", "state": state})
    if admin_mode and discord_id in config.ADMIN_DISCORD_IDS:
        client.post("/admin/toggle-mode")
    return resp


def without_toast(location: str) -> str:
    """redirect 위치에서 1회성 토스트 파라미터(?toast=…&toast_type=…)를 뗀 경로 — 액션 라우트 테스트가
    "어디로 갔는지"만 볼 때 쓴다."""
    import re as _re

    return _re.sub(r"[?&]toast=[^&]*&toast_type=[^&]*", "", location)


def toast_of(location: str) -> tuple[str, str]:
    """redirect 위치의 토스트 (문구, 종류)."""
    from urllib.parse import parse_qs, urlparse

    q = parse_qs(urlparse(location).query)
    return (q.get("toast", [""])[0], q.get("toast_type", [""])[0])
