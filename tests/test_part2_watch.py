"""2부 대비 F2(기준 샘플)·F3(변경 감지)·F5(개편 스위치 확인 DM) 검증.

로스트아크 API·디스코드 DM·개발자 사이트는 전부 monkeypatch로 대체한다(실제 호출 없음)."""
import os

os.environ.setdefault("DISCORD_TOKEN", "test-token")
os.environ.setdefault("ADMIN_API_KEY", "test-admin-key")
os.environ.setdefault("WEBAPP_API_KEY", "test-webapp-key")

import asyncio
import copy
import json
import sys
import types
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

import bot.database.manager as db
import config
from bot.database import schema_part2
from bot.services import admin_log, admin_notify, loa_content, notice_watch, part2_samples, part2_shape, part2_watch

KST = timezone(timedelta(hours=9))
ADMIN = "111"
ADMIN2 = "112"
OTHER = "222"
NOW = datetime(2026, 12, 9, 10, 5, tzinfo=KST)
HEADERS = {"X-Webapp-Key": "test-webapp-key"}


def run(coro):
    return asyncio.run(coro)


def raw_for(name, guild="달빛길드", equipment=("무기", "투구", "팔찌", "어빌리티 스톤"), stats=("치명", "특화", "제압")):
    return {
        "ArmoryProfile": {
            "CharacterName": name, "GuildName": guild, "TownName": f"{name}의 영지",
            "CharacterImage": f"https://img/{name}.png", "ItemAvgLevel": "1,720.00",
            "Stats": [{"Type": s, "Value": "100", "Tooltip": [f"<b>{name}</b>"]} for s in stats],
        },
        "ArmoryEquipment": [
            {"Type": t, "Name": f"+25 {t}", "Grade": "고대", "Tooltip": json.dumps({"a": f"{name} 착용"}, ensure_ascii=False)}
            for t in equipment
        ],
        "ArkPassive": {"IsArkPassive": True, "Points": [{"Name": "진화", "Value": 120}], "Effects": [{"Name": "진화", "Description": "x"}]},
        "ArmoryGem": {"Gems": [{"Slot": 0, "Name": "보석"}], "Effects": {"Skills": []}},
    }


@pytest.fixture()
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "test.db"))
    monkeypatch.setattr(config, "ADMIN_DISCORD_IDS", {ADMIN, ADMIN2})
    run(db.init_db())
    part2_watch.invalidate_baseline()
    loa_content._reset_state_for_tests()
    sent = []

    class Msg:
        def __init__(self, n):
            self.id = 9000 + n
            self.channel = types.SimpleNamespace(id=8000 + n)

    async def deliver(bot, discord_id, text, view=None):
        sent.append({"to": discord_id, "text": text, "view": view})
        return Msg(len(sent))

    async def no_edit(bot, refs, text):
        return 0

    monkeypatch.setattr(admin_notify, "_deliver", deliver)
    monkeypatch.setattr(admin_notify, "edit_messages", no_edit)
    yield sent
    part2_watch.invalidate_baseline()
    loa_content._reset_state_for_tests()


async def _add_chars(rows):
    async with db._connect() as conn:
        for discord_id, name, level, cls in rows:
            await conn.execute(
                "INSERT INTO user_characters (discord_id, character_name, item_level, character_class) VALUES (?, ?, ?, ?)",
                (discord_id, name, level, cls),
            )
        await conn.commit()


def _guild(env_sent):
    run(db.add_user_api_key("u1", "본계정", "key-1"))
    run(db.add_user_api_key("u2", "본계정", "key-2"))
    run(_add_chars([
        ("u1", "딜러하나", 1750, "버서커"), ("u1", "딜러둘", 1720, "워로드"), ("u2", "딜러셋", 1700, "슬레이어"),
        ("u2", "딜러넷", 1650, "디스트로이어"), ("u1", "바드하나", 1740, "바드"), ("u2", "홀나하나", 1600, "홀리나이트"),
        ("nokey", "키없음", 1800, "버서커"),
    ]))


