"""2부 레이드 데이터 — 난이도 열 3개 추가 + 운영 데이터 1회 이관.

raid_difficulties에 더하는 열
- min_combat_power: 입장에 필요한 최소 전투력. NULL이면 조건 없음.
- bound_gold: 파티 모드로 깼을 때 골드 합계 중 캐릭터 귀속분. NULL이면 모름(0으로 센다).
- party_mode: 0이면 동료 모드 전용 — 공대를 열 수 없고 숙제 체크만 된다.

이관은 app_settings의 FLAG_KEY가 없을 때 한 번만, 한 트랜잭션으로 돈다. 도중에 실패하면 전부 되돌리고
예외를 올려 봇이 뜨지 않게 한다 — 배포 스크립트가 헬스체크 실패로 보고 이전 버전으로 돌아간다.
관리자가 손으로 바꾼 값은 덮어쓰지 않고 건너뛴 뒤, 로그와 관리자 활동 기록에 남긴다.
바뀌는 테이블은 같은 트랜잭션에서 part2_backup_* 로 복사해 둔다. 되돌리기: scripts/part2_rollback.py
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

from bot.data.part2_raids import DEACTIVATE, GATES, OLD_LEVELS, PART2_DIFFICULTIES, PREFERENCE_MAP

KST = timezone(timedelta(hours=9))
FLAG_KEY = "part2_raid_migration"
BACKUP_PREFIX = "part2_backup_"
BACKUP_TABLES = ("raids_data", "raid_difficulties", "raid_subscriptions", "raid_difficulty_prefs", "job_classes")

_NEW_COLUMNS = (
    ("min_combat_power", "INTEGER"),
    ("bound_gold", "INTEGER"),
    ("party_mode", "INTEGER NOT NULL DEFAULT 1"),
)


async def _rows(db, sql: str, params=()) -> list[tuple]:
    cur = await db.execute(sql, params)
    return [tuple(r) for r in await cur.fetchall()]


async def _add_columns(db) -> None:
    have = {r[1] for r in await _rows(db, "PRAGMA table_info(raid_difficulties)")}
    for col, definition in _NEW_COLUMNS:
        if col not in have:
            await db.execute(f"ALTER TABLE raid_difficulties ADD COLUMN {col} {definition}")


async def migrate(db) -> None:
    await _add_columns(db)
    await db.commit()
    if await _rows(db, "SELECT 1 FROM app_settings WHERE key=?", (FLAG_KEY,)):
        return
    fresh = not await _rows(db, "SELECT 1 FROM raid_categories LIMIT 1")
    await db.execute("BEGIN IMMEDIATE")
    try:
        report = {"done": [], "skipped": []}
        if fresh:  # 새 설치 — seed_game_data가 처음부터 2부 값으로 채운다
            report["done"].append("새 설치라 옮길 데이터가 없습니다.")
        else:
            await _backup(db)
            await _migrate_raids(db, report)
        report["at"] = datetime.now(KST).replace(microsecond=0).isoformat()
        await db.execute(
            "INSERT INTO app_settings (key, value) VALUES (?, ?)",
            (FLAG_KEY, json.dumps(report, ensure_ascii=False)),
        )
        if not fresh:
            await _log_action(db, report)
        await db.commit()
    except BaseException:
        await db.rollback()
        raise
    if not fresh:
        for line in report["done"]:
            print(f"[2부 이관] {line}")
        for line in report["skipped"]:
            print(f"[2부 이관] 건너뜀: {line}")


async def _backup(db) -> None:
    for table in BACKUP_TABLES:
        await db.execute(f"DROP TABLE IF EXISTS {BACKUP_PREFIX}{table}")
        # rowid도 옮긴다 — 레이드 정렬의 마지막 기준이 rowid다
        await db.execute(f"CREATE TABLE {BACKUP_PREFIX}{table} AS SELECT rowid AS _rowid, * FROM {table}")


async def _find_raid(db, target: str, short: str) -> str | None:
    """운영 DB의 실제 레이드 이름. 익스트림 카테고리는 뺀다. 이름이 다르면 포함 관계로 하나만 있을 때 인정한다."""
    names = [r[0] for r in await _rows(
        db,
        "SELECT r.name FROM raids_data r LEFT JOIN raid_categories c ON c.name=r.category "
        "WHERE COALESCE(c.is_extreme, 0)=0",
    )]
    if target in names:
        return target
    near = [n for n in names if short in n and "익스트림" not in n]
    return near[0] if len(near) == 1 else None


async def _migrate_raids(db, report: dict) -> None:
    done, skipped = report["done"], report["skipped"]
    for target, rows in PART2_DIFFICULTIES.items():
        name = await _find_raid(db, target, "지평" if target == "지평의 성당" else target)
        if name is None:
            skipped.append(f"{target}: 레이드를 찾지 못했습니다.")
            continue
        had_master = bool(await _rows(
            db, "SELECT 1 FROM raid_difficulties WHERE raid_name=? AND difficulty='마스터'", (name,)))
        await _migrate_difficulties(db, name, target, rows, report)
        if had_master:
            # 이미 새 난이도 체계 — "하드"가 새 하드인지 옛 하드인지 알 수 없어 저장된 선택은 그대로 둔다
            skipped.append(f"{name}: '마스터'가 이미 있어 구독·선호 난이도의 이름은 바꾸지 않았습니다.")
        else:
            await _migrate_preferences(db, name, PREFERENCE_MAP[target], report)

    for target in DEACTIVATE:
        name = await _find_raid(db, target, "4막" if "4막" in target else target)
        if name is None:
            skipped.append(f"{target}: 레이드를 찾지 못했습니다.")
            continue
        cur = await db.execute("UPDATE raids_data SET is_active=0 WHERE name=? AND is_active=1", (name,))
        if cur.rowcount:
            done.append(f"{name}: 비활성으로 바꿈(기록은 남김)")

    cur = await db.execute("INSERT OR IGNORE INTO job_classes (name, is_support) VALUES ('트레이서', 0)")
    if cur.rowcount > 0:
        done.append("직업 트레이서(딜러) 추가")

    live = await _rows(
        db, "SELECT raid_name, difficulty FROM parties WHERE status IN ('recruiting','full','closed')")
    if live:
        skipped.append(f"진행 중인 공대 {len(live)}개는 열 때의 난이도 이름 그대로 두었습니다.")


async def _migrate_difficulties(db, name: str, target: str, rows, report: dict) -> None:
    done, skipped = report["done"], report["skipped"]
    old_levels = OLD_LEVELS[target]

    # 지평: 1/2/3단계 행의 이름부터 바꾼다(정원·분할 값을 그대로 이어받는다)
    old_level_of: dict[str, int] = {}
    existing = {r[0] for r in await _rows(db, "SELECT difficulty FROM raid_difficulties WHERE raid_name=?", (name,))}
    for old, new in PREFERENCE_MAP[target].items() if target == "지평의 성당" else ():
        old_level_of[new] = old_levels[old]
        if old not in existing:
            continue
        if new in existing:
            skipped.append(f"{name} {old}: '{new}'이(가) 이미 있어 그대로 두었습니다.")
            continue
        await db.execute(
            "UPDATE raid_difficulties SET difficulty=? WHERE raid_name=? AND difficulty=?", (new, name, old))
        done.append(f"{name}: {old} → {new}")
    if target != "지평의 성당":
        old_level_of = dict(old_levels)

    current = {
        r[0]: r[1:] for r in await _rows(
            db,
            "SELECT difficulty, min_level, total_slots, party_split, gates, clear_gold, min_combat_power, bound_gold "
            "FROM raid_difficulties WHERE raid_name=? ORDER BY sort_order", (name,))
    }
    slots, split = next(((r[1], r[2]) for r in current.values()), (8, 4) if target == "벨가르딘" else (4, None))

    for diff, level, power, gold, bound, party in rows:
        if diff not in current:
            await db.execute(
                "INSERT INTO raid_difficulties (raid_name, difficulty, min_level, total_slots, party_split, gates, "
                "sort_order, clear_gold, min_combat_power, bound_gold, party_mode) VALUES (?,?,?,?,?,?,0,?,?,?,?)",
                (name, diff, level, slots, split, GATES, gold, power, bound, int(party)),
            )
            done.append(f"{name} {diff}: 추가(전투력 {power}, 레벨 {level}, 골드 {gold:,})")
            continue
        cur_level, _, _, cur_gates, cur_gold, cur_power, cur_bound = current[diff]
        values: dict = {"party_mode": int(party)}
        if cur_level == level or cur_level == old_level_of.get(diff):
            values["min_level"] = level
        else:
            skipped.append(f"{name} {diff}: 입장 레벨 {cur_level}은 손으로 바꾼 값이라 {level}로 바꾸지 않았습니다.")
        for col, now, new in (("clear_gold", cur_gold, gold), ("min_combat_power", cur_power, power),
                              ("bound_gold", cur_bound, bound)):
            if now is None or now == new:
                values[col] = new
            else:
                skipped.append(f"{name} {diff}: {col} {now}은 손으로 넣은 값이라 {new}로 바꾸지 않았습니다.")
        values["gates"] = GATES
        await db.execute(
            f"UPDATE raid_difficulties SET {', '.join(f'{c}=?' for c in values)} WHERE raid_name=? AND difficulty=?",
            (*values.values(), name, diff),
        )
        done.append(f"{name} {diff}: 레벨 {cur_level} → {values.get('min_level', cur_level)}, "
                    f"관문 {cur_gates} → {GATES}, 골드 {values.get('clear_gold', cur_gold)}")

    # 순서: 노말 → 하드 → 마스터 → 나이트메어, 표에 없는 난이도는 뒤에
    order = [r[0] for r in rows]
    extra = [d for d in current if d not in order]
    for d in extra:
        skipped.append(f"{name} {d}: 2부 표에 없는 난이도라 그대로 두었습니다.")
    await db.executemany(
        "UPDATE raid_difficulties SET sort_order=? WHERE raid_name=? AND difficulty=?",
        [(i, name, d) for i, d in enumerate(order + extra)],
    )


async def _migrate_preferences(db, name: str, mapping: dict[str, str], report: dict) -> None:
    """옛 이름을 한꺼번에 바꾼다(노말→하드, 하드→마스터가 연쇄로 겹치지 않게 지우고 다시 넣는다)."""
    marks = ",".join("?" * len(mapping))
    for table, label, cols in (
        ("raid_subscriptions", "구독", "discord_id, raid_name, difficulty, created_at"),
        ("raid_difficulty_prefs", "선호 난이도", "discord_id, character_name, raid_name, difficulty, updated_at"),
    ):
        names = [c.strip() for c in cols.split(",")]
        at = names.index("difficulty")
        rows = await _rows(
            db, f"SELECT {cols} FROM {table} WHERE raid_name=? AND difficulty IN ({marks})", (name, *mapping))
        if not rows:
            continue
        await db.execute(f"DELETE FROM {table} WHERE raid_name=? AND difficulty IN ({marks})", (name, *mapping))
        await db.executemany(
            f"INSERT OR IGNORE INTO {table} ({cols}) VALUES ({','.join('?' * len(names))})",
            [(*r[:at], mapping[r[at]], *r[at + 1:]) for r in rows],
        )
        report["done"].append(f"{name}: {label} {len(rows)}건의 난이도 이름을 옮김")


async def _log_action(db, report: dict) -> None:
    """관리 › 작업 기록에 한 줄. 되돌리기 버튼은 없다(scripts/part2_rollback.py로 되돌린다)."""
    await db.execute(
        "INSERT INTO admin_actions (at, actor_name, source, action, target, summary, detail_json) "
        "VALUES (?, '자동 이관', 'api', 'raid.part2_migrate', '2부', ?, ?)",
        (report["at"], f"2부 레이드 데이터 이관 · 변경 {len(report['done'])}건, 건너뜀 {len(report['skipped'])}건",
         json.dumps(report, ensure_ascii=False)),
    )
