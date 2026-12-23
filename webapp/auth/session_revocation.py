"""로그아웃한 세션 무효화.

세션은 서명된 쿠키라 로그아웃해도 브라우저에서 지워질 뿐, 그 전에 복사해 둔 쿠키는 만료(30일)까지
그대로 통했다. 로그인할 때 세션마다 임의의 sid를 넣고, 로그아웃하면 그 sid를 만료 시각까지 막는다.
막은 목록은 알림 DB(webapp 소유)에 두어 재시작해도 유지되고, 조회는 메모리에서 한다.
"""
import logging
import secrets
import time

import aiosqlite

from webapp import config

logger = logging.getLogger("webapp.auth")

MAX_TRACKED = 50000  # 로그인·로그아웃을 반복해 목록을 끝없이 키우는 것 방지 — 넘으면 오래된 것부터 버린다

_revoked: dict[str, float] = {}  # sid → 막아 둘 마지막 시각(epoch 초)


def new_sid() -> str:
    return secrets.token_urlsafe(16)


def is_revoked(sid: str | None) -> bool:
    if not sid:
        return False
    until = _revoked.get(sid)
    if until is None:
        return False
    if until < time.time():
        _revoked.pop(sid, None)
        return False
    return True


def reset() -> None:
    _revoked.clear()


async def load() -> None:
    """앱 시작 때 — 아직 만료 전인 목록을 메모리로 읽고 지난 것은 지운다."""
    now = time.time()
    async with aiosqlite.connect(config.NOTIFICATION_DB_PATH) as db:
        await db.execute("DELETE FROM revoked_sessions WHERE expires_at < ?", (now,))
        await db.commit()
        cur = await db.execute("SELECT sid, expires_at FROM revoked_sessions")
        _revoked.update({sid: until for sid, until in await cur.fetchall()})


async def revoke(sid: str | None) -> None:
    if not sid:
        return
    until = time.time() + config.SESSION_MAX_AGE_DAYS * 24 * 60 * 60
    if len(_revoked) >= MAX_TRACKED:
        for old in sorted(_revoked, key=_revoked.get)[: MAX_TRACKED // 10]:
            _revoked.pop(old, None)
    _revoked[sid] = until
    try:
        async with aiosqlite.connect(config.NOTIFICATION_DB_PATH) as db:
            await db.execute(
                "INSERT OR REPLACE INTO revoked_sessions (sid, expires_at) VALUES (?, ?)", (sid, until),
            )
            await db.execute("DELETE FROM revoked_sessions WHERE expires_at < ?", (time.time(),))
            await db.commit()
    except aiosqlite.Error:
        # 저장에 실패해도 이 프로세스가 도는 동안은 메모리 목록으로 막힌다
        logger.warning("로그아웃 세션 기록 실패", exc_info=True)
