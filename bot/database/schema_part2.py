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

-- 기준 샘플(F2): 개편 전(before)·직후(after) 대표 캐릭터의 아머리 원본과 모양 요약.
-- 원본에는 실제 이름이 들어 있어 서버 밖으로 내보내지 않는다(내보낼 때는 이름을 가린다).
CREATE TABLE IF NOT EXISTS api_samples (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    phase           TEXT NOT NULL,
    sample_key      TEXT NOT NULL,
    character_name  TEXT NOT NULL,
    discord_id      TEXT,
    captured_at     TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    raw_json        TEXT NOT NULL,
    shape_json      TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_api_samples_phase ON api_samples(phase);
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


# ── 기준 샘플(api_samples) ─────────────────────────────────────

SAMPLE_PHASES = ("before", "after")


async def replace_samples(phase: str, rows: list[dict]) -> None:
    """phase의 샘플을 통째로 바꾼다(한 트랜잭션). rows: sample_key, character_name, discord_id,
    raw(dict), shape(dict)."""
    if phase not in SAMPLE_PHASES:
        raise ValueError(phase)
    async with _connect() as db:
        await db.execute("DELETE FROM api_samples WHERE phase=?", (phase,))
        await db.executemany(
            "INSERT INTO api_samples (phase, sample_key, character_name, discord_id, raw_json, shape_json) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            [
                (phase, r["sample_key"], r["character_name"], r.get("discord_id"),
                 json.dumps(r["raw"], ensure_ascii=False), dumps(r["shape"]))
                for r in rows
            ],
        )
        await db.commit()


async def list_samples(phase: str, *, with_raw: bool = False) -> list[dict]:
    cols = "id, phase, sample_key, character_name, discord_id, captured_at, shape_json"
    if with_raw:
        cols += ", raw_json"
    async with _connect() as db:
        cur = await db.execute(f"SELECT {cols} FROM api_samples WHERE phase=? ORDER BY id", (phase,))
        rows = await cur.fetchall()
    keys = [c.strip() for c in cols.split(",")]
    out = []
    for r in rows:
        item = dict(zip(keys, r))
        item["shape"] = json.loads(item.pop("shape_json") or "{}")
        if with_raw:
            item["raw"] = json.loads(item.pop("raw_json") or "null")
        out.append(item)
    return out


async def has_samples(phase: str) -> bool:
    async with _connect() as db:
        cur = await db.execute("SELECT 1 FROM api_samples WHERE phase=? LIMIT 1", (phase,))
        return (await cur.fetchone()) is not None
