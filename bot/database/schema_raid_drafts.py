"""F4 공지 → 레이드 초안 저장소.

초안은 자동으로 레이드가 되지 않는다. 관리자가 승인(applied)하거나 무시(dismissed)할 때까지 pending.
UNIQUE(notice_link, raid_name, kind) — 같은 공지·같은 레이드·같은 종류는 한 번만 만든다. 무시한 초안도
행이 남아 있어서 같은 공지를 다시 읽어도 다시 뜨지 않는다.
"""
from __future__ import annotations

import json

from bot.database.manager import _connect

SCHEMA = """
CREATE TABLE IF NOT EXISTS raid_drafts (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    notice_link   TEXT NOT NULL,
    notice_title  TEXT,
    kind          TEXT NOT NULL,
    raid_name     TEXT NOT NULL,
    payload_json  TEXT NOT NULL,
    evidence_json TEXT NOT NULL DEFAULT '{}',
    status        TEXT NOT NULL DEFAULT 'pending',
    created_at    TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    decided_by    TEXT,
    decided_at    TIMESTAMP,
    UNIQUE (notice_link, raid_name, kind)
);
CREATE INDEX IF NOT EXISTS idx_raid_drafts_status ON raid_drafts(status);
"""

_COLS = (
    "id", "notice_link", "notice_title", "kind", "raid_name", "payload_json", "evidence_json",
    "status", "created_at", "decided_by", "decided_at",
)


def _row(r) -> dict:
    d = dict(zip(_COLS, r))
    d["payload"] = json.loads(d.pop("payload_json") or "{}")
    d["evidence"] = json.loads(d.pop("evidence_json") or "{}")
    return d


async def insert_draft(
    notice_link: str, notice_title: str, kind: str, raid_name: str, payload: dict, evidence: dict,
) -> int | None:
    """새로 만들었으면 id, 같은 (공지, 레이드, 종류)가 이미 있으면(무시한 것 포함) None."""
    async with _connect() as db:
        cur = await db.execute(
            "INSERT OR IGNORE INTO raid_drafts "
            "(notice_link, notice_title, kind, raid_name, payload_json, evidence_json) VALUES (?, ?, ?, ?, ?, ?)",
            (
                notice_link, notice_title, kind, raid_name,
                json.dumps(payload, ensure_ascii=False), json.dumps(evidence, ensure_ascii=False),
            ),
        )
        await db.commit()
        return cur.lastrowid if cur.rowcount else None


async def list_drafts(status: str = "pending", limit: int = 50) -> list[dict]:
    async with _connect() as db:
        cur = await db.execute(
            f"SELECT {', '.join(_COLS)} FROM raid_drafts WHERE status=? ORDER BY id DESC LIMIT ?",
            (status, limit),
        )
        rows = await cur.fetchall()
    return [_row(r) for r in rows]


async def get_draft(draft_id: int) -> dict | None:
    async with _connect() as db:
        cur = await db.execute(f"SELECT {', '.join(_COLS)} FROM raid_drafts WHERE id=?", (draft_id,))
        r = await cur.fetchone()
    return _row(r) if r else None


async def claim_draft(draft_id: int, status: str, decided_by: str) -> bool:
    """pending → status 선점(두 번 눌러도 한 번만 처리). 이미 처리됐으면 False."""
    async with _connect() as db:
        cur = await db.execute(
            "UPDATE raid_drafts SET status=?, decided_by=?, decided_at=CURRENT_TIMESTAMP "
            "WHERE id=? AND status='pending'",
            (status, decided_by, draft_id),
        )
        await db.commit()
        return cur.rowcount > 0


async def release_draft(draft_id: int) -> None:
    """승인 도중 실패하면 다시 대기로."""
    async with _connect() as db:
        await db.execute(
            "UPDATE raid_drafts SET status='pending', decided_by=NULL, decided_at=NULL WHERE id=?",
            (draft_id,),
        )
        await db.commit()