def _serve(monkeypatch, make=raw_for):
    calls = []

    async def get_armory(api_key, name, filters=None):
        calls.append((api_key, name, filters))
        return make(name)

    monkeypatch.setattr(part2_samples.loa, "get_armory", get_armory)
    return calls


# ── F2 샘플 선택·저장·비교 ─────────────────────────────────────

def test_pick_samples_rule_high_mid_low_per_role():
    rows = [{"discord_id": "a", "character_name": f"d{i}", "item_level": lv, "is_support": 0}
            for i, lv in enumerate([1700, 1750, 1600, 1650, 1720])]
    rows += [{"discord_id": "a", "character_name": "s1", "item_level": 1740, "is_support": 1},
             {"discord_id": "a", "character_name": "s2", "item_level": 1600, "is_support": 1}]
    picked = {p["sample_key"]: p["character_name"] for p in part2_samples.pick_samples(rows)}
    assert picked == {"dealer_high": "d1", "dealer_mid": "d0", "dealer_low": "d2",
                      "support_high": "s1", "support_low": "s2"}


def test_pick_samples_takes_what_exists():
    rows = [{"discord_id": "a", "character_name": "only", "item_level": 1700, "is_support": 0}]
    assert [p["sample_key"] for p in part2_samples.pick_samples(rows)] == ["dealer_high"]
    assert part2_samples.pick_samples([]) == []


def test_choose_samples_uses_job_classes_and_skips_owner_without_key(env):
    _guild(env)
    picked = {p["sample_key"]: p["character_name"] for p in run(part2_samples.choose_samples())}
    assert "키없음" not in picked.values()
    assert picked["support_high"] == "바드하나" and picked["support_low"] == "홀나하나"
    assert picked["dealer_high"] == "딜러하나" and picked["dealer_low"] == "딜러넷"
    assert len(picked) == 5


def test_capture_samples_six_calls_spaced_and_confirm_before_overwrite(env, monkeypatch):
    _guild(env)
    calls = _serve(monkeypatch)
    sleeps = []

    async def fake_sleep(sec):
        sleeps.append(sec)

    result = run(part2_samples.capture_samples("before", sleep=fake_sleep))
    assert result["success"] and len(result["saved"]) == 5
    assert len(calls) == 5 and all(c[2] == part2_samples.loa.ARMORY_DETAIL_FILTERS for c in calls)
    assert sleeps == [1.5] * 4
    assert {c[0] for c in calls} == {"key-1", "key-2"}  # 각 캐릭터 주인의 키

    again = run(part2_samples.capture_samples("before", sleep=fake_sleep))
    assert again["needs_confirm"] and not again["success"]
    assert len(calls) == 5  # 확인 전에는 조회도 안 한다

    ok = run(part2_samples.capture_samples("before", confirm=True, sleep=fake_sleep))
    assert ok["success"]
    assert len(run(schema_part2.list_samples("before"))) == 5


def test_shape_is_structure_only_and_same_response_has_no_diff():
    a = part2_shape.shape_of(raw_for("가나다"))
    b = part2_shape.shape_of(raw_for("라마바"))
    assert a == b
    assert part2_shape.diff_shapes(a, b) == []
    assert "가나다" not in json.dumps(a, ensure_ascii=False)
    assert a["equipment_types"] == sorted(["무기", "투구", "팔찌", "어빌리티 스톤"])
    assert a["stats"] == sorted(["치명", "특화", "제압"])
    assert a["arkpassive_points"] == ["진화"]
    assert "keys:ArmoryProfile.Stats" in a


