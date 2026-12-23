"""2부 레이드 데이터 이관 — 운영 DB의 2026-12-23 값(레이드·난이도·구독)을 그대로 넣은 임시 DB로 검증."""
import os

os.environ.setdefault("DISCORD_TOKEN", "test-token")
os.environ.setdefault("ADMIN_API_KEY", "test-admin-key")
os.environ.setdefault("WEBAPP_API_KEY", "test-webapp-key")

import asyncio
import json
import sqlite3

import pytest

import bot.data.raids as raids_module
import bot.database.manager as db
from bot.database import schema_part2_raids as mig
from scripts.part2_rollback import rollback

run = asyncio.run

OLD_DIFFS = [
    ("아르모체(4막)", "노말", 1700, 8, 4), ("아르모체(4막)", "하드", 1720, 8, 4),
    ("종막", "노말", 1710, 8, 4), ("종막", "하드", 1730, 8, 4),
    ("세르카", "노말", 1700, 4, None), ("세르카", "하드", 1730, 4, None), ("세르카", "나이트메어", 1740, 4, None),
    ("벨가르딘", "노말", 1750, 8, 4), ("벨가르딘", "하드", 1770, 8, 4), ("벨가르딘", "나이트메어", 1780, 8, 4),
    ("지평의 성당", "1단계", 1700, 4, None), ("지평의 성당", "2단계", 1720, 4, None), ("지평의 성당", "3단계", 1750, 4, None),
]
OLD_SUBS = [
    ("벨가르딘", "노말"), ("벨가르딘", "하드"), ("세르카", "하드"), ("아르모체(4막)", "하드"), ("종막", "하드"),
    ("지평의 성당", "1단계"), ("지평의 성당", "2단계"), ("지평의 성당", "3단계"),
]


def rows(path, sql, *params):
    con = sqlite3.connect(path)
    try:
        return con.execute(sql, params).fetchall()
    finally:
        con.close()


def execute(path, sql, *params):
    con = sqlite3.connect(path)
    con.execute(sql, params)
    con.commit()
    con.close()


@pytest.fixture()
def prod(tmp_path, monkeypatch):
    """이관 직전의 운영 DB — 새 열도 이관 표시도 없는 상태."""
    path = str(tmp_path / "prod.db")
    monkeypatch.setattr(db, "DB_PATH", path)
    run(db.init_db())
    con = sqlite3.connect(path)
    con.execute("DELETE FROM app_settings")
    con.execute("DELETE FROM job_classes WHERE name='트레이서'")
    con.execute("DELETE FROM raids_data")
    for col in ("min_combat_power", "bound_gold", "party_mode"):
        con.execute(f"ALTER TABLE raid_difficulties DROP COLUMN {col}")
    con.execute("DELETE FROM raid_difficulties")
    con.execute("INSERT INTO raid_categories (name, sort_order, is_extreme) VALUES ('익스트림', 3, 1)")
    con.executemany(
        "INSERT INTO raids_data (name, short_name, icon, category, is_active, sort_order) VALUES (?,?,'x',?,?,?)",
        [("아르모체(4막)", "4막", "카제로스", 1, 0), ("종막", "종막", "카제로스", 1, 1), ("세르카", "세르카", "그림자", 1, 0),
         ("벨가르딘", "벨가르딘", "그림자", 1, 1), ("지평의 성당", "지평", "어비스", 1, 0),
         ("익스트림 종막", "익종", "익스트림", 0, 0), ("익스트림 세르카", "익세", "익스트림", 0, 1)])
    con.executemany(
        "INSERT INTO raid_difficulties (raid_name, difficulty, min_level, total_slots, party_split, gates, sort_order) "
        "VALUES (?,?,?,?,?,2,0)", OLD_DIFFS)
    con.executemany(
        "INSERT INTO raid_subscriptions (discord_id, raid_name, difficulty, created_at) VALUES ('1',?,?,'2026-11-01')", OLD_SUBS)
    con.execute("INSERT INTO raid_subscriptions (discord_id, raid_name, difficulty) VALUES ('2','세르카','전체')")
    con.executemany(
        "INSERT INTO raid_difficulty_prefs (discord_id, character_name, raid_name, difficulty) VALUES ('1',?,?,?)",
        [("가", "세르카", "노말"), ("가", "벨가르딘", "나이트메어"), ("나", "세르카", "하드"), ("나", "지평의 성당", "2단계")])
    con.executemany(
        "INSERT INTO raid_completions (discord_id, character_name, raid_name, difficulty, week_key) VALUES ('1','가',?,?,'2026-12-16')",
        [("세르카", "하드"), ("지평의 성당", "1단계")])
    con.execute("INSERT INTO party_history (message_id, guild_id, leader_id, raid_name, difficulty, proficiency, scheduled_time, "
                "total_slots, min_level, status) VALUES ('h1','1','1','세르카','하드','숙련','12/17 21:00',4,1730,'disbanded')")
    con.commit()
    con.close()
    yield path
    run(raids_module.reload())


