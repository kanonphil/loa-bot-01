"""입장 판정(최소 전투력 → 레벨)과 주간 골드 규칙 — 봇·웹 공용 순수 함수."""
import os

os.environ.setdefault("DISCORD_TOKEN", "test-token")
os.environ.setdefault("ADMIN_API_KEY", "test-admin-key")
os.environ.setdefault("WEBAPP_API_KEY", "test-webapp-key")

import asyncio
from pathlib import Path

import pytest

import bot.api.lostark as loa
import bot.data.raids as raids_module
import bot.database.manager as db
from bot.data import raid_entry as re_
from bot.data.part2_raids import PART2_DIFFICULTIES
from bot.services import expedition

run = asyncio.run
ROOT = Path(__file__).resolve().parents[1]
FRESH = "2026-12-22 21:00:00"  # UTC = 2026-12-23 06:00 KST
STALE = "2026-12-22 20:59:59"


def D(raid, diff):
    _, level, power, gold, bound, party = next(r for r in PART2_DIFFICULTIES[raid] if r[0] == diff)
    return {"min_level": level, "min_combat_power": power, "clear_gold": gold, "bound_gold": bound, "party_mode": party}


def test_bot_and_web_use_the_same_file():
    assert (ROOT / "bot/data/raid_entry.py").read_bytes() == (ROOT / "webapp/raid_entry.py").read_bytes()


@pytest.mark.parametrize("cp,ok,reason", [
    (2650, True, None), (2650.0, True, None), (2649.99, False, "전투력 1 부족"), (2330, False, "전투력 320 부족"),
    (1200.5, False, "전투력 1,450 부족"),
])
def test_power_boundary(cp, ok, reason):
    r = re_.check_entry(1715, cp, FRESH, 1715, 2650)
    assert (r["ok"], r["reason"]) == (ok, reason)


def test_level_boundary_and_power_comes_first():
    assert re_.check_entry(1715, 9999, FRESH, 1715, 2650)["ok"]
    assert re_.check_entry(1714.99, 9999, FRESH, 1715, 2650)["reason"] == "레벨 1715 필요"
    assert re_.check_entry(1700, 2330, FRESH, 1715, 2650)["reason"] == "전투력 320 부족 · 레벨 1715 필요"
    assert re_.check_entry(None, 9999, FRESH, 1715, 2650)["reason"] == "아이템 레벨 미확인"


@pytest.mark.parametrize("cp,at,note", [
    (100, STALE, re_.NOTE_STALE), (100, None, re_.NOTE_STALE), (100, "이상한 값", re_.NOTE_STALE), (None, FRESH, re_.NOTE_MISSING),
])
def test_old_or_missing_power_never_blocks(cp, at, note):
    r = re_.check_entry(1715, cp, at, 1715, 2650)
    assert r["ok"] and r["reason"] is None and r["note"] == note
    # 레벨은 그대로 막는다
    assert re_.check_entry(1700, cp, at, 1715, 2650)["reason"] == "레벨 1715 필요"


def test_no_power_requirement_means_no_note():
    r = re_.check_entry(1700, None, None, 1700, None)
    assert r["ok"] and r["note"] is None


def test_part2_start_is_kst_six():
    assert re_.cp_state(1, FRESH) == "fresh" and re_.cp_state(1, STALE) == "stale"
    assert re_.cp_state(1, "2026-12-23T06:00:00+09:00") == "fresh"


# ── 골드: 손으로 계산한 예시 ──────────────────────────────

def test_gold_example_1_two_best_of_three_done():
    # 세르카 마스터 50,000(귀속 25,000) + 벨가르딘 하드 50,000(25,000) + 지평 하드 40,000 → 큰 2개만
    g = re_.weekly_gold([D("세르카", "마스터"), D("벨가르딘", "하드"), D("지평의 성당", "하드")], [])
    assert g == {"earned": 100000, "earned_bound": 50000, "total": 100000, "total_bound": 50000, "left": 0}


def test_gold_example_2_one_done_one_left():
    # 지평 하드 40,000(전액 귀속)을 끝냄. 남은 1회: 세르카는 하드 42,000(31,500)까지, 벨가르딘은 노말 40,000 → 42,000
    g = re_.weekly_gold(
        [D("지평의 성당", "하드")],
        [[D("세르카", "노말"), D("세르카", "하드")], [D("벨가르딘", "노말")]])
    assert g == {"earned": 40000, "earned_bound": 40000, "total": 82000, "total_bound": 71500, "left": 1}