def test_diff_reports_added_and_removed_parts_and_stats():
    before = part2_shape.shape_of(raw_for("x"))
    after_raw = raw_for("x", equipment=("무기", "투구", "완갑", "성물"), stats=("치명", "특화", "기량"))
    after_raw["ArmoryProfile"].pop("TownName")
    after = part2_shape.shape_of(after_raw)
    lines = part2_shape.describe(part2_shape.diff_shapes(before, after))
    assert "새 장비 부위: 성물, 완갑" in lines
    assert "없어진 장비 부위: 어빌리티 스톤, 팔찌" in lines
    assert "새 스탯: 기량" in lines and "없어진 스탯: 제압" in lines
    assert "없어진 ArmoryProfile의 키: TownName" in lines


def test_compare_report_same_then_changed(env, monkeypatch):
    _guild(env)
    _serve(monkeypatch)

    async def nosleep(_):
        pass

    run(part2_samples.capture_samples("before", sleep=nosleep))
    assert run(part2_samples.compare_report())["available"] is False
    run(part2_samples.capture_samples("after", sleep=nosleep))
    rep = run(part2_samples.compare_report())
    assert rep["available"] and rep["same"] and rep["lines"] == []

    _serve(monkeypatch, lambda n: raw_for(n, equipment=("무기", "완갑")))
    run(part2_samples.capture_samples("after", sleep=nosleep))
    rep = run(part2_samples.compare_report())
    assert not rep["same"] and "새 장비 부위: 완갑" in rep["lines"]


# ── 내보내기: 실명 0건 ─────────────────────────────────────────

def test_anonymize_removes_every_real_name_including_tooltips():
    samples = [
        {"phase": "before", "sample_key": "dealer_high", "character_name": "실명캐릭", "discord_id": "123456",
         "raw": raw_for("실명캐릭", guild="실명길드"), "shape": part2_shape.shape_of(raw_for("실명캐릭"))},
        {"phase": "before", "sample_key": "support_high", "character_name": "실명바드", "discord_id": "654321",
         "raw": raw_for("실명바드", guild="실명길드"), "shape": {}},
    ]
    samples[0]["raw"]["ArmoryEquipment"][0]["Tooltip"] = json.dumps({"x": "실명바드와 실명캐릭 그리고 다른길드원"}, ensure_ascii=False)
    out = part2_samples.anonymize_samples(samples, extra_names=["다른길드원", "실명캐릭"])
    text = json.dumps(out, ensure_ascii=False)
    for real in ("실명캐릭", "실명바드", "실명길드", "다른길드원", "실명캐릭의 영지", "123456", "654321", "https://img/"):
        assert real not in text, real
    assert out[0]["raw"]["ArmoryProfile"]["CharacterName"] == "캐릭터A"
    assert out[1]["raw"]["ArmoryProfile"]["CharacterName"] == "캐릭터B"
    assert out[0]["raw"]["ArmoryProfile"]["GuildName"] == "길드A"
    assert out[0]["character_name"] == "캐릭터A"
    assert part2_samples.leaked_names(out, ["실명캐릭", "실명바드", "실명길드", "다른길드원"]) == []
    # 구조는 그대로
    assert part2_shape.shape_of(out[0]["raw"]) == part2_shape.shape_of(samples[0]["raw"])


def test_export_script_writes_files_without_real_names(env, monkeypatch, tmp_path):
    _guild(env)
    _serve(monkeypatch)

    async def nosleep(_):
        pass

    run(part2_samples.capture_samples("before", sleep=nosleep))
    sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))
    import export_part2_samples as script

    out_dir = tmp_path / "fixtures"
    written, leaks = run(script.export(out_dir))
    assert leaks == [] and len(written) == 5
    blob = "".join(p.read_text(encoding="utf-8") for p in written)
    for real in ("딜러하나", "딜러둘", "딜러셋", "딜러넷", "바드하나", "홀나하나", "키없음", "달빛길드"):
        assert real not in blob, real
    assert "캐릭터A" in blob


# ── F3-c 응답 모양 감시 ─────────────────────────────────────────

def test_observe_does_nothing_without_baseline(env):
    assert run(part2_watch.observe_armory(raw_for("x", equipment=("완갑",)), "x")) == 0
    assert run(schema_part2.list_schema_alerts()) == []