def table(path):
    return rows(path, "SELECT raid_name, difficulty, min_level, min_combat_power, clear_gold, bound_gold, party_mode, gates, "
                      "total_slots, party_split FROM raid_difficulties WHERE raid_name NOT IN ('아르모체(4막)','종막') "
                      "ORDER BY raid_name, sort_order")


EXPECTED = [
    ("벨가르딘", "노말", 1715, 2000, 40000, None, 0, 2, 8, 4),
    ("벨가르딘", "하드", 1740, 3400, 50000, 25000, 1, 2, 8, 4),
    ("벨가르딘", "마스터", 1765, 5700, 62000, 15500, 1, 2, 8, 4),
    ("벨가르딘", "나이트메어", 1790, 8800, 75000, 0, 1, 2, 8, 4),
    ("세르카", "노말", 1700, 1250, 30000, None, 0, 2, 4, None),
    ("세르카", "하드", 1715, 2650, 42000, 31500, 1, 2, 4, None),
    ("세르카", "마스터", 1740, 4400, 50000, 25000, 1, 2, 4, None),
    ("세르카", "나이트메어", 1765, 6900, 64000, 16000, 1, 2, 4, None),
    ("지평의 성당", "노말", 1700, 1000, 30000, None, 0, 2, 4, None),
    ("지평의 성당", "하드", 1715, 2350, 40000, 40000, 1, 2, 4, None),
    ("지평의 성당", "마스터", 1740, 3900, 50000, 50000, 1, 2, 4, None),
]


def test_production_values_become_part2_table(prod):
    run(db.init_db())
    assert table(prod) == EXPECTED
    active = dict(rows(prod, "SELECT name, is_active FROM raids_data"))
    assert (active["아르모체(4막)"], active["종막"], active["세르카"], active["벨가르딘"], active["지평의 성당"]) == (0, 0, 1, 1, 1)
    assert rows(prod, "SELECT is_support FROM job_classes WHERE name='트레이서'") == [(0,)]
    report = json.loads(rows(prod, "SELECT value FROM app_settings WHERE key=?", mig.FLAG_KEY)[0][0])
    assert report["skipped"] == []
    assert rows(prod, "SELECT action, source FROM admin_actions") == [("raid.part2_migrate", "api")]


def test_preferences_follow_trophy_rule_and_history_stays(prod):
    run(db.init_db())
    subs = rows(prod, "SELECT raid_name, difficulty, created_at FROM raid_subscriptions WHERE discord_id='1' ORDER BY raid_name, difficulty")
    assert sorted((r, d) for r, d, _ in subs) == sorted([
        ("벨가르딘", "하드"), ("벨가르딘", "마스터"), ("세르카", "마스터"), ("아르모체(4막)", "하드"), ("종막", "하드"),
        ("지평의 성당", "노말"), ("지평의 성당", "하드"), ("지평의 성당", "마스터"),
    ])
    assert {c for *_, c in subs} == {"2026-11-01"}
    assert rows(prod, "SELECT difficulty FROM raid_subscriptions WHERE discord_id='2'") == [("전체",)]
    assert sorted(rows(prod, "SELECT character_name, raid_name, difficulty FROM raid_difficulty_prefs")) == sorted([
        ("가", "세르카", "하드"), ("가", "벨가르딘", "나이트메어"), ("나", "세르카", "마스터"), ("나", "지평의 성당", "하드")])
    assert sorted(rows(prod, "SELECT raid_name, difficulty FROM raid_completions")) == [("세르카", "하드"), ("지평의 성당", "1단계")]
    assert rows(prod, "SELECT difficulty, min_level FROM party_history") == [("하드", 1730)]


