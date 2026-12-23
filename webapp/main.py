import asyncio
import logging
import re
import time
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
from pathlib import Path
from urllib.parse import parse_qs

import httpx
from fastapi import Depends, FastAPI, Request
from fastapi.exceptions import RequestValidationError
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.middleware.gzip import GZipMiddleware
from starlette.middleware.sessions import SessionMiddleware
from starlette.responses import PlainTextResponse, RedirectResponse
from starlette.staticfiles import StaticFiles

from webapp import config, guild_info, notification_store, party_events
from webapp.csrf import OriginCheckMiddleware
from webapp.body_limit import BodySizeLimitMiddleware
from webapp.rate_limit import RateLimitMiddleware
from webapp.security_headers import SecurityHeadersMiddleware
from webapp.clients import bot_client
from webapp.auth import session_revocation
from webapp.auth.dependencies import AdminModeOff, NotAuthenticated
from webapp.flash import redirect_with_toast
from webapp.routes import (
    admin,
    auth_routes,
    calendar,
    character,
    dashboard,
    events,
    expedition,
    invites,
    loa,
    more,
    notifications,
    pages,
    party,
    raid_check,
    ranking,
    tools,
)
from webapp.templating import templates

logger = logging.getLogger("webapp")

CLEANUP_INTERVAL_SECONDS = 6 * 60 * 60  # 6시간마다 보관기간 지난 알림 정리


def _cleanup_sleep_seconds(now: datetime | None = None) -> float:
    """다음 정리까지 대기 — 6시간 주기이되 다음 주간 리셋(수요일 06:00 KST) 직후에 맞춰 깬다.
    프로세스 시작 시각 기준 6시간 주기만 쓰면 리셋 후 최대 6시간 동안 전주 알림이 남았다."""
    now = now or datetime.now(notification_store._KST)
    next_reset = notification_store._current_week_reset(now) + timedelta(days=7)
    until_reset = (next_reset - now).total_seconds() + 5
    return max(5.0, min(CLEANUP_INTERVAL_SECONDS, until_reset))


async def _cleanup_loop() -> None:
    while True:
        try:
            deleted = await notification_store.delete_expired(config.NOTIFICATION_RETENTION_DAYS)
            if deleted:
                logger.info("만료된 알림 %d개 삭제 (보관기간 %d일)", deleted, config.NOTIFICATION_RETENTION_DAYS)
        except Exception:
            logger.exception("알림 자동 정리 중 오류")
        try:
            # 주간 리셋(수요일 06:00 KST)이 지나면 전주 공대 알림을 자동으로 비운다.
            purged = await notification_store.delete_before_week_reset()
            if purged:
                logger.info("전주 공대 알림 %d개 삭제 (주간 리셋)", purged)
        except Exception:
            logger.exception("주간 알림 정리 중 오류")
        await asyncio.sleep(_cleanup_sleep_seconds())


@asynccontextmanager
async def lifespan(app: FastAPI):
    await notification_store.init_db()
    await session_revocation.load()
    await guild_info.refresh()
    cleanup_task = asyncio.create_task(_cleanup_loop())
    party_poll_task = asyncio.create_task(party_events.poll_loop())
    try:
        yield
    finally:
        cleanup_task.cancel()
        party_poll_task.cancel()
        await bot_client.aclose()


# /docs·/redoc·/openapi.json은 끈다 — 로그인 없이 전체 라우트 목록(관리자 경로 포함)이 그대로
# 공개되고 있었고, 30일 접근 로그에서 스캐너가 실제로 받아가고 있었다. 이 앱은 사람이 쓰는 HTML
# 사이트라 API 문서가 필요 없다.
_SAFE_PATH_VALUE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


async def _validate_path_ids(request: Request) -> None:
    """URL 경로의 식별자(message_id·target_discord_id)는 영숫자만 허용한다. 봇 호출 URL에 그대로
    들어가므로 `..`·`%2F` 같은 값이 다른 내부 API 경로로 새는 걸 라우트 앞단에서 막는다
    (bot_client도 한 번 더 이스케이프한다)."""
    for key in ("message_id", "target_discord_id"):
        value = request.path_params.get(key)
        if value is not None and not _SAFE_PATH_VALUE.match(str(value)):
            raise StarletteHTTPException(status_code=404)


app = FastAPI(
    title="로아봇 웹", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None,
    dependencies=[Depends(_validate_path_ids)],
)