def test_gold_example_3_nothing_done_level_1700():
    # 1700: 지평 노말 30,000 + 세르카 노말 30,000, 둘 다 동료 전용이라 전액 귀속
    g = re_.weekly_gold([], [[D("지평의 성당", "노말")], [D("세르카", "노말")]])
    assert g == {"earned": 0, "earned_bound": 0, "total": 60000, "total_bound": 60000, "left": 2}


def test_gold_example_4_top_character():
    # 벨가르딘 나이트메어 75,000(귀속 0)을 끝냄. 남은 1회는 세르카 나이트메어 64,000(16,000) > 지평 마스터 50,000
    g = re_.weekly_gold(
        [D("벨가르딘", "나이트메어")], [[D("세르카", "나이트메어")], [D("지평의 성당", "마스터")]])
    assert g == {"earned": 75000, "earned_bound": 0, "total": 139000, "total_bound": 16000, "left": 1}


def test_gold_example_5_seventh_character_bound_only():
    # 7번째 캐릭터: 세르카 하드의 귀속 31,500 + 벨가르딘은 하드 귀속 25,000보다 노말 전액 귀속 40,000이 크다
    g = re_.weekly_gold(
        [D("세르카", "하드")], [[D("벨가르딘", "노말"), D("벨가르딘", "하드")]], role="bound")
    assert g == {"earned": 31500, "earned_bound": 31500, "total": 71500, "total_bound": 71500, "left": 1}
    assert re_.weekly_gold([D("세르카", "하드")], [], role="none")["total"] == 0


def test_raids_without_gold_do_not_use_up_a_run():
    empty = {"min_level": 1700, "clear_gold": None}
    g = re_.weekly_gold([empty, empty, D("지평의 성당", "노말")], [[D("세르카", "노말")]])
    assert g["earned"] == 30000 and g["total"] == 60000


# ── 저장된 전투력의 "받은 시각" ─────────────────────────────

@pytest.fixture()
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "t.db"))
    run(db.init_db())
    run(raids_module.reload())
    key_id = None

    async def setup():
        nonlocal key_id
        await db.set_user_api_key("1", "key") if hasattr(db, "set_user_api_key") else None
        key_id = await db.add_user_api_key_unique("1", "본계정", "key")
        await db.add_character("1", "접속함", api_key_id=key_id)
        await db.add_character("1", "미접속", api_key_id=key_id)
        for n in ("접속함", "미접속"):
            await db.update_character_combat_power("1", n, 2000)
        async with db._connect() as con:
            await con.execute("UPDATE user_characters SET combat_power_at='2026-12-20 19:00:00'")
            await con.commit()

    run(setup())

    async def siblings(key, name):
        return [{"CharacterName": n, "CharacterClassName": "워로드", "ItemAvgLevel": "1,720.00"} for n in ("접속함", "미접속")]

    async def armory(key, name, filters=None):
        return {"ArmoryProfile": {"CombatPower": "2,700.00"}} if name == "접속함" else None  # 개편 뒤 미접속은 본문이 null

    async def nosleep(*_):
        return None

    monkeypatch.setattr(loa, "get_siblings", siblings)
    monkeypatch.setattr(loa, "get_armory", armory)
    monkeypatch.setattr(expedition.asyncio, "sleep", nosleep)
    yield
    run(raids_module.reload())


@pytest.mark.parametrize("sync", ["manual", "daily"])
def test_null_response_keeps_power_and_time(env, sync):
    if sync == "manual":
        run(expedition.sync_characters_for_discord_id("1"))
    else:
        run(expedition.sync_all_accounts_daily())
    chars = {c["character_name"]: c for c in run(db.get_cached_characters("1", max_age_hours=99999))}
    assert chars["접속함"]["combat_power"] == 2700 and chars["접속함"]["combat_power_at"] > "2026-12-20 19:00:00"
    assert (chars["미접속"]["combat_power"], chars["미접속"]["combat_power_at"]) == (2000, "2026-12-20 19:00:00")
    assert chars["미접속"]["item_level"] == 1720