def test_observe_records_new_shape_once(env, monkeypatch):
    _guild(env)
    _serve(monkeypatch)

    async def nosleep(_):
        pass

    run(part2_samples.capture_samples("before", sleep=nosleep))
    same = raw_for("누구")
    assert run(part2_watch.observe_armory(same, "누구")) == 0
    changed = raw_for("누구", equipment=("무기", "완갑"), stats=("치명", "기량"))
    changed["ArmorySeal"] = {"Slots": []}
    assert run(part2_watch.observe_armory(changed, "누구")) == 3  # 완갑, 기량, 최상위 ArmorySeal
    assert run(part2_watch.observe_armory(changed, "다른캐릭")) == 0
    alerts = {a["signature"]: a for a in run(schema_part2.list_schema_alerts())}
    assert set(alerts) == {"shape:equipment_types+완갑", "shape:stats+기량", "shape:top+ArmorySeal"}
    assert alerts["shape:equipment_types+완갑"]["count"] == 2
    assert alerts["shape:equipment_types+완갑"]["kind"] == "shape"


# ── F3-b 공지 감지 ─────────────────────────────────────────────

def _notice(i, title):
    return {"title": title, "link": f"https://lostark/notice/{i}", "date": "2026-12-09T10:00:00+09:00", "type": "공지"}


def test_first_run_marks_all_seen_without_dm(env):
    result = run(notice_watch.on_notices([_notice(1, "12월 업데이트 내역 안내"), _notice(2, "2부 개편 안내")]))
    assert result["first_run"] and env == []
    assert run(notice_watch.load_seen()) == ["https://lostark/notice/1", "https://lostark/notice/2"]
    again = run(notice_watch.on_notices([_notice(1, "12월 업데이트 내역 안내 (내용 수정)")]))
    assert again["new"] == [] and env == []


def test_classify_keywords_and_editable():
    kw = notice_watch.DEFAULT_KEYWORDS
    assert notice_watch.classify("12월 10일(수) 업데이트 내역 안내", kw) == "raid"
    assert notice_watch.classify("신규 레이드 오픈", kw) == "raid"
    assert notice_watch.classify("정기 점검 연장 안내", kw) == "alert"
    assert notice_watch.classify("오픈 api 변경 안내", kw) == "alert"
    assert notice_watch.classify("상점 판매 안내", kw) == "log"
    assert notice_watch.classify("상점 판매 안내", {"raid": [], "alert": ["상점"]}) == "alert"


def test_new_notices_bundled_into_one_dm_to_every_admin(env):
    run(notice_watch.on_notices([_notice(0, "옛 공지")]))
    titles = [f"업데이트 내역 {i}" for i in range(4)] + ["임시 점검 안내", "2부 개편", "상점 안내"]
    result = run(notice_watch.on_notices([_notice(i + 1, t) for i, t in enumerate(titles)]))
    assert len(result["new"]) == 7
    assert sorted(m["to"] for m in env) == [ADMIN, ADMIN2]
    text = env[0]["text"]
    assert text.startswith("새 공지 6건")
    assert "외 1건" in text and "상점 안내" not in text
    assert text.count("· ") == 5
    recent = run(notice_watch.recent_notices())
    assert {r["category"] for r in recent} == {"raid", "alert", "log"}


def test_log_only_notice_sends_nothing(env):
    run(notice_watch.on_notices([]))
    run(notice_watch.on_notices([_notice(5, "상점 판매 안내")]))
    assert env == []
    assert run(notice_watch.recent_notices())[0]["category"] == "log"