templates.env.globals["get_guild_name"] = guild_info.get_name
templates.env.globals["get_guild_icon_url"] = guild_info.get_icon_url
# 정적 파일(CSS/JS) 캐시 무효화용 — 프로세스 시작 시각을 쿼리스트링에 붙인다.
# 이게 없으면 CSS를 고쳐서 재배포해도 브라우저/Cloudflare가 예전 파일을 계속
# 캐시해서, 실제로는 반영됐는데 사용자 눈에는 안 바뀐 것처럼 보이는 문제가 있었다.
templates.env.globals["static_version"] = str(int(time.time()))

app.add_middleware(
    SessionMiddleware,
    secret_key=config.SESSION_SECRET,
    same_site="lax",
    https_only=config.SESSION_HTTPS_ONLY,
    max_age=config.SESSION_MAX_AGE_DAYS * 24 * 60 * 60,
    domain=config.SESSION_COOKIE_DOMAIN,
)

# 원본→Cloudflare 구간이 느려질 때(2026-09-21: 엣지→원본 왕복 1.3초+패킷 손실로 116KB
# CSS가 60초 넘게 걸림) 전송량 자체를 줄이는 게 유일하게 앱 쪽에서 할 수 있는 완화다 —
# HTML/CSS/JS는 gzip으로 5~10배 작아진다. SSE(text/event-stream)는 Starlette가 알아서
# 제외하므로 실시간 알림에는 영향 없음.
app.add_middleware(GZipMiddleware, minimum_size=1000)


# 요청 본문 64KB 상한 — webapp/body_limit.py
app.add_middleware(BodySizeLimitMiddleware)
# IP별 요청 횟수 제한 — webapp/rate_limit.py
app.add_middleware(RateLimitMiddleware)
# 보안 헤더(CSP nonce·no-store·nosniff 등) — webapp/security_headers.py. 429 응답에도 붙도록 바깥에 둔다.
app.add_middleware(SecurityHeadersMiddleware)
# CSRF — 규칙은 webapp/csrf.py 참고. 세션 미들웨어와 무관하게 헤더만 보므로 순서 영향 없음.
app.add_middleware(OriginCheckMiddleware)

class VersionedStaticFiles(StaticFiles):
    """?v=<버전>이 붙은 요청(템플릿이 항상 붙인다)은 내용이 바뀌면 URL이 바뀌므로 1년 immutable,
    버전 없는 요청은 매번 재검증. 안 붙이면 브라우저/Cloudflare가 휴리스틱으로만 캐시해 재요청이 잦았다."""

    async def get_response(self, path, scope):
        response = await super().get_response(path, scope)
        if response.status_code in (200, 304):
            versioned = bool(parse_qs(scope.get("query_string", b"").decode("latin-1")).get("v"))
            response.headers["Cache-Control"] = (
                "public, max-age=31536000, immutable" if versioned else "no-cache"
            )
        return response


STATIC_DIR = Path(__file__).resolve().parent / "static"
app.mount("/static", VersionedStaticFiles(directory=str(STATIC_DIR)), name="static")

app.include_router(auth_routes.router)
app.include_router(pages.router)
app.include_router(dashboard.router)
app.include_router(expedition.router)
app.include_router(character.router)
app.include_router(raid_check.router)
app.include_router(ranking.router)
app.include_router(party.router)
app.include_router(invites.router)
app.include_router(loa.router)
app.include_router(calendar.router)
app.include_router(tools.router)
app.include_router(more.router)
app.include_router(events.router)
app.include_router(notifications.router)
app.include_router(admin.router)

# 기능별 화면 라우트는 webapp/routes/feat_*.py에 따로 둔다(admin.py·party.py가 커서 동시 작업 충돌이 잦았다).
import importlib as _importlib
import pkgutil as _pkgutil

import webapp.routes as _routes_pkg

for _m in sorted(m.name for m in _pkgutil.iter_modules(_routes_pkg.__path__) if m.name.startswith("feat_")):
    app.include_router(_importlib.import_module(f"webapp.routes.{_m}").router)


def _login_required_response(request):
    """로그인이 필요할 때의 응답. 페이지 이동만 /login으로 보낸다 — fetch/htmx/EventSource까지
    /login(307)으로 보내면 그 요청이 /login의 OAuth state를 덮어써서 진행 중이던 로그인이
    invalid_state로 깨지고, htmx POST는 아무 안내 없이 실패했다."""
    headers = request.headers
    is_htmx = bool(headers.get("HX-Request"))
    is_sse = "text/event-stream" in headers.get("accept", "")
    fetch_mode = headers.get("sec-fetch-mode")
    is_fetch = (fetch_mode is not None and fetch_mode != "navigate") or bool(headers.get("x-requested-with"))
    if is_htmx:
        return PlainTextResponse("로그인이 필요합니다.", status_code=401, headers={"HX-Redirect": "/login"})
    if is_sse or is_fetch:
        return PlainTextResponse("로그인이 필요합니다.", status_code=401)
    return RedirectResponse("/login")


