"""공대 알림(생성/클리어/게스트 합류) 이력 저장소.
봇 서버의 SQLite(길드 데이터)와는 완전히 분리된, webapp 자체 소유 DB.
알림 자체는 전역(길드 전체) 이벤트 1건이고, 유저별 읽음 여부만 별도 테이블로 추적한다
— 구독 안 한 유저는 애초에 조회하지 않으므로 별도 필터링이 필요 없다.
"""
from datetime import datetime, timedelta, timezone

import aiosqlite

from webapp import config

SCHEMA = """
-- target_discord_id가 NULL이면 길드 전체 이벤트(생성/클리어/게스트 합류), 값이 있으면
-- 그 유저 개인 알림(초대/강퇴/위임/일정 변경/빈자리/파티 완성/시작 시간 — 봇 DM의 웹 복사본).
CREATE TABLE IF NOT EXISTS notifications (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    type              TEXT NOT NULL,
    message_id        TEXT NOT NULL,
    text              TEXT NOT NULL,
    raid_name         TEXT,
    difficulty        TEXT,
    target_discord_id TEXT,
    created_at        TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS notification_reads (
    discord_id      TEXT NOT NULL,
    notification_id INTEGER NOT NULL,
    read_at         TEXT NOT NULL,
    PRIMARY KEY (discord_id, notification_id)
);

CREATE TABLE IF NOT EXISTS notification_subscriptions (
    discord_id           TEXT PRIMARY KEY,
    subscribed           INTEGER NOT NULL DEFAULT 0,
    notify_created       INTEGER NOT NULL DEFAULT 1,
    notify_cleared       INTEGER NOT NULL DEFAULT 1,
    notify_guest_joined  INTEGER NOT NULL DEFAULT 1,
    notify_personal      INTEGER NOT NULL DEFAULT 1
);

-- 레이드+난이도 단위 알림 필터 (봇의 /레이드구독과 같은 개념).
-- 유저에게 필터가 하나도 없으면 "전체 레이드" 알림을 받는다.
-- difficulty가 ''(빈 문자열)이면 그 레이드의 모든 난이도를 뜻한다. NULL을 쓰면 PRIMARY KEY가 NULL을
-- 서로 다른 값으로 취급해 같은 "모든 난이도" 필터가 중복 저장됐다 — 그래서 NULL 대신 ''를 쓴다.
CREATE TABLE IF NOT EXISTS notification_raid_filters (
    discord_id  TEXT NOT NULL,
    raid_name   TEXT NOT NULL,
    difficulty  TEXT,
    PRIMARY KEY (discord_id, raid_name, difficulty)
);

-- 폴링 커서 등 프로세스가 재시작돼도 이어가야 하는 작은 상태(예: 봇 알림 큐 마지막 id).
CREATE TABLE IF NOT EXISTS poll_state (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

-- 로그아웃한 세션(sid) — 만료 시각(epoch 초)까지 그 쿠키를 받지 않는다(webapp/auth/session_revocation.py).
CREATE TABLE IF NOT EXISTS revoked_sessions (
    sid        TEXT PRIMARY KEY,
    expires_at REAL NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_notifications_created_at ON notifications(created_at);
"""

# 기존 DB에 새 컬럼을 추가하는 마이그레이션 — 이미 있으면 sqlite가 에러를 내므로 무시한다.
_MIGRATIONS = [
    "ALTER TABLE notifications ADD COLUMN raid_name TEXT",
    "ALTER TABLE notifications ADD COLUMN difficulty TEXT",
    "ALTER TABLE notification_subscriptions ADD COLUMN notify_created INTEGER NOT NULL DEFAULT 1",
    "ALTER TABLE notification_subscriptions ADD COLUMN notify_cleared INTEGER NOT NULL DEFAULT 1",
    "ALTER TABLE notification_subscriptions ADD COLUMN notify_guest_joined INTEGER NOT NULL DEFAULT 1",
    "ALTER TABLE notifications ADD COLUMN target_discord_id TEXT",
    "ALTER TABLE notification_subscriptions ADD COLUMN notify_personal INTEGER NOT NULL DEFAULT 1",
]