def test_raid_notice_calls_raid_drafts_if_present(env, monkeypatch):
    fake = types.ModuleType("bot.services.raid_drafts")
    called = []

    async def create_drafts_from_notice(link, title):
        called.append((link, title))
        return 2

    fake.create_drafts_from_notice = create_drafts_from_notice
    monkeypatch.setitem(sys.modules, "bot.services.raid_drafts", fake)
    run(notice_watch.on_notices([]))
    result = run(notice_watch.on_notices([_notice(7, "신규 레이드 업데이트 내역 안내")]))
    assert called == [("https://lostark/notice/7", "신규 레이드 업데이트 내역 안내")]
    assert result["drafts"] == 2
    assert "레이드 초안 2건을 만들었습니다. 관리자 › 레이드에서 확인해 주세요." in env[0]["text"]


def test_seen_list_keeps_latest_300(env):
    run(notice_watch.on_notices([_notice(i, "상점") for i in range(250)]))
    run(notice_watch.on_notices([_notice(i, "상점") for i in range(250, 400)]))
    seen = run(notice_watch.load_seen())
    assert len(seen) == 300
    assert seen[0] == "https://lostark/notice/250"
    assert "https://lostark/notice/0" in seen and "https://lostark/notice/399" in seen
    assert notice_watch.merge_seen(["a", "b"], ["c", "a"], limit=3) == ["c", "a", "b"]


def test_refresh_content_hands_new_notices_to_watch(env, monkeypatch):
    async def key():
        return "server-key", None

    pages = {"n": [{"Title": "업데이트 내역 안내", "Date": "2026-12-09T10:00:00", "Link": "https://lostark/n/1"}]}

    async def notices(k, t=None):
        return pages["n"] if t is None else []

    async def empty(k):
        return []

    monkeypatch.setattr(loa_content, "_server_key", key)
    monkeypatch.setattr(loa_content.loa, "get_notices", notices)
    monkeypatch.setattr(loa_content.loa, "get_events", empty)
    assert run(loa_content.refresh_content(NOW))
    assert env == []  # 첫 실행
    pages["n"] = pages["n"] + [{"Title": "2부 개편 안내", "Date": "2026-12-09T11:00:00", "Link": "https://lostark/n/2"}]
    assert run(loa_content.refresh_content(NOW))
    assert len(env) == 2 and "2부 개편 안내" in env[0]["text"]


def test_maintenance_done_notice_triggers_switch_check(env, monkeypatch):
    calls = []

    async def check(bot, now=None):
        calls.append(bot)
        return {}

    monkeypatch.setattr(part2_watch, "check_after_maintenance", check)
    run(notice_watch.on_notices([]))
    run(notice_watch.on_notices([_notice(9, "12월 10일 정기 점검 완료 안내")]))
    assert len(calls) == 1


def test_update_notice_without_maintenance_done_also_checks(env, monkeypatch):
    """2026-12-23에는 '점검 완료' 공지가 없었다 — 업데이트 내역 공지로도 확인한다."""
    calls = []

    async def check(bot, now=None):
        calls.append(now)
        return {"changed": False}

    monkeypatch.setattr(part2_watch, "check_after_maintenance", check)
    run(notice_watch.on_notices([]))
    run(notice_watch.on_notices([_notice(9, "12월 23일(수) 업데이트 내역 안내")], now=NOW))
    assert len(calls) == 1
    # 아직 바뀐 게 없으면 1시간마다 다시, 24시간 뒤에는 그만
    assert run(part2_watch.check_tick(None, NOW + timedelta(minutes=59))) is None
    assert run(part2_watch.check_tick(None, NOW + timedelta(minutes=60))) == {"changed": False}
    assert run(part2_watch.check_tick(None, NOW + timedelta(minutes=61))) is None
    assert run(part2_watch.check_tick(None, NOW + timedelta(hours=24))) is None
    assert run(part2_watch.check_tick(None, NOW + timedelta(hours=24, minutes=1))) is None
    assert len(calls) == 2