@app.exception_handler(NotAuthenticated)
async def not_authenticated_handler(request, exc):
    return _login_required_response(request)


@app.exception_handler(AdminModeOff)
async def admin_mode_off_handler(request, exc):
    """관리자 모드가 꺼진 채 관리 주소·관리자 액션에 들어오면 화면은 홈 + 안내, fetch/htmx는 403 문구."""
    accept = request.headers.get("accept", "")
    if request.headers.get("HX-Request") or (request.method != "GET" and "text/html" not in accept) or "application/json" in accept:
        return PlainTextResponse(exc.detail, status_code=403)
    return redirect_with_toast("/main", exc.detail, "error")


def _error_page(request, status: int, title: str, desc: str):
    if request.headers.get("HX-Request"):
        return PlainTextResponse(title, status_code=status)
    user = request.session.get("user") if "session" in request.scope else None
    return templates.TemplateResponse(
        request, "error.html",
        {"user": user, "active": None, "title": title, "desc": desc},
        status_code=status,
    )


_HTTP_TITLES = {
    403: ("접근할 수 없습니다", "이 작업을 할 권한이 없습니다."),
    404: ("페이지를 찾을 수 없습니다", "주소가 바뀌었거나 삭제된 페이지입니다."),
    405: ("허용되지 않는 요청입니다", "이 주소는 이 방식으로 열 수 없습니다."),
}


@app.exception_handler(StarletteHTTPException)
async def http_exception_handler(request, exc):
    """웹앱 자체가 던지는 403(본인 캐릭터 아님·관리자 아님)/404 등이 FastAPI 기본 JSON으로 떨어졸
    사용자가 원시 {"detail": ...}를 보던 문제. 로그인 필요(401 NotAuthenticated)는 기존대로 /login."""
    if isinstance(exc, NotAuthenticated) or exc.status_code == 401:
        return _login_required_response(request)
    title, desc = _HTTP_TITLES.get(exc.status_code, ("요청을 처리하지 못했습니다", "잠시 후 다시 시도해주세요."))
    if isinstance(exc.detail, str) and exc.detail:
        desc = exc.detail
    return _error_page(request, exc.status_code, title, desc)


@app.exception_handler(RequestValidationError)
async def validation_error_handler(request, exc):
    """폼 필드가 빠졌거나 형식이 틀리면(422) 기본 JSON 대신 안내 — 대부분 뒤로가기·중복 제출·조작된 폼."""
    return _error_page(request, 422, "입력값이 올바르지 않습니다", "필요한 값이 빠졌거나 형식이 맞지 않습니다. 이전 화면으로 돌아가 다시 시도해주세요.")


@app.exception_handler(httpx.HTTPError)
async def bot_unreachable_handler(request, exc):
    """bot_client의 모든 호출이 raise_for_status()라 봇 서버가 죽거나 4xx/5xx를 주면
    모든 페이지가 원시 500으로 떨어졌다 — 한 곳에서 받아 안내 페이지로 바꾼다.
    봇이 403을 주는 경우는 로그인 뒤 관리자 목록에서 빠진 세션(is_admin이 세션에
    고정돼 있음)이라 재로그인을 안내한다."""
    status, title = 502, "봇 서버와 통신하지 못했습니다"
    desc = "잠시 후 다시 시도해주세요. 계속 반복되면 관리자에게 알려주세요."
    if isinstance(exc, httpx.HTTPStatusError) and exc.response.status_code == 403:
        status, title = 403, "관리자 권한이 없습니다"
        desc = "권한이 바뀌었을 수 있습니다. 로그아웃 후 다시 로그인해주세요."
    logger.warning("봇 서버 오류: %s %s → %r", request.method, request.url.path, exc)
    if request.headers.get("HX-Request"):
        return PlainTextResponse(title, status_code=status)
    user = request.session.get("user") if "session" in request.scope else None
    return templates.TemplateResponse(
        request, "error.html",
        {"user": user, "active": None, "title": title, "desc": desc},
        status_code=status,
    )


@app.get("/health")
async def health():
    return {"status": "ok"}
