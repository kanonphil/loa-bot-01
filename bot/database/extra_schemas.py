"""bot/database/schema_*.py 모듈을 찾아 순서대로 적용한다.

각 모듈은 다음을 가질 수 있다.
- SCHEMA: str — CREATE TABLE IF NOT EXISTS ... 처럼 여러 번 실행해도 안전한 SQL(executescript).
- async def migrate(db) -> None — 기존 테이블에 열 추가처럼 SQL만으로 멱등하게 못 하는 것.

새 기능은 manager.py의 거대한 SCHEMA를 고치지 말고 schema_<기능>.py 파일 하나를 추가한다.
"""
from __future__ import annotations

import importlib
import pkgutil

import bot.database as _pkg


def _modules():
    names = sorted(
        m.name for m in pkgutil.iter_modules(_pkg.__path__) if m.name.startswith("schema_")
    )
    return [importlib.import_module(f"bot.database.{n}") for n in names]


async def apply_all(db) -> None:
    for mod in _modules():
        sql = getattr(mod, "SCHEMA", None)
        if sql:
            await db.executescript(sql)
        migrate = getattr(mod, "migrate", None)
        if migrate:
            await migrate(db)