# 모든 난이도 필터를 NULL에서 ''로 옮기는 마이그레이션 — 여러 번 실행해도 결과가 같다.
# 1) 이미 같은 키가 ''로 있으면 NULL 행은 지운다  2) NULL끼리 중복이면 하나만 남긴다  3) 남은 NULL을 ''로.
_FILTER_DEDUPE_MIGRATIONS = [
    "DELETE FROM notification_raid_filters WHERE difficulty IS NULL AND EXISTS ("
    " SELECT 1 FROM notification_raid_filters f2 WHERE f2.discord_id = notification_raid_filters.discord_id"
    " AND f2.raid_name = notification_raid_filters.raid_name AND f2.difficulty = '')",
    "DELETE FROM notification_raid_filters WHERE difficulty IS NULL AND rowid NOT IN ("
    " SELECT MIN(rowid) FROM notification_raid_filters WHERE difficulty IS NULL GROUP BY discord_id, raid_name)",
    "UPDATE notification_raid_filters SET difficulty = '' WHERE difficulty IS NULL",
]

# 2부(2026-12-23) 난이도 이름 — 봇의 bot/data/part2_raids.py PREFERENCE_MAP과 같은 표(서버가 달라 import하지 않는다).
# 공지의 트로피 이관 기준: 옛 노말 → 하드, 옛 하드 → 마스터, 지평 1/2/3단계 → 노말/하드/마스터.
_PART2_FLAG = "part2_filter_migration"
_PART2_MAP = {
    "지평의 성당": {"1단계": "노말", "2단계": "하드", "3단계": "마스터"},
    "세르카": {"노말": "하드", "하드": "마스터"},
    "벨가르딘": {"노말": "하드", "하드": "마스터"},
}


async def _migrate_part2_filters(db) -> None:
    """레이드 필터의 옛 난이도 이름을 한 번만 옮긴다. 옮기기 전 내용은 part2_backup_filters에 남긴다.
    그 레이드에 '마스터' 필터가 이미 있으면 새 이름으로 고른 것이라 보고 건드리지 않는다."""
    cur = await db.execute("SELECT 1 FROM poll_state WHERE key=?", (_PART2_FLAG,))
    if await cur.fetchone():
        return
    await db.execute("BEGIN IMMEDIATE")
    try:
        await db.execute("DROP TABLE IF EXISTS part2_backup_filters")
        await db.execute("CREATE TABLE part2_backup_filters AS SELECT * FROM notification_raid_filters")
        moved = 0
        for raid, mapping in _PART2_MAP.items():
            cur = await db.execute(
                "SELECT discord_id, difficulty FROM notification_raid_filters WHERE raid_name=?", (raid,))
            rows = [tuple(r) for r in await cur.fetchall()]
            if any(d == "마스터" for _, d in rows):
                print(f"[2부 이관] 웹 필터 {raid}: '마스터'가 이미 있어 그대로 두었습니다.")
                continue
            old = [(uid, d) for uid, d in rows if d in mapping]
            await db.executemany(
                "DELETE FROM notification_raid_filters WHERE discord_id=? AND raid_name=? AND difficulty=?",
                [(uid, raid, d) for uid, d in old])
            await db.executemany(
                "INSERT OR IGNORE INTO notification_raid_filters (discord_id, raid_name, difficulty) VALUES (?, ?, ?)",
                [(uid, raid, mapping[d]) for uid, d in old])
            moved += len(old)
        await db.execute("INSERT INTO poll_state (key, value) VALUES (?, ?)", (_PART2_FLAG, _now_iso()))
        await db.commit()
    except BaseException:
        await db.rollback()
        raise
    if moved:
        print(f"[2부 이관] 웹 레이드 필터 {moved}건의 난이도 이름을 옮겼습니다.")


# 이 유저에게 보이는 알림 — 전체 이벤트 + 본인 앞으로 온 개인 알림
_VISIBLE = "(n.target_discord_id IS NULL OR n.target_discord_id = ?)"
_PERSONAL_ONLY = "n.target_discord_id = ?"


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


