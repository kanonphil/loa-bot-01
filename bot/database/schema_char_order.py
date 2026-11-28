"""원정대 캐릭터 순서 + 골드 캐릭터(2부: 골드 받는 캐릭터 원정대당 6개).

user_characters에 두 칸을 더한다.
- sort_order: 원정대 안의 순서(0부터). NULL은 맨 뒤, 그 사이는 added_at 순 — 순서를 저장한 뒤
  새로 추가한 캐릭터가 여기에 해당한다.
- is_gold: 골드 캐릭터 표시. 원정대에 하나도 없으면 예전처럼 모든 캐릭터의 골드를 센다.

char_order_saved: 사용자가 순서를 직접 저장한 적이 있는 원정대. 대표 캐릭터는 저장한 적이
있을 때만 "맨 위 캐릭터"가 되고, 없으면 예전 규칙(인증 캐릭터 → 처음 추가한 캐릭터) 그대로다.
배포 직후 랭킹·사용자 목록의 대표 캐릭터가 바뀌지 않게 하려는 것.
"""
from __future__ import annotations

from bot.database.manager import _connect

GOLD_LIMIT = 6

SCHEMA = """
CREATE TABLE IF NOT EXISTS char_order_saved (
    discord_id TEXT PRIMARY KEY,
    saved_at   TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);
"""

# 원정대 목록 공통 정렬 — 저장한 순서, 순서 없는 캐릭터는 뒤에서 추가한 순.
ORDER_SQL = "(sort_order IS NULL), sort_order, added_at"


async def migrate(db) -> None:
    for col, definition in (("sort_order", "INTEGER"), ("is_gold", "INTEGER NOT NULL DEFAULT 0")):
        try:
            await db.execute(f"ALTER TABLE user_characters ADD COLUMN {col} {definition}")
        except Exception:
            pass
    await _backfill_sort_order(db)


async def _backfill_sort_order(db) -> None:
    """순서가 하나도 없는 원정대에 지금 화면 순서(ORDER BY added_at — 원정대·숙제표가 쓰던 정렬)를
    그대로 적어 둔다. 같은 시각에 한꺼번에 추가된 캐릭터도 지금 나오는 순서 그대로 굳힌다.
    한 번 채워진 원정대는 다시 건드리지 않으므로 여러 번 돌아도 안전하다."""
    cur = await db.execute(
        "SELECT discord_id FROM user_characters GROUP BY discord_id HAVING COUNT(sort_order) = 0"
    )
    targets = [r[0] for r in await cur.fetchall()]
    for discord_id in targets:
        cur = await db.execute(
            "SELECT character_name FROM user_characters WHERE discord_id=? ORDER BY added_at",
            (discord_id,),
        )
        names = [r[0] for r in await cur.fetchall()]
        await db.executemany(
            "UPDATE user_characters SET sort_order=? WHERE discord_id=? AND character_name=?",
            [(i, discord_id, n) for i, n in enumerate(names)],
        )


async def get_order_state(discord_id: str) -> dict:
    """원정대 화면의 '순서·골드 캐릭터 정하기'에 필요한 것.
    {saved, representative, gold_count, characters: [{character_name, is_gold}] (저장 순서)}"""
    import bot.database.manager as m

    async with _connect() as db:
        cur = await db.execute(
            f"SELECT character_name, is_gold FROM user_characters WHERE discord_id=? ORDER BY {ORDER_SQL}",
            (discord_id,),
        )
        rows = await cur.fetchall()
        cur = await db.execute("SELECT 1 FROM char_order_saved WHERE discord_id=?", (discord_id,))
        saved = await cur.fetchone() is not None
        cur = await db.execute(
            f"SELECT {m._REPRESENTATIVE_CHARACTER_SQL.format(alias='x')} FROM (SELECT ? AS discord_id) x",
            (discord_id,),
        )
        rep = await cur.fetchone()
    characters = [{"character_name": r[0], "is_gold": bool(r[1])} for r in rows]
    return {
        "saved": saved,
        "representative": rep[0] if rep else None,
        "gold_count": sum(1 for c in characters if c["is_gold"]),
        "gold_limit": GOLD_LIMIT,
        "characters": characters,
    }


async def is_order_saved(discord_id: str) -> bool:
    """원정대 화면에서 순서를 한 번이라도 저장했는지 — 저장했으면 공대 참여 캐릭터 목록도 이 순서를 따른다."""
    async with _connect() as db:
        cur = await db.execute("SELECT 1 FROM char_order_saved WHERE discord_id=?", (discord_id,))
        return await cur.fetchone() is not None


async def save_order(discord_id: str, order: list[str], gold: list[str]) -> dict:
    """원정대 전체 순서와 골드 캐릭터를 한 번에 저장한다. 요청 목록이 지금 원정대 캐릭터와
    정확히 같아야 한다(빠지거나 남의 캐릭터가 섞이면 거절) — 화면을 연 사이 캐릭터가 바뀐 경우도 막는다."""
    if len(order) != len(set(order)):
        return {"success": False, "reason": "같은 캐릭터가 두 번 들어 있습니다."}
    gold_set = set(gold)
    if len(gold_set) > GOLD_LIMIT:
        return {"success": False, "reason": f"골드 캐릭터는 {GOLD_LIMIT}개까지 정할 수 있습니다."}
    if not gold_set <= set(order):
        return {"success": False, "reason": "골드 캐릭터는 원정대 캐릭터 중에서 골라야 합니다."}
    async with _connect() as db:
        cur = await db.execute("SELECT character_name FROM user_characters WHERE discord_id=?", (discord_id,))
        mine = {r[0] for r in await cur.fetchall()}
        if not mine:
            return {"success": False, "reason": "등록된 캐릭터가 없습니다."}
        if set(order) != mine:
            return {
                "success": False,
                "reason": "원정대 캐릭터가 바뀌었습니다. 새로고침한 뒤 다시 정해 주세요.",
            }
        await db.executemany(
            "UPDATE user_characters SET sort_order=?, is_gold=? WHERE discord_id=? AND character_name=?",
            [(i, 1 if n in gold_set else 0, discord_id, n) for i, n in enumerate(order)],
        )
        await db.execute(
            "INSERT INTO char_order_saved (discord_id) VALUES (?) "
            "ON CONFLICT(discord_id) DO UPDATE SET saved_at=CURRENT_TIMESTAMP",
            (discord_id,),
        )
        await db.commit()
    return {"success": True, "representative": order[0], "gold_count": len(gold_set)}