def test_check_uses_next_sample_when_first_has_not_logged_in(env, monkeypatch):
    run(schema_part2.replace_samples("before", [
        {"sample_key": k, "character_name": n, "discord_id": "1", "raw": raw_for(n), "shape": part2_shape.shape_of(raw_for(n))}
        for k, n in (("a", "미접속"), ("b", "접속"))]))
    asked = []

    async def fetch(discord_id, name, api_key_id=None):
        asked.append(name)
        return None if name == "미접속" else raw_for(name, equipment=("무기", "완갑"))

    monkeypatch.setattr(part2_samples, "fetch_raw", fetch)
    assert run(part2_watch.request_check(None, NOW))["changed"] is True
    assert asked == ["미접속", "접속"]
    assert run(part2_watch.check_tick(None, NOW + timedelta(hours=2))) is None  # 알렸으니 더 보지 않는다


def test_shop_notice_with_new_word_is_not_raid():
    kw = notice_watch.DEFAULT_KEYWORDS
    assert notice_watch.classify("12월 23일(수) 신규 상품 및 확률 안내", kw) == "log"
    assert notice_watch.classify("[상점] 신규 레이드 기념 패키지 판매 안내", kw) == "log"
    assert notice_watch.classify("2부 신규 상품 안내", kw) == "alert"
    assert notice_watch.classify("신규 레이드 안내", kw) == "raid"


# ── F3-a 변경 기록 + 대기 알림 묶음 ─────────────────────────────

def test_changelog_version_parse():
    html = "<li>V1.2.10 수정</li><li>V1.10.0 추가</li><span>V1.9.99</span>"
    assert part2_watch.parse_changelog_version(html) == "V1.10.0"
    assert part2_watch.parse_changelog_version("버전 없음") is None
    assert part2_watch.parse_changelog_version(None) is None


def test_changelog_first_run_saves_without_dm_then_dms_on_change(env, monkeypatch):
    page = {"html": "V1.0.0"}

    async def fetch():
        return page["html"]

    monkeypatch.setattr(part2_watch, "fetch_changelog", fetch)
    assert run(part2_watch.check_changelog(None)) is None and env == []
    assert run(db.get_setting(part2_watch.CHANGELOG_KEY)) == "V1.0.0"
    assert run(part2_watch.check_changelog(None)) is None and env == []
    page["html"] = "V1.0.0 V1.1.0"
    assert run(part2_watch.check_changelog(None)) == "V1.1.0"
    assert len(env) == 2 and "V1.0.0 → V1.1.0" in env[0]["text"]
    page["html"] = None  # 페이지를 못 읽으면 조용히
    assert run(part2_watch.check_changelog(None)) is None and len(env) == 2


def test_daily_digest_one_dm_then_marked(env, monkeypatch):
    async def fetch():
        return None

    monkeypatch.setattr(part2_watch, "fetch_changelog", fetch)
    for i in range(12):
        run(schema_part2.record_schema_alert("shape", f"shape:x+{i}", f"새 항목 {i}", "캐릭"))
    run(part2_watch.daily_watch(None))
    assert len(env) == 2
    assert "처음 보는 변화 12건" in env[0]["text"] and "외 2건" in env[0]["text"]
    assert run(schema_part2.pending_schema_alerts()) == []
    run(part2_watch.daily_watch(None))
    assert len(env) == 2


# ── F5 개편 스위치 확인 DM ──────────────────────────────────────

def _baseline(env, monkeypatch):
    _guild(env)
    _serve(monkeypatch)

    async def nosleep(_):
        pass

    run(part2_samples.capture_samples("before", sleep=nosleep))


def test_check_after_maintenance_only_when_shape_changed(env, monkeypatch):
    _baseline(env, monkeypatch)
    calls = _serve(monkeypatch)
    assert run(part2_watch.check_after_maintenance(None, NOW)) == {"changed": False}
    assert len(calls) == 1 and env == []

    _serve(monkeypatch, lambda n: raw_for(n, equipment=("무기", "완갑")))
    result = run(part2_watch.check_after_maintenance(None, NOW))
    assert result["changed"] and "새 장비 부위: 완갑" in result["lines"]
    assert len(env) == 2 and env[0]["view"] is not None
    assert "개편 스위치를 켤까요?" in env[0]["text"]
    state = run(part2_watch.get_prompt())
    assert state["status"] == "waiting" and len(state["messages"]) == 2
    # 이미 묻는 중이면 다시 보내지 않는다
    assert run(part2_watch.check_after_maintenance(None, NOW))["skipped"] == "pending"