async def init_db() -> None:
    async with aiosqlite.connect(config.NOTIFICATION_DB_PATH) as db:
        await db.executescript(SCHEMA)
        for migration in _MIGRATIONS:
            try:
                await db.execute(migration)
            except aiosqlite.OperationalError:
                pass  # duplicate column — 이미 마이그레이션됨
        for migration in _FILTER_DEDUPE_MIGRATIONS:
            await db.execute(migration)
        await db.commit()
        await _migrate_part2_filters(db)


async def get_state(key: str) -> str | None:
    async with aiosqlite.connect(config.NOTIFICATION_DB_PATH) as db:
        cur = await db.execute("SELECT value FROM poll_state WHERE key=?", (key,))
        row = await cur.fetchone()
        return row[0] if row else None


async def set_state(key: str, value: str) -> None:
    async with aiosqlite.connect(config.NOTIFICATION_DB_PATH) as db:
        await db.execute(
            "INSERT INTO poll_state (key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, value),
        )
        await db.commit()


async def is_subscribed(discord_id: str) -> bool:
    async with aiosqlite.connect(config.NOTIFICATION_DB_PATH) as db:
        cur = await db.execute(
            "SELECT subscribed FROM notification_subscriptions WHERE discord_id=?", (discord_id,)
        )
        row = await cur.fetchone()
        return bool(row and row[0])


async def set_subscribed(discord_id: str, subscribed: bool) -> None:
    async with aiosqlite.connect(config.NOTIFICATION_DB_PATH) as db:
        await db.execute(
            "INSERT INTO notification_subscriptions (discord_id, subscribed) VALUES (?, ?) "
            "ON CONFLICT(discord_id) DO UPDATE SET subscribed=excluded.subscribed",
            (discord_id, int(subscribed)),
        )
        await db.commit()


EVENT_TYPES = ("created", "cleared", "guest_joined")
_TYPE_COLUMNS = {
    "created": "notify_created",
    "cleared": "notify_cleared",
    "guest_joined": "notify_guest_joined",
}


