import json
import os
import aiosqlite
from contextlib import asynccontextmanager
from datetime import datetime, timezone, timedelta
from typing import Optional
from config import encrypt_api_key, decrypt_api_key, is_plaintext_key

# LOA_DB_PATH로 덮어쓸 수 있음 — 로컬 테스트 시 운영 DB(loa_bot.db)와 분리하는 용도.
DB_PATH = os.environ.get("LOA_DB_PATH", "loa_bot.db")
KST = timezone(timedelta(hours=9))

# 진행 중(아직 끝나지 않은) 공대 상태 / 끝난 공대 상태.
# 'disbanded' = 클리어·파티원 전원 이탈·관리자 종료(기존 의미 그대로),
# 'expired'   = 주간 리셋 때 클리어 없이 자동 종료된 공대 — 어디서도 클리어로 세지 않는다.
ACTIVE_STATUSES = ("recruiting", "full", "closed")
ENDED_STATUSES = ("disbanded", "expired")

# 시작 시각이 이만큼 지났는데도 진행 중 상태면 파티장에게 한 번 정리 요청 DM.
OVERDUE_NOTIFY_HOURS = 6


def is_ended(party: dict | None) -> bool:
    """파티가 없거나 이미 끝난 상태(disbanded/expired)면 True."""
    return not party or party.get("status") in ENDED_STATUSES


@asynccontextmanager
async def _connect():
    """모든 DB 접근의 단일 진입점. 호출마다 새 커넥션을 여는 구조는 유지하되,
    웹 API·디스코드 버튼·30초 루프가 동시에 쓸 때 곧바로 'database is locked'가
    나지 않도록 busy_timeout을 건다(WAL 모드는 init_db에서 파일 단위로 한 번 켠다)."""
    async with aiosqlite.connect(DB_PATH) as conn:
        await conn.execute("PRAGMA busy_timeout=5000")
        yield conn


def _week_start_for(dt: datetime) -> datetime:
    """dt가 속한 주의 시작(수요일 06:00 KST). naive면 KST로 간주."""
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=KST)
    dt = dt.astimezone(KST)
    days_since_wed = (dt.weekday() - 2) % 7
    week_start = (dt - timedelta(days=days_since_wed)).replace(
        hour=6, minute=0, second=0, microsecond=0
    )
    if week_start > dt:
        week_start -= timedelta(days=7)
    return week_start


def _parse_db_datetime(value: str | None) -> datetime | None:
    """DB에 섞여 있는 두 가지 시각 형식을 aware datetime으로 — KST ISO 문자열
    (scheduled_datetime/ended_at)과 CURRENT_TIMESTAMP의 naive UTC 'YYYY-MM-DD HH:MM:SS'
    (created_at). 둘을 문자열 그대로 비교하면 형식이 달라 결과가 틀린다."""
    if not value:
        return None
    text = str(value)
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    if dt.tzinfo is None:
        # 'T' 없는 CURRENT_TIMESTAMP 형식은 UTC, 그 외 naive ISO는 KST로 간주
        dt = dt.replace(tzinfo=timezone.utc if "T" not in text else KST)
    return dt

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    discord_id   TEXT PRIMARY KEY,
    loa_api_key  TEXT NOT NULL,
    registered_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS user_characters (
    discord_id      TEXT,
    character_name  TEXT,
    item_level      REAL,
    character_class TEXT,
    cached_at       TIMESTAMP,
    added_at        TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (discord_id, character_name)
);