def test_check_after_maintenance_skips_when_mode_on_or_no_baseline(env, monkeypatch):
    assert run(part2_watch.check_after_maintenance(None, NOW))["skipped"] == "no_baseline"
    run(schema_part2.set_part2_mode(True))
    assert run(part2_watch.check_after_maintenance(None, NOW))["skipped"] == "already_on"


def _prompt(env, monkeypatch):
    _baseline(env, monkeypatch)
    _serve(monkeypatch, lambda n: raw_for(n, equipment=("무기", "완갑")))
    run(part2_watch.check_after_maintenance(None, NOW))
    env.clear()


def test_buttons_reject_non_admin(env, monkeypatch):
    _prompt(env, monkeypatch)
    for press in (part2_watch.press_on, part2_watch.press_later, part2_watch.press_skip):
        r = run(press(OTHER, NOW))
        assert r == {"ok": False, "ephemeral": True, "message": "권한이 없습니다."}
    assert run(schema_part2.get_part2_mode()) is False
    assert run(part2_watch.get_prompt())["status"] == "waiting"


def test_press_on_turns_mode_on_records_and_reports(env, monkeypatch):
    _prompt(env, monkeypatch)
    r = run(part2_watch.press_on(ADMIN, NOW))
    assert r["ok"] and run(schema_part2.get_part2_mode()) is True
    actions = run(admin_log.list_actions())
    assert actions[0]["action"] == "part2.mode" and actions[0]["undoable"]

    async def nosleep(_):
        pass

    text = run(part2_watch.finish_turn_on(None, ADMIN, sleep=nosleep))
    assert "개편 후 샘플 5개를 저장했습니다." in text and "새 장비 부위: 완갑" in text
    assert len(run(schema_part2.list_samples("after"))) == 5
    # 다른 관리자가 늦게 눌러도 다시 켜지지 않는다
    late = run(part2_watch.press_on(ADMIN2, NOW))
    assert not late["ok"] and "이미 켜졌습니다" in late["message"]
    # 되돌리기 → 꺼짐
    assert run(admin_log.undo_action(actions[0]["id"], ADMIN))["success"]
    assert run(schema_part2.get_part2_mode()) is False


def test_later_up_to_three_times_and_reasks(env, monkeypatch):
    _prompt(env, monkeypatch)
    now = NOW
    for i in range(1, 4):
        r = run(part2_watch.press_later(ADMIN, now))
        assert r["ok"] and f"({i}/3)" in r["message"]
        assert run(part2_watch.prompt_tick(None, now + timedelta(minutes=30))) is None
        now = now + timedelta(hours=1, minutes=1)
        assert run(part2_watch.prompt_tick(None, now)) == "reasked"
    assert len(env) == 6  # 다시 묻기 3번 × 관리자 2명
    refused = run(part2_watch.press_later(ADMIN, now))
    assert not refused["ok"] and refused["ephemeral"] and "3번까지만" in refused["message"]
    assert run(part2_watch.get_prompt())["status"] == "waiting"


def test_skip_records_only(env, monkeypatch):
    _prompt(env, monkeypatch)
    r = run(part2_watch.press_skip(ADMIN, NOW))
    assert r["ok"] and run(schema_part2.get_part2_mode()) is False
    assert run(admin_log.list_actions())[0]["action"] == "part2.prompt_skip"
    assert run(part2_watch.get_prompt())["status"] == "declined"


def test_prompt_expires_after_24h(env, monkeypatch):
    _prompt(env, monkeypatch)
    late = NOW + timedelta(hours=24, minutes=1)
    r = run(part2_watch.press_on(ADMIN, late))
    assert not r["ok"] and "만료" in r["message"]
    assert run(schema_part2.get_part2_mode()) is False
    assert run(part2_watch.get_prompt())["status"] == "expired"


