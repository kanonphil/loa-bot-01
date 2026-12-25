"""공대 초대 — 자리 보장 시간과 초대 유효 시간을 나누고, 끝난 초대를 이력으로 남긴다.

예전에는 초대 1건 = 자리 1시간 예약이라, 1시간이 지나면 자리와 함께 초대도 사라졌다.
- 자리 보장(hold): 초대한 뒤 1시간. 이 동안만 다른 사람이 그 자리에 못 들어온다.
- 초대 유효: 공대 시작 전까지. 보장이 끝난 뒤에는 빈 자리가 있을 때 먼저 들어온 순서다.

party_invites에는 응답을 기다리는 초대만 있다. 수락·거절·취소·시간 지남으로 끝나면
party_invite_log로 옮긴다(예전에는 지우기만 해서 이력을 볼 수 없었다).
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

HOLD_HOURS = 1
# 일정이 없는 공대의 초대는 시작 시각으로 끝낼 수 없어 하루 뒤 정리한다
NO_SCHEDULE_HOURS = 24
LOG_SHOW_DAYS = 30
LOG_KEEP_DAYS = 90

SCHEMA = """
CREATE TABLE IF NOT EXISTS party_invite_log (
    id                 INTEGER PRIMARY KEY AUTOINCREMENT,
    message_id         TEXT NOT NULL,
    discord_id         TEXT NOT NULL,
    leader_id          TEXT,
    raid_name          TEXT,
    difficulty         TEXT,
    scheduled_time     TEXT,
    scheduled_datetime TEXT,
    character_name     TEXT,
    status             TEXT NOT NULL,
    invited_at         TIMESTAMP,
    ended_at           TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS idx_invite_log_user ON party_invite_log(discord_id, ended_at);
"""

# 지금 자리를 맡아 두고 있는 초대인지 — 이 열이 생기기 전 초대(NULL)는 예전 규칙(보낸 지 1시간) 그대로.
HOLD_UNTIL_SQL = f"COALESCE(hold_until, datetime(invited_at, '+{HOLD_HOURS} hours'))"
HELD_SQL = f"{HOLD_UNTIL_SQL} > datetime('now')"


async def migrate(db) -> None:
    for col, definition in (("hold_until", "TIMESTAMP"), ("hold_released", "INTEGER NOT NULL DEFAULT 0")):
        try:
            await db.execute(f"ALTER TABLE party_invites ADD COLUMN {col} {definition}")
        except Exception:
            pass


def _sql_utc(dt: datetime) -> str:
    """CURRENT_TIMESTAMP와 같은 모양(naive UTC) — 문자열 그대로 비교할 수 있게."""
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def hold_until_for(scheduled_datetime: str | None, now: datetime | None = None) -> str:
    """자리 보장이 끝나는 시각 — 1시간 뒤, 시작이 더 가까우면 시작 시각까지.
    시작이 이미 지난 공대(뒤늦게 부르는 경우)는 그대로 1시간."""
    from bot.database.manager import _parse_db_datetime

    now = now or datetime.now(timezone.utc)
    until = now + timedelta(hours=HOLD_HOURS)
    start = _parse_db_datetime(scheduled_datetime)
    if start is not None and now < start < until:
        until = start
    return _sql_utc(until)


def minutes_left(hold_until: str | None, now: datetime | None = None) -> int:
    from bot.database.manager import _parse_db_datetime

    until = _parse_db_datetime(hold_until)
    if until is None:
        return 0
    return max(0, int((until - (now or datetime.now(timezone.utc))).total_seconds() // 60))


async def log_invite(db, message_id: str, discord_id: str, status: str, character_name: str | None = None) -> None:
    """응답이 끝난 초대를 이력에 옮겨 적는다 — party_invites 행을 지우기 직전, 같은 트랜잭션에서 부른다.
    status: accepted / declined / cancelled / expired. 초대가 없으면 아무것도 적지 않는다."""
    await db.execute(
        "INSERT INTO party_invite_log (message_id, discord_id, leader_id, raid_name, difficulty, "
        " scheduled_time, scheduled_datetime, character_name, status, invited_at) "
        "SELECT i.message_id, i.discord_id, p.leader_id, p.raid_name, p.difficulty, "
        "       p.scheduled_time, p.scheduled_datetime, ?, ?, i.invited_at "
        "FROM party_invites i JOIN parties p ON p.message_id = i.message_id "
        "WHERE i.message_id=? AND i.discord_id=?",
        (character_name, status, message_id, discord_id),
    )
    await db.execute(
        "DELETE FROM party_invite_log WHERE ended_at < datetime('now', ?)", (f"-{LOG_KEEP_DAYS} days",),
    )


async def end_invite(message_id: str, discord_id: str, status: str) -> bool:
    """초대를 끝내고 이력에 남긴다. 초대가 없으면(이미 처리됨) False — 동시에 눌러도 이력은 한 줄만 남는다."""
    from bot.database.manager import _connect

    async with _connect() as db:
        await db.execute("BEGIN IMMEDIATE")
        await log_invite(db, message_id, discord_id, status)
        cur = await db.execute(
            "DELETE FROM party_invites WHERE message_id=? AND discord_id=?", (message_id, discord_id),
        )
        await db.commit()
        return cur.rowcount > 0


async def get_invite_log(discord_id: str, limit: int = 20) -> list[dict]:
    """내가 받은 지난 초대 — 최근 30일, 최신순."""
    import aiosqlite

    import bot.database.manager as m

    async with m._connect() as db:
        db.row_factory = aiosqlite.Row
        cur = await db.execute(
            "SELECT l.message_id, l.raid_name, l.difficulty, l.scheduled_time, l.scheduled_datetime, "
            "       l.character_name, l.status, l.invited_at, l.ended_at, "
            f"      {m._REPRESENTATIVE_CHARACTER_SQL.format(alias='x')} AS leader_name "
            "FROM (SELECT *, leader_id AS leader FROM party_invite_log) l "
            "LEFT JOIN (SELECT DISTINCT leader_id AS discord_id FROM party_invite_log) x ON x.discord_id = l.leader "
            "WHERE l.discord_id=? AND l.ended_at >= datetime('now', ?) "
            "ORDER BY l.ended_at DESC, l.id DESC LIMIT ?",
            (discord_id, f"-{LOG_SHOW_DAYS} days", limit),
        )
        return [dict(r) for r in await cur.fetchall()]


async def get_party_invites(message_id: str) -> list[dict]:
    """이 공대의 응답 대기 초대 전부 — held면 자리를 맡아 두는 중, 아니면 초대만 유효."""
    import aiosqlite

    import bot.database.manager as m

    async with m._connect() as db:
        db.row_factory = aiosqlite.Row
        cur = await db.execute(
            f"SELECT i.discord_id, i.slot_number, i.invited_at, {HOLD_UNTIL_SQL} AS hold_until, "
            f"       ({HELD_SQL}) AS held, {m._REPRESENTATIVE_CHARACTER_SQL.format(alias='i')} AS name "
            "FROM party_invites i WHERE i.message_id=? ORDER BY i.slot_number, i.invited_at",
            (message_id,),
        )
        rows = [dict(r) for r in await cur.fetchall()]
    for r in rows:
        r["held"] = bool(r["held"])
        r["hold_minutes"] = minutes_left(r["hold_until"]) if r["held"] else 0
    return rows


async def get_invited_ids(message_id: str) -> set[str]:
    """응답 대기 중인 사람 전부(자리 보장이 끝난 초대 포함) — 같은 사람을 또 초대하지 않게."""
    return {i["discord_id"] for i in await get_party_invites(message_id)}


async def hold_again(message_id: str, discord_id: str) -> int | None:
    """자리를 다시 1시간 맡는다. 원래 자리가 비어 있으면 그 자리, 아니면 첫 빈 자리.
    반환: 맡은 자리 번호, 빈 자리나 초대가 없으면 None."""
    from bot.database.manager import _connect

    async with _connect() as db:
        await db.execute("BEGIN IMMEDIATE")
        cur = await db.execute(
            "SELECT i.slot_number, p.total_slots, p.scheduled_datetime FROM party_invites i "
            "JOIN parties p ON p.message_id=i.message_id WHERE i.message_id=? AND i.discord_id=?",
            (message_id, discord_id),
        )
        row = await cur.fetchone()
        if not row:
            return None
        own, total, scheduled = row
        blocked = await blocked_slots(db, message_id, discord_id)
        free = [n for n in [own, *range(1, total + 1)] if 1 <= n <= total and n not in blocked]
        if not free:
            return None
        await db.execute(
            "UPDATE party_invites SET slot_number=?, hold_until=?, hold_released=0 WHERE message_id=? AND discord_id=?",
            (free[0], hold_until_for(scheduled), message_id, discord_id),
        )
        await db.commit()
        return free[0]


async def blocked_slots(db, message_id: str, discord_id: str | None = None) -> set[int]:
    """들어갈 수 없는 자리 — 이미 찬 자리 + 다른 사람에게 맡아 둔 자리."""
    cur = await db.execute("SELECT slot_number FROM party_slots WHERE party_message_id=?", (message_id,))
    taken = {r[0] for r in await cur.fetchall()}
    cur = await db.execute(
        f"SELECT slot_number FROM party_invites WHERE message_id=? AND {HELD_SQL} AND discord_id IS NOT ?",
        (message_id, discord_id),
    )
    return taken | {r[0] for r in await cur.fetchall()}


async def get_newly_released() -> list[str]:
    """자리 보장이 방금 끝난 공대들 — 모집 글의 "예약됨" 표시를 풀어야 한다. 한 번 돌려준 초대는 다시 안 나온다."""
    from bot.database.manager import _connect

    async with _connect() as db:
        await db.execute("BEGIN IMMEDIATE")
        cur = await db.execute(
            f"SELECT DISTINCT message_id FROM party_invites WHERE hold_released=0 AND NOT ({HELD_SQL})"
        )
        ids = [r[0] for r in await cur.fetchall()]
        await db.execute(f"UPDATE party_invites SET hold_released=1 WHERE hold_released=0 AND NOT ({HELD_SQL})")
        await db.commit()
    return ids


async def get_expired_invites(now: datetime | None = None) -> list[dict]:
    """유효 기간이 끝난 초대 — 공대가 시작했거나(자리 보장이 더 길면 그때까지), 공대가 끝났거나 없어진 것.
    일정이 없는 공대는 초대한 지 하루."""
    import aiosqlite

    from bot.database.manager import ENDED_STATUSES, _connect, _parse_db_datetime

    now = now or datetime.now(timezone.utc)
    async with _connect() as db:
        db.row_factory = aiosqlite.Row
        cur = await db.execute(
            "SELECT i.message_id, i.discord_id, i.slot_number, i.dm_channel_id, i.dm_message_id, i.invited_at, "
            f"      {HOLD_UNTIL_SQL} AS hold_until, p.status, p.scheduled_datetime "
            "FROM party_invites i LEFT JOIN parties p ON p.message_id = i.message_id"
        )
        rows = [dict(r) for r in await cur.fetchall()]

    def is_over(r: dict) -> bool:
        if r["status"] is None or r["status"] in ENDED_STATUSES:
            return True
        start = _parse_db_datetime(r["scheduled_datetime"])
        if start is None:
            sent = _parse_db_datetime(r["invited_at"])
            return sent is None or now >= sent + timedelta(hours=NO_SCHEDULE_HOURS)
        hold = _parse_db_datetime(r["hold_until"])
        return now >= (max(start, hold) if hold else start)

    return [r for r in rows if is_over(r)]