def _dump(path):
    names = [r[0] for r in rows(path, "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")]
    return {n: rows(path, f"SELECT * FROM {n}") for n in names}


def test_second_run_changes_nothing(prod):
    run(db.init_db())
    before = _dump(prod)
    run(db.init_db())
    assert _dump(prod) == before


def test_admin_values_are_kept_and_reported(prod):
    execute(prod, "UPDATE raid_difficulties SET min_level=1735 WHERE raid_name='세르카' AND difficulty='하드'")
    execute(prod, "UPDATE raid_difficulties SET clear_gold=99999 WHERE raid_name='벨가르딘' AND difficulty='노말'")
    run(db.init_db())
    got = {(r[0], r[1]): r for r in table(prod)}
    assert got[("세르카", "하드")][2:5] == (1735, 2650, 42000)  # 레벨만 지키고 비어 있던 칸은 채운다
    assert got[("벨가르딘", "노말")][4] == 99999
    report = json.loads(rows(prod, "SELECT value FROM app_settings WHERE key=?", mig.FLAG_KEY)[0][0])
    assert len(report["skipped"]) == 2
    assert "1735" in report["skipped"][0] and "99999" in report["skipped"][1]


def test_already_renamed_raid_keeps_preferences(prod):
    execute(prod, "INSERT INTO raid_difficulties (raid_name, difficulty, min_level, total_slots, gates) VALUES ('세르카','마스터',1740,4,2)")
    run(db.init_db())
    assert rows(prod, "SELECT difficulty FROM raid_subscriptions WHERE raid_name='세르카' AND discord_id='1'") == [("하드",)]
    assert [r for r in table(prod) if r[0] == "세르카"] == [r for r in EXPECTED if r[0] == "세르카"]


def test_failure_rolls_back_everything_and_stops_startup(prod, monkeypatch):
    async def boom(*a, **k):
        raise RuntimeError("중간 실패")

    monkeypatch.setattr(mig, "_migrate_preferences", boom)
    with pytest.raises(RuntimeError):
        run(db.init_db())
    assert rows(prod, "SELECT COUNT(*) FROM app_settings") == [(0,)]
    assert rows(prod, "SELECT COUNT(*) FROM raid_difficulties") == [(len(OLD_DIFFS),)]
    assert rows(prod, "SELECT COUNT(*) FROM raid_difficulties WHERE difficulty='마스터'") == [(0,)]
    monkeypatch.undo()
    monkeypatch.setattr(db, "DB_PATH", prod)
    run(db.init_db())  # 다시 켜면 처음부터 끝까지 된다
    assert table(prod) == EXPECTED


def test_rollback_script_restores_and_stays_off(prod):
    tables = ("raids_data", "raid_subscriptions", "raid_difficulty_prefs", "job_classes")
    before = {t: sorted(rows(prod, f"SELECT rowid, * FROM {t}")) for t in tables}
    old_diffs = sorted(rows(prod, "SELECT raid_name, difficulty, min_level, total_slots, party_split, gates, sort_order, clear_gold FROM raid_difficulties"))
    run(db.init_db())
    after = _dump(prod)
    rollback(prod, apply=False)
    assert _dump(prod) == after  # 확인만 하면 아무것도 안 바뀐다
    rollback(prod, apply=True)
    run(db.init_db())
    for t in tables:
        assert sorted(rows(prod, f"SELECT rowid, * FROM {t}")) == before[t]
    assert sorted(rows(prod, "SELECT raid_name, difficulty, min_level, total_slots, party_split, gates, sort_order, clear_gold FROM raid_difficulties")) == old_diffs


def test_new_install_seeds_part2_values(tmp_path, monkeypatch):
    path = str(tmp_path / "new.db")
    monkeypatch.setattr(db, "DB_PATH", path)
    run(db.init_db())
    assert table(path) == EXPECTED
    assert rows(path, "SELECT COUNT(*) FROM admin_actions") == [(0,)]