CREATE TABLE IF NOT EXISTS user_api_keys (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    discord_id  TEXT NOT NULL,
    label       TEXT NOT NULL,
    api_key     TEXT NOT NULL,
    added_at    TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_user_api_keys_discord_id
    ON user_api_keys(discord_id);

CREATE TABLE IF NOT EXISTS raid_completions (
    discord_id     TEXT,
    character_name TEXT,
    raid_name      TEXT,
    difficulty     TEXT,
    week_key       TEXT,
    completed_at   TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (discord_id, character_name, raid_name, difficulty, week_key)
);

CREATE TABLE IF NOT EXISTS parties (
    message_id          TEXT PRIMARY KEY,
    channel_id          TEXT,
    guild_id            TEXT,
    leader_id           TEXT,
    raid_name           TEXT,
    difficulty          TEXT,
    proficiency         TEXT,
    scheduled_time      TEXT,
    scheduled_datetime  TEXT,
    total_slots         INTEGER,
    min_level           INTEGER,
    status              TEXT DEFAULT 'recruiting',
    notified            INTEGER DEFAULT 0,
    memo                TEXT,
    created_at          TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS party_waitlist (
    party_message_id TEXT,
    discord_id       TEXT,
    created_at       TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (party_message_id, discord_id)
);

CREATE TABLE IF NOT EXISTS party_slots (
    party_message_id TEXT,
    slot_number      INTEGER,
    discord_id       TEXT,
    character_name   TEXT,
    character_class  TEXT,
    role             TEXT DEFAULT 'dps',
    joined_at        TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (party_message_id, slot_number)
);

CREATE UNIQUE INDEX IF NOT EXISTS idx_party_user
    ON party_slots(party_message_id, discord_id);

-- 완료(클리어)/취소된 파티가 purge_party로 지워지기 직전에 남기는 이력.
-- 주간 리셋 때 parties/party_slots에서는 완전히 삭제되지만, 여기는 계속 보관된다
-- (캘린더/통계에서 지난달 이전 기록도 조회할 수 있어야 하기 때문).
CREATE TABLE IF NOT EXISTS party_history (
    message_id          TEXT PRIMARY KEY,
    guild_id            TEXT,
    leader_id           TEXT,
    raid_name           TEXT,
    difficulty          TEXT,
    proficiency         TEXT,
    scheduled_time      TEXT,
    scheduled_datetime  TEXT,
    total_slots         INTEGER,
    min_level           INTEGER,
    status              TEXT,
    memo                TEXT,
    created_at          TIMESTAMP,
    slot_count          INTEGER,
    slots_json          TEXT,
    archived_at         TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS guild_settings (
    guild_id         TEXT PRIMARY KEY,
    forum_channel_id TEXT
);

CREATE TABLE IF NOT EXISTS raid_categories (
    name       TEXT PRIMARY KEY,
    sort_order INTEGER NOT NULL DEFAULT 0,
    is_extreme INTEGER NOT NULL DEFAULT 0
);

-- sort_order: 카테고리 안에서의 표시 순서. 이게 없던 시절엔 rowid(= 추가한 순서)로
-- 정렬해서 나중에 추가한 레이드를 위로 올릴 방법이 아예 없었다.
-- is_pinned: 카테고리를 무시하고 모집 목록 맨 위로 올리는 "상단 고정".
CREATE TABLE IF NOT EXISTS raids_data (
    name            TEXT PRIMARY KEY,
    short_name      TEXT NOT NULL,
    icon            TEXT NOT NULL DEFAULT '⚔️',
    category        TEXT NOT NULL,
    is_active       INTEGER NOT NULL DEFAULT 1,
    available_from  TEXT,
    available_until TEXT,
    sort_order      INTEGER NOT NULL DEFAULT 0,
    is_pinned       INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS raid_difficulties (
    raid_name   TEXT NOT NULL,
    difficulty  TEXT NOT NULL,
    min_level   INTEGER NOT NULL,
    total_slots INTEGER NOT NULL,
    party_split INTEGER,
    gates       INTEGER NOT NULL DEFAULT 1,
    sort_order  INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (raid_name, difficulty)
);

CREATE TABLE IF NOT EXISTS job_classes (
    name       TEXT PRIMARY KEY,
    is_support INTEGER NOT NULL DEFAULT 0
);

-- 레이드 체크에서 캐릭터별로 "이 레이드만 보이게" 고른 선택 상태.
-- _state에 행이 없으면 "커스터마이즈 안 함"(입장 가능한 레이드 전체 표시, 기존 동작),
-- _state에 행이 있으면 character_raid_selection에 담긴 레이드만 표시한다
-- (전부 해제해서 0개를 선택한 상태와, 애초에 선택한 적이 없는 상태를 구분하기 위해 테이블을 분리).
CREATE TABLE IF NOT EXISTS character_raid_selection_state (
    discord_id      TEXT,
    character_name  TEXT,
    PRIMARY KEY (discord_id, character_name)
);

CREATE TABLE IF NOT EXISTS character_raid_selection (
    discord_id      TEXT,
    character_name  TEXT,
    raid_name       TEXT,
    PRIMARY KEY (discord_id, character_name, raid_name)
);

-- 캐릭터·레이드별 선호 난이도 (주간 리셋과 무관하게 유지)
CREATE TABLE IF NOT EXISTS raid_difficulty_prefs (
    discord_id      TEXT,
    character_name  TEXT,
    raid_name       TEXT,
    difficulty      TEXT,
    updated_at      TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (discord_id, character_name, raid_name)
);

CREATE TABLE IF NOT EXISTS raid_subscriptions (
    discord_id  TEXT,
    raid_name   TEXT,
    difficulty  TEXT,
    created_at  TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (discord_id, raid_name, difficulty)
);

CREATE TABLE IF NOT EXISTS party_invites (
    message_id     TEXT,
    discord_id     TEXT,
    slot_number    INTEGER NOT NULL DEFAULT 0,
    invited_at     TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    dm_channel_id  TEXT,
    dm_message_id  TEXT,
    PRIMARY KEY (message_id, discord_id)
);

CREATE TABLE IF NOT EXISTS user_preferences (
    discord_id        TEXT PRIMARY KEY,
    pre_notify_hours  REAL NOT NULL DEFAULT 1.0
);

CREATE TABLE IF NOT EXISTS party_comments (
    id                 INTEGER PRIMARY KEY AUTOINCREMENT,
    party_message_id   TEXT,
    discord_id         TEXT,
    author_name        TEXT,
    content            TEXT,
    source             TEXT,  -- 'discord' | 'web'
    discord_message_id TEXT,  -- source='discord'일 때만 채움
    created_at         TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_party_comments_party
    ON party_comments(party_message_id);

CREATE TABLE IF NOT EXISTS notification_logs (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    discord_id  TEXT NOT NULL,
    raid_name   TEXT NOT NULL,
    difficulty  TEXT NOT NULL,
    message_id  TEXT NOT NULL,
    sent_at     TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

-- 봇이 보낸 DM/채널 공지를 웹에도 똑같이 보여주기 위한 개인 알림 큐. 웹앱이 10초마다
-- id 기준으로 새 행만 가져가 자기 알림함에 넣는다(웹앱 DB는 별도라 봇이 직접 못 씀).
CREATE TABLE IF NOT EXISTS web_notifications (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    discord_id  TEXT NOT NULL,
    kind        TEXT NOT NULL,
    message_id  TEXT,
    text        TEXT NOT NULL,
    created_at  TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS party_pre_notifications (
    message_id  TEXT,
    discord_id  TEXT,
    PRIMARY KEY (message_id, discord_id)
);

-- 공대 "클리어"가 실제로 새로 만든 raid_completions 행 목록. 관리자 클리어 되돌리기가
-- 이 목록에 있는 행만 지우도록 — 예전엔 (레이드, 난이도, 주차)만으로 지워서 다른 공대나
-- 수동 체크로 얻은 기록까지 같이 날아갔다.
CREATE TABLE IF NOT EXISTS party_clear_completions (
    message_id      TEXT NOT NULL,
    discord_id      TEXT NOT NULL,
    character_name  TEXT NOT NULL,
    raid_name       TEXT NOT NULL,
    difficulty      TEXT NOT NULL,
    week_key        TEXT NOT NULL,
    PRIMARY KEY (message_id, discord_id, character_name)
);

-- 범용 키-값 설정(관리자가 웹에서 정하는 값 — 예: 거래소 추적 아이템 목록 JSON).
CREATE TABLE IF NOT EXISTS app_settings (
    key    TEXT PRIMARY KEY,
    value  TEXT
);

-- 로스트아크 공용 데이터(공지/이벤트/캘린더/시세)의 마지막 정상 스냅샷 — 재시작해도
-- 카드가 비지 않게 한다(bot/services/loa_content.py).
CREATE TABLE IF NOT EXISTS loa_content_cache (
    key          TEXT PRIMARY KEY,
    payload_json TEXT NOT NULL,
    fetched_at   TEXT NOT NULL
);

-- 추적 아이템 이름 → 거래소 아이템 id(POST /markets/items 검색으로 한 번 찾아 둔다).
CREATE TABLE IF NOT EXISTS loa_market_items (
    name          TEXT PRIMARY KEY,
    item_id       INTEGER NOT NULL,
    category_code INTEGER,
    icon          TEXT,
    resolved_at   TEXT
);

-- 골드 섬 알림(2부에서 캘린더 API가 없어져 2026-12-23부터 쓰지 않는다 — 구독 기록만 보존).
CREATE TABLE IF NOT EXISTS loa_gold_island_subs (
    discord_id  TEXT PRIMARY KEY,
    created_at  TEXT
);

-- 골드 섬 DM 발송 기록(위와 같은 이유로 더 쌓이지 않는다).
CREATE TABLE IF NOT EXISTS loa_gold_island_dm (
    discord_id  TEXT NOT NULL,
    date        TEXT NOT NULL,
    PRIMARY KEY (discord_id, date)
);

-- 캐릭터 전투력/아이템레벨 일별 기록(하루 한 줄, 같은 날 다시 쓰면 덮어쓴다).
CREATE TABLE IF NOT EXISTS character_cp_history (
    character_name  TEXT NOT NULL,
    date            TEXT NOT NULL,
    combat_power    REAL,
    item_level      REAL,
    PRIMARY KEY (character_name, date)
);

-- 관리자 활동 기록(웹·디스코드·관리자 API 공통). undo_json이 있으면 되돌리기 가능.
CREATE TABLE IF NOT EXISTS admin_actions (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    at                TEXT NOT NULL,
    actor_discord_id  TEXT,
    actor_name        TEXT,
    source            TEXT,
    action            TEXT NOT NULL,
    target            TEXT,
    summary           TEXT,
    detail_json       TEXT,
    undo_json         TEXT,
    undone_at         TEXT
);

CREATE INDEX IF NOT EXISTS idx_admin_actions_at ON admin_actions(at);
"""


def get_week_key() -> str:
    """수요일 06:00 KST 기준 현재 주 키 반환"""
    return _week_start_for(datetime.now(KST)).strftime("%Y-%m-%d")


def get_week_key_for_dt(dt_iso: str) -> str:
    """임의 ISO datetime 문자열에 해당하는 주 키 반환."""
    return _week_start_for(datetime.fromisoformat(dt_iso)).strftime("%Y-%m-%d")


def get_week_start_iso() -> str:
    """현재 주 시작 시각(수요일 06:00 KST)을 ISO 문자열로 반환."""
    return _week_start_for(datetime.now(KST)).isoformat()


async def init_db() -> None:
    async with _connect() as db:
        # WAL은 DB 파일에 영구 저장되는 설정 — 읽기와 쓰기가 서로를 막지 않게 한다.
        await db.execute("PRAGMA journal_mode=WAL")
        await db.executescript(SCHEMA)
        # 기존 DB 마이그레이션 (컬럼 없으면 추가)
        for col, definition in [
            ("scheduled_datetime", "TEXT"),
            ("notified",           "INTEGER DEFAULT 0"),
            ("memo",               "TEXT"),
        ]:
            try:
                await db.execute(f"ALTER TABLE parties ADD COLUMN {col} {definition}")
            except Exception:
                pass
        for col, definition in [
            ("is_extreme", "INTEGER NOT NULL DEFAULT 0"),
        ]:
            try:
                await db.execute(f"ALTER TABLE raid_categories ADD COLUMN {col} {definition}")
            except Exception:
                pass
        for col, definition in [
            ("is_active",       "INTEGER NOT NULL DEFAULT 1"),
            ("available_from",  "TEXT"),
            ("available_until", "TEXT"),
            ("sort_order",      "INTEGER NOT NULL DEFAULT 0"),
            ("is_pinned",       "INTEGER NOT NULL DEFAULT 0"),
        ]:
            try:
                await db.execute(f"ALTER TABLE raids_data ADD COLUMN {col} {definition}")
            except Exception:
                pass
        try:
            await db.execute("ALTER TABLE party_slots ADD COLUMN role TEXT DEFAULT 'dps'")
        except Exception:
            pass
        for col, definition in [
            ("item_level",      "REAL"),
            ("character_class", "TEXT"),
            ("cached_at",       "TIMESTAMP"),
            ("api_key_id",      "INTEGER"),
            ("combat_power",    "INTEGER"),   # 전투력 랭킹용 — 아머리 조회로 갱신
            ("combat_power_at", "TIMESTAMP"),
            ("armory_detail_json", "TEXT"),   # 캐릭터 상세 페이지 캐시 — "동기화" 눌러야 갱신
            ("armory_synced_at",   "TIMESTAMP"),
        ]:
            try:
                await db.execute(f"ALTER TABLE user_characters ADD COLUMN {col} {definition}")
            except Exception:
                pass
        try:
            await db.execute("ALTER TABLE party_invites ADD COLUMN slot_number INTEGER NOT NULL DEFAULT 0")
        except Exception:
            pass
        # 초대 DM 메시지 위치 — 웹에서 수락/거절하거나 만료됐을 때 DM의 수락/거절 버튼을 정리하기 위해
        for col in ("dm_channel_id", "dm_message_id"):
            try:
                await db.execute(f"ALTER TABLE party_invites ADD COLUMN {col} TEXT")
            except Exception:
                pass
        try:
            await db.execute("ALTER TABLE parties ADD COLUMN pre_notified INTEGER DEFAULT 0")
        except Exception:
            pass
        try:
            await db.execute("ALTER TABLE parties ADD COLUMN extreme_period_notified INTEGER NOT NULL DEFAULT 0")
        except Exception:
            pass
        for col, definition in [
            # 끝난 시각(KST ISO) — 주간 정리가 "언제 끝났는지" 기준으로 스레드를 지운다.
            # 비어 있으면(이 컬럼 이전에 끝난 공대) 예전처럼 일정/생성 시각으로 판단.
            ("ended_at",         "TEXT"),
            # 클리어 처리 시각 — 'disbanded' 중 실제 클리어만 되돌리기 대상이 된다.
            ("cleared_at",       "TEXT"),
            # 시작 +6시간 정리 요청 DM 발송 여부(1회성)
            ("overdue_notified", "INTEGER NOT NULL DEFAULT 0"),
        ]:
            try:
                await db.execute(f"ALTER TABLE parties ADD COLUMN {col} {definition}")
            except Exception:
                pass
        # 난이도별 클리어 골드(관리자 입력, 비어 있으면 NULL — 주간 골드 합산에서 0으로 센다)
        try:
            await db.execute("ALTER TABLE raid_difficulties ADD COLUMN clear_gold INTEGER")
        except Exception:
            pass
        # 웹 접속 시각(UTC, CURRENT_TIMESTAMP 형식) — 웹앱이 로그인/세션 재확인 때 부르는
        # /api/internal/verify-user가 찍는다(유저당 최대 분당 1회). 관리자 유저 목록의 last_active_at 재료.
        try:
            await db.execute("ALTER TABLE users ADD COLUMN last_seen_at TIMESTAMP")
        except Exception:
            pass
        # on_message가 메시지마다 channel_id로 파티를 찾는다
        await db.execute("CREATE INDEX IF NOT EXISTS idx_parties_channel ON parties(channel_id)")
        await db.commit()
        # 기능별 추가 테이블은 bot/database/schema_*.py에 따로 둔다(이 파일이 너무 커서,
        # 여러 작업이 동시에 SCHEMA 문자열을 고치면 충돌이 잦았다). 이름순으로 적용.
        from bot.database import extra_schemas
        await extra_schemas.apply_all(db)
        await db.commit()
    await seed_game_data()
    await _migrate_encrypt_api_keys()
    await _migrate_backfill_user_api_keys()
    await _migrate_backfill_raid_sort_order()


# ──────────────────────────────────────────────
# 서버 설정
# ──────────────────────────────────────────────

async def set_forum_channel(guild_id: str, forum_channel_id: str) -> None:
    async with _connect() as db:
        await db.execute(
            "INSERT INTO guild_settings (guild_id, forum_channel_id) VALUES (?, ?) "
            "ON CONFLICT(guild_id) DO UPDATE SET forum_channel_id=excluded.forum_channel_id",
            (guild_id, forum_channel_id),
        )
        await db.commit()


async def get_forum_channel_id(guild_id: str) -> Optional[str]:
    async with _connect() as db:
        cur = await db.execute(
            "SELECT forum_channel_id FROM guild_settings WHERE guild_id=?", (guild_id,)
        )
        row = await cur.fetchone()
    return row[0] if row else None


# ──────────────────────────────────────────────
# 사용자 API 키
# ──────────────────────────────────────────────

async def _migrate_encrypt_api_keys() -> None:
    """ENCRYPTION_KEY 설정 시 기존 평문 API 키를 암호화 (1회성 마이그레이션).

    레거시 단일 키(users.loa_api_key)뿐 아니라 부계정 테이블(user_api_keys.api_key)도
    함께 처리한다 — 이전에는 users만 마이그레이션해서, ENCRYPTION_KEY를 나중에
    설정한 서버에서 그 이전에 부계정으로 등록된 키들이 영구히 평문으로 남는 문제가
    있었다(add_user_api_key는 저장 "당시"의 ENCRYPTION_KEY 유무만 반영하기 때문).

    평문 판단은 Fernet 접두어로만 한다(config.is_plaintext_key) — 이미 암호문인 값은
    현재 키로 복호화되지 않더라도(키 교체 등) 절대 다시 암호화하지 않는다."""
    import config as _config

    if not _config.encryption_enabled():
        return
    async with _connect() as db:
        migrated = 0

        cur = await db.execute("SELECT discord_id, loa_api_key FROM users")
        rows = await cur.fetchall()
        for discord_id, stored in rows:
            if stored and is_plaintext_key(stored):
                await db.execute(
                    "UPDATE users SET loa_api_key=? WHERE discord_id=?",
                    (encrypt_api_key(stored), discord_id),
                )
                migrated += 1

        cur = await db.execute("SELECT id, api_key FROM user_api_keys")
        rows = await cur.fetchall()
        for key_id, stored in rows:
            if stored and is_plaintext_key(stored):
                await db.execute(
                    "UPDATE user_api_keys SET api_key=? WHERE id=?",
                    (encrypt_api_key(stored), key_id),
                )
                migrated += 1

        if migrated > 0:
            await db.commit()
            print(f"[DB] API 키 암호화 마이그레이션 완료: {migrated}개")


async def _migrate_backfill_user_api_keys() -> None:
    """부계정 기능 배포 이전에 등록한 유저는 키가 users.loa_api_key에만 있고
    user_api_keys에는 없어서, list_user_api_keys가 빈 목록을 반환해 /원정대 등에서
    "등록 안 됨"으로 잘못 처리되던 문제. user_api_keys가 하나도 없는 유저만
    레거시 키를 그대로 옮겨 채운다(1회성, 이미 있으면 건드리지 않아 새 가입자와 무관)."""
    async with _connect() as db:
        db.row_factory = aiosqlite.Row
        cur = await db.execute("SELECT discord_id, loa_api_key, registered_at FROM users")
        users_rows = await cur.fetchall()

        migrated = 0
        for row in users_rows:
            discord_id = row["discord_id"]
            existing = await (await db.execute(
                "SELECT 1 FROM user_api_keys WHERE discord_id=? LIMIT 1", (discord_id,)
            )).fetchone()
            if existing:
                continue  # 이미 부계정 테이블에 있음 — 새 가입자거나 이미 마이그레이션됨

            char_row = await (await db.execute(
                "SELECT character_name FROM user_characters WHERE discord_id=? ORDER BY added_at LIMIT 1",
                (discord_id,),
            )).fetchone()
            label = char_row["character_name"] if char_row else "기본 계정"

            insert_cur = await db.execute(
                "INSERT INTO user_api_keys (discord_id, label, api_key, added_at) VALUES (?, ?, ?, ?)",
                (discord_id, label, row["loa_api_key"], row["registered_at"]),
            )
            await db.execute(
                "UPDATE user_characters SET api_key_id=? WHERE discord_id=? AND api_key_id IS NULL",
                (insert_cur.lastrowid, discord_id),
            )
            migrated += 1

        if migrated > 0:
            await db.commit()
            print(f"[DB] user_api_keys 백필 마이그레이션 완료: {migrated}명")


async def _migrate_backfill_raid_sort_order() -> None:
    """sort_order 컬럼이 생기기 전에 등록된 레이드는 전부 0이라 정렬이 동점이 된다.
    배포 직후 순서가 바뀌면 안 되므로, 기존 정렬 기준이던 rowid 순서를 그대로
    0..N-1로 옮겨 담는다(카테고리별로 따로 매김). 한 카테고리 안에서 이미
    0이 아닌 값이 하나라도 있으면 사람이 정한 순서로 보고 건드리지 않는다."""
    async with _connect() as db:
        db.row_factory = aiosqlite.Row
        cur = await db.execute(
            "SELECT name, category, sort_order FROM raids_data ORDER BY rowid"
        )
        rows = [dict(r) for r in await cur.fetchall()]

        by_cat: dict[str, list[dict]] = {}
        for r in rows:
            by_cat.setdefault(r["category"], []).append(r)

        backfilled = 0
        for raids in by_cat.values():
            if len(raids) < 2:
                continue
            if any(r["sort_order"] for r in raids):
                continue  # 이미 순서가 매겨진 카테고리
            for i, r in enumerate(raids):
                await db.execute(
                    "UPDATE raids_data SET sort_order=? WHERE name=?", (i, r["name"])
                )
                backfilled += 1

        if backfilled > 0:
            await db.commit()
            print(f"[DB] raids_data.sort_order 백필 완료: {backfilled}개")


async def delete_user(discord_id: str) -> None:
    """유저 데이터 전체 삭제 (관리자용). user_api_keys(부계정 포함)뿐 아니라 참여
    중이던 파티 슬롯·대기열·초대·구독·레이드 선택 상태까지 함께 정리해 고아 row가
    남지 않도록 한다 — 이전에는 이 테이블들이 안 지워져서, 유저를 삭제해도 활성
    공대 화면에 유령 파티원이 계속 표시될 수 있었다. 파티 자체(리더 위임/해체 등
    discord 부수효과가 필요한 처리)는 여기서 다루지 않는다 — 관리자의 강제 탈퇴는
    즉시 반영되는 하드 삭제가 목적이라 봇 인스턴스 없이도 동작해야 하기 때문."""
    async with _connect() as db:
        await db.execute("DELETE FROM users          WHERE discord_id=?", (discord_id,))
        await db.execute("DELETE FROM user_characters WHERE discord_id=?", (discord_id,))
        await db.execute("DELETE FROM user_preferences WHERE discord_id=?", (discord_id,))
        await db.execute("DELETE FROM user_api_keys    WHERE discord_id=?", (discord_id,))
        await db.execute("DELETE FROM party_slots      WHERE discord_id=?", (discord_id,))
        await db.execute("DELETE FROM party_waitlist   WHERE discord_id=?", (discord_id,))
        await db.execute("DELETE FROM party_invites    WHERE discord_id=?", (discord_id,))
        await db.execute("DELETE FROM party_invite_log WHERE discord_id=?", (discord_id,))
        await db.execute("DELETE FROM raid_subscriptions WHERE discord_id=?", (discord_id,))
        await db.execute("DELETE FROM character_raid_selection WHERE discord_id=?", (discord_id,))
        await db.execute("DELETE FROM character_raid_selection_state WHERE discord_id=?", (discord_id,))
        await db.execute("DELETE FROM raid_difficulty_prefs WHERE discord_id=?", (discord_id,))
        await db.commit()


async def set_user_api_key(discord_id: str, api_key: str) -> None:
    async with _connect() as db:
        await db.execute(
            "INSERT INTO users (discord_id, loa_api_key) VALUES (?, ?) "
            "ON CONFLICT(discord_id) DO UPDATE SET loa_api_key=excluded.loa_api_key",
            (discord_id, encrypt_api_key(api_key)),
        )
        await db.commit()


async def get_user_api_key(discord_id: str) -> Optional[str]:
    async with _connect() as db:
        cur = await db.execute(
            "SELECT loa_api_key FROM users WHERE discord_id=?", (discord_id,)
        )
        row = await cur.fetchone()
    return decrypt_api_key(row[0]) if row else None


async def get_all_user_ids() -> list[str]:
    """API 등록 유저 전원의 discord_id — 관리자 전체 공지 DM 대상."""
    async with _connect() as db:
        cur = await db.execute("SELECT discord_id FROM users ORDER BY registered_at")
        rows = await cur.fetchall()
    return [r[0] for r in rows]


async def get_stale_users(days: int = 14) -> list[dict]:
    """캐릭터 동기화가 N일 이상 안 된 유저 — API 키 만료 의심 목록. 매일 04시
    자동 동기화(account_sync_task)가 도는데도 cached_at이 안 움직이면 키가 죽은 것."""
    async with _connect() as db:
        db.row_factory = aiosqlite.Row
        cur = await db.execute(
            "SELECT u.discord_id, u.registered_at, MAX(uc.cached_at) AS last_sync "
            "FROM users u LEFT JOIN user_characters uc ON u.discord_id = uc.discord_id "
            "GROUP BY u.discord_id "
            "HAVING last_sync IS NULL OR last_sync < datetime('now', ?) "
            "ORDER BY last_sync ASC",
            (f"-{days} days",),
        )
        rows = await cur.fetchall()
    return [dict(r) for r in rows]


async def user_exists(discord_id: str) -> bool:
    """discord_id가 /api등록을 마쳐 users 테이블에 있는지만 확인 (복호화 없이 가볍게)."""
    async with _connect() as db:
        cur = await db.execute(
            "SELECT 1 FROM users WHERE discord_id=?", (discord_id,)
        )
        row = await cur.fetchone()
    return row is not None


async def touch_user_last_seen(discord_id: str) -> None:
    """users.last_seen_at을 지금(UTC)으로. 미등록 유저면 아무 일도 없다."""
    async with _connect() as db:
        await db.execute(
            "UPDATE users SET last_seen_at=CURRENT_TIMESTAMP WHERE discord_id=?", (discord_id,)
        )
        await db.commit()


# 관리자 유저 목록(GET /api/internal/admin/users)의 집계 — 유저별 쿼리 없이 한 번에.
# last_active_at = 아래 시각 중 가장 늦은 것(전부 SQLite CURRENT_TIMESTAMP, 즉 UTC
# "YYYY-MM-DD HH:MM:SS" — 같은 형식이라 MAX 문자열 비교가 곧 시간 비교):
#   - party_slots.joined_at        현재 남아 있는 공대 참여(주간 정리로 지워진 공대는 빠짐)
#   - party_comments.created_at    공대 댓글(디스코드 스레드·웹 모두)
#   - raid_completions.completed_at 레이드 클리어 체크(수동 체크·공대 클리어 모두)
#   - users.last_seen_at           웹 로그인/세션 재확인(verify-user)
# 캐릭터 동기화(cached_at)는 자동 갱신도 섞여 있어 넣지 않는다 — 그건 last_sync로 따로 준다.
_ADMIN_USER_LIST_SQL = (
    "WITH act(discord_id, t) AS ("
    "  SELECT discord_id, joined_at FROM party_slots"
    "  UNION ALL SELECT discord_id, created_at FROM party_comments"
    "  UNION ALL SELECT discord_id, completed_at FROM raid_completions"
    "  UNION ALL SELECT discord_id, last_seen_at FROM users"
    "), last_act AS ("
    "  SELECT discord_id, MAX(t) AS last_active_at FROM act WHERE t IS NOT NULL GROUP BY discord_id"
    "), char_agg AS ("
    "  SELECT discord_id, COUNT(*) AS character_count, MAX(cached_at) AS last_sync"
    "  FROM user_characters GROUP BY discord_id"
    ") "
    "SELECT u.discord_id, u.registered_at, "
    "{representative} AS representative, "
    "ca.last_sync AS last_sync, COALESCE(ca.character_count, 0) AS character_count, "
    "la.last_active_at AS last_active_at "
    "FROM users u "
    "LEFT JOIN char_agg ca ON ca.discord_id=u.discord_id "
    "LEFT JOIN last_act la ON la.discord_id=u.discord_id "
    "ORDER BY u.registered_at DESC"
)


async def get_admin_user_list() -> list[dict]:
    """등록 유저 전체 + representative/last_sync/character_count/last_active_at (위 주석 참고)."""
    sql = _ADMIN_USER_LIST_SQL.replace(
        "{representative}", _REPRESENTATIVE_CHARACTER_SQL.format(alias="u")
    )
    async with _connect() as db:
        db.row_factory = aiosqlite.Row
        cur = await db.execute(sql)
        return [dict(r) for r in await cur.fetchall()]


# ──────────────────────────────────────────────
# 유저별 다중 API 키 (부계정 지원)
# ──────────────────────────────────────────────

async def api_key_already_registered(api_key: str) -> bool:
    """같은 로스트아크 API 키가 이미 (누구의 계정으로든) 등록돼 있는지 — 저장값은 암호화돼
    있어(암호문은 매번 달라짐) 복호화해서 비교한다. 유저 수가 수십 명이라 전수 비교로 충분."""
    async with _connect() as db:
        cur = await db.execute("SELECT api_key FROM user_api_keys")
        rows = await cur.fetchall()
    return any(decrypt_api_key(r[0]) == api_key for r in rows if r[0])


async def add_user_api_key_unique(discord_id: str, label: str, api_key: str) -> int | None:
    """add_user_api_key + 중복 키 거부를 한 트랜잭션(BEGIN IMMEDIATE)으로 — 검증 API 왕복
    동안 같은 키 등록 요청이 두 번 들어와도 하나만 저장된다. 중복이면 None."""
    now = datetime.now(KST).isoformat()
    async with _connect() as db:
        await db.execute("BEGIN IMMEDIATE")
        cur = await db.execute("SELECT api_key FROM user_api_keys")
        if any(decrypt_api_key(r[0]) == api_key for r in await cur.fetchall() if r[0]):
            await db.rollback()
            return None
        cur = await db.execute(
            "INSERT INTO user_api_keys (discord_id, label, api_key, added_at) VALUES (?, ?, ?, ?)",
            (discord_id, label, encrypt_api_key(api_key), now),
        )
        new_id = cur.lastrowid
        await db.commit()
    existing = await list_user_api_keys(discord_id)
    if len(existing) == 1:
        await set_user_api_key(discord_id, api_key)
    return new_id


async def relink_unlinked_characters(discord_id: str, api_key_id: int, character_names: list[str]) -> int:
    """api_key_id가 NULL인(키 삭제 후 남은) 이 유저의 캐릭터 중 character_names에 있는 것을
    새 계정에 연결. 반환: 연결한 캐릭터 수."""
    if not character_names:
        return 0
    placeholders = ",".join("?" for _ in character_names)
    async with _connect() as db:
        cur = await db.execute(
            f"UPDATE user_characters SET api_key_id=? WHERE discord_id=? AND api_key_id IS NULL "
            f"AND character_name IN ({placeholders})",
            (api_key_id, discord_id, *character_names),
        )
        await db.commit()
        return cur.rowcount


async def add_user_api_key(discord_id: str, label: str, api_key: str) -> int:
    """새 계정(API 키)을 등록. 이 discord_id의 첫 계정이면 레거시 users.loa_api_key에도 미러링.
    반환: 새로 생성된 user_api_keys.id"""
    now = datetime.now(KST).isoformat()
    async with _connect() as db:
        cur = await db.execute(
            "INSERT INTO user_api_keys (discord_id, label, api_key, added_at) VALUES (?, ?, ?, ?)",
            (discord_id, label, encrypt_api_key(api_key), now),
        )
        new_id = cur.lastrowid
        await db.commit()

    existing = await list_user_api_keys(discord_id)
    if len(existing) == 1:
        # 이 discord_id의 첫 계정 — 레거시 단일 키 컬럼도 함께 채워 기존 호출부 호환 유지
        await set_user_api_key(discord_id, api_key)

    return new_id


async def list_user_api_keys(discord_id: str) -> list[dict]:
    """등록된 계정 목록 (복호화된 키는 포함하지 않음)."""
    async with _connect() as db:
        db.row_factory = aiosqlite.Row
        cur = await db.execute(
            "SELECT id, label, added_at FROM user_api_keys WHERE discord_id=? ORDER BY added_at",
            (discord_id,),
        )
        rows = await cur.fetchall()
    return [dict(r) for r in rows]


async def get_user_api_key_by_id(key_id: int) -> Optional[str]:
    """복호화된 API 키 반환 — 로스트아크 API 호출용 (내부 전용)."""
    async with _connect() as db:
        cur = await db.execute(
            "SELECT api_key FROM user_api_keys WHERE id=?", (key_id,)
        )
        row = await cur.fetchone()
    return decrypt_api_key(row[0]) if row else None


async def remove_user_api_key(discord_id: str, key_id: int) -> bool:
    """계정(API 키) 삭제. 해당 키를 쓰던 캐릭터의 api_key_id는 NULL로 남긴다(캐릭터 자체는 삭제하지 않음).
    삭제한 키가 레거시 users.loa_api_key로 미러링돼 있었다면, 남은 키 중 하나로 승격하거나(없으면) 비운다."""
    async with _connect() as db:
        cur = await db.execute(
            "SELECT api_key FROM user_api_keys WHERE id=? AND discord_id=?",
            (key_id, discord_id),
        )
        row = await cur.fetchone()
        if not row:
            return False
        removed_key_encrypted = row[0]

        await db.execute(
            "UPDATE user_characters SET api_key_id=NULL WHERE api_key_id=?", (key_id,)
        )
        await db.execute(
            "DELETE FROM user_api_keys WHERE id=? AND discord_id=?", (key_id, discord_id)
        )
        await db.commit()

    # 레거시 컬럼이 방금 삭제한 키를 가리키고 있었다면 다른 키로 승격하거나 비운다
    current_legacy = await get_user_api_key(discord_id)
    removed_key = decrypt_api_key(removed_key_encrypted)
    if current_legacy == removed_key:
        remaining = await list_user_api_keys(discord_id)
        if remaining:
            promoted_key = await get_user_api_key_by_id(remaining[0]["id"])
            if promoted_key:
                await set_user_api_key(discord_id, promoted_key)
        else:
            async with _connect() as db:
                await db.execute("DELETE FROM users WHERE discord_id=?", (discord_id,))
                await db.commit()

    return True


async def get_all_api_keys() -> list[dict]:
    """모든 유저의 모든 등록 계정 — 일일 자동 동기화용. {id, discord_id, label} 목록 반환."""
    async with _connect() as db:
        db.row_factory = aiosqlite.Row
        cur = await db.execute(
            "SELECT id, discord_id, label FROM user_api_keys ORDER BY discord_id, added_at"
        )
        rows = await cur.fetchall()
    return [dict(r) for r in rows]


async def get_characters_by_api_key_id(api_key_id: int) -> list[str]:
    """특정 계정(api_key_id)에 연결된 캐릭터 이름 목록."""
    async with _connect() as db:
        cur = await db.execute(
            "SELECT character_name FROM user_characters WHERE api_key_id=? "
            "ORDER BY (sort_order IS NULL), sort_order, added_at",
            (api_key_id,),
        )
        rows = await cur.fetchall()
    return [r[0] for r in rows]


async def get_character_api_key_id(discord_id: str, character_name: str) -> Optional[int]:
    """단일 캐릭터가 연결된 api_key_id 조회. 없으면(레거시 데이터) None."""
    async with _connect() as db:
        cur = await db.execute(
            "SELECT api_key_id FROM user_characters WHERE discord_id=? AND character_name=?",
            (discord_id, character_name),
        )
        row = await cur.fetchone()
    return row[0] if row and row[0] is not None else None


# ──────────────────────────────────────────────
# 캐릭터 등록
# ──────────────────────────────────────────────

async def find_conflicting_owner(character_names: list[str], discord_id: str) -> tuple[str, str] | None:
    """character_names 중 discord_id가 아닌 다른 계정이 이미 등록한 캐릭터가 있으면
    (그 캐릭터명, 그 계정의 discord_id)를 반환. 없으면 None.
    캐릭터명은 게임 내에서 유일하므로, 다른 discord_id가 이미 등록했다면 이 원정대는
    이미 다른 디스코드 계정에 연결된 것 — 원정대 중복 등록 차단에 쓴다."""
    if not character_names:
        return None
    placeholders = ",".join("?" for _ in character_names)
    async with _connect() as db:
        cur = await db.execute(
            f"SELECT character_name, discord_id FROM user_characters "
            f"WHERE character_name IN ({placeholders}) AND discord_id != ? LIMIT 1",
            (*character_names, discord_id),
        )
        row = await cur.fetchone()
    return (row[0], row[1]) if row else None


async def add_character(discord_id: str, character_name: str, api_key_id: int | None = None) -> bool:
    """캐릭터를 등록. 이미 다른 discord_id가 등록한 캐릭터라면 거부한다 —
    verify_and_register_api_key에서 원정대 단위로 미리 막지만, 여기서도 한 번 더
    막아 레이스(동시 등록) 상황에서도 중복 등록이 뚫리지 않게 한다."""
    try:
        async with _connect() as db:
            cur = await db.execute(
                "SELECT 1 FROM user_characters WHERE character_name=? AND discord_id!=?",
                (character_name, discord_id),
            )
            if await cur.fetchone():
                return False
            await db.execute(
                "INSERT INTO user_characters (discord_id, character_name, api_key_id) VALUES (?, ?, ?)",
                (discord_id, character_name, api_key_id),
            )
            await db.commit()
        return True
    except aiosqlite.IntegrityError:
        return False


async def remove_character(discord_id: str, character_name: str) -> bool:
    async with _connect() as db:
        cur = await db.execute(
            "DELETE FROM user_characters WHERE discord_id=? AND character_name=?",
            (discord_id, character_name),
        )
        await db.execute(
            "DELETE FROM raid_difficulty_prefs WHERE discord_id=? AND character_name=?",
            (discord_id, character_name),
        )
        await db.commit()
        return cur.rowcount > 0


async def get_active_party_slots_for_character(discord_id: str, character_name: str) -> list[str]:
    """이 discord_id가 이 캐릭터로 현재 참여 중인 활성(recruiting/full/closed) 파티의
    message_id 목록. 캐릭터 삭제 시 그 파티에서도 자동으로 나가게 하기 위한 조회 —
    이전에는 캐릭터를 삭제해도 참여 중이던 파티 슬롯이 그대로 남아 유령 파티원이 됐다."""
    async with _connect() as db:
        cur = await db.execute(
            "SELECT ps.party_message_id FROM party_slots ps "
            "JOIN parties p ON p.message_id = ps.party_message_id "
            "WHERE ps.discord_id=? AND ps.character_name=? "
            "AND p.status IN ('recruiting', 'full', 'closed')",
            (discord_id, character_name),
        )
        rows = await cur.fetchall()
    return [r[0] for r in rows]


async def get_user_characters(discord_id: str) -> list[str]:
    async with _connect() as db:
        cur = await db.execute(
            "SELECT character_name FROM user_characters WHERE discord_id=? "
            "ORDER BY (sort_order IS NULL), sort_order, added_at",
            (discord_id,),
        )
        rows = await cur.fetchall()
    return [r[0] for r in rows]


async def update_character_combat_power(discord_id: str, character_name: str, combat_power: float) -> bool:
    """전투력 캐시 갱신 (랭킹용). 아머리 조회로 얻은 값을 저장한다.
    소수점 2자리까지 그대로 저장한다 — 로스트아크 오픈API 원본이 "4,368.47"처럼
    소수점을 포함해서 내려주고, SQLite는 INTEGER 선언 컬럼이라도 소수부가 있는 값을
    잘라내지 않고 REAL로 그대로 보존한다(정수로 반올림해서 버리지 않음).
    combat_power_at은 "API에서 실제로 받은 시각"이다 — 값을 못 받았으면(응답 null) 이 함수를 부르지 말 것.
    입장 판정(bot/data/raid_entry.py)이 이 시각으로 2부 뒤 값인지 가린다.
    반환값 False는 discord_id+character_name이 user_characters에 없어(등록 안 된 캐릭터,
    또는 다른 계정 소유) 아무 행도 갱신되지 않았다는 뜻 — 호출부가 로깅할 수 있게 알려준다."""
    async with _connect() as db:
        cur = await db.execute(
            "UPDATE user_characters SET combat_power=?, combat_power_at=CURRENT_TIMESTAMP "
            "WHERE discord_id=? AND character_name=?",
            (float(combat_power), discord_id, character_name),
        )
        updated = cur.rowcount > 0
        if updated:
            # 전투력 추이용 일별 기록(하루 한 줄, 같은 날 다시 쓰면 덮어쓴다). 일일 4시 동기화,
            # 수동 동기화, 캐릭터 상세 동기화가 모두 이 함수를 거치므로 여기 한 곳에서 남긴다.
            # 아이템레벨은 같은 동기화가 직전에 갱신한 캐시 값을 함께 적는다.
            await db.execute(
                "INSERT INTO character_cp_history (character_name, date, combat_power, item_level) "
                "SELECT character_name, ?, ?, item_level FROM user_characters "
                "WHERE discord_id=? AND character_name=? "
                "ON CONFLICT(character_name, date) DO UPDATE SET "
                "combat_power=excluded.combat_power, "
                "item_level=COALESCE(excluded.item_level, character_cp_history.item_level)",
                (datetime.now(KST).date().isoformat(), float(combat_power), discord_id, character_name),
            )
        await db.commit()
        return updated


async def get_cp_history(character_name: str, days: int = 90) -> list[dict]:
    """캐릭터 전투력/아이템레벨 일별 기록(오래된 날짜부터)."""
    since = (datetime.now(KST).date() - timedelta(days=max(int(days), 1) - 1)).isoformat()
    async with _connect() as db:
        db.row_factory = aiosqlite.Row
        cur = await db.execute(
            "SELECT date, combat_power, item_level FROM character_cp_history "
            "WHERE character_name=? AND date>=? ORDER BY date",
            (character_name, since),
        )
        return [dict(r) for r in await cur.fetchall()]


async def get_cp_baselines(character_names: list[str], days: int = 7) -> dict[str, float]:
    """랭킹 cp_growth_7d용 — 각 캐릭터의 'days일 전 이전 마지막 기록' 전투력.
    그만큼 오래된 기록이 없으면 빠진다(증가량 null)."""
    names = [n for n in dict.fromkeys(character_names) if n]
    if not names:
        return {}
    cutoff = (datetime.now(KST).date() - timedelta(days=days)).isoformat()
    out: dict[str, float] = {}
    async with _connect() as db:
        for i in range(0, len(names), 500):
            chunk = names[i:i + 500]
            marks = ",".join("?" * len(chunk))
            cur = await db.execute(
                "SELECT h.character_name, h.combat_power FROM character_cp_history h "
                "JOIN (SELECT character_name, MAX(date) AS d FROM character_cp_history "
                f"      WHERE date<=? AND combat_power IS NOT NULL AND character_name IN ({marks}) "
                "      GROUP BY character_name) last "
                "ON last.character_name=h.character_name AND last.d=h.date",
                (cutoff, *chunk),
            )
            for name, cp in await cur.fetchall():
                out[name] = cp
    return out


async def get_character_armory_cache(discord_id: str, character_name: str) -> dict | None:
    """캐릭터 상세 페이지 캐시(아머리 조회 결과) — "동기화"를 누르기 전까지는 이 값을 그대로
    보여준다(F5로 로스트아크 API를 다시 부르지 않기 위함). 캐시가 없으면 None."""
    async with _connect() as db:
        cur = await db.execute(
            "SELECT armory_detail_json, armory_synced_at FROM user_characters "
            "WHERE discord_id=? AND character_name=?",
            (discord_id, character_name),
        )
        row = await cur.fetchone()
    if not row or not row[0]:
        return None
    import json

    return {"detail": json.loads(row[0]), "synced_at": row[1]}


async def set_character_armory_cache(discord_id: str, character_name: str, detail: dict) -> bool:
    """"동기화" 버튼(또는 최초 조회 시 1회)으로 갱신한 아머리 상세를 캐시에 저장.
    반환값 False는 update_character_combat_power와 동일한 이유로 아무 행도 갱신되지 않았다는 뜻."""
    import json

    async with _connect() as db:
        cur = await db.execute(
            "UPDATE user_characters SET armory_detail_json=?, armory_synced_at=CURRENT_TIMESTAMP "
            "WHERE discord_id=? AND character_name=?",
            (json.dumps(detail, ensure_ascii=False), discord_id, character_name),
        )
        await db.commit()
        return cur.rowcount > 0


async def get_expedition_ranking(metric: str, limit: int = 100, role: str | None = None) -> list[dict]:
    """전체 원정대(모든 유저의 모든 캐릭터) 랭킹.
    metric: 'combat_power' | 'item_level' | 'weekly_clears'.
    role: 'dps' | 'support' | None — combat_power 지표에서만 적용되는 딜러/서포터 필터.
    딜러가 압도적으로 많고(서포터는 전체 직업의 일부뿐) 두 그룹의 전투력 체급이
    달라서, 섞어서 한 줄로 세우면 서포터가 상위권에 거의 안 보였다. item_level/
    weekly_clears에는 적용하지 않는다(요청 범위가 전투력 랭킹으로 한정됨).
    반환 각 항목: discord_id, character_name, character_class, value(정렬 기준값),
    item_level, combat_power(참고 표시용)."""
    async with _connect() as db:
        db.row_factory = aiosqlite.Row
        if metric == "weekly_clears":
            week = get_week_key()
            # 원정대(discord_id) 단위로 합산 — 캐릭터마다 따로 줄을 세우면 같은 사람이
            # 여러 캐릭터로 여러 번 등장해 "누가 많이 클리어했는지"를 한눈에 보기 어려웠다.
            # 표시용 이름/직업은 그 원정대의 대표 캐릭터(최초 등록 캐릭터 — 초대 대상자
            # 목록(ManageView._handle_invite)과 동일한 기준)를 쓴다.
            # user_characters와 INNER JOIN — 게스트 초대(API 키 미등록자)로 참여해
            # 클리어된 raid_completions 행은 user_characters에 매칭되는 캐릭터가 없어
            # LEFT JOIN이면 class/item_level이 NULL인 채로 랭킹에 노출됐다. "원정대
            # 랭킹"은 실제 등록된 길드원 캐릭터만 보여줘야 하므로 INNER JOIN으로 제외한다.
            cur = await db.execute(
                "SELECT c.discord_id, "
                "  rep.character_name AS character_name, "
                "  rep.character_class AS character_class, "
                "  rep.item_level AS item_level, "
                "  rep.combat_power AS combat_power, "
                "  COUNT(*) AS value "
                "FROM raid_completions c "
                "JOIN user_characters uc "
                "  ON uc.discord_id=c.discord_id AND uc.character_name=c.character_name "
                "LEFT JOIN user_characters rep "
                f"  ON rep.discord_id=c.discord_id AND rep.character_name={_REPRESENTATIVE_CHARACTER_SQL.format(alias='c')} "
                "WHERE c.week_key=? "
                "GROUP BY c.discord_id "
                "ORDER BY value DESC "
                "LIMIT ?",
                (week, limit),
            )
        else:
            column = "combat_power" if metric == "combat_power" else "item_level"
            role_join = ""
            role_filter = ""
            if metric == "combat_power" and role in ("dps", "support"):
                role_join = "JOIN job_classes jc ON jc.name = user_characters.character_class "
                role_filter = f"AND jc.is_support = {1 if role == 'support' else 0} "
            cur = await db.execute(
                f"SELECT user_characters.discord_id, user_characters.character_name, "
                f"user_characters.character_class, user_characters.item_level, "
                f"user_characters.combat_power, user_characters.{column} AS value "
                f"FROM user_characters {role_join}"
                f"WHERE user_characters.{column} IS NOT NULL AND user_characters.{column} > 0 "
                f"{role_filter}"
                f"ORDER BY value DESC LIMIT ?",
                (limit,),
            )
        rows = await cur.fetchall()
    entries = [dict(r) for r in rows]
    # 7일 전투력 증가량 — 현재 캐시 전투력 − 7일 전(이전) 마지막 기록. 비교할 기록이 없으면 None.
    baselines = await get_cp_baselines([e.get("character_name") for e in entries])
    for e in entries:
        base, cp = baselines.get(e.get("character_name")), e.get("combat_power")
        e["cp_growth_7d"] = round(float(cp) - float(base), 2) if base is not None and cp is not None else None
    return entries


async def update_character_cache(
    discord_id: str, character_name: str, item_level: float, character_class: str,
    api_key_id: int | None = None,
) -> None:
    """캐릭터 캐시 갱신. api_key_id를 넘기면 해당 캐릭터가 어느 계정 소속인지도 함께 기록한다
    (None이면 기존 값 유지 — 매번 새로 조회하지 않는 호출부와 호환)."""
    async with _connect() as db:
        if api_key_id is not None:
            await db.execute(
                "UPDATE user_characters SET item_level=?, character_class=?, "
                "cached_at=CURRENT_TIMESTAMP, api_key_id=? "
                "WHERE discord_id=? AND character_name=?",
                (item_level, character_class, api_key_id, discord_id, character_name),
            )
        else:
            await db.execute(
                "UPDATE user_characters SET item_level=?, character_class=?, cached_at=CURRENT_TIMESTAMP "
                "WHERE discord_id=? AND character_name=?",
                (item_level, character_class, discord_id, character_name),
            )
        await db.commit()


async def get_cached_characters(discord_id: str, max_age_hours: int = 6) -> list[dict]:
    """캐시된 캐릭터 목록. max_age_hours 이상 지난 항목은 item_level=None 반환."""
    async with _connect() as db:
        db.row_factory = aiosqlite.Row
        cur = await db.execute(
            "SELECT character_name, character_class, "
            "CASE WHEN cached_at >= datetime('now', ?) THEN item_level ELSE NULL END AS item_level, "
            "combat_power, combat_power_at "
            "FROM user_characters WHERE discord_id=? "
            "ORDER BY (sort_order IS NULL), sort_order, added_at",
            (f"-{max_age_hours} hours", discord_id),
        )
        rows = await cur.fetchall()
    return [dict(r) for r in rows]


async def get_cached_characters_with_account(discord_id: str, max_age_hours: int = 6) -> list[dict]:
    """캐시된 캐릭터 목록 + 소속 계정 라벨(account_label). 웹 원정대 페이지에서
    계정별로 묶어 보여주는 용도. 계정 정보가 없는(레거시) 캐릭터는 account_label=None."""
    async with _connect() as db:
        db.row_factory = aiosqlite.Row
        cur = await db.execute(
            "SELECT uc.character_name, uc.character_class, "
            "CASE WHEN uc.cached_at >= datetime('now', ?) THEN uc.item_level ELSE NULL END AS item_level, "
            "uc.api_key_id, k.label AS account_label, uc.cached_at, uc.is_gold, "
            "uc.combat_power, uc.combat_power_at "
            "FROM user_characters uc "
            "LEFT JOIN user_api_keys k ON k.id = uc.api_key_id "
            "WHERE uc.discord_id=? ORDER BY (uc.sort_order IS NULL), uc.sort_order, uc.added_at",
            (f"-{max_age_hours} hours", discord_id),
        )
        rows = await cur.fetchall()
    return [dict(r) for r in rows]


# ──────────────────────────────────────────────
# 레이드 체크
# ──────────────────────────────────────────────

async def get_completions(
    discord_id: str, character_name: str, week_key: str | None = None
) -> set[str]:
    week = week_key if week_key is not None else get_week_key()
    async with _connect() as db:
        cur = await db.execute(
            "SELECT raid_name, difficulty FROM raid_completions "
            "WHERE discord_id=? AND character_name=? AND week_key=?",
            (discord_id, character_name, week),
        )
        rows = await cur.fetchall()
    return {f"{r[0]}_{r[1]}" for r in rows}


async def get_week_completions_by_character(discord_id: str, week_key: str) -> dict[str, set[str]]:
    """원정대 전체의 그 주 완료 기록을 쿼리 한 번으로 — {캐릭터명: {"레이드_난이도", ...}}.
    캐릭터마다 get_completions를 부르면 캐릭터 수만큼 커넥션을 열었다."""
    async with _connect() as db:
        cur = await db.execute(
            "SELECT character_name, raid_name, difficulty FROM raid_completions "
            "WHERE discord_id=? AND week_key=?",
            (discord_id, week_key),
        )
        rows = await cur.fetchall()
    result: dict[str, set[str]] = {}
    for name, raid_name, difficulty in rows:
        result.setdefault(name, set()).add(f"{raid_name}_{difficulty}")
    return result


async def get_all_selected_raids(discord_id: str) -> dict[str, list[str]]:
    """원정대 전체의 "표시할 레이드" 선택을 한 번에 — 커스터마이즈한 캐릭터만 키로 들어간다
    (키가 없으면 get_selected_raids의 None과 같은 뜻: 입장 가능한 레이드 전체 표시)."""
    async with _connect() as db:
        cur = await db.execute(
            "SELECT character_name FROM character_raid_selection_state WHERE discord_id=?",
            (discord_id,),
        )
        result: dict[str, list[str]] = {r[0]: [] for r in await cur.fetchall()}
        cur = await db.execute(
            "SELECT character_name, raid_name FROM character_raid_selection WHERE discord_id=?",
            (discord_id,),
        )
        for name, raid_name in await cur.fetchall():
            if name in result:
                result[name].append(raid_name)
    return result


async def toggle_completion(
    discord_id: str, character_name: str, raid_name: str, difficulty: str
) -> bool:
    week = get_week_key()
    async with _connect() as db:
        cur = await db.execute(
            "SELECT 1 FROM raid_completions "
            "WHERE discord_id=? AND character_name=? AND raid_name=? AND difficulty=? AND week_key=?",
            (discord_id, character_name, raid_name, difficulty, week),
        )
        exists = await cur.fetchone()
        if exists:
            await db.execute(
                "DELETE FROM raid_completions "
                "WHERE discord_id=? AND character_name=? AND raid_name=? AND difficulty=? AND week_key=?",
                (discord_id, character_name, raid_name, difficulty, week),
            )
            await db.commit()
            return False
        else:
            # 레이드 하나당 이번 주에 인정되는 난이도는 1개뿐 — 다른 난이도로
            # 새로 체크하면 그 레이드의 기존 체크는 자동으로 대체된다.
            await db.execute(
                "DELETE FROM raid_completions "
                "WHERE discord_id=? AND character_name=? AND raid_name=? AND week_key=?",
                (discord_id, character_name, raid_name, week),
            )
            await db.execute(
                "INSERT INTO raid_completions (discord_id, character_name, raid_name, difficulty, week_key) "
                "VALUES (?, ?, ?, ?, ?)",
                (discord_id, character_name, raid_name, difficulty, week),
            )
            await db.commit()
            return True


async def get_selected_raids(discord_id: str, character_name: str) -> list[str] | None:
    """캐릭터별로 저장된 "표시할 레이드" 선택 목록. 커스터마이즈한 적이 없으면 None
    (호출 측에서 입장 가능한 레이드 전체를 보여주면 됨), 있으면 선택된 raid_name 목록
    (전부 해제했으면 빈 리스트)."""
    async with _connect() as db:
        cur = await db.execute(
            "SELECT 1 FROM character_raid_selection_state WHERE discord_id=? AND character_name=?",
            (discord_id, character_name),
        )
        if await cur.fetchone() is None:
            return None
        cur2 = await db.execute(
            "SELECT raid_name FROM character_raid_selection WHERE discord_id=? AND character_name=?",
            (discord_id, character_name),
        )
        rows = await cur2.fetchall()
    return [r[0] for r in rows]


async def set_selected_raids(discord_id: str, character_name: str, raid_names: list[str]) -> None:
    async with _connect() as db:
        await db.execute(
            "INSERT OR IGNORE INTO character_raid_selection_state (discord_id, character_name) VALUES (?, ?)",
            (discord_id, character_name),
        )
        await db.execute(
            "DELETE FROM character_raid_selection WHERE discord_id=? AND character_name=?",
            (discord_id, character_name),
        )
        await db.executemany(
            "INSERT INTO character_raid_selection (discord_id, character_name, raid_name) VALUES (?, ?, ?)",
            [(discord_id, character_name, raid_name) for raid_name in raid_names],
        )
        await db.commit()


async def get_difficulty_prefs(discord_id: str) -> dict[tuple[str, str], str]:
    """유저의 선호 난이도 전체 — {(character_name, raid_name): difficulty}. 쿼리 1회."""
    async with _connect() as db:
        cur = await db.execute(
            "SELECT character_name, raid_name, difficulty FROM raid_difficulty_prefs WHERE discord_id=?",
            (discord_id,),
        )
        rows = await cur.fetchall()
    return {(r[0], r[1]): r[2] for r in rows}


async def set_difficulty_pref(
    discord_id: str, character_name: str, raid_name: str, difficulty: str | None
) -> None:
    """선호 난이도 저장. difficulty=None이면 삭제."""
    async with _connect() as db:
        if difficulty is None:
            await db.execute(
                "DELETE FROM raid_difficulty_prefs WHERE discord_id=? AND character_name=? AND raid_name=?",
                (discord_id, character_name, raid_name),
            )
        else:
            await db.execute(
                "INSERT INTO raid_difficulty_prefs (discord_id, character_name, raid_name, difficulty) "
                "VALUES (?, ?, ?, ?) "
                "ON CONFLICT(discord_id, character_name, raid_name) DO UPDATE SET "
                "difficulty=excluded.difficulty, updated_at=CURRENT_TIMESTAMP",
                (discord_id, character_name, raid_name, difficulty),
            )
        await db.commit()


# ──────────────────────────────────────────────
# 파티
# ──────────────────────────────────────────────

async def create_party(
    message_id: str,
    channel_id: str,
    guild_id: str,
    leader_id: str,
    raid_name: str,
    difficulty: str,
    proficiency: str,
    scheduled_time: str,
    scheduled_datetime: str | None,
    total_slots: int,
    min_level: int,
    memo: str | None = None,
) -> None:
    async with _connect() as db:
        await db.execute(
            "INSERT INTO parties (message_id, channel_id, guild_id, leader_id, "
            "raid_name, difficulty, proficiency, scheduled_time, scheduled_datetime, "
            "total_slots, min_level, memo) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                message_id, channel_id, guild_id, leader_id,
                raid_name, difficulty, proficiency, scheduled_time, scheduled_datetime,
                total_slots, min_level, memo,
            ),
        )
        await db.commit()


async def find_recent_duplicate_party(
    leader_id: str, raid_name: str, difficulty: str, scheduled_datetime: str | None, within_seconds: int = 15
) -> Optional[dict]:
    """방금 이 리더가 똑같은 조건(레이드/난이도/일정)으로 만든 파티가 있는지 확인.
    응답이 느릴 때 이중 클릭/폼 재제출로 스레드가 두 개 생성되는 것을 막기 위한 가드 —
    있으면 새로 만들지 않고 이 파티를 그대로 재사용한다."""
    async with _connect() as db:
        db.row_factory = aiosqlite.Row
        cur = await db.execute(
            "SELECT * FROM parties WHERE leader_id=? AND raid_name=? AND difficulty=? "
            "AND (scheduled_datetime IS ? OR scheduled_datetime=?) "
            "AND created_at >= datetime('now', ?) "
            "ORDER BY created_at DESC LIMIT 1",
            (leader_id, raid_name, difficulty, scheduled_datetime, scheduled_datetime, f"-{within_seconds} seconds"),
        )
        row = await cur.fetchone()
    return dict(row) if row else None


async def get_parties_due_notification(now_iso: str) -> list[dict]:
    """알림 시간이 된 미통보 파티 목록"""
    async with _connect() as db:
        db.row_factory = aiosqlite.Row
        cur = await db.execute(
            "SELECT * FROM parties "
            "WHERE scheduled_datetime IS NOT NULL "
            "AND scheduled_datetime <= ? "
            "AND notified = 0 "
            "AND status IN ('recruiting', 'full', 'closed')",
            (now_iso,),
        )
        rows = await cur.fetchall()
    return [dict(r) for r in rows]


async def mark_notified(message_id: str) -> None:
    async with _connect() as db:
        await db.execute(
            "UPDATE parties SET notified=1 WHERE message_id=?", (message_id,)
        )
        await db.commit()


async def get_party(message_id: str) -> Optional[dict]:
    async with _connect() as db:
        db.row_factory = aiosqlite.Row
        cur = await db.execute("SELECT * FROM parties WHERE message_id=?", (message_id,))
        row = await cur.fetchone()
    return dict(row) if row else None


async def get_user_active_slots_in_raid(
    discord_id: str, raid_name: str, exclude_message_id: str,
    party_week_key: str | None = None,
) -> list[dict]:
    """같은 레이드의 다른 활성 파티에 이미 참여 중인 슬롯 목록.
    party_week_key가 주어지면 같은 주차 파티만 반환한다.
    """
    async with _connect() as db:
        db.row_factory = aiosqlite.Row
        cur = await db.execute(
            "SELECT ps.character_name, ps.party_message_id AS message_id, p.scheduled_datetime "
            "FROM party_slots ps "
            "JOIN parties p ON ps.party_message_id = p.message_id "
            "WHERE ps.discord_id = ? "
            "AND p.raid_name = ? "
            "AND p.message_id != ? "
            "AND p.status IN ('recruiting', 'full', 'closed')",
            (discord_id, raid_name, exclude_message_id),
        )
        rows = await cur.fetchall()

    if party_week_key is None:
        return [dict(r) for r in rows]

    result = []
    current_week = get_week_key()
    for r in rows:
        row = dict(r)
        sdt = row.get("scheduled_datetime")
        other_week = get_week_key_for_dt(sdt) if sdt else current_week
        if other_week == party_week_key:
            result.append(row)
    return result


async def get_party_by_channel(channel_id: str) -> Optional[dict]:
    """Forum Thread ID(channel_id)로 파티 조회."""
    async with _connect() as db:
        db.row_factory = aiosqlite.Row
        cur = await db.execute("SELECT * FROM parties WHERE channel_id=?", (channel_id,))
        row = await cur.fetchone()
    return dict(row) if row else None


async def get_party_slots(message_id: str) -> list[dict]:
    """is_guest: /api등록으로 users 테이블에 있는 유저가 아니면(=게스트 초대로 참여) True."""
    async with _connect() as db:
        db.row_factory = aiosqlite.Row
        cur = await db.execute(
            "SELECT ps.*, (u.discord_id IS NULL) AS is_guest FROM party_slots ps "
            "LEFT JOIN users u ON u.discord_id = ps.discord_id "
            "WHERE ps.party_message_id=? ORDER BY ps.slot_number",
            (message_id,),
        )
        rows = await cur.fetchall()
    result = []
    for r in rows:
        row = dict(r)
        row["is_guest"] = bool(row["is_guest"])
        result.append(row)
    return result



async def auto_assign_slot(
    message_id: str,
    discord_id: str,
    character_name: str,
    character_class: str,
    role: str,
    total_slots: int,
    *,
    party_group: int | None = None,
    party_split: int | None = None,
) -> tuple[bool, int, str]:
    """자동 슬롯 배정.
    party_group/party_split 지정 시 해당 파티 슬롯 범위 내에서만 배정.
    반환: (success, slot_number, message)

    확인(빈 슬롯·서포터 수)과 INSERT를 BEGIN IMMEDIATE 한 트랜잭션으로 묶는다 — 예전엔
    서포터 두 명이 동시에 누르면 둘 다 "서포터 없음"을 확인한 뒤 각자 다른 슬롯에 들어갔다.
    """
    if party_split and party_group is not None:
        # 웹 폼은 party_group을 그대로 넘긴다 — 범위 밖 번호(0, -1, 3 등)는 정원 밖 슬롯
        # 번호(-7, 9 …)를 만들어 화면엔 안 보이는데 인원·클리어에는 잡히는 유령 파티원이 됐다.
        num_groups = total_slots // party_split if party_split > 0 else 0
        if not (1 <= party_group <= num_groups):
            return False, 0, "참여할 파티 번호가 올바르지 않습니다."
    async with _connect() as db:
        await db.execute("BEGIN IMMEDIATE")
        result = await _auto_assign_slot_tx(
            db, message_id, discord_id, character_name, character_class, role, total_slots,
            party_group=party_group, party_split=party_split,
        )
        if result[0]:
            await db.commit()
        else:
            await db.rollback()
    return result


async def _auto_assign_slot_tx(
    db, message_id: str, discord_id: str, character_name: str, character_class: str,
    role: str, total_slots: int, *, party_group: int | None, party_split: int | None,
) -> tuple[bool, int, str]:
    cur = await db.execute(
        "SELECT slot_number FROM party_slots WHERE party_message_id=? AND discord_id=?",
        (message_id, discord_id),
    )
    existing = await cur.fetchone()
    if existing:
        return False, 0, f"이미 **{existing[0]}번** 슬롯에 참여 중입니다."

    # 초대로 맡아 둔 자리도 찬 것으로 본다(보장 시간이 지난 초대는 제외) — 초대 중인 자리 탈취 방지
    from bot.database.schema_invites import blocked_slots, log_invite

    taken = await blocked_slots(db, message_id, discord_id)

    if party_group and party_split:
        start = (party_group - 1) * party_split + 1
        end   = start + party_split
        available = [s for s in range(start, end) if s not in taken]
        if not available:
            return False, 0, f"{party_group}파티에 빈 자리가 없습니다."
        # 서포터 중복 체크 (파티당 1명 제한)
        if role == "support":
            cur = await db.execute(
                "SELECT COUNT(*) FROM party_slots "
                "WHERE party_message_id=? AND slot_number >= ? AND slot_number < ? AND role='support'",
                (message_id, start, end),
            )
            support_count = (await cur.fetchone())[0]
            if support_count >= 1:
                return False, 0, f"{party_group}파티에 이미 서포터가 있습니다."
    else:
        available = [s for s in range(1, total_slots + 1) if s not in taken]
        if not available:
            return False, 0, "빈 슬롯이 없습니다."
        # 단일 파티 서포터 중복 체크
        if role == "support":
            cur = await db.execute(
                "SELECT COUNT(*) FROM party_slots "
                "WHERE party_message_id=? AND role='support'",
                (message_id,),
            )
            support_count = (await cur.fetchone())[0]
            if support_count >= 1:
                return False, 0, "이미 파티에 서포터가 있습니다."

    slot_number = available[0]

    try:
        await db.execute(
            "INSERT INTO party_slots "
            "(party_message_id, slot_number, discord_id, character_name, character_class, role) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (message_id, slot_number, discord_id, character_name, character_class, role),
        )
    except aiosqlite.IntegrityError:
        # 동시 참여 요청으로 슬롯 충돌 발생 시
        return False, 0, "다른 유저가 동시에 참여해 슬롯이 찼습니다. 다시 시도해주세요."

    # 초대받은 사람이 "참여하기"로 들어왔으면 그 초대는 수락한 것으로 정리한다
    await log_invite(db, message_id, discord_id, "accepted", character_name)
    await db.execute("DELETE FROM party_invites WHERE message_id=? AND discord_id=?", (message_id, discord_id))

    cur = await db.execute(
        "SELECT COUNT(*), p.total_slots FROM party_slots ps "
        "JOIN parties p ON p.message_id = ps.party_message_id "
        "WHERE ps.party_message_id=?",
        (message_id,),
    )
    count, total = await cur.fetchone()
    if count >= total:
        await db.execute(
            "UPDATE parties SET status='full' WHERE message_id=? AND status='recruiting'",
            (message_id,)
        )
    return True, slot_number, "참여 완료"


async def get_extreme_join_block_reason(discord_id: str, party: dict) -> str | None:
    """익스트림 공대 참여를 막아야 하면 사유, 아니면 None. 일반 레이드면 항상 None.

    규칙(원정대 단위 주 1회): 그 주에 이 discord_id가 (어느 캐릭터로든, 어느 익스트림
    레이드든) 이미 다른 익스트림 공대에 참여 중이거나 익스트림을 클리어했다면 막는다.
    예전엔 "참여 중" 확인은 익스트림 전체, "클리어" 확인은 같은 레이드만 봐서 범위가 달랐고,
    게스트 초대 수락은 이 확인을 아예 건너뛰었다. 등록 유저 참여/초대 수락/게스트 수락이
    모두 이 함수를 쓴다."""
    from bot.data.raids import RAIDS, _parse_aware

    raid_info = RAIDS.get(party["raid_name"], {})
    if not raid_info.get("is_extreme"):
        return None

    party_week_key = (
        get_week_key_for_dt(party["scheduled_datetime"])
        if party.get("scheduled_datetime")
        else get_week_key()
    )
    # naive로 저장된 기간 값도 KST로 간주해 비교한다(aware와 비교하다 TypeError 나던 문제)
    avail_from = _parse_aware(raid_info.get("available_from"))
    avail_until = _parse_aware(raid_info.get("available_until"))
    sdt = _parse_aware(party.get("scheduled_datetime"))
    if sdt and avail_from and sdt < avail_from:
        return f"이 공대 일정은 운영 기간 시작({avail_from.month}/{avail_from.day}) 전입니다."
    if avail_until and avail_until < datetime.now(KST):
        return "운영 기간이 종료된 레이드입니다."

    extreme_slot = await get_user_extreme_slot_this_week(
        discord_id, party_week_key, exclude_message_id=party["message_id"],
    )
    if extreme_slot:
        return (
            f"이번 주 익스트림 레이드는 **{extreme_slot['character_name']}**으로 "
            f"이미 참여 중입니다.\n원정대당 1캐릭터만 참여할 수 있습니다."
        )
    # 진행 중 공대만 보면 클리어 뒤엔 같은 주에 또 들어갈 수 있었다 — 클리어 기록도 본다
    status = await get_expedition_extreme_status(discord_id, party_week_key)
    if status:
        cleared = next(iter(status.values()))
        return (
            f"이번 주 익스트림 레이드는 이미 **{cleared['character_name']}**(캐릭터)로 클리어했습니다.\n"
            f"원정대당 주 1회만 클리어할 수 있습니다."
        )
    return None


def party_requirement(party: dict) -> dict:
    """공대의 입장 조건. 레벨은 공대를 열 때 값(parties.min_level), 최소 전투력은 지금 레이드 설정에서 읽는다."""
    from bot.data.raids import get_difficulty_info

    diff = get_difficulty_info(party.get("raid_name"), party.get("difficulty")) or {}
    return {"min_level": party.get("min_level"), "min_combat_power": diff.get("min_combat_power")}


def _entry_short(char: dict, entry: dict) -> dict:
    return {"name": char["character_name"], "level": char["item_level"],
            "combat_power": char.get("combat_power"), "reason": entry["reason"]}


async def get_party_join_eligibility(message_id: str, discord_id: str, *, via_invite: bool = False) -> dict:
    """파티 참여 가능 여부 + 캐릭터별 필터링 결과.

    via_invite=True(초대 수락 경로)면 이 유저에게 유효한 초대가 있을 때 '모집 마감' 상태여도 통과.

    Discord의 참여하기 버튼(bot/ui/views.py PartyView._handle_join)과 웹의 참여 API가
    동일하게 사용하는 단일 검증 로직 — 두 곳에서 각자 구현하면 규칙이 어긋날 수 있으니
    반드시 이 함수를 통해서만 판단할 것.

    반환:
      {"can_join": False, "reason": "..."}
      또는
      {"can_join": True, "qualifying": [{"name","level","class"}, ...],
       "party_split": int | None, "total_slots": int,
       "gold_done": [...], "in_other_party": [...],
       "level_too_low": [{"name","level","reason"}, ...], "no_cache": [...],
       "min_level": int, "min_combat_power": int | None}
    level_too_low는 입장 조건(전투력 또는 레벨)이 모자란 캐릭터다 — 이름은 예전 응답과 맞추려고 그대로 둔다.
    qualifying[].note는 막지는 않지만 알릴 것("전투력 확인 필요 · 동기화").
    """
    from bot.data import raid_entry
    from bot.data.raids import RAIDS

    party = await get_party(message_id)
    if is_ended(party):
        return {"can_join": False, "reason": "유효하지 않은 파티입니다."}
    # 파티장이 마감 후에도 초대는 보낼 수 있으므로, 유효한 초대를 가진 사람은 마감 상태여도
    # 수락으로 들어올 수 있어야 한다(예약 슬롯이 있으니 정원 문제도 없다).
    has_invite = via_invite and (await get_invite(message_id, discord_id)) is not None
    if party["status"] == "closed" and not has_invite:
        return {"can_join": False, "reason": "모집이 마감된 파티입니다."}
    if party["status"] == "full":
        return {"can_join": False, "reason": "파티가 이미 꽉 찼습니다."}

    party_week_key = (
        get_week_key_for_dt(party["scheduled_datetime"])
        if party.get("scheduled_datetime")
        else get_week_key()
    )

    slots = await get_party_slots(message_id)
    if any(s["discord_id"] == discord_id for s in slots):
        return {"can_join": False, "reason": "이미 파티에 참여 중입니다."}

    raid_info = RAIDS.get(party["raid_name"], {})
    block = await get_extreme_join_block_reason(discord_id, party)
    if block:
        return {"can_join": False, "reason": block}

    api_key = await get_user_api_key(discord_id)
    if not api_key:
        return {"can_join": False, "reason": "먼저 /api등록으로 API 키를 등록해주세요."}

    registered = await get_user_characters(discord_id)
    if not registered:
        return {"can_join": False, "reason": "먼저 /캐릭터등록으로 캐릭터를 등록해주세요."}

    min_level: int = party["min_level"]
    need = party_requirement(party)
    cached = await get_cached_characters(discord_id, max_age_hours=99999)
    cache_map = {c["character_name"]: c for c in cached}

    qualifying: list[dict] = []
    level_too_low: list[dict] = []
    no_cache: list[str] = []

    for char_name in registered:
        c = cache_map.get(char_name)
        if not c or c["item_level"] is None:
            no_cache.append(char_name)
            continue
        entry = raid_entry.check_difficulty(c, need)
        if not entry["ok"]:
            level_too_low.append(_entry_short(c, entry))
        else:
            qualifying.append(
                {"name": char_name, "level": c["item_level"], "class": c["character_class"], "note": entry["note"]}
            )

    # 골드 완료 캐릭터 필터링 — 파티 주차 기준
    gold_done: list[str] = []
    filtered = []
    for q in qualifying:
        completions = await get_completions(discord_id, q["name"], week_key=party_week_key)
        if any(k.startswith(f"{party['raid_name']}_") for k in completions):
            gold_done.append(q["name"])
        else:
            filtered.append(q)
    qualifying = filtered

    # 같은 레이드·같은 주차의 다른 공대에 이미 참여 중인 캐릭터 필터링
    already_slots = await get_user_active_slots_in_raid(
        discord_id, party["raid_name"], message_id, party_week_key=party_week_key
    )
    already_chars = {s["character_name"] for s in already_slots}
    in_other_party: list[str] = []
    filtered2 = []
    for q in qualifying:
        if q["name"] in already_chars:
            in_other_party.append(q["name"])
        else:
            filtered2.append(q)
    qualifying = filtered2

    party_split = (raid_info.get("difficulties") or {}).get(party["difficulty"], {}).get(
        "party_split"
    )

    return {
        "can_join": True,
        "qualifying": qualifying,
        "party_split": party_split,
        "total_slots": party["total_slots"],
        "gold_done": gold_done,
        "in_other_party": in_other_party,
        "level_too_low": level_too_low,
        "no_cache": no_cache,
        "min_level": min_level,
        "min_combat_power": need["min_combat_power"],
    }


async def get_party_switch_eligibility(message_id: str, discord_id: str) -> dict:
    """이미 파티에 참여 중인 유저가 "캐릭터 변경"으로 고를 수 있는 후보 목록.

    get_party_join_eligibility와 대부분 같은 필터(레벨/골드완료/캐시여부)를 쓰지만
    한 가지만 다르다 — 같은 레이드의 다른 공대에 참여 중인 캐릭터를 후보에서 아예
    빼지 않고, 대신 candidate["in_other_party"]에 그 공대 정보를 담아 반환한다.
    화면에서 "캐릭터명 (타 공대 참여중)"으로 보여준 뒤, 선택하면 그 공대에서는
    자동으로 나가고 이 공대로 옮겨 온다 — 실행은 switch_party_character가 담당.

    반환:
      {"can_switch": False, "reason": "..."}
      또는
      {"can_switch": True, "current_character": "...",
       "candidates": [{"name","level","class","in_other_party": {"message_id","raid_name"}|None}, ...],
       "gold_done": [...], "level_too_low": [...], "no_cache": [...]}
    """
    party = await get_party(message_id)
    if is_ended(party):
        return {"can_switch": False, "reason": "유효하지 않은 파티입니다."}

    slots = await get_party_slots(message_id)
    current = next((s for s in slots if s["discord_id"] == discord_id), None)
    if not current:
        return {"can_switch": False, "reason": "이 파티에 참여하고 있지 않습니다."}

    party_week_key = (
        get_week_key_for_dt(party["scheduled_datetime"])
        if party.get("scheduled_datetime")
        else get_week_key()
    )

    from bot.data import raid_entry
    from bot.data.raids import RAIDS as _RAIDS
    if _RAIDS.get(party["raid_name"], {}).get("is_extreme"):
        # 원정대 단위 주 1회 — 어느 익스트림 레이드든 그 주에 클리어했으면 막는다(참여 규칙과 같은 범위)
        status = await get_expedition_extreme_status(discord_id, party_week_key)
        cleared = next(iter(status.values()), None)
        if cleared:
            return {
                "can_switch": False,
                "reason": f"이번 주 익스트림 레이드는 이미 **{cleared['character_name']}**(캐릭터)로 클리어했습니다.",
            }

    registered = await get_user_characters(discord_id)
    min_level: int = party["min_level"]
    need = party_requirement(party)
    cached = await get_cached_characters(discord_id, max_age_hours=99999)
    cache_map = {c["character_name"]: c for c in cached}

    candidates: list[dict] = []
    level_too_low: list[dict] = []
    no_cache: list[str] = []

    for char_name in registered:
        if char_name == current["character_name"]:
            continue  # 이미 참여 중인 캐릭터로는 "변경"할 수 없다
        c = cache_map.get(char_name)
        if not c or c["item_level"] is None:
            no_cache.append(char_name)
            continue
        entry = raid_entry.check_difficulty(c, need)
        if not entry["ok"]:
            level_too_low.append(_entry_short(c, entry))
        else:
            candidates.append(
                {"name": char_name, "level": c["item_level"], "class": c["character_class"], "in_other_party": None,
                 "note": entry["note"]}
            )

    gold_done: list[str] = []
    filtered = []
    for cand in candidates:
        completions = await get_completions(discord_id, cand["name"], week_key=party_week_key)
        if any(k.startswith(f"{party['raid_name']}_") for k in completions):
            gold_done.append(cand["name"])
        else:
            filtered.append(cand)
    candidates = filtered

    already_slots = await get_user_active_slots_in_raid(
        discord_id, party["raid_name"], message_id, party_week_key=party_week_key
    )
    already_by_name = {s["character_name"]: s["message_id"] for s in already_slots}
    for cand in candidates:
        other_message_id = already_by_name.get(cand["name"])
        if other_message_id:
            cand["in_other_party"] = {"message_id": other_message_id, "raid_name": party["raid_name"]}

    return {
        "can_switch": True,
        "current_character": current["character_name"],
        "candidates": candidates,
        "gold_done": gold_done,
        "level_too_low": level_too_low,
        "no_cache": no_cache,
        "min_level": min_level,
        "min_combat_power": need["min_combat_power"],
    }


async def switch_party_character(
    message_id: str, discord_id: str, character_name: str, character_class: str, role: str
) -> None:
    """참여 중인 슬롯의 캐릭터만 교체한다(슬롯 번호·참여 시각은 유지)."""
    async with _connect() as db:
        await db.execute(
            "UPDATE party_slots SET character_name=?, character_class=?, role=? "
            "WHERE party_message_id=? AND discord_id=?",
            (character_name, character_class, role, message_id, discord_id),
        )
        await db.commit()


async def switch_party_role(message_id: str, discord_id: str, new_role: str) -> tuple[bool, str]:
    """참여 중인 슬롯의 역할(딜러/서포터)만 바꾼다 — 캐릭터·슬롯 번호는 그대로 유지.
    파티를 나갔다 재참여할 필요 없이 딜러↔서포터를 전환할 수 있게 하는 기능
    (기존엔 이 방법뿐이라 사용자가 불편함을 지적함).

    서포터로 전환은 (1) 캐릭터 직업이 서포터 직업이어야 하고 (2) 같은 파티
    (분할 파티면 같은 소파티) 안에 이미 서포터가 없어야 가능 — join과 동일한 제약.
    딜러로 전환은 제약 없이 항상 가능."""
    from bot.data.raids import RAIDS, SUPPORT_CLASSES

    if new_role not in ("dps", "support"):
        return False, "잘못된 역할입니다."

    party = await get_party(message_id)
    if is_ended(party):
        return False, "유효하지 않은 파티입니다."

    async with _connect() as db:
        db.row_factory = aiosqlite.Row
        cur = await db.execute(
            "SELECT * FROM party_slots WHERE party_message_id=? AND discord_id=?",
            (message_id, discord_id),
        )
        current = await cur.fetchone()
        if not current:
            return False, "이 파티에 참여하고 있지 않습니다."
        current = dict(current)

        if current["role"] == new_role:
            return False, "이미 이 역할로 참여 중입니다."

        if new_role == "support":
            if current["character_class"] not in SUPPORT_CLASSES:
                return False, f"{current['character_class']}은(는) 서포터 역할을 맡을 수 없습니다."

            party_split = (RAIDS.get(party["raid_name"], {}).get("difficulties") or {}).get(
                party["difficulty"], {}
            ).get("party_split")

            start, end = 1, party["total_slots"] + 1
            if party_split and party["total_slots"] > party_split:
                sub_idx = (current["slot_number"] - 1) // party_split
                start = sub_idx * party_split + 1
                end = start + party_split

            cur = await db.execute(
                "SELECT COUNT(*) FROM party_slots WHERE party_message_id=? AND slot_number>=? "
                "AND slot_number<? AND role='support' AND discord_id!=?",
                (message_id, start, end, discord_id),
            )
            support_count = (await cur.fetchone())[0]
            if support_count >= 1:
                return False, "이미 서포터가 있는 파티입니다."

        await db.execute(
            "UPDATE party_slots SET role=? WHERE party_message_id=? AND discord_id=?",
            (new_role, message_id, discord_id),
        )
        await db.commit()

    return True, "역할이 변경되었습니다."


async def leave_slot(message_id: str, discord_id: str) -> bool:
    async with _connect() as db:
        cur = await db.execute(
            "DELETE FROM party_slots WHERE party_message_id=? AND discord_id=?",
            (message_id, discord_id),
        )
        if cur.rowcount > 0:
            await db.execute(
                "UPDATE parties SET status='recruiting' WHERE message_id=? AND status='full'",
                (message_id,),
            )
            await db.commit()
            return True
        await db.commit()
        return False


async def transfer_leader(message_id: str, new_leader_id: str) -> None:
    async with _connect() as db:
        await db.execute(
            "UPDATE parties SET leader_id=? WHERE message_id=?",
            (new_leader_id, message_id),
        )
        await db.commit()


async def complete_raid_for_party(message_id: str) -> int:
    """파티원 전체 레이드 완료 처리 (INSERT OR IGNORE — 중복 토글 없음).
    반환: 처리된 인원 수
    """
    party = await get_party(message_id)
    if not party:
        return 0
    slots = await get_party_slots(message_id)
    # 파티 일정 주차 기준으로 기록 (당주 클리어가 아닌 경우에도 올바른 주차 반영)
    if party.get("scheduled_datetime"):
        week = get_week_key_for_dt(party["scheduled_datetime"])
    else:
        week = get_week_key()
    raid_name  = party["raid_name"]
    difficulty = party["difficulty"]
    from bot.data.raids import RAIDS
    is_extreme = bool(RAIDS.get(raid_name, {}).get("is_extreme"))
    count = 0
    async with _connect() as db:
        for slot in slots:
            if is_extreme:
                # 익스트림은 원정대당 주 1줄 — 웹에서 다른 캐릭터로 미리 체크해둔 게 있으면 공대 기록이 대체한다
                await db.execute(
                    "DELETE FROM raid_completions WHERE discord_id=? AND raid_name=? AND week_key=?",
                    (slot["discord_id"], raid_name, week),
                )
            else:
                # 레이드 하나당 그 주에 인정되는 난이도는 1개(toggle_completion과 같은 규칙) —
                # 수동으로 노말을 체크해 둔 캐릭터가 하드 공대를 클리어하면 두 줄이 되어 이중 집계됐다.
                await db.execute(
                    "DELETE FROM raid_completions WHERE discord_id=? AND character_name=? "
                    "AND raid_name=? AND week_key=? AND difficulty!=?",
                    (slot["discord_id"], slot["character_name"], raid_name, week, difficulty),
                )
            cur = await db.execute(
                "INSERT OR IGNORE INTO raid_completions "
                "(discord_id, character_name, raid_name, difficulty, week_key) "
                "VALUES (?, ?, ?, ?, ?)",
                (slot["discord_id"], slot["character_name"], raid_name, difficulty, week),
            )
            if cur.rowcount > 0:
                count += 1
                # 이 클리어가 "새로 만든" 행만 기록 — 되돌리기는 이 행들만 지운다
                await db.execute(
                    "INSERT OR REPLACE INTO party_clear_completions "
                    "(message_id, discord_id, character_name, raid_name, difficulty, week_key) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    (message_id, slot["discord_id"], slot["character_name"], raid_name, difficulty, week),
                )
        await db.commit()
    return count


async def disband_party(message_id: str, *, cleared: bool = False) -> None:
    """파티 종료(status='disbanded'). cleared=True면 클리어 처리로 끝났다는 표시(cleared_at)도
    남긴다 — 관리자 되돌리기는 이 표시가 있는 공대만 받는다."""
    now_iso = datetime.now(KST).isoformat()
    async with _connect() as db:
        await db.execute(
            "UPDATE parties SET status='disbanded', ended_at=?, "
            "cleared_at=CASE WHEN ? THEN ? ELSE cleared_at END WHERE message_id=?",
            (now_iso, int(cleared), now_iso, message_id),
        )
        await db.execute(
            "DELETE FROM party_waitlist WHERE party_message_id=?", (message_id,)
        )
        await db.commit()


async def expire_party(message_id: str) -> bool:
    """주간 리셋 자동 종료 — 클리어 없이 기한이 지난 공대. 'expired'는 클리어가 아니므로
    완료 기록·이력·캘린더 어디에서도 클리어로 세지 않는다. 진행 중 상태일 때만 바꾼다."""
    async with _connect() as db:
        cur = await db.execute(
            "UPDATE parties SET status='expired', ended_at=? "
            "WHERE message_id=? AND status IN ('recruiting', 'full', 'closed')",
            (datetime.now(KST).isoformat(), message_id),
        )
        await db.execute(
            "DELETE FROM party_waitlist WHERE party_message_id=?", (message_id,)
        )
        await db.commit()
        return cur.rowcount > 0


async def get_party_clear_completions(message_id: str) -> list[dict]:
    async with _connect() as db:
        db.row_factory = aiosqlite.Row
        cur = await db.execute(
            "SELECT discord_id, character_name, raid_name, difficulty, week_key "
            "FROM party_clear_completions WHERE message_id=?",
            (message_id,),
        )
        return [dict(r) for r in await cur.fetchall()]


async def revert_party_clear_completions(message_id: str) -> int:
    """클리어가 만든 완료 기록만 지운다(다른 공대·수동 체크로 얻은 같은 레이드 기록은 보존).
    반환: 지운 완료 행 수."""
    removed = 0
    async with _connect() as db:
        cur = await db.execute(
            "SELECT discord_id, character_name, raid_name, difficulty, week_key "
            "FROM party_clear_completions WHERE message_id=?",
            (message_id,),
        )
        for discord_id, character_name, raid_name, difficulty, week_key in await cur.fetchall():
            d = await db.execute(
                "DELETE FROM raid_completions WHERE discord_id=? AND character_name=? "
                "AND raid_name=? AND difficulty=? AND week_key=?",
                (discord_id, character_name, raid_name, difficulty, week_key),
            )
            removed += d.rowcount
        await db.execute("DELETE FROM party_clear_completions WHERE message_id=?", (message_id,))
        await db.commit()
    return removed


# ──────────────────────────────────────────────
# 빈자리 알림 대기열
# ──────────────────────────────────────────────

async def add_waitlist(message_id: str, discord_id: str) -> bool:
    """대기열 등록. 이미 있으면 False 반환."""
    try:
        async with _connect() as db:
            await db.execute(
                "INSERT INTO party_waitlist (party_message_id, discord_id) VALUES (?, ?)",
                (message_id, discord_id),
            )
            await db.commit()
        return True
    except aiosqlite.IntegrityError:
        return False


async def remove_waitlist(message_id: str, discord_id: str) -> bool:
    """대기열 취소. 없으면 False 반환."""
    async with _connect() as db:
        cur = await db.execute(
            "DELETE FROM party_waitlist WHERE party_message_id=? AND discord_id=?",
            (message_id, discord_id),
        )
        await db.commit()
        return cur.rowcount > 0


async def get_waitlist(message_id: str) -> list[str]:
    """대기열 discord_id 목록 반환."""
    async with _connect() as db:
        cur = await db.execute(
            "SELECT discord_id FROM party_waitlist WHERE party_message_id=? ORDER BY created_at",
            (message_id,),
        )
        rows = await cur.fetchall()
    return [r[0] for r in rows]


async def clear_waitlist(message_id: str) -> None:
    async with _connect() as db:
        await db.execute(
            "DELETE FROM party_waitlist WHERE party_message_id=?", (message_id,)
        )
        await db.commit()


async def update_party_memo(message_id: str, memo: str | None) -> None:
    async with _connect() as db:
        await db.execute(
            "UPDATE parties SET memo=? WHERE message_id=?", (memo, message_id)
        )
        await db.commit()


async def update_party_schedule(
    message_id: str, scheduled_time: str, scheduled_datetime: str
) -> None:
    """일정 변경. notified·pre_notified 모두 리셋하여 새 시각에 알림이 재발송된다."""
    async with _connect() as db:
        await db.execute(
            "UPDATE parties SET scheduled_time=?, scheduled_datetime=?, "
            "notified=0, pre_notified=0, overdue_notified=0 WHERE message_id=?",
            (scheduled_time, scheduled_datetime, message_id),
        )
        await db.execute(
            "DELETE FROM party_pre_notifications WHERE message_id=?", (message_id,)
        )
        await db.commit()


async def update_party_difficulty(
    message_id: str, difficulty: str, proficiency: str, total_slots: int, min_level: int
) -> None:
    """난이도/숙련도 변경 — 정원/레벨 요건도 새 난이도 기준으로 함께 갱신된다.
    기존 슬롯 번호는 건드리지 않는다(범위를 벗어나는 슬롯은 호출부에서 미리 거부).
    정원이 바뀌면 full/recruiting 상태도 같은 트랜잭션에서 다시 계산한다 — 안 그러면
    8/8 완성 파티를 16인 난이도로 바꿔도 'full'이 남아 아무도 참여할 수 없었다
    (상태를 full로 바꾸는 곳이 auto_assign_slot뿐이고 되돌리는 곳이 없었음)."""
    async with _connect() as db:
        await db.execute(
            "UPDATE parties SET difficulty=?, proficiency=?, total_slots=?, min_level=? WHERE message_id=?",
            (difficulty, proficiency, total_slots, min_level, message_id),
        )
        cur = await db.execute(
            "SELECT COUNT(*) FROM party_slots WHERE party_message_id=?", (message_id,)
        )
        filled = (await cur.fetchone())[0]
        new_status = "full" if filled >= total_slots else "recruiting"
        await db.execute(
            "UPDATE parties SET status=? WHERE message_id=? AND status IN ('recruiting', 'full')",
            (new_status, message_id),
        )
        await db.commit()


async def get_party_slot_item_levels(message_id: str) -> list[dict]:
    """참여 중인 슬롯별 캐릭터/아이템 레벨/전투력 — 난이도 변경 시 입장 조건 검증용.
    게스트 초대 등 user_characters에 매칭되는 캐릭터가 없으면 item_level=None."""
    async with _connect() as db:
        db.row_factory = aiosqlite.Row
        cur = await db.execute(
            "SELECT ps.discord_id, ps.character_name, uc.item_level, uc.combat_power, uc.combat_power_at "
            "FROM party_slots ps LEFT JOIN user_characters uc "
            "  ON uc.discord_id=ps.discord_id AND uc.character_name=ps.character_name "
            "WHERE ps.party_message_id=?",
            (message_id,),
        )
        rows = await cur.fetchall()
    return [dict(r) for r in rows]


async def close_party(message_id: str) -> None:
    """모집만 마감 (파티는 유지 — 클리어 가능)."""
    async with _connect() as db:
        await db.execute(
            "UPDATE parties SET status='closed' WHERE message_id=?", (message_id,)
        )
        await db.commit()


async def reopen_party(message_id: str) -> None:
    """모집 재개 — 파티원이 가득 찼으면 full, 아니면 recruiting으로 복원."""
    party = await get_party(message_id)
    if not party or party["status"] != "closed":
        return
    slots = await get_party_slots(message_id)
    new_status = "full" if len(slots) >= party["total_slots"] else "recruiting"
    async with _connect() as db:
        await db.execute(
            "UPDATE parties SET status=? WHERE message_id=?", (new_status, message_id)
        )
        await db.commit()


async def revert_disbanded_party(message_id: str) -> str | None:
    """클리어(disbanded) 취소 — 관리자 전용 "되돌리기"에서만 쓴다. reopen_party는
    closed에서만 동작하므로(리더의 정상 재개용) 별도 함수로 둔다 — reopen_party의
    가드를 풀어 disbanded도 받아주면, 리더가 실수로 그 경로를 타서 완료 체크
    취소 같은 부수효과 없이 상태만 되돌리는 불일치가 생길 수 있다."""
    party = await get_party(message_id)
    if not party or party["status"] != "disbanded" or not party.get("cleared_at"):
        return None
    slots = await get_party_slots(message_id)
    new_status = "full" if len(slots) >= party["total_slots"] else "recruiting"
    async with _connect() as db:
        await db.execute(
            "UPDATE parties SET status=?, cleared_at=NULL, ended_at=NULL WHERE message_id=?",
            (new_status, message_id),
        )
        await db.commit()
    return new_status


async def get_user_parties(discord_id: str) -> list[dict]:
    """특정 유저가 참여 중인 활성 파티 목록."""
    async with _connect() as db:
        db.row_factory = aiosqlite.Row
        cur = await db.execute(
            "SELECT DISTINCT p.* FROM parties p "
            "JOIN party_slots ps ON p.message_id = ps.party_message_id "
            "WHERE ps.discord_id=? AND p.status IN ('recruiting', 'full', 'closed') "
            "ORDER BY p.created_at DESC",
            (discord_id,),
        )
        rows = await cur.fetchall()
    return [dict(r) for r in rows]


async def get_parties_led_by(discord_id: str) -> list[dict]:
    """이 유저가 파티장인 활성 공대."""
    async with _connect() as db:
        db.row_factory = aiosqlite.Row
        cur = await db.execute(
            "SELECT * FROM parties WHERE leader_id=? AND status IN ('recruiting', 'full', 'closed')",
            (discord_id,),
        )
        return [dict(r) for r in await cur.fetchall()]


async def get_guild_parties(guild_id: str) -> list[dict]:
    """서버의 모집 중/완성된 파티 목록 (최신순)."""
    async with _connect() as db:
        db.row_factory = aiosqlite.Row
        cur = await db.execute(
            "SELECT * FROM parties WHERE guild_id=? AND status IN ('recruiting', 'full', 'closed') "
            "ORDER BY created_at DESC",
            (guild_id,),
        )
        rows = await cur.fetchall()
    return [dict(r) for r in rows]


async def get_guild_parties_with_slots(guild_id: str) -> list[dict]:
    """get_guild_parties + 각 파티의 슬롯을 쿼리 2번으로 가져온다. 파티마다
    get_party_slots를 부르면 N+1인데, 이 목록은 웹앱이 10초마다 폴링하는 가장
    뜨거운 경로라 파티 수만큼 쿼리가 늘어나는 걸 막는다."""
    parties = await get_guild_parties(guild_id)
    if not parties:
        return []
    ids = [p["message_id"] for p in parties]
    placeholders = ",".join("?" * len(ids))
    async with _connect() as db:
        db.row_factory = aiosqlite.Row
        cur = await db.execute(
            "SELECT ps.*, (u.discord_id IS NULL) AS is_guest FROM party_slots ps "
            "LEFT JOIN users u ON u.discord_id = ps.discord_id "
            f"WHERE ps.party_message_id IN ({placeholders}) "
            "ORDER BY ps.party_message_id, ps.slot_number",
            ids,
        )
        rows = await cur.fetchall()
        comment_cur = await db.execute(
            "SELECT party_message_id, COUNT(*) AS n FROM party_comments "
            f"WHERE party_message_id IN ({placeholders}) GROUP BY party_message_id",
            ids,
        )
        comment_counts = {r["party_message_id"]: r["n"] for r in await comment_cur.fetchall()}
        waitlist_cur = await db.execute(
            "SELECT party_message_id, COUNT(*) AS n FROM party_waitlist "
            f"WHERE party_message_id IN ({placeholders}) GROUP BY party_message_id",
            ids,
        )
        waitlist_counts = {r["party_message_id"]: r["n"] for r in await waitlist_cur.fetchall()}
    by_party: dict[str, list[dict]] = {mid: [] for mid in ids}
    for r in rows:
        row = dict(r)
        row["is_guest"] = bool(row["is_guest"])
        by_party[row["party_message_id"]].append(row)
    return [
        {
            **p, "slots": by_party[p["message_id"]],
            "comment_count": comment_counts.get(p["message_id"], 0),
            "waitlist_count": waitlist_counts.get(p["message_id"], 0),
        }
        for p in parties
    ]


def _party_reference_dt(party: dict) -> datetime | None:
    """주차 판단 기준 시각 — 일정이 있으면 일정, 없으면(레거시) 생성 시각."""
    return _parse_db_datetime(party.get("scheduled_datetime")) or _parse_db_datetime(party.get("created_at"))


async def get_prev_week_disbanded_parties(week_start_iso: str) -> list[dict]:
    """스레드 삭제 + purge 대상 — 이번 주가 시작되기 전에 "끝난"(disbanded/expired) 파티.

    끝난 시각(ended_at)이 있으면 그것으로 판단한다. 예전엔 일정(scheduled_datetime) 기준이라,
    주간 리셋 때 자동 종료된 공대(일정은 당연히 지난주)가 30초 뒤 다음 주기에 곧바로
    삭제됐다(한 주 보관하려던 의도와 다르게). ended_at이 없는 옛 행은 예전 기준을 쓰되,
    문자열 비교 대신 datetime으로 비교한다(created_at은 UTC 'YYYY-MM-DD HH:MM:SS'라
    KST ISO 문자열과 직접 비교하면 틀린다)."""
    week_start = _parse_db_datetime(week_start_iso)
    async with _connect() as db:
        db.row_factory = aiosqlite.Row
        cur = await db.execute(
            "SELECT * FROM parties WHERE status IN ('disbanded', 'expired')"
        )
        rows = [dict(r) for r in await cur.fetchall()]
    result = []
    for p in rows:
        ref = _parse_db_datetime(p.get("ended_at")) or _party_reference_dt(p)
        if ref is not None and week_start is not None and ref < week_start:
            result.append(p)
    return result


async def purge_party(message_id: str, archived_status: str | None = None) -> None:
    """파티·슬롯·대기열·알림 기록을 완전히 삭제하기 전에 party_history에 이력을 남긴다.
    archived_status를 넘기면 그 값으로 기록(예: 취소 흐름에서 "cancelled"), 안 넘기면
    파티의 현재 status 그대로 남긴다(예: 주간 리셋 때 정리되는 클리어된 파티는 "disbanded")."""
    from bot.database.schema_invites import log_invite

    async with _connect() as db:
        db.row_factory = aiosqlite.Row
        cur = await db.execute("SELECT * FROM parties WHERE message_id=?", (message_id,))
        party = await cur.fetchone()
        if party is not None:
            party = dict(party)
            slots_cur = await db.execute(
                "SELECT discord_id, character_name, character_class, role "
                "FROM party_slots WHERE party_message_id=? ORDER BY slot_number",
                (message_id,),
            )
            slots = [dict(r) for r in await slots_cur.fetchall()]
            await db.execute(
                "INSERT OR REPLACE INTO party_history "
                "(message_id, guild_id, leader_id, raid_name, difficulty, proficiency, "
                " scheduled_time, scheduled_datetime, total_slots, min_level, status, memo, "
                " created_at, slot_count, slots_json) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    party["message_id"], party["guild_id"], party["leader_id"],
                    party["raid_name"], party["difficulty"], party["proficiency"],
                    party["scheduled_time"], party["scheduled_datetime"],
                    party["total_slots"], party["min_level"],
                    archived_status or party["status"], party["memo"],
                    party["created_at"], len(slots), json.dumps(slots, ensure_ascii=False),
                ),
            )
        # 답을 못 한 초대도 받은 사람의 이력에는 남긴다
        cur = await db.execute("SELECT discord_id FROM party_invites WHERE message_id=?", (message_id,))
        for (invitee,) in [tuple(r) for r in await cur.fetchall()]:
            await log_invite(db, message_id, invitee, "cancelled" if archived_status == "cancelled" else "expired")
        await db.execute("DELETE FROM party_slots             WHERE party_message_id=?", (message_id,))
        await db.execute("DELETE FROM party_waitlist          WHERE party_message_id=?", (message_id,))
        await db.execute("DELETE FROM party_pre_notifications WHERE message_id=?",       (message_id,))
        await db.execute("DELETE FROM party_invites           WHERE message_id=?",       (message_id,))
        await db.execute("DELETE FROM parties                 WHERE message_id=?",       (message_id,))
        await db.commit()


async def get_prev_week_active_parties(week_start_iso: str) -> list[dict]:
    """현재 주 시작 이전인 미종료 파티 (주간 리셋 정리용).
    scheduled_datetime이 없는 파티는 created_at 기준으로 판단한다.
    """
    week_start = _parse_db_datetime(week_start_iso)
    async with _connect() as db:
        db.row_factory = aiosqlite.Row
        cur = await db.execute(
            "SELECT * FROM parties WHERE status IN ('recruiting', 'full', 'closed')"
        )
        rows = [dict(r) for r in await cur.fetchall()]
    result = []
    for p in rows:
        ref = _party_reference_dt(p)
        if ref is not None and week_start is not None and ref < week_start:
            result.append(p)
    return result


async def get_overdue_parties(now: datetime) -> list[dict]:
    """시작 시각 + OVERDUE_NOTIFY_HOURS가 지났는데 아직 진행 중(클리어/취소 안 됨)이고,
    파티장에게 정리 요청 DM을 아직 안 보낸 파티."""
    async with _connect() as db:
        db.row_factory = aiosqlite.Row
        cur = await db.execute(
            "SELECT * FROM parties WHERE status IN ('recruiting', 'full', 'closed') "
            "AND scheduled_datetime IS NOT NULL "
            "AND (overdue_notified IS NULL OR overdue_notified = 0)"
        )
        rows = [dict(r) for r in await cur.fetchall()]
    due = []
    for p in rows:
        start = _parse_db_datetime(p["scheduled_datetime"])
        if start is not None and start + timedelta(hours=OVERDUE_NOTIFY_HOURS) <= now:
            due.append(p)
    return due


async def mark_overdue_notified(message_id: str) -> None:
    async with _connect() as db:
        await db.execute("UPDATE parties SET overdue_notified=1 WHERE message_id=?", (message_id,))
        await db.commit()


async def get_calendar_parties(guild_id: str, start_iso: str, end_iso: str) -> list[dict]:
    """일정 캘린더용 — [start_iso, end_iso) 구간에 scheduled_datetime이 있는 파티 전체.
    현재 진행 중/최근에 끝난 파티(parties 테이블)와, 주간 리셋 등으로 이미 purge된
    지난 이력(party_history 테이블)을 합쳐서 반환한다 — 그래야 지난달 이전 기록도 보인다.
    취소된 파티(status='cancelled')는 party_history에 남지만, 실제 진행되지 않은 일정이라
    캘린더에는 굳이 보여주지 않는다."""
    async with _connect() as db:
        db.row_factory = aiosqlite.Row
        cur = await db.execute(
            "SELECT message_id, raid_name, difficulty, proficiency, scheduled_time, "
            "scheduled_datetime, total_slots, min_level, status, slot_count FROM ("
            "  SELECT p.message_id, p.raid_name, p.difficulty, p.proficiency, p.scheduled_time, "
            "         p.scheduled_datetime, p.total_slots, p.min_level, p.status, "
            "         (SELECT COUNT(*) FROM party_slots s WHERE s.party_message_id = p.message_id) AS slot_count "
            "  FROM parties p WHERE p.guild_id = ? AND p.status != 'expired' "
            "  UNION ALL "
            "  SELECT h.message_id, h.raid_name, h.difficulty, h.proficiency, h.scheduled_time, "
            "         h.scheduled_datetime, h.total_slots, h.min_level, h.status, h.slot_count "
            "  FROM party_history h WHERE h.guild_id = ? AND h.status NOT IN ('cancelled', 'expired') "
            ") combined "
            "WHERE scheduled_datetime IS NOT NULL AND scheduled_datetime >= ? AND scheduled_datetime < ? "
            "ORDER BY scheduled_datetime ASC",
            (guild_id, guild_id, start_iso, end_iso),
        )
        rows = await cur.fetchall()
    return [dict(r) for r in rows]


async def get_disbanded_parties(guild_id: str, limit: int = 50) -> list[dict]:
    """disbanded(클리어) 파티 이력 (최신순). 주간 리셋으로 이미 purge된 지난 이력은
    party_history에서, 아직 살아있는(이번 주) 것은 parties에서 가져와 합친다."""
    async with _connect() as db:
        db.row_factory = aiosqlite.Row
        cur = await db.execute(
            "SELECT message_id, channel_id, guild_id, leader_id, raid_name, difficulty, proficiency, "
            "scheduled_time, scheduled_datetime, total_slots, min_level, status, notified, memo, "
            "created_at, slot_count, cleared_at FROM ("
            "  SELECT p.message_id, p.channel_id, p.guild_id, p.leader_id, p.raid_name, p.difficulty, "
            "         p.proficiency, p.scheduled_time, p.scheduled_datetime, p.total_slots, p.min_level, "
            "         p.status, p.notified, p.memo, p.created_at, "
            "         (SELECT COUNT(*) FROM party_slots s WHERE s.party_message_id = p.message_id) AS slot_count, "
            "         p.cleared_at "
            "  FROM parties p WHERE p.guild_id=? AND p.status='disbanded' "
            "  UNION ALL "
            "  SELECT h.message_id, NULL, h.guild_id, h.leader_id, h.raid_name, h.difficulty, "
            "         h.proficiency, h.scheduled_time, h.scheduled_datetime, h.total_slots, h.min_level, "
            "         h.status, NULL, h.memo, h.created_at, h.slot_count, NULL "
            "  FROM party_history h WHERE h.guild_id=? AND h.status='disbanded'"
            ") combined "
            "ORDER BY created_at DESC LIMIT ?",
            (guild_id, guild_id, limit),
        )
        rows = await cur.fetchall()
    return [dict(r) for r in rows]


async def add_completion(
    discord_id: str, character_name: str, raid_name: str, difficulty: str, week_key: str
) -> bool:
    """레이드 클리어 수동 추가."""
    try:
        async with _connect() as db:
            await db.execute(
                "INSERT INTO raid_completions "
                "(discord_id, character_name, raid_name, difficulty, week_key) "
                "VALUES (?, ?, ?, ?, ?)",
                (discord_id, character_name, raid_name, difficulty, week_key),
            )
            await db.commit()
        return True
    except aiosqlite.IntegrityError:
        return False


async def remove_completion(
    discord_id: str, character_name: str, raid_name: str, difficulty: str, week_key: str
) -> bool:
    """레이드 클리어 수동 삭제."""
    async with _connect() as db:
        cur = await db.execute(
            "DELETE FROM raid_completions "
            "WHERE discord_id=? AND character_name=? AND raid_name=? AND difficulty=? AND week_key=?",
            (discord_id, character_name, raid_name, difficulty, week_key),
        )
        await db.commit()
        return cur.rowcount > 0


async def get_weekly_clear_stats(week_key: str | None = None) -> list[dict]:
    """주차별 레이드×난이도 클리어 수 — 관리자 통계(관리자 API·웹 공용)."""
    week = week_key or get_week_key()
    async with _connect() as db:
        db.row_factory = aiosqlite.Row
        cur = await db.execute(
            "SELECT raid_name, difficulty, COUNT(*) AS count "
            "FROM raid_completions WHERE week_key=? "
            "GROUP BY raid_name, difficulty ORDER BY count DESC",
            (week,),
        )
        rows = await cur.fetchall()
    return [dict(r) for r in rows]


async def get_character_clear_stats(week_key: str | None = None) -> list[dict]:
    """주차별 캐릭터별 클리어 수 — 관리자 통계(관리자 API·웹 공용)."""
    week = week_key or get_week_key()
    async with _connect() as db:
        db.row_factory = aiosqlite.Row
        cur = await db.execute(
            "SELECT discord_id, character_name, COUNT(*) AS clears "
            "FROM raid_completions WHERE week_key=? "
            "GROUP BY discord_id, character_name ORDER BY clears DESC",
            (week,),
        )
        rows = await cur.fetchall()
    return [dict(r) for r in rows]


async def get_available_weeks(limit: int = 12) -> list[str]:
    """클리어 기록이 있는 주차 키(최신순)."""
    async with _connect() as db:
        cur = await db.execute(
            "SELECT DISTINCT week_key FROM raid_completions ORDER BY week_key DESC LIMIT ?",
            (limit,),
        )
        rows = await cur.fetchall()
    return [r[0] for r in rows]


async def get_representative_names(discord_ids: list[str]) -> dict[str, str | None]:
    """discord_id → 대표 캐릭터명. 관리자 화면(구독 현황/통계)에서 ID 대신 이름을 보여줄 때."""
    ids = list(dict.fromkeys(discord_ids))
    if not ids:
        return {}
    placeholders = ",".join("?" * len(ids))
    async with _connect() as db:
        cur = await db.execute(
            "SELECT u.discord_id, "
            f"{_REPRESENTATIVE_CHARACTER_SQL.format(alias='u')} AS representative "
            f"FROM users u WHERE u.discord_id IN ({placeholders})",
            ids,
        )
        rows = await cur.fetchall()
    return {r[0]: r[1] for r in rows}


async def get_weekly_activity(guild_id: str) -> list[dict]:
    """서버의 주차별 파티 생성 수."""
    async with _connect() as db:
        db.row_factory = aiosqlite.Row
        cur = await db.execute(
            "SELECT strftime('%Y-%W', created_at) AS week, COUNT(*) AS count "
            "FROM parties WHERE guild_id=? "
            "GROUP BY week ORDER BY week DESC LIMIT 12",
            (guild_id,),
        )
        rows = await cur.fetchall()
    return [dict(r) for r in rows]


async def get_popular_raids(guild_id: str) -> list[dict]:
    """서버의 레이드별 공대 생성 수 (전체 기간)."""
    async with _connect() as db:
        db.row_factory = aiosqlite.Row
        cur = await db.execute(
            "SELECT raid_name, difficulty, COUNT(*) AS count "
            "FROM parties WHERE guild_id=? "
            "GROUP BY raid_name, difficulty ORDER BY count DESC LIMIT 10",
            (guild_id,),
        )
        rows = await cur.fetchall()
    return [dict(r) for r in rows]


async def get_active_users(guild_id: str) -> list[dict]:
    """서버에서 파티에 참여한 유저 수 (주차별)."""
    async with _connect() as db:
        db.row_factory = aiosqlite.Row
        cur = await db.execute(
            "SELECT COUNT(DISTINCT ps.discord_id) AS user_count "
            "FROM party_slots ps JOIN parties p ON ps.party_message_id = p.message_id "
            "WHERE p.guild_id=? AND p.status IN ('recruiting', 'full', 'closed')",
            (guild_id,),
        )
        row = await cur.fetchone()
    return dict(row) if row else {"user_count": 0}


async def create_invite(message_id: str, discord_id: str, slot_number: int) -> bool:
    """초대 생성 — 자리는 1시간(시작이 더 가까우면 시작까지) 맡아 둔다. 중복이면 False."""
    from bot.database.schema_invites import hold_until_for

    try:
        async with _connect() as db:
            cur = await db.execute("SELECT scheduled_datetime FROM parties WHERE message_id=?", (message_id,))
            row = await cur.fetchone()
            await db.execute(
                "INSERT INTO party_invites (message_id, discord_id, slot_number, hold_until) VALUES (?, ?, ?, ?)",
                (message_id, discord_id, slot_number, hold_until_for(row[0] if row else None)),
            )
            await db.commit()
        return True
    except aiosqlite.IntegrityError:
        return False


async def delete_invite(message_id: str, discord_id: str) -> None:
    """이력 없이 지운다 — DM을 못 보내 되돌리는 경우처럼 없던 일로 할 때만. 응답·취소·만료는 schema_invites.end_invite."""
    async with _connect() as db:
        await db.execute(
            "DELETE FROM party_invites WHERE message_id=? AND discord_id=?",
            (message_id, discord_id),
        )
        await db.commit()


async def set_invite_dm_message(message_id: str, discord_id: str, dm_channel_id: str, dm_message_id: str) -> None:
    """초대 DM을 보낸 직후 그 메시지 위치를 기록 — 나중에 버튼 없는 최종 상태로 편집하기 위해."""
    async with _connect() as db:
        await db.execute(
            "UPDATE party_invites SET dm_channel_id=?, dm_message_id=? WHERE message_id=? AND discord_id=?",
            (dm_channel_id, dm_message_id, message_id, discord_id),
        )
        await db.commit()


async def get_pending_invites_with_dm() -> list[dict]:
    """DM 위치가 기록된 대기 중 초대 — 봇 재시작 시 수락/거절 버튼을 다시 붙이는 용도."""
    async with _connect() as db:
        db.row_factory = aiosqlite.Row
        cur = await db.execute(
            "SELECT message_id, discord_id, dm_channel_id, dm_message_id FROM party_invites "
            "WHERE dm_message_id IS NOT NULL"
        )
        return [dict(r) for r in await cur.fetchall()]


async def get_invite(message_id: str, discord_id: str) -> dict | None:
    async with _connect() as db:
        db.row_factory = aiosqlite.Row
        cur = await db.execute(
            "SELECT message_id, discord_id, slot_number, invited_at, dm_channel_id, dm_message_id "
            "FROM party_invites WHERE message_id=? AND discord_id=?",
            (message_id, discord_id),
        )
        row = await cur.fetchone()
    return dict(row) if row else None


async def get_reserved_slots(message_id: str) -> dict[int, str]:
    """지금 맡아 둔 자리 번호 → discord_id. 자리 보장이 끝난 초대는 빠진다(초대는 유효하지만 자리는 비어 있다)."""
    from bot.database.schema_invites import HELD_SQL

    async with _connect() as db:
        cur = await db.execute(
            f"SELECT slot_number, discord_id FROM party_invites WHERE message_id=? AND {HELD_SQL}",
            (message_id,),
        )
        rows = await cur.fetchall()
    return {r[0]: r[1] for r in rows}


# 대표 캐릭터 선택 우선순위(여러 쿼리가 공유) — ⓪ 원정대 화면에서 순서를 직접 저장했으면 맨 위
# 캐릭터(schema_char_order — 저장한 적 없는 원정대는 배포 전과 같은 아래 규칙) → ① 그 계정이 최초 등록한 API 키의
# 인증 캐릭터(user_api_keys.label과 이름이 일치) → ② 없으면 가장 먼저 추가된 캐릭터
# → ③ 그것도 없으면 최근 참여 슬롯 캐릭터. added_at만으로 정렬하면 "원정대 전체
# 자동 등록"이 여러 캐릭터를 같은 타임스탬프로 한꺼번에 넣어서 순서가 API 응답
# 순서에 좌우되고, 인증에 쓴 캐릭터가 아닌 엉뚱한 캐릭터가 뽑히는 문제가 있었다.
_REPRESENTATIVE_CHARACTER_SQL = (
    "COALESCE("
    "  (SELECT uc.character_name FROM user_characters uc"
    "   JOIN char_order_saved cos ON cos.discord_id=uc.discord_id"
    "   WHERE uc.discord_id={alias}.discord_id"
    "   ORDER BY (uc.sort_order IS NULL), uc.sort_order, uc.added_at LIMIT 1),"
    "  (SELECT uc.character_name FROM user_characters uc"
    "   JOIN user_api_keys uk ON uk.discord_id=uc.discord_id AND uk.label=uc.character_name"
    "   WHERE uc.discord_id={alias}.discord_id ORDER BY uk.id ASC LIMIT 1),"
    "  (SELECT uc.character_name FROM user_characters uc WHERE uc.discord_id={alias}.discord_id ORDER BY uc.added_at LIMIT 1),"
    "  (SELECT ps.character_name FROM party_slots ps WHERE ps.discord_id={alias}.discord_id ORDER BY ps.joined_at DESC LIMIT 1)"
    ")"
)


async def get_invitable_users(exclude_ids: set[str] | list[str]) -> list[dict]:
    """등록된(API 키 있는) 유저 전체 + 대표 캐릭터명 — Discord "초대" 버튼
    (ManageView._handle_invite)이 쓰던 인라인 쿼리를 옮긴 것. exclude_ids(이미
    파티에 있거나 초대/예약된 유저)는 호출부에서 걸러낸다."""
    async with _connect() as db:
        db.row_factory = aiosqlite.Row
        cur = await db.execute(
            "SELECT u.discord_id, "
            f"{_REPRESENTATIVE_CHARACTER_SQL.format(alias='u')} AS representative "
            "FROM users u ORDER BY u.registered_at DESC"
        )
        rows = [dict(r) for r in await cur.fetchall()]
    exclude = set(exclude_ids)
    return [r for r in rows if r["discord_id"] not in exclude]


async def get_user_invites(discord_id: str) -> list[dict]:
    """로그인한 유저에게 온 대기 중인 초대 목록 — 웹 "내게 온 초대" 화면용.
    디스코드는 DM으로 바로 알림이 가서 이 조회가 필요 없었지만, 웹은 이 목록이
    있어야 수락/거절할 방법이 생긴다.

    held: 자리를 맡아 두는 중 · hold_minutes: 남은 보장 시간 · free_slots: 지금 이 사람이 들어갈 수 있는 자리 수."""
    from bot.database.schema_invites import HELD_SQL, HOLD_UNTIL_SQL, blocked_slots, minutes_left

    async with _connect() as db:
        db.row_factory = aiosqlite.Row
        cur = await db.execute(
            "SELECT i.message_id, i.slot_number, i.invited_at, "
            "       p.raid_name, p.difficulty, p.proficiency, p.scheduled_time, "
            "       p.scheduled_datetime, p.leader_id, p.min_level, p.status, p.total_slots, "
            f"      {HOLD_UNTIL_SQL} AS hold_until, ({HELD_SQL}) AS held, "
            f"      {_REPRESENTATIVE_CHARACTER_SQL.format(alias='l')} AS leader_name "
            "FROM party_invites i JOIN parties p ON p.message_id = i.message_id "
            "LEFT JOIN (SELECT DISTINCT leader_id AS discord_id FROM parties) l ON l.discord_id = p.leader_id "
            "WHERE i.discord_id = ? "
            "ORDER BY i.invited_at DESC",
            (discord_id,),
        )
        rows = [dict(r) for r in await cur.fetchall()]
        for r in rows:
            r["held"] = bool(r["held"])
            r["hold_minutes"] = minutes_left(r["hold_until"]) if r["held"] else 0
            r["free_slots"] = r["total_slots"] - len(await blocked_slots(db, r["message_id"], discord_id))
    return rows


async def add_party_comment(
    party_message_id: str, discord_id: str, author_name: str, content: str,
    source: str, discord_message_id: str | None = None,
) -> None:
    """파티 스레드 댓글 저장(디스코드/웹 공용) — 파티가 나중에 purge(party_history로
    이관)돼도 이 테이블은 독립적이라 계속 조회 가능하다."""
    async with _connect() as db:
        await db.execute(
            "INSERT INTO party_comments "
            "(party_message_id, discord_id, author_name, content, source, discord_message_id) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (party_message_id, discord_id, author_name, content, source, discord_message_id),
        )
        await db.commit()


async def get_party_comments(party_message_id: str) -> list[dict]:
    async with _connect() as db:
        db.row_factory = aiosqlite.Row
        cur = await db.execute(
            "SELECT id, discord_id, author_name, content, source, created_at "
            "FROM party_comments WHERE party_message_id=? ORDER BY created_at ASC, id ASC",
            (party_message_id,),
        )
        rows = await cur.fetchall()
    return [dict(r) for r in rows]


async def delete_party_comment(comment_id: int, discord_id: str) -> tuple[bool, str | None]:
    """본인이 웹에서 쓴 댓글만 삭제 가능. (삭제됐는지, 그 댓글의 discord_message_id)."""
    async with _connect() as db:
        db.row_factory = aiosqlite.Row
        cur = await db.execute(
            "SELECT discord_message_id FROM party_comments WHERE id=? AND discord_id=? AND source='web'",
            (comment_id, discord_id),
        )
        row = await cur.fetchone()
        if row is None:
            return False, None
        await db.execute("DELETE FROM party_comments WHERE id=?", (comment_id,))
        await db.commit()
        return True, row["discord_message_id"]


INVITE_NO_SEAT = "지금은 빈 자리가 없습니다. 자리가 나면 공대 시작 전까지 다시 수락할 수 있습니다."


async def assign_invite_slot(
    message_id: str, discord_id: str,
    character_name: str, character_class: str, role: str,
) -> tuple[bool, str]:
    """예약된 슬롯에 직접 배정. (success, message)
    자리 보장 중이면 맡아 둔 자리, 보장이 끝났으면 빈 자리 중 하나에 들어간다.
    확인~INSERT를 BEGIN IMMEDIATE로 묶어 동시 수락·동시 서포터 참여를 직렬화한다."""
    from bot.database.schema_invites import HELD_SQL, blocked_slots, log_invite

    async with _connect() as db:
        await db.execute("BEGIN IMMEDIATE")
        cur = await db.execute(
            f"SELECT i.slot_number, ({HELD_SQL}), p.total_slots, rd.party_split "
            "FROM party_invites i JOIN parties p ON p.message_id=i.message_id "
            "LEFT JOIN raid_difficulties rd ON rd.raid_name=p.raid_name AND rd.difficulty=p.difficulty "
            "WHERE i.message_id=? AND i.discord_id=?",
            (message_id, discord_id),
        )
        row = await cur.fetchone()
        if not row:
            return False, "초대 정보를 찾을 수 없습니다."
        own_slot, held, total_slots, party_split_val = row

        # 이미 파티에 참여 중이면 실패
        cur = await db.execute(
            "SELECT 1 FROM party_slots WHERE party_message_id=? AND discord_id=?",
            (message_id, discord_id),
        )
        if await cur.fetchone():
            return False, "이미 파티에 참여 중입니다."

        blocked = await blocked_slots(db, message_id, discord_id)
        split = party_split_val or total_slots or 1

        def group_of(n: int) -> int:
            return (n - 1) // split

        if held:
            # 맡아 둔 자리 그대로
            if own_slot in blocked:
                return False, "이미 점유된 슬롯입니다."
            candidates = [own_slot]
        else:
            # 보장이 끝난 초대 — 초대받은 자리, 같은 파티, 나머지 순서로 빈 자리를 찾는다
            candidates = sorted(
                (n for n in range(1, (total_slots or 0) + 1) if n not in blocked),
                key=lambda n: (n != own_slot, group_of(n) != group_of(own_slot), n),
            )
            if not candidates:
                return False, INVITE_NO_SEAT

        # 서포터는 파티당 1명
        if role == "support":
            cur = await db.execute(
                "SELECT slot_number FROM party_slots WHERE party_message_id=? AND role='support'", (message_id,),
            )
            full_groups = {group_of(r[0]) for r in await cur.fetchall()}
            open_slots = [n for n in candidates if group_of(n) not in full_groups]
            if not open_slots:
                if held and party_split_val:
                    return False, f"이미 {group_of(own_slot) + 1}파티에 서포터가 있습니다."
                return False, "이미 서포터가 있습니다."
            candidates = open_slots
        slot_number = candidates[0]

        try:
            await db.execute(
                "INSERT INTO party_slots "
                "(party_message_id, slot_number, discord_id, character_name, character_class, role) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (message_id, slot_number, discord_id, character_name, character_class, role),
            )
        except aiosqlite.IntegrityError:
            # 수락 버튼/웹 수락이 동시에 두 번 들어온 경우 — 500 대신 사유를 돌려준다
            await db.rollback()
            return False, "이미 파티에 참여 중입니다."
        await log_invite(db, message_id, discord_id, "accepted", character_name)
        await db.execute(
            "DELETE FROM party_invites WHERE message_id=? AND discord_id=?",
            (message_id, discord_id),
        )

        # 파티 풀 여부 확인
        cur = await db.execute(
            "SELECT COUNT(*), p.total_slots FROM party_slots ps "
            "JOIN parties p ON p.message_id = ps.party_message_id "
            "WHERE ps.party_message_id=?",
            (message_id,),
        )
        count, total = await cur.fetchone()
        if count >= total:
            await db.execute(
                "UPDATE parties SET status='full' WHERE message_id=? AND status='recruiting'",
                (message_id,),
            )
        await db.commit()
    return True, f"{slot_number}번 슬롯 배정 완료"




async def log_notification(
    discord_id: str, raid_name: str, difficulty: str, message_id: str
) -> None:
    """구독 DM 발송 이력 기록."""
    async with _connect() as db:
        await db.execute(
            "INSERT INTO notification_logs (discord_id, raid_name, difficulty, message_id) "
            "VALUES (?, ?, ?, ?)",
            (discord_id, raid_name, difficulty, message_id),
        )
        await db.commit()


async def add_web_notification(discord_id: str, kind: str, message_id: str | None, text: str) -> int:
    """웹 알림함용 개인 알림 1건 저장. 7일 지난 행은 같이 정리한다(웹앱이 이미 가져갔고,
    웹 알림함 자체의 보관기간이 따로 있다)."""
    async with _connect() as db:
        cur = await db.execute(
            "INSERT INTO web_notifications (discord_id, kind, message_id, text) VALUES (?, ?, ?, ?)",
            (discord_id, kind, message_id, text),
        )
        await db.execute("DELETE FROM web_notifications WHERE created_at < datetime('now', '-7 days')")
        await db.commit()
        return cur.lastrowid


async def get_latest_web_notification_id() -> int:
    async with _connect() as db:
        cur = await db.execute("SELECT COALESCE(MAX(id), 0) FROM web_notifications")
        return (await cur.fetchone())[0]


async def get_web_notifications_after(after_id: int, limit: int = 200) -> list[dict]:
    async with _connect() as db:
        db.row_factory = aiosqlite.Row
        cur = await db.execute(
            "SELECT id, discord_id, kind, message_id, text, created_at FROM web_notifications "
            "WHERE id > ? ORDER BY id ASC LIMIT ?",
            (after_id, limit),
        )
        return [dict(r) for r in await cur.fetchall()]


async def get_notification_logs(limit: int = 100) -> list[dict]:
    """알림 발송 이력 조회."""
    async with _connect() as db:
        db.row_factory = aiosqlite.Row
        cur = await db.execute(
            "SELECT * FROM notification_logs ORDER BY sent_at DESC LIMIT ?",
            (limit,),
        )
        rows = await cur.fetchall()
    return [dict(r) for r in rows]


async def get_user_party_history(
  discord_id: str, limit: int = 20, offset: int = 0,
) -> tuple[list[dict], bool, int]:
  """유저의 파티 참여 이력 — 아직 살아있는 파티(parties)와, 클리어/취소로 이미
  purge_party()가 지워버린 지난 이력(party_history, slots_json에 슬롯 스냅샷 보관)을
  합쳐서 반환한다. parties 테이블만 봤다면 실제 참여 기록 대부분(클리어된 공대는 곧 purge됨)이
  누락돼 "이력"이라는 이름이 무색해진다.

  과거엔 LIMIT 20을 고정해서 21번째 이후 기록은 화면에서 영영 안 보였다(운영 DB에서
  실제로 43건 가진 유저가 있었다 — 데이터는 멀쩡한데 그냥 잘려서 안 보인 것).

  번호가 매겨진 페이지 링크(1 2 3 4 5)를 보여주려면 전체 건수를 알아야 해서 COUNT를
  같이 낸다 — 이 UNION ALL은 party_history 쪽이 인덱스 없는 JSON 필터라 ORDER BY로
  정렬할 때 이미 전체를 훑어야 하므로(LIMIT/OFFSET으로 건너뛸 수 없음), COUNT를
  추가해도 같은 데이터를 한 번 더 훑는 정도지 새로운 차수의 비용이 아니다."""
  async with _connect() as db:
    db.row_factory = aiosqlite.Row
    # slots_json: 살아있는 파티는 party_slots를 그 자리에서 JSON으로 묶고, 지난 이력은
    # purge_party가 남긴 스냅샷을 그대로 쓴다 — 웹 이력 화면의 "함께한 멤버" 표시용.
    combined_sql = (
      "SELECT DISTINCT message_id, raid_name, difficulty, proficiency, "
      "scheduled_time, scheduled_datetime, status, character_name, role, created_at, "
      "total_slots, memo, leader_id, slots_json FROM ("
      "  SELECT p.message_id, p.raid_name, p.difficulty, p.proficiency, "
      "         p.scheduled_time, p.scheduled_datetime, p.status, ps.character_name, ps.role, p.created_at, "
      "         p.total_slots, p.memo, p.leader_id, "
      "         (SELECT json_group_array(json_object('discord_id', s2.discord_id, "
      "                  'character_name', s2.character_name, 'character_class', s2.character_class, "
      "                  'role', s2.role)) "
      "          FROM (SELECT * FROM party_slots WHERE party_message_id = p.message_id ORDER BY slot_number) s2) AS slots_json "
      "  FROM parties p JOIN party_slots ps ON p.message_id = ps.party_message_id "
      "  WHERE ps.discord_id = ? "
      "  UNION ALL "
      "  SELECT h.message_id, h.raid_name, h.difficulty, h.proficiency, "
      "         h.scheduled_time, h.scheduled_datetime, h.status, "
      "         json_extract(je.value, '$.character_name'), "
      "         json_extract(je.value, '$.role'), h.created_at, "
      "         h.total_slots, h.memo, h.leader_id, h.slots_json "
      "  FROM party_history h, json_each(h.slots_json) je "
      "  WHERE json_extract(je.value, '$.discord_id') = ? "
      ") combined"
    )
    count_cur = await db.execute(
      f"SELECT COUNT(*) FROM ({combined_sql})", (discord_id, discord_id),
    )
    total_count = (await count_cur.fetchone())[0]

    cur = await db.execute(
      f"{combined_sql} ORDER BY created_at DESC LIMIT ? OFFSET ?",
      (discord_id, discord_id, limit, offset),
    )
    rows = await cur.fetchall()
  entries = []
  for r in rows:
    entry = dict(r)
    try:
      entry["members"] = json.loads(entry.pop("slots_json") or "[]")
    except (TypeError, ValueError):
      entry["members"] = []
    entries.append(entry)
  has_more = offset + len(entries) < total_count
  return entries, has_more, total_count


async def get_all_active_party_ids() -> list[tuple[str, str]]:
    """봇 재시작 시 활성 파티 복구용. (message_id, channel_id) 반환."""
    async with _connect() as db:
        cur = await db.execute(
            "SELECT message_id, channel_id FROM parties WHERE status IN ('recruiting', 'full', 'closed')"
        )
        rows = await cur.fetchall()
    return [(r[0], r[1]) for r in rows]


# ──────────────────────────────────────────────
# 게임 데이터 (레이드 / 직업) — DB 기반 관리
# ──────────────────────────────────────────────

# ── 카테고리 ───────────────────────────────────

async def get_categories() -> list[dict]:
    async with _connect() as db:
        db.row_factory = aiosqlite.Row
        cur = await db.execute(
            "SELECT name, sort_order, is_extreme FROM raid_categories ORDER BY sort_order"
        )
        rows = await cur.fetchall()
    return [dict(r) for r in rows]


async def add_category(name: str, sort_order: int) -> bool:
    try:
        async with _connect() as db:
            await db.execute(
                "INSERT INTO raid_categories (name, sort_order) VALUES (?, ?)",
                (name, sort_order),
            )
            await db.commit()
        return True
    except aiosqlite.IntegrityError:
        return False


async def remove_category(name: str) -> bool:
    async with _connect() as db:
        cur = await db.execute(
            "DELETE FROM raid_categories WHERE name=?", (name,)
        )
        await db.commit()
        return cur.rowcount > 0


async def update_category_sort(name: str, sort_order: int) -> bool:
    async with _connect() as db:
        cur = await db.execute(
            "UPDATE raid_categories SET sort_order=? WHERE name=?", (sort_order, name)
        )
        await db.commit()
        return cur.rowcount > 0


# ── 레이드 ─────────────────────────────────────

async def get_raids_dict() -> dict:
    """RAIDS 딕셔너리 포맷으로 반환 (카테고리 순 → 난이도 순)."""
    async with _connect() as db:
        db.row_factory = aiosqlite.Row
        cur = await db.execute(
            "SELECT r.name, r.short_name, r.icon, r.category, "
            "r.is_active, r.available_from, r.available_until, "
            "r.sort_order AS raid_sort_order, r.is_pinned, c.is_extreme, "
            "d.difficulty, d.min_level, d.total_slots, d.party_split, d.gates, d.sort_order, d.clear_gold, "
            "d.min_combat_power, d.bound_gold, d.party_mode "
            "FROM raids_data r "
            "JOIN raid_categories c ON r.category = c.name "
            "LEFT JOIN raid_difficulties d ON r.name = d.raid_name "
            # rowid를 마지막에 남겨, sort_order가 동점일 때의 순서를 예전과 동일하게 유지한다.
            "ORDER BY c.sort_order, r.sort_order, r.rowid, d.sort_order"
        )
        rows = await cur.fetchall()
    result: dict = {}
    for row in rows:
        r = dict(row)
        name = r["name"]
        if name not in result:
            result[name] = {
                "short_name":     r["short_name"],
                "icon":           r["icon"],
                "category":       r["category"],
                "is_extreme":     bool(r["is_extreme"]),
                "is_active":      bool(r["is_active"]),
                "available_from": r["available_from"],
                "available_until":r["available_until"],
                "sort_order":     r["raid_sort_order"],
                "is_pinned":      bool(r["is_pinned"]),
                "difficulties":   {},
                # 난이도명 → 클리어 골드(미입력이면 None) — difficulties와 같은 순서
                "difficulty_gold": {},
            }
        if r["difficulty"]:
            result[name]["difficulties"][r["difficulty"]] = {
                "min_level":  r["min_level"],
                "total_slots":r["total_slots"],
                "party_split":r["party_split"],
                "gates":      r["gates"],
                "sort_order": r["sort_order"],
                "clear_gold": r["clear_gold"],
                # 2부: 최소 전투력(NULL=조건 없음) · 파티 모드 귀속 골드 · 공대로 갈 수 있나(노말은 동료 전용)
                "min_combat_power": r["min_combat_power"],
                "bound_gold": r["bound_gold"],
                "party_mode": bool(r["party_mode"]),
            }
            result[name]["difficulty_gold"][r["difficulty"]] = r["clear_gold"]
    return result


async def get_next_raid_sort_order(category: str) -> int:
    """이 카테고리에 레이드를 추가할 때 쓸 sort_order(현재 최댓값+1).
    난이도(get_next_difficulty_sort_order)와 같은 이유 — 전부 0으로 넣으면
    정렬이 동점이 되어 추가한 순서가 지켜지지 않는다."""
    async with _connect() as db:
        cur = await db.execute(
            "SELECT COALESCE(MAX(sort_order), -1) FROM raids_data WHERE category=?",
            (category,),
        )
        return (await cur.fetchone())[0] + 1


async def add_raid(name: str, short_name: str, icon: str, category: str) -> bool:
    try:
        sort_order = await get_next_raid_sort_order(category)
        async with _connect() as db:
            await db.execute(
                "INSERT INTO raids_data (name, short_name, icon, category, sort_order) "
                "VALUES (?, ?, ?, ?, ?)",
                (name, short_name, icon, category, sort_order),
            )
            await db.commit()
        return True
    except aiosqlite.IntegrityError:
        return False


async def reorder_raids(category: str, order: list[str]) -> int:
    """한 카테고리의 레이드 순서를 통째로 다시 매긴다. 관리 화면의 드래그 정렬은
    "최종 배열"을 만들기 때문에, 항목마다 숫자를 따로 보내면 중간 상태가 저장돼
    순서가 깨진다 — 배열 하나를 한 트랜잭션에서 적용한다.
    order에 없는 레이드는 뒤로 밀리되 기존 상대 순서를 유지한다.
    반환값은 실제로 순서를 부여한 레이드 수."""
    async with _connect() as db:
        cur = await db.execute(
            "SELECT name FROM raids_data WHERE category=? ORDER BY sort_order, rowid",
            (category,),
        )
        existing = [r[0] for r in await cur.fetchall()]
        if not existing:
            return 0

        wanted = [n for n in order if n in existing]
        final = wanted + [n for n in existing if n not in wanted]
        for i, name in enumerate(final):
            await db.execute(
                "UPDATE raids_data SET sort_order=? WHERE name=?", (i, name)
            )
        await db.commit()
        return len(final)


async def reorder_categories(order: list[str]) -> int:
    """카테고리 순서를 배열로 통째로 재부여. reorder_raids와 같은 이유."""
    async with _connect() as db:
        cur = await db.execute(
            "SELECT name FROM raid_categories ORDER BY sort_order, name"
        )
        existing = [r[0] for r in await cur.fetchall()]
        if not existing:
            return 0

        wanted = [n for n in order if n in existing]
        final = wanted + [n for n in existing if n not in wanted]
        for i, name in enumerate(final):
            await db.execute(
                "UPDATE raid_categories SET sort_order=? WHERE name=?", (i, name)
            )
        await db.commit()
        return len(final)


async def set_raid_pinned(name: str, is_pinned: bool) -> bool:
    """상단 고정 — 카테고리를 무시하고 모집 목록 맨 위로 올린다."""
    async with _connect() as db:
        cur = await db.execute(
            "UPDATE raids_data SET is_pinned=? WHERE name=?", (int(is_pinned), name)
        )
        await db.commit()
        return cur.rowcount > 0


async def move_raid_category(name: str, category: str) -> bool:
    """레이드를 다른 카테고리로 옮긴다(순서는 그 카테고리 맨 뒤)."""
    next_sort = await get_next_raid_sort_order(category)
    async with _connect() as db:
        cur = await db.execute(
            "UPDATE raids_data SET category=?, sort_order=? WHERE name=?",
            (category, next_sort, name),
        )
        await db.commit()
        return cur.rowcount > 0


async def remove_raid(name: str) -> bool:
    async with _connect() as db:
        await db.execute(
            "DELETE FROM raid_difficulties WHERE raid_name=?", (name,)
        )
        cur = await db.execute("DELETE FROM raids_data WHERE name=?", (name,))
        await db.commit()
        return cur.rowcount > 0


async def count_live_parties_for_raid(name: str) -> int:
    """레이드 삭제 가드 — 진행 중(모집중/완성/마감) 공대가 이 레이드를 쓰고 있으면 지우지 않는다
    (지우면 그 공대의 정원·서포터 분할·익스트림 판정 정보가 사라진다)."""
    async with _connect() as db:
        cur = await db.execute(
            "SELECT COUNT(*) FROM parties WHERE raid_name=? AND status IN ('recruiting', 'full', 'closed')",
            (name,),
        )
        return (await cur.fetchone())[0]


async def raid_exists(name: str) -> bool:
    async with _connect() as db:
        cur = await db.execute(
            "SELECT 1 FROM raids_data WHERE name=?", (name,)
        )
        return await cur.fetchone() is not None


async def update_category_extreme(name: str, is_extreme: bool) -> bool:
    async with _connect() as db:
        cur = await db.execute(
            "UPDATE raid_categories SET is_extreme=? WHERE name=?",
            (int(is_extreme), name),
        )
        await db.commit()
        return cur.rowcount > 0


async def set_raid_active(name: str, is_active: bool) -> bool:
    async with _connect() as db:
        cur = await db.execute(
            "UPDATE raids_data SET is_active=? WHERE name=?",
            (int(is_active), name),
        )
        await db.commit()
        return cur.rowcount > 0


async def set_raid_period(name: str, from_iso: str | None, until_iso: str | None) -> bool:
    async with _connect() as db:
        cur = await db.execute(
            "UPDATE raids_data SET available_from=?, available_until=? WHERE name=?",
            (from_iso, until_iso, name),
        )
        await db.commit()
        return cur.rowcount > 0


async def get_user_extreme_slot_this_week(
    discord_id: str, party_week_key: str, exclude_message_id: str | None = None,
) -> dict | None:
    """이번 주 익스트림 파티에 참여 중인 슬롯 반환(exclude_message_id 공대는 제외). 없으면 None."""
    async with _connect() as db:
        db.row_factory = aiosqlite.Row
        cur = await db.execute(
            "SELECT ps.character_name, p.raid_name, p.scheduled_datetime "
            "FROM party_slots ps "
            "JOIN parties p ON ps.party_message_id = p.message_id "
            "JOIN raids_data r ON r.name = p.raid_name "
            "JOIN raid_categories c ON c.name = r.category "
            "WHERE ps.discord_id = ? "
            "AND c.is_extreme = 1 "
            "AND p.message_id != ? "
            "AND p.status IN ('recruiting', 'full', 'closed')",
            (discord_id, exclude_message_id or ""),
        )
        rows = await cur.fetchall()
    for row in rows:
        r = dict(row)
        sdt = r.get("scheduled_datetime")
        if sdt and get_week_key_for_dt(sdt) == party_week_key:
            return r
    return None


async def get_expired_extreme_parties(now_iso: str) -> list[dict]:
    """available_until이 지났고 아직 기간 만료 알림이 발송되지 않은 익스트림 레이드의 활성 파티."""
    async with _connect() as db:
        db.row_factory = aiosqlite.Row
        cur = await db.execute(
            "SELECT p.* FROM parties p "
            "JOIN raids_data r ON r.name = p.raid_name "
            "JOIN raid_categories c ON c.name = r.category "
            "WHERE c.is_extreme = 1 "
            "AND r.available_until IS NOT NULL "
            "AND r.available_until < ? "
            "AND p.status IN ('recruiting', 'full', 'closed') "
            "AND (p.extreme_period_notified IS NULL OR p.extreme_period_notified = 0)",
            (now_iso,),
        )
        rows = await cur.fetchall()
    return [dict(r) for r in rows]


async def mark_extreme_period_notified(message_id: str) -> None:
    """익스트림 레이드 운영 기간 만료 알림 발송 완료 표시 — 30초 루프 중복 방지."""
    async with _connect() as db:
        await db.execute(
            "UPDATE parties SET extreme_period_notified = 1 WHERE message_id = ?",
            (message_id,),
        )
        await db.commit()


# ── 난이도 ─────────────────────────────────────

async def get_next_difficulty_sort_order(raid_name: str) -> int:
    """이 레이드에 다음 난이도를 추가할 때 쓸 sort_order(현재 최댓값+1).
    관리자 앱처럼 순서를 직접 입력받지 않는 호출부가, 매번 0을 넣어서
    입력 순서(노말→하드→나이트메어)가 가나다 순으로 뒤섞이는 걸 방지한다."""
    async with _connect() as db:
        cur = await db.execute(
            "SELECT COALESCE(MAX(sort_order), -1) FROM raid_difficulties WHERE raid_name=?",
            (raid_name,),
        )
        row = await cur.fetchone()
    return row[0] + 1


async def add_difficulty(
    raid_name: str, difficulty: str, min_level: int,
    total_slots: int, party_split: int | None, gates: int, sort_order: int,
    clear_gold: int | None = None, min_combat_power: int | None = None,
    bound_gold: int | None = None, party_mode: bool = True,
) -> bool:
    try:
        async with _connect() as db:
            await db.execute(
                "INSERT INTO raid_difficulties "
                "(raid_name, difficulty, min_level, total_slots, party_split, gates, sort_order, clear_gold, "
                "min_combat_power, bound_gold, party_mode) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (raid_name, difficulty, min_level, total_slots, party_split, gates, sort_order, clear_gold,
                 min_combat_power, bound_gold, int(party_mode)),
            )
            await db.commit()
        return True
    except aiosqlite.IntegrityError:
        return False


async def reorder_difficulties(raid_name: str, order: list[str]) -> int:
    """한 레이드의 난이도 순서를 배열로 통째로 재부여. reorder_raids와 같은 이유."""
    async with _connect() as db:
        cur = await db.execute(
            "SELECT difficulty FROM raid_difficulties WHERE raid_name=? ORDER BY sort_order",
            (raid_name,),
        )
        existing = [r[0] for r in await cur.fetchall()]
        if not existing:
            return 0

        wanted = [d for d in order if d in existing]
        final = wanted + [d for d in existing if d not in wanted]
        for i, diff in enumerate(final):
            await db.execute(
                "UPDATE raid_difficulties SET sort_order=? WHERE raid_name=? AND difficulty=?",
                (i, raid_name, diff),
            )
        await db.commit()
        return len(final)


async def remove_difficulty(raid_name: str, difficulty: str) -> bool:
    async with _connect() as db:
        cur = await db.execute(
            "DELETE FROM raid_difficulties WHERE raid_name=? AND difficulty=?",
            (raid_name, difficulty),
        )
        await db.commit()
        return cur.rowcount > 0


# ── 직업 ───────────────────────────────────────

async def get_support_classes_set() -> set[str]:
    async with _connect() as db:
        cur = await db.execute(
            "SELECT name FROM job_classes WHERE is_support=1"
        )
        rows = await cur.fetchall()
    return {r[0] for r in rows}


async def get_all_job_classes() -> list[dict]:
    async with _connect() as db:
        db.row_factory = aiosqlite.Row
        cur = await db.execute(
            "SELECT name, is_support FROM job_classes ORDER BY name"
        )
        rows = await cur.fetchall()
    return [dict(r) for r in rows]


async def add_job_class(name: str, is_support: bool) -> bool:
    try:
        async with _connect() as db:
            await db.execute(
                "INSERT INTO job_classes (name, is_support) VALUES (?, ?)",
                (name, int(is_support)),
            )
            await db.commit()
        return True
    except aiosqlite.IntegrityError:
        return False


async def remove_job_class(name: str) -> bool:
    async with _connect() as db:
        cur = await db.execute("DELETE FROM job_classes WHERE name=?", (name,))
        await db.commit()
        return cur.rowcount > 0


# ── 초기 시드 ───────────────────────────────────

# ──────────────────────────────────────────────
# 레이드 구독
# ──────────────────────────────────────────────

async def subscribe_raid(discord_id: str, raid_name: str, difficulty: str) -> bool:
    """구독 등록. 이미 있으면 False 반환."""
    try:
        async with _connect() as db:
            await db.execute(
                "INSERT INTO raid_subscriptions (discord_id, raid_name, difficulty) VALUES (?, ?, ?)",
                (discord_id, raid_name, difficulty),
            )
            await db.commit()
        return True
    except aiosqlite.IntegrityError:
        return False


async def unsubscribe_raid(discord_id: str, raid_name: str, difficulty: str) -> bool:
    """구독 취소. 없으면 False 반환."""
    async with _connect() as db:
        cur = await db.execute(
            "DELETE FROM raid_subscriptions WHERE discord_id=? AND raid_name=? AND difficulty=?",
            (discord_id, raid_name, difficulty),
        )
        await db.commit()
        return cur.rowcount > 0


async def get_user_subscriptions(discord_id: str) -> list[dict]:
    """유저의 구독 목록 반환."""
    async with _connect() as db:
        db.row_factory = aiosqlite.Row
        cur = await db.execute(
            "SELECT raid_name, difficulty, created_at FROM raid_subscriptions "
            "WHERE discord_id=? ORDER BY raid_name, difficulty",
            (discord_id,),
        )
        rows = await cur.fetchall()
    return [dict(r) for r in rows]


async def get_all_subscriptions() -> list[dict]:
    """관리자용 — 전체 구독 목록."""
    async with _connect() as db:
        db.row_factory = aiosqlite.Row
        cur = await db.execute(
            "SELECT discord_id, raid_name, difficulty, created_at "
            "FROM raid_subscriptions ORDER BY raid_name, difficulty, created_at"
        )
        rows = await cur.fetchall()
    return [dict(r) for r in rows]


async def get_raid_subscribers(raid_name: str, difficulty: str) -> list[str]:
    """특정 레이드+난이도 구독자 discord_id 목록 반환. "전체" 난이도로 구독한
    사람(RaidSelectView의 "전체 난이도" 옵션)도 같이 포함한다."""
    async with _connect() as db:
        cur = await db.execute(
            "SELECT discord_id FROM raid_subscriptions "
            "WHERE raid_name=? AND difficulty IN (?, '전체')",
            (raid_name, difficulty),
        )
        rows = await cur.fetchall()
    return [r[0] for r in rows]


async def seed_game_data() -> None:
    """테이블이 비어있을 때 기본 레이드·직업 데이터를 삽입한다."""
    async with _connect() as db:
        cur = await db.execute("SELECT COUNT(*) FROM raid_categories")
        if (await cur.fetchone())[0] > 0:
            return  # 이미 시드됨

        await db.executemany(
            "INSERT OR IGNORE INTO raid_categories (name, sort_order) VALUES (?, ?)",
            [("카제로스", 0), ("그림자", 1), ("어비스", 2)],
        )
        # 2부(2026-12-23) 기준 — 4막·종막은 골드가 없어 비활성으로만 넣어 둔다
        await db.executemany(
            "INSERT OR IGNORE INTO raids_data (name, short_name, icon, category, is_active) VALUES (?, ?, ?, ?, ?)",
            [
                ("아르모체(4막)", "4막",  "🗡️", "카제로스", 0),
                ("종막",         "종막", "🗡️", "카제로스", 0),
                ("세르카",       "세르카","🗡️", "그림자", 1),
                ("벨가르딘",     "벨가르딘", "🗡️", "그림자", 1),
                ("지평의 성당",  "지평", "🔔", "어비스", 1),
            ],
        )
        await db.executemany(
            "INSERT OR IGNORE INTO raid_difficulties "
            "(raid_name, difficulty, min_level, total_slots, party_split, gates, sort_order) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            [
                ("아르모체(4막)", "노말", 1700, 8, 4, 2, 0),
                ("아르모체(4막)", "하드", 1720, 8, 4, 2, 1),
                ("종막",         "노말", 1710, 8, 4, 2, 0),
                ("종막",         "하드", 1730, 8, 4, 2, 1),
            ],
        )
        from bot.data.part2_raids import GATES, PART2_DIFFICULTIES
        await db.executemany(
            "INSERT OR IGNORE INTO raid_difficulties "
            "(raid_name, difficulty, min_level, total_slots, party_split, gates, sort_order, "
            "clear_gold, min_combat_power, bound_gold, party_mode) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [
                (raid, diff, level, *((8, 4) if raid == "벨가르딘" else (4, None)), GATES, i,
                 gold, power, bound, int(party))
                for raid, rows in PART2_DIFFICULTIES.items()
                for i, (diff, level, power, gold, bound, party) in enumerate(rows)
            ],
        )
        await db.executemany(
            "INSERT OR IGNORE INTO job_classes (name, is_support) VALUES (?, ?)",
            [
                ("워로드", 0), ("버서커", 0), ("디스트로이어", 0), ("홀리나이트", 1),
                ("슬레이어", 0), ("발키리", 1),
                ("배틀마스터", 0), ("인파이터", 0), ("기공사", 0), ("창술사", 0),
                ("스트라이커", 0), ("브레이커", 0),
                ("데빌헌터", 0), ("호크아이", 0), ("스카우터", 0), ("블래스터", 0),
                ("건슬링어", 0), ("트레이서", 0),
                ("블레이드", 0), ("데모닉", 0), ("소울이터", 0), ("리퍼", 0),
                ("아르카나", 0), ("소서리스", 0), ("서머너", 0), ("바드", 1),
                ("도화가", 1), ("기상술사", 0), ("환수사", 0),
                ("가디언나이트", 0),
            ],
        )
        await db.commit()


# ──────────────────────────────────────────────
# 사전 알림(N시간 전) — 스키마(user_preferences / party_pre_notifications)만 있고
# 봇/웹 어디에도 구현이 없던 기능. 유저별 "몇 시간 전"을 저장하고, 알림 루프가
# 참여 중인 파티의 시작 시각이 그 안으로 들어오면 한 번만 DM을 보낸다.
# ──────────────────────────────────────────────

PRE_NOTIFY_HOURS_CHOICES = (0.0, 0.5, 1.0, 2.0, 3.0, 6.0, 12.0, 24.0)


async def get_pre_notify_hours(discord_id: str) -> float:
    """행이 없으면 0(끔) — 스키마 DEFAULT 1.0은 이 기능이 구현되기 전 값이라, 아무도
    설정한 적 없는 유저에게 갑자기 DM이 가지 않도록 '설정한 사람만' 받는다."""
    async with _connect() as db:
        cur = await db.execute(
            "SELECT pre_notify_hours FROM user_preferences WHERE discord_id=?", (discord_id,)
        )
        row = await cur.fetchone()
    return float(row[0]) if row else 0.0


async def set_pre_notify_hours(discord_id: str, hours: float) -> None:
    async with _connect() as db:
        await db.execute(
            "INSERT INTO user_preferences (discord_id, pre_notify_hours) VALUES (?, ?) "
            "ON CONFLICT(discord_id) DO UPDATE SET pre_notify_hours=excluded.pre_notify_hours",
            (discord_id, float(hours)),
        )
        await db.commit()


async def get_due_pre_notifications(now: datetime) -> list[dict]:
    """(파티, 참여자) 쌍 중 사전 알림을 보내야 하는 것들 — 참여자가 N시간 전 알림을 켜뒀고,
    시작까지 남은 시간이 N시간 이내이며, 아직 시작 전이고, 이 파티에 대해 아직 안 보낸 것.
    scheduled_datetime은 KST ISO 문자열이라 시간 비교는 파이썬에서 한다."""
    async with _connect() as db:
        db.row_factory = aiosqlite.Row
        cur = await db.execute(
            "SELECT p.message_id, p.guild_id, p.channel_id, p.raid_name, p.difficulty, "
            "       p.proficiency, p.scheduled_time, p.scheduled_datetime, "
            "       ps.discord_id, up.pre_notify_hours "
            "FROM parties p "
            "JOIN party_slots ps ON ps.party_message_id = p.message_id "
            "JOIN user_preferences up ON up.discord_id = ps.discord_id "
            "LEFT JOIN party_pre_notifications pn "
            "       ON pn.message_id = p.message_id AND pn.discord_id = ps.discord_id "
            "WHERE p.status IN ('recruiting', 'full', 'closed') "
            "  AND p.scheduled_datetime IS NOT NULL "
            "  AND up.pre_notify_hours > 0 "
            "  AND pn.discord_id IS NULL"
        )
        rows = await cur.fetchall()
    due = []
    for r in rows:
        row = dict(r)
        try:
            start = datetime.fromisoformat(row["scheduled_datetime"])
        except (TypeError, ValueError):
            continue
        if start.tzinfo is None:
            start = start.replace(tzinfo=KST)
        remaining = start - now
        if timedelta(0) < remaining <= timedelta(hours=float(row["pre_notify_hours"])):
            row["remaining_minutes"] = int(remaining.total_seconds() // 60)
            due.append(row)
    return due


async def mark_pre_notified(message_id: str, discord_id: str) -> None:
    async with _connect() as db:
        await db.execute(
            "INSERT OR IGNORE INTO party_pre_notifications (message_id, discord_id) VALUES (?, ?)",
            (message_id, discord_id),
        )
        await db.commit()


# ──────────────────────────────────────────────
# 지난 주차 클리어 기록 (웹 레이드 체크 → "지난 주차")
# ──────────────────────────────────────────────

async def get_user_completion_weeks(discord_id: str, limit: int = 12) -> list[str]:
    """이 유저의 클리어 기록이 있는 주차 키(최신순)."""
    async with _connect() as db:
        cur = await db.execute(
            "SELECT DISTINCT week_key FROM raid_completions WHERE discord_id=? "
            "ORDER BY week_key DESC LIMIT ?",
            (discord_id, limit),
        )
        rows = await cur.fetchall()
    return [r[0] for r in rows]


async def get_user_week_completions(discord_id: str, week_key: str) -> list[dict]:
    """주차 하나의 캐릭터별 클리어 목록. 캐릭터 직업은 지금 캐시 기준(과거 주차엔 저장 안 됨)."""
    async with _connect() as db:
        db.row_factory = aiosqlite.Row
        cur = await db.execute(
            "SELECT c.character_name, c.raid_name, c.difficulty, uc.character_class "
            "FROM raid_completions c "
            "LEFT JOIN user_characters uc "
            "       ON uc.discord_id = c.discord_id AND uc.character_name = c.character_name "
            "WHERE c.discord_id=? AND c.week_key=? "
            "ORDER BY c.character_name, c.raid_name, c.difficulty",
            (discord_id, week_key),
        )
        rows = await cur.fetchall()
    by_char: dict[str, dict] = {}
    for r in rows:
        entry = by_char.setdefault(
            r["character_name"],
            {"character_name": r["character_name"], "character_class": r["character_class"], "completions": []},
        )
        entry["completions"].append({"raid_name": r["raid_name"], "difficulty": r["difficulty"]})
    return list(by_char.values())


# ──────────────────────────────────────────────
# 레이드/카테고리/난이도 "수정" — 이전엔 토글·순서·기간만 있고 이름/약칭/아이콘/수치는
# 삭제 후 재등록해야 했다(그러면 구독·레이드 선택·클리어 기록이 고아로 남는다).
# 이름 변경은 그 문자열을 키처럼 들고 있는 테이블 전부를 한 트랜잭션으로 함께 갱신한다.
# ──────────────────────────────────────────────

async def update_raid(name: str, short_name: str, icon: str) -> bool:
    """약칭·아이콘만 바꾼다(이름은 rename_raid). 정렬/카테고리/기간/고정은 그대로."""
    async with _connect() as db:
        cur = await db.execute(
            "UPDATE raids_data SET short_name=?, icon=? WHERE name=?",
            (short_name, icon, name),
        )
        await db.commit()
        return cur.rowcount > 0


_KEEP = object()


async def update_difficulty(
    raid_name: str, difficulty: str, min_level: int, total_slots: int,
    party_split: int | None, gates: int, clear_gold=_KEEP,
    min_combat_power=_KEEP, bound_gold=_KEEP, party_mode=_KEEP,
) -> bool:
    """난이도 수치 변경. parties.total_slots/min_level은 개설 시점 스냅샷이라 여기서
    건드리지 않는다 — 이미 올라간 공대는 자기 값을 유지하고, 개별 공대는
    update_party_difficulty로 따로 바꾼다. clear_gold와 2부 열 3개는 안 넘기면 기존 값을 유지한다
    (골드 칸이 없는 예전 호출부가 값을 지우지 않게)."""
    sets = "min_level=?, total_slots=?, party_split=?, gates=?"
    params: list = [min_level, total_slots, party_split, gates]
    for column, value in (("clear_gold", clear_gold), ("min_combat_power", min_combat_power),
                          ("bound_gold", bound_gold), ("party_mode", party_mode)):
        if value is not _KEEP:
            sets += f", {column}=?"
            params.append(int(value) if column == "party_mode" else value)
    async with _connect() as db:
        cur = await db.execute(
            f"UPDATE raid_difficulties SET {sets} WHERE raid_name=? AND difficulty=?",
            (*params, raid_name, difficulty),
        )
        await db.commit()
        return cur.rowcount > 0


# raid_name을 키(PK 일부)로 갖는 테이블은 UPDATE OR REPLACE — 옛날에 같은 이름으로
# 존재했다 삭제된 레이드의 잔존 행(구독/선택/클리어 기록)과 PK가 충돌하면 IntegrityError
# 대신 새 이름 쪽으로 덮어쓴다. 그 외 테이블은 그냥 UPDATE.
_RAID_NAME_REFS_REPLACE = ("raid_difficulties", "raid_completions", "character_raid_selection", "raid_subscriptions")
_RAID_NAME_REFS_PLAIN = ("parties", "party_history", "notification_logs")


async def rename_raid(old: str, new: str) -> bool:
    """레이드 이름 변경 + 참조 테이블 전부 연쇄 갱신(한 트랜잭션). old가 없으면 False."""
    async with _connect() as db:
        try:
            cur = await db.execute("UPDATE raids_data SET name=? WHERE name=?", (new, old))
            if cur.rowcount == 0:
                await db.rollback()
                return False
            for table in _RAID_NAME_REFS_REPLACE:
                await db.execute(f"UPDATE OR REPLACE {table} SET raid_name=? WHERE raid_name=?", (new, old))
            for table in _RAID_NAME_REFS_PLAIN:
                await db.execute(f"UPDATE {table} SET raid_name=? WHERE raid_name=?", (new, old))
            await db.commit()
        except Exception:
            await db.rollback()
            raise
    return True


async def rename_category(old: str, new: str) -> bool:
    """카테고리 이름 변경 — raids_data.category만 따라간다(카테고리를 참조하는 곳은 그것뿐)."""
    async with _connect() as db:
        try:
            cur = await db.execute("UPDATE raid_categories SET name=? WHERE name=?", (new, old))
            if cur.rowcount == 0:
                await db.rollback()
                return False
            await db.execute("UPDATE raids_data SET category=? WHERE category=?", (new, old))
            await db.commit()
        except Exception:
            await db.rollback()
            raise
    return True


async def rename_difficulty(raid_name: str, old: str, new: str) -> bool:
    """난이도 이름 변경 — (레이드, 난이도) 쌍을 참조하는 테이블을 연쇄 갱신.
    raid_subscriptions의 '전체' 와일드카드 행은 difficulty=old에 안 걸리므로 그대로 남는다."""
    async with _connect() as db:
        try:
            cur = await db.execute(
                "UPDATE OR REPLACE raid_difficulties SET difficulty=? WHERE raid_name=? AND difficulty=?",
                (new, raid_name, old),
            )
            if cur.rowcount == 0:
                await db.rollback()
                return False
            for table in ("raid_completions", "raid_subscriptions"):
                await db.execute(
                    f"UPDATE OR REPLACE {table} SET difficulty=? WHERE raid_name=? AND difficulty=?",
                    (new, raid_name, old),
                )
            for table in ("parties", "party_history", "notification_logs"):
                await db.execute(
                    f"UPDATE {table} SET difficulty=? WHERE raid_name=? AND difficulty=?",
                    (new, raid_name, old),
                )
            await db.commit()
        except Exception:
            await db.rollback()
            raise
    return True


async def count_raid_references(name: str, difficulty: str | None = None) -> dict:
    """이름 변경 확인 창에 보여줄 참조 건수. difficulty를 주면 (레이드, 난이도) 쌍 기준
    (character_raid_selection은 난이도가 없어 레이드 기준 그대로)."""
    async with _connect() as db:
        async def count(table: str, extra: str = "", with_diff: bool = True) -> int:
            sql = f"SELECT COUNT(*) FROM {table} WHERE raid_name=?"
            params: list = [name]
            if difficulty is not None and with_diff:
                sql += " AND difficulty=?"
                params.append(difficulty)
            cur = await db.execute(sql + extra, params)
            return (await cur.fetchone())[0]

        return {
            "parties_live": await count("parties", " AND status IN ('recruiting', 'full', 'closed')"),
            "parties_all": await count("parties"),
            "party_history": await count("party_history"),
            "raid_completions": await count("raid_completions"),
            "raid_subscriptions": await count("raid_subscriptions"),
            "character_raid_selection": await count("character_raid_selection", with_diff=False),
            "notification_logs": await count("notification_logs"),
        }


async def count_raids_in_category(name: str) -> int:
    """카테고리 삭제 가드용 — get_raids_dict는 카테고리와 inner JOIN이라 고아를 못 보니 직접 센다."""
    async with _connect() as db:
        cur = await db.execute("SELECT COUNT(*) FROM raids_data WHERE category=?", (name,))
        return (await cur.fetchone())[0]


# ──────────────────────────────────────────────
# 익스트림 레이드 — 원정대(discord_id) 단위 주 1회.
# 저장은 그대로 raid_completions의 "어느 캐릭터가" 한 줄이고, 원정대 상태는 거기서 파생한다
# (주차별 기록·랭킹·관리자 클리어 편집이 같은 테이블을 그대로 쓸 수 있도록).
# ──────────────────────────────────────────────

_EXTREME_COMPLETION_JOIN = (
    "FROM raid_completions c "
    "JOIN raids_data r ON r.name = c.raid_name "
    "JOIN raid_categories cat ON cat.name = r.category "
)


async def get_expedition_extreme_status(discord_id: str, week_key: str | None = None) -> dict[str, dict]:
    """주차의 익스트림 클리어 상태 — {raid_name: {"difficulty", "character_name"}}. 없으면 빈 dict."""
    week = week_key or get_week_key()
    async with _connect() as db:
        db.row_factory = aiosqlite.Row
        cur = await db.execute(
            "SELECT c.raid_name, c.difficulty, c.character_name "
            + _EXTREME_COMPLETION_JOIN +
            "WHERE c.discord_id=? AND c.week_key=? AND cat.is_extreme=1 "
            "ORDER BY c.completed_at DESC, c.rowid DESC",
            (discord_id, week),
        )
        rows = await cur.fetchall()
    status: dict[str, dict] = {}
    for r in rows:
        status.setdefault(r["raid_name"], {"difficulty": r["difficulty"], "character_name": r["character_name"]})
    return status


async def get_expedition_extreme_completion(discord_id: str, raid_name: str, week_key: str) -> dict | None:
    """특정 익스트림 레이드를 이 원정대가 그 주에 클리어했는지 — 참여 차단 규칙용."""
    return (await get_expedition_extreme_status(discord_id, week_key)).get(raid_name)


async def set_extreme_completion(
    discord_id: str, raid_name: str, difficulty: str, character_name: str, week_key: str | None = None,
) -> None:
    """원정대 단위 체크 — 같은 주 그 레이드의 기존 줄(캐릭터·난이도 무관)을 지우고 한 줄만 남긴다."""
    week = week_key or get_week_key()
    async with _connect() as db:
        await db.execute(
            "DELETE FROM raid_completions WHERE discord_id=? AND raid_name=? AND week_key=?",
            (discord_id, raid_name, week),
        )
        await db.execute(
            "INSERT INTO raid_completions (discord_id, character_name, raid_name, difficulty, week_key) "
            "VALUES (?, ?, ?, ?, ?)",
            (discord_id, character_name, raid_name, difficulty, week),
        )
        await db.commit()


async def clear_extreme_completion(discord_id: str, raid_name: str, week_key: str | None = None) -> int:
    week = week_key or get_week_key()
    async with _connect() as db:
        cur = await db.execute(
            "DELETE FROM raid_completions WHERE discord_id=? AND raid_name=? AND week_key=?",
            (discord_id, raid_name, week),
        )
        await db.commit()
        return cur.rowcount


# ──────────────────────────────────────────────
# 범용 설정 / 로스트아크 공용 데이터 캐시
# ──────────────────────────────────────────────

async def get_setting(key: str) -> str | None:
    async with _connect() as db:
        cur = await db.execute("SELECT value FROM app_settings WHERE key=?", (key,))
        row = await cur.fetchone()
    return row[0] if row else None


async def set_setting(key: str, value: str | None) -> None:
    async with _connect() as db:
        await db.execute(
            "INSERT INTO app_settings (key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, value),
        )
        await db.commit()


async def get_content_snapshot(key: str) -> dict | None:
    """{"payload": ..., "fetched_at": ...} 또는 None. JSON이 깨져 있으면 None."""
    async with _connect() as db:
        cur = await db.execute(
            "SELECT payload_json, fetched_at FROM loa_content_cache WHERE key=?", (key,)
        )
        row = await cur.fetchone()
    if not row:
        return None
    try:
        return {"payload": json.loads(row[0]), "fetched_at": row[1]}
    except (TypeError, ValueError):
        return None


async def set_content_snapshot(key: str, payload, fetched_at: str) -> None:
    async with _connect() as db:
        await db.execute(
            "INSERT INTO loa_content_cache (key, payload_json, fetched_at) VALUES (?, ?, ?) "
            "ON CONFLICT(key) DO UPDATE SET payload_json=excluded.payload_json, fetched_at=excluded.fetched_at",
            (key, json.dumps(payload, ensure_ascii=False), fetched_at),
        )
        await db.commit()


async def get_market_item_ids() -> dict[str, dict]:
    async with _connect() as db:
        db.row_factory = aiosqlite.Row
        cur = await db.execute("SELECT name, item_id, category_code, icon FROM loa_market_items")
        rows = await cur.fetchall()
    return {r["name"]: dict(r) for r in rows}


async def set_market_item_id(name: str, item_id: int, category_code: int | None, icon: str | None) -> None:
    async with _connect() as db:
        await db.execute(
            "INSERT INTO loa_market_items (name, item_id, category_code, icon, resolved_at) "
            "VALUES (?, ?, ?, ?, ?) "
            "ON CONFLICT(name) DO UPDATE SET item_id=excluded.item_id, "
            "category_code=excluded.category_code, icon=excluded.icon, resolved_at=excluded.resolved_at",
            (name, int(item_id), category_code, icon, datetime.now(KST).isoformat()),
        )
        await db.commit()


# ──────────────────────────────────────────────
# 관리자 활동 기록 (bot/services/admin_log.py)
# ──────────────────────────────────────────────

async def insert_admin_action(
    at: str, actor_discord_id: str | None, actor_name: str, source: str, action: str,
    target: str | None, summary: str, detail_json: str | None, undo_json: str | None,
) -> int:
    async with _connect() as db:
        cur = await db.execute(
            "INSERT INTO admin_actions (at, actor_discord_id, actor_name, source, action, target, "
            "summary, detail_json, undo_json) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (at, actor_discord_id, actor_name, source, action, target, summary, detail_json, undo_json),
        )
        await db.commit()
        return cur.lastrowid


async def list_admin_actions(prefixes: tuple[str, ...] | None, limit: int = 100) -> list[dict]:
    """최신순. prefixes가 있으면 action이 그 접두어 중 하나로 시작하는 것만."""
    where = ""
    params: list = []
    if prefixes:
        where = "WHERE " + " OR ".join("substr(action, 1, ?) = ?" for _ in prefixes)
        for p in prefixes:
            params += [len(p), p]
    async with _connect() as db:
        db.row_factory = aiosqlite.Row
        cur = await db.execute(
            f"SELECT * FROM admin_actions {where} ORDER BY id DESC LIMIT ?", (*params, limit)
        )
        return [dict(r) for r in await cur.fetchall()]


async def get_admin_action(action_id: int) -> dict | None:
    async with _connect() as db:
        db.row_factory = aiosqlite.Row
        cur = await db.execute("SELECT * FROM admin_actions WHERE id=?", (action_id,))
        row = await cur.fetchone()
    return dict(row) if row else None


async def set_admin_action_undone(action_id: int, undone_at: str | None) -> bool:
    """undone_at을 채우거나(되돌리기 선점 — 이미 되돌린 건이면 False) 비운다(되돌리기 실패 시 복구)."""
    async with _connect() as db:
        if undone_at is None:
            cur = await db.execute("UPDATE admin_actions SET undone_at=NULL WHERE id=?", (action_id,))
        else:
            cur = await db.execute(
                "UPDATE admin_actions SET undone_at=? WHERE id=? AND undone_at IS NULL", (undone_at, action_id)
            )
        await db.commit()
        return cur.rowcount > 0
