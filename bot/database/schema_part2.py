"""2부 개편 대비 저장소 — 응답 모양 변화·파싱 실패 기록(schema_alerts)과 개편 스위치.

schema_alerts는 "차이의 종류"(signature)를 키로 한 번만 쌓는다. 같은 차이가 길드원 캐릭터
전부에서 나와도 한 행의 count만 늘어난다. notified_at이 NULL인 행이 관리자 DM 대기분이다.
"""
from __future__ import annotations

import json

from bot.database.manager import _connect

SCHEMA = """
CREATE TABLE IF NOT EXISTS schema_alerts (
    signature    TEXT PRIMARY KEY,
    kind         TEXT NOT NULL,
    detail       TEXT,
    example      TEXT,
    count        INTEGER NOT NULL DEFAULT 1,
    first_seen   TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    last_seen    TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    notified_at  TIMESTAMP
);
"""

PART2_MODE_KEY = "part2_mode"


async def record_schema_alert(kind: str, signature: str, detail: str = "", example: str = "") -> bool:
    """처음 보는 signature면 새 행을 만들고 True, 이미 있으면 count만 올리고 False."""
    async with _connect() as db:
        cur = await db.execute(
            "UPDATE schema_alerts SET count=count+1, last_seen=CURRENT_TIMESTAMP WHERE signature=?",
            (signature,),
        )
        if cur.rowcount:
            await db.commit()
            return False
        await db.execute(
            "INSERT INTO schema_alerts (signature, kind, detail, example) VALUES (?, ?, ?, ?)",
            (signature, kind, detail[:500], example[:200]),
        )
        await db.commit()
        return True


async def list_schema_alerts(limit: int = 100) -> list[dict]:
    async with _connect() as db:
        cur = await db.execute(
            "SELECT signature, kind, detail, example, count, first_seen, last_seen, notified_at "
            "FROM schema_alerts ORDER BY last_seen DESC LIMIT ?",
            (limit,),
        )
        rows = await cur.fetchall()
    keys = ("signature", "kind", "detail", "example", "count", "first_seen", "last_seen", "notified_at")
    return [dict(zip(keys, r)) for r in rows]


async def pending_schema_alerts() -> list[dict]:
    return [a for a in await list_schema_alerts(500) if not a["notified_at"]]


async def mark_schema_alerts_notified(signatures: list[str]) -> None:
    if not signatures:
        return
    async with _connect() as db:
        await db.executemany(
            "UPDATE schema_alerts SET notified_at=CURRENT_TIMESTAMP WHERE signature=?",
            [(s,) for s in signatures],
        )
        await db.commit()


async def get_part2_mode() -> bool:
    import bot.database.manager as m

    return (await m.get_setting(PART2_MODE_KEY)) == "on"


async def set_part2_mode(on: bool) -> None:
    import bot.database.manager as m

    await m.set_setting(PART2_MODE_KEY, "on" if on else "off")


def dumps(value) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True)