async def get_preferences(discord_id: str) -> dict:
    """구독 여부 + 종류별 on/off + 레이드 필터 목록.
    행이 없는 유저(설정 안 함)는 종류 전부 on, 필터 없음(=전체 레이드)이 기본값."""
    async with aiosqlite.connect(config.NOTIFICATION_DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        cur = await db.execute(
            "SELECT subscribed, notify_created, notify_cleared, notify_guest_joined, notify_personal "
            "FROM notification_subscriptions WHERE discord_id=?",
            (discord_id,),
        )
        row = await cur.fetchone()
        cur = await db.execute(
            "SELECT raid_name, difficulty FROM notification_raid_filters "
            "WHERE discord_id=? ORDER BY raid_name, difficulty",
            (discord_id,),
        )
        # 저장은 ''(모든 난이도)지만 호출 측은 None을 "모든 난이도"로 쓴다.
        filters = [{**dict(r), "difficulty": dict(r)["difficulty"] or None} for r in await cur.fetchall()]
    return {
        "subscribed": bool(row and row["subscribed"]),
        "notify_created": bool(row["notify_created"]) if row else True,
        "notify_cleared": bool(row["notify_cleared"]) if row else True,
        "notify_guest_joined": bool(row["notify_guest_joined"]) if row else True,
        "notify_personal": bool(row["notify_personal"]) if row else True,
        "raid_filters": filters,
    }


async def set_type_preferences(
    discord_id: str, created: bool, cleared: bool, guest_joined: bool, personal: bool = True,
) -> None:
    async with aiosqlite.connect(config.NOTIFICATION_DB_PATH) as db:
        await db.execute(
            "INSERT INTO notification_subscriptions "
            "(discord_id, subscribed, notify_created, notify_cleared, notify_guest_joined, notify_personal) "
            "VALUES (?, 0, ?, ?, ?, ?) "
            "ON CONFLICT(discord_id) DO UPDATE SET "
            "notify_created=excluded.notify_created, notify_cleared=excluded.notify_cleared, "
            "notify_guest_joined=excluded.notify_guest_joined, notify_personal=excluded.notify_personal",
            (discord_id, int(created), int(cleared), int(guest_joined), int(personal)),
        )
        await db.commit()


async def add_raid_filter(discord_id: str, raid_name: str, difficulty: str | None) -> None:
    async with aiosqlite.connect(config.NOTIFICATION_DB_PATH) as db:
        await db.execute(
            "INSERT OR IGNORE INTO notification_raid_filters (discord_id, raid_name, difficulty) "
            "VALUES (?, ?, ?)",
            (discord_id, raid_name, difficulty or ""),
        )
        await db.commit()


async def remove_raid_filter(discord_id: str, raid_name: str, difficulty: str | None) -> None:
    async with aiosqlite.connect(config.NOTIFICATION_DB_PATH) as db:
        await db.execute(
            "DELETE FROM notification_raid_filters WHERE discord_id=? AND raid_name=? AND difficulty=?",
            (discord_id, raid_name, difficulty or ""),
        )
        await db.commit()


def _matches(
    prefs: dict, event_type: str, raid_name: str | None, difficulty: str | None, targeted: bool = False,
) -> bool:
    """이 알림이 유저의 종류 토글 + 레이드 필터를 통과하는지.
    레이드 정보가 없는 알림(구버전 데이터)은 필터로 거르지 않고 보여준다.
    개인 알림(targeted)은 본인 앞으로 온 것이라 레이드 필터와 무관하게 '개인 알림' 토글만 본다."""
    if targeted:
        return prefs.get("notify_personal", True)
    if not prefs.get(f"notify_{event_type}", True):
        return False
    filters = prefs.get("raid_filters") or []
    if not filters or raid_name is None:
        return True
    for f in filters:
        if f["raid_name"] == raid_name and (f["difficulty"] is None or f["difficulty"] == difficulty):
            return True
    return False


async def event_matches(
    discord_id: str, event_type: str, raid_name: str | None, difficulty: str | None, targeted: bool = False,
) -> bool:
    """실시간 toast(SSE)에서 유저별로 이 이벤트를 보낼지 판단."""
    prefs = await get_preferences(discord_id)
    return _matches(prefs, event_type, raid_name, difficulty, targeted)


async def add_notification(
    event_type: str,
    message_id: str,
    text: str,
    raid_name: str | None = None,
    difficulty: str | None = None,
    target_discord_id: str | None = None,
) -> dict:
    now = _now_iso()
    async with aiosqlite.connect(config.NOTIFICATION_DB_PATH) as db:
        cur = await db.execute(
            "INSERT INTO notifications (type, message_id, text, raid_name, difficulty, target_discord_id, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (event_type, message_id, text, raid_name, difficulty, target_discord_id, now),
        )
        await db.commit()
        return {
            "id": cur.lastrowid,
            "type": event_type,
            "message_id": message_id,
            "text": text,
            "raid_name": raid_name,
            "difficulty": difficulty,
            "target_discord_id": target_discord_id,
            "created_at": now,
        }


def _filter_rows(prefs: dict, rows: list[dict], limit: int) -> list[dict]:
    filtered = [
        r for r in rows
        if _matches(prefs, r["type"], r["raid_name"], r["difficulty"], targeted=bool(r.get("target_discord_id")))
    ]
    return filtered[:limit]


async def list_unread(discord_id: str, limit: int = 30, personal_only: bool = False) -> list[dict]:
    """personal_only: 구독하지 않은 유저 — 전체 이벤트 이력은 안 쌓지만 본인 앞으로 온
    개인 알림(초대/강퇴 등)은 봐야 하므로 그것만 보여준다."""
    prefs = await get_preferences(discord_id)
    scope = _PERSONAL_ONLY if personal_only else _VISIBLE
    async with aiosqlite.connect(config.NOTIFICATION_DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        cur = await db.execute(
            "SELECT n.id, n.type, n.message_id, n.text, n.raid_name, n.difficulty, n.target_discord_id, n.created_at "
            "FROM notifications n "
            f"WHERE {scope} AND NOT EXISTS ("
            "  SELECT 1 FROM notification_reads r "
            "  WHERE r.notification_id = n.id AND r.discord_id = ?"
            ") "
            "ORDER BY n.id DESC",
            (discord_id, discord_id),
        )
        rows = [dict(r) for r in await cur.fetchall()]
    return _filter_rows(prefs, rows, limit)


async def unread_count(discord_id: str, personal_only: bool = False) -> int:
    """읽지 않은 알림 수 — 종류 토글/레이드 필터 적용 후 개수라 list_unread를 재사용한다.
    (알림 보존 기간이 짧아 행 수가 적으므로 전체 조회 비용은 무시할 수준)"""
    return len(await list_unread(discord_id, limit=10**9, personal_only=personal_only))


async def list_read(discord_id: str, limit: int = 30, personal_only: bool = False) -> list[dict]:
    """이미 읽은 알림 — 종 아이콘 패널의 "읽음" 탭용. 종류 토글/레이드 필터는 동일하게 적용."""
    prefs = await get_preferences(discord_id)
    scope = _PERSONAL_ONLY if personal_only else _VISIBLE
    async with aiosqlite.connect(config.NOTIFICATION_DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        cur = await db.execute(
            "SELECT n.id, n.type, n.message_id, n.text, n.raid_name, n.difficulty, n.target_discord_id, n.created_at "
            "FROM notifications n "
            "JOIN notification_reads r ON r.notification_id = n.id AND r.discord_id = ? "
            f"WHERE {scope} "
            "ORDER BY n.id DESC",
            (discord_id, discord_id),
        )
        rows = [dict(r) for r in await cur.fetchall()]
    return _filter_rows(prefs, rows, limit)


async def mark_read_ids(discord_id: str, notification_ids: list[int]) -> int:
    """주어진 알림만 읽음 처리 — 패널이 방금 보여준 목록과 정확히 같은 것만 읽음으로 바꾼다
    (그 사이 새로 도착한 알림까지 읽음 처리하지 않도록)."""
    if not notification_ids:
        return 0
    now = _now_iso()
    async with aiosqlite.connect(config.NOTIFICATION_DB_PATH) as db:
        cur = await db.executemany(
            "INSERT OR IGNORE INTO notification_reads (discord_id, notification_id, read_at) VALUES (?, ?, ?)",
            [(discord_id, nid, now) for nid in notification_ids],
        )
        await db.commit()
        return cur.rowcount


async def mark_all_read(discord_id: str) -> int:
    """이 유저에게 보이는 안 읽은 알림을 전부 읽음 처리(남의 개인 알림은 건드리지 않는다).
    종 아이콘을 열기만 해도 전부 읽음이 되도록. 반환: 새로 읽음 처리된 알림 수."""
    now = _now_iso()
    async with aiosqlite.connect(config.NOTIFICATION_DB_PATH) as db:
        cur = await db.execute(
            "INSERT OR IGNORE INTO notification_reads (discord_id, notification_id, read_at) "
            "SELECT ?, n.id, ? FROM notifications n "
            f"WHERE {_VISIBLE} AND NOT EXISTS ("
            "  SELECT 1 FROM notification_reads r "
            "  WHERE r.notification_id = n.id AND r.discord_id = ?"
            ")",
            (discord_id, now, discord_id, discord_id),
        )
        await db.commit()
        return cur.rowcount


# 주간 리셋(수요일 06:00 KST) 기준 — 봇의 get_week_key와 동일한 경계.
_KST = timezone(timedelta(hours=9))


def _current_week_reset(now: datetime | None = None) -> datetime:
    """현재 주의 시작(가장 최근 수요일 06:00 KST)을 KST datetime으로 반환."""
    now = now or datetime.now(_KST)
    days_since_wed = (now.weekday() - 2) % 7
    week_start = (now - timedelta(days=days_since_wed)).replace(
        hour=6, minute=0, second=0, microsecond=0
    )
    if week_start > now:
        week_start -= timedelta(days=7)
    return week_start


async def delete_before_week_reset() -> int:
    """주간 리셋 이전에 생성된 알림(=지난 주 공대 일정 관련 내역)을 모두 삭제.
    주간 초기화가 지나면 전주 공대 알림이 읽음 탭에서 자동으로 비워진다. 삭제 수 반환."""
    cutoff = _current_week_reset()
    async with aiosqlite.connect(config.NOTIFICATION_DB_PATH) as db:
        # created_at은 UTC ISO. cutoff(KST)를 UTC로 바꿔 문자열 비교(둘 다 ISO offset 포함).
        cutoff_iso = cutoff.astimezone(timezone.utc).isoformat()
        cur = await db.execute("SELECT id FROM notifications WHERE created_at < ?", (cutoff_iso,))
        old_ids = [row[0] for row in await cur.fetchall()]
        if old_ids:
            placeholders = ",".join("?" for _ in old_ids)
            await db.execute(
                f"DELETE FROM notification_reads WHERE notification_id IN ({placeholders})", old_ids
            )
            await db.execute(f"DELETE FROM notifications WHERE id IN ({placeholders})", old_ids)
            await db.commit()
    return len(old_ids)


async def mark_read(discord_id: str, notification_id: int) -> dict | None:
    """읽음 처리하고 해당 알림을 반환(상세 페이지로 리다이렉트할 message_id를 얻기 위함)."""
    async with aiosqlite.connect(config.NOTIFICATION_DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        cur = await db.execute(
            "SELECT id, type, message_id, text, target_discord_id, created_at FROM notifications "
            "WHERE id=? AND (target_discord_id IS NULL OR target_discord_id=?)",
            (notification_id, discord_id),
        )
        row = await cur.fetchone()
        if not row:
            return None
        await db.execute(
            "INSERT OR IGNORE INTO notification_reads (discord_id, notification_id, read_at) "
            "VALUES (?, ?, ?)",
            (discord_id, notification_id, _now_iso()),
        )
        await db.commit()
        return dict(row)


async def delete_expired(retention_days: int) -> int:
    """created_at 기준 retention_days보다 오래된 알림+읽음기록 삭제. 삭제된 알림 수 반환."""
    cutoff = (datetime.now(timezone.utc) - timedelta(days=retention_days)).isoformat()
    async with aiosqlite.connect(config.NOTIFICATION_DB_PATH) as db:
        cur = await db.execute("SELECT id FROM notifications WHERE created_at < ?", (cutoff,))
        expired_ids = [row[0] for row in await cur.fetchall()]
        if expired_ids:
            placeholders = ",".join("?" for _ in expired_ids)
            await db.execute(
                f"DELETE FROM notification_reads WHERE notification_id IN ({placeholders})", expired_ids
            )
            await db.execute(
                f"DELETE FROM notifications WHERE id IN ({placeholders})", expired_ids
            )
            await db.commit()
    return len(expired_ids)


# ── 관리자가 레이드/난이도 이름을 바꿨을 때 — 봇 DB는 봇이 연쇄 갱신하지만 이 DB는 웹앱 소유라
# 여기서 따로 맞춘다. 안 하면 유저의 레이드 필터가 옛 이름을 들고 조용히 매치되지 않는다.

async def rename_raid(old: str, new: str) -> None:
    async with aiosqlite.connect(config.NOTIFICATION_DB_PATH) as db:
        await db.execute("UPDATE notifications SET raid_name=? WHERE raid_name=?", (new, old))
        await db.execute("UPDATE OR REPLACE notification_raid_filters SET raid_name=? WHERE raid_name=?", (new, old))
        await db.commit()


async def rename_difficulty(raid_name: str, old: str, new: str) -> None:
    """''(모든 난이도) 필터는 difficulty=old에 안 걸려 그대로 남는다."""
    async with aiosqlite.connect(config.NOTIFICATION_DB_PATH) as db:
        await db.execute(
            "UPDATE notifications SET difficulty=? WHERE raid_name=? AND difficulty=?", (new, raid_name, old)
        )
        await db.execute(
            "UPDATE OR REPLACE notification_raid_filters SET difficulty=? WHERE raid_name=? AND difficulty=?",
            (new, raid_name, old),
        )
        await db.commit()