def test_prompt_tick_expires(env, monkeypatch):
    _prompt(env, monkeypatch)
    assert run(part2_watch.prompt_tick(None, NOW + timedelta(hours=25))) == "expired"
    assert run(part2_watch.prompt_tick(None, NOW + timedelta(hours=26))) is None


class _Resp:
    def __init__(self):
        self.calls = []

    async def send_message(self, content, ephemeral=False):
        self.calls.append(("send", content, ephemeral))

    async def edit_message(self, content=None, view=None):
        self.calls.append(("edit", content, view))


def _interaction(user_id):
    return types.SimpleNamespace(
        user=types.SimpleNamespace(id=int(user_id)), response=_Resp(), client=None,
        message=types.SimpleNamespace(id=9001), followup=types.SimpleNamespace(send=None),
    )


def test_view_is_persistent_and_rejects_non_admin(env, monkeypatch):
    from bot.ui.part2_views import Part2SwitchView

    _prompt(env, monkeypatch)

    async def go():
        view = Part2SwitchView()
        assert view.timeout is None and view.is_persistent()
        ids = {c.custom_id for c in view.children}
        assert ids == {"part2:switch:on", "part2:switch:later", "part2:switch:skip"}
        inter = _interaction(OTHER)
        await view.turn_on.callback(inter)
        return inter.response.calls

    calls = run(go())
    assert calls == [("send", "권한이 없습니다.", True)]
    assert run(schema_part2.get_part2_mode()) is False


def test_view_later_edits_message(env, monkeypatch):
    from bot.ui.part2_views import Part2SwitchView

    _prompt(env, monkeypatch)
    # 질문을 보낸 날짜로 시계를 고정 — 안 그러면 실제 날짜가 24시간을 넘긴 뒤부터 "만료"로 처리돼 깨진다
    monkeypatch.setattr(part2_watch, "_now", lambda: NOW)

    async def go():
        view = Part2SwitchView()
        inter = _interaction(ADMIN)
        await view.later.callback(inter)
        return inter.response.calls

    calls = run(go())
    assert calls[0][0] == "edit" and "(1/3)" in calls[0][1] and calls[0][2] is None


# ── 관리자 내부 API ────────────────────────────────────────────

def test_internal_part2_admin_only_and_mode_toggle(env):
    from bot.api.server import app

    client = TestClient(app)
    assert client.get("/api/internal/admin/part2", params={"discord_id": OTHER}, headers=HEADERS).status_code == 403
    r = client.get("/api/internal/admin/part2", params={"discord_id": ADMIN}, headers=HEADERS)
    assert r.status_code == 200
    body = r.json()
    assert body["mode"] is False and body["samples"]["before"]["count"] == 0
    assert body["keywords"]["raid"][0] == "레이드" and body["report"]["available"] is False

    denied = client.post("/api/internal/admin/part2/mode", json={"discord_id": OTHER, "on": True}, headers=HEADERS).json()
    assert denied["success"] is False
    ok = client.post("/api/internal/admin/part2/mode", json={"discord_id": ADMIN, "on": True}, headers=HEADERS).json()
    assert ok == {"success": True, "changed": True, "mode": True}
    assert run(schema_part2.get_part2_mode()) is True

    kw = client.post("/api/internal/admin/part2/keywords",
                     json={"discord_id": ADMIN, "raid": ["레이드", " 신규 "], "alert": "2부, 점검 연장"}, headers=HEADERS).json()
    assert kw["keywords"] == {"raid": ["레이드", "신규"], "alert": ["2부", "점검 연장"]}
    assert run(notice_watch.get_keywords())["alert"] == ["2부", "점검 연장"]
    assert client.get("/api/internal/admin/part2", params={"discord_id": ADMIN}).status_code in (401, 403)
