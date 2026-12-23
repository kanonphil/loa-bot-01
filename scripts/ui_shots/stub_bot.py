"""스크린샷용 봇 내부 API 스텁 — webapp이 부르는 /api/internal/* 를 그럴듯한 데이터로 응답."""
import sys
from datetime import datetime, timedelta, timezone

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parents[2]))
import os
os.environ.setdefault("DISCORD_CLIENT_ID", "x"); os.environ.setdefault("DISCORD_CLIENT_SECRET", "x")
os.environ.setdefault("BOT_API_WEBAPP_KEY", "k"); os.environ.setdefault("DISCORD_GUILD_ID", "1"); os.environ.setdefault("SESSION_SECRET", "s")
import json
from pathlib import Path

# 캐릭터 상세 — SHOT_ARMORY_FILE={이름: detail} JSON을 주면 그 데이터로 찍는다. 기본은 2부(V11) 딜러 샘플, "옛캐시"는 2부 이전 캐시.
_FIX = Path(__file__).resolve().parents[2] / "webapp" / "tests" / "fixtures"
_V11 = json.loads((_FIX / "armory_v11_detail.json").read_text(encoding="utf-8"))
ARMORY = {"옛캐시": json.loads((_FIX / "armory_v10_detail.json").read_text(encoding="utf-8")), "서폿": _V11["support"]}
if os.environ.get("SHOT_ARMORY_FILE"):
    ARMORY.update(json.loads(Path(os.environ["SHOT_ARMORY_FILE"]).read_text(encoding="utf-8")))
from bot.data.part2_raids import PART2_DIFFICULTIES  # noqa: E402

KST = timezone(timedelta(hours=9))
now = datetime.now(KST)
ME = "111"
app = FastAPI()

CHARS = [
    {"character_name": "발키리", "combat_power": 4512.3, "combat_power_at": "2026-12-23 03:00:00", "character_class": "홀리나이트", "item_level": 1735.0, "account_label": "본계정", "cached_at": (datetime.utcnow() - timedelta(hours=5)).strftime("%Y-%m-%d %H:%M:%S")},
    {"character_name": "워로드부캐", "combat_power": 3104.7, "combat_power_at": "2026-12-23 03:00:00", "character_class": "워로드", "item_level": 1722.5, "account_label": "본계정", "cached_at": (datetime.utcnow() - timedelta(hours=5)).strftime("%Y-%m-%d %H:%M:%S")},
    {"character_name": "소서리스", "combat_power": 1320.5, "combat_power_at": "2026-12-23 03:00:00", "character_class": "소서리스", "item_level": 1700.0, "account_label": "본계정", "cached_at": (datetime.utcnow() - timedelta(hours=5)).strftime("%Y-%m-%d %H:%M:%S")},
]
RAIDS = {
    "아르모체(4막)": {"short_name": "4막", "icon": "🗡️", "category": "카제로스", "is_extreme": False, "is_active": True, "is_pinned": True, "sort_order": 0,
                  "available_from": None, "available_until": None,
                  "difficulties": {"노말": {"min_level": 1700, "total_slots": 8, "party_split": 4, "gates": 2, "sort_order": 0}, "하드": {"min_level": 1720, "total_slots": 8, "party_split": 4, "gates": 2, "sort_order": 1}}},
    "종막": {"short_name": "종막", "icon": "⚔️", "category": "카제로스", "is_extreme": False, "is_active": True, "is_pinned": False, "sort_order": 1,
            "available_from": None, "available_until": None,
            "difficulties": {"노말": {"min_level": 1710, "total_slots": 8, "party_split": 4, "gates": 2, "sort_order": 0}, "하드": {"min_level": 1730, "total_slots": 8, "party_split": 4, "gates": 2, "sort_order": 1}}},
    # 엔드 콘텐츠 3종은 2부 실제 값(bot/data/part2_raids.py) — 난이도 4개·긴 이름(나이트메어) 잘림 검수용
    **{raid: {"short_name": short, "icon": icon, "category": cat, "is_extreme": False, "is_active": True, "is_pinned": False, "sort_order": i,
              "available_from": None, "available_until": None,
              "difficulties": {d: {"min_level": lv, "total_slots": 8 if raid == "벨가르딘" else 4, "party_split": 4 if raid == "벨가르딘" else None, "gates": 2,
                                   "sort_order": k, "clear_gold": gold, "min_combat_power": cp, "bound_gold": bound, "party_mode": party_ok}
                               for k, (d, lv, cp, gold, bound, party_ok) in enumerate(PART2_DIFFICULTIES[raid])}}
       for raid, short, icon, cat, i in (("세르카", "세르카", "🌊", "그림자", 0), ("벨가르딘", "벨가르딘", "💀", "그림자", 1), ("지평의 성당", "지평", "⛪", "어비스", 0))},
    "카멘 익스트림": {"short_name": "익스", "icon": "🔥", "category": "익스트림", "is_extreme": True, "is_active": True, "is_pinned": False, "sort_order": 0,
                 "available_from": (now - timedelta(days=2)).isoformat(), "available_until": (now + timedelta(days=12)).isoformat(),
                 "difficulties": {"노말": {"min_level": 1700, "total_slots": 8, "party_split": 4, "gates": 1, "sort_order": 0}, "하드": {"min_level": 1730, "total_slots": 8, "party_split": 4, "gates": 1, "sort_order": 1}}},
}
CATEGORIES = [{"name": "카제로스", "sort_order": 0, "is_extreme": 0}, {"name": "그림자", "sort_order": 1, "is_extreme": 0}, {"name": "어비스", "sort_order": 2, "is_extreme": 0}, {"name": "익스트림", "sort_order": 3, "is_extreme": 1}]
# SHOT_PART2=1 — 운영과 같은 2부 상태: 4막·종막·익스트림 비활성, 전투력이 모자라거나 개편 전 값인 캐릭터, 골드 캐릭터 6개 + 7번째.
# 기본(끔)은 4막·종막을 쓰는 상호작용 점검 스크립트(interact*.py, home_check.py)를 위해 두 레이드를 켜 둔다.
PART2 = os.environ.get("SHOT_PART2") == "1"
if os.environ.get("SHOT_FOUR") == "1":  # 공대에서 난이도 4개가 다 뜨는 경우(measure_party_create.py --four)
    for _r in ("세르카", "벨가르딘"):
        RAIDS[_r]["difficulties"]["노말"]["party_mode"] = True
if PART2:
    for _r in ("아르모체(4막)", "종막", "카멘 익스트림"):
        RAIDS[_r]["is_active"] = False
    CHARS[:] = [
        {"character_name": n, "character_class": c, "item_level": lv, "combat_power": cp, "combat_power_at": at, "account_label": "본계정", "cached_at": CHARS[0]["cached_at"]}
        for n, c, lv, cp, at in (
            ("발키리", "홀리나이트", 1768.3, 9902.4, "2026-12-23 08:00:00"), ("나이트메어도화가", "도화가", 1765.0, 6580.0, "2026-12-23 08:00:00"),
            ("워로드부캐", "워로드", 1742.5, 4080.0, "2026-12-23 08:00:00"), ("트레이서", "트레이서", 1740.0, 3120.8, "2026-12-20 19:00:00"),
            ("소서리스", "소서리스", 1716.7, 2650.0, "2026-12-23 08:00:00"), ("기상술사", "기상술사", 1700.0, 1120.0, "2026-12-23 08:00:00"),
            ("블래스터", "블래스터", 1715.0, 2700.0, "2026-12-23 08:00:00"))]
    if os.environ.get("SHOT_GUIDE") == "1":  # 가이드 사진은 한 화면에 들어오게 세 캐릭터만
        CHARS[:] = [c for c in CHARS if c["character_name"] in ("발키리", "워로드부캐", "소서리스")]
import stub_home; stub_home.register(app, RAIDS, CHARS, PART2)  # 홈 화면 스텁(먼저 등록해 같은 경로의 정적 스텁을 덮는다)

def party(mid, raid, diff, leader, start, status="recruiting", slots=None, memo=None):
    return {"message_id": mid, "channel_id": "c" + mid, "guild_id": "1", "leader_id": leader, "raid_name": raid, "difficulty": diff,
            "proficiency": "숙련", "scheduled_time": start.strftime("%m/%d %H:%M"), "scheduled_datetime": start.isoformat(),
            "total_slots": RAIDS[raid]["difficulties"][diff]["total_slots"], "min_level": RAIDS[raid]["difficulties"][diff]["min_level"],
            "status": status, "memo": memo, "slots": slots or [], "comment_count": 2, "waitlist_count": 1, "created_at": now.isoformat()}

def slot(n, did, name, cls, role): return {"slot_number": n, "discord_id": did, "character_name": name, "character_class": cls, "role": role, "is_guest": False}

PARTIES = [
    party("p1", "아르모체(4막)", "하드", ME, now + timedelta(hours=3), slots=[slot(1, ME, "발키리", "홀리나이트", "support"), slot(2, "222", "리퍼짱", "리퍼", "dps"), slot(3, "333", "버서커", "버서커", "dps")], memo="음성 필수 · 9시 정각 출발"),
    party("p2", "종막", "노말", "222", now + timedelta(days=1, hours=2), slots=[slot(1, "222", "리퍼짱", "리퍼", "dps"), slot(2, "444", "바드님", "바드", "support"), slot(3, "555", "건슬", "건슬링어", "dps"), slot(4, "666", "데헌", "데빌헌터", "dps"), slot(5, "777", "블레", "블레이드", "dps")]),
    party("p3", "카멘 익스트림", "노말", "888", now + timedelta(days=2), slots=[slot(1, "888", "스카", "스카우터", "dps")]),
    party("p4", "세르카", "하드", ME, now - timedelta(hours=5), status="full", slots=[slot(1, ME, "워로드부캐", "워로드", "dps"), slot(2, "222", "리퍼짱", "리퍼", "dps"), slot(3, "444", "바드님", "바드", "support"), slot(4, "555", "건슬", "건슬링어", "dps")]),
]
COMMENTS = [
    {"id": 1, "discord_id": "222", "author_name": "리퍼짱", "content": "9시에 정확히 출발하나요?", "source": "discord", "created_at": now.strftime("%Y-%m-%d %H:%M")},
    {"id": 2, "discord_id": ME, "author_name": "발키리", "content": "네, 5분 전에 모여주세요.", "source": "web", "created_at": now.strftime("%Y-%m-%d %H:%M")},
]
if PART2:
    PARTIES[:] = [
        party("p1", "세르카", "마스터", ME, now + timedelta(hours=3), slots=[slot(1, ME, "발키리", "홀리나이트", "support"), slot(2, "222", "리퍼짱", "리퍼", "dps")], memo="음성 필수 · 9시 정각 출발"),
        party("p2", "벨가르딘", "하드", "222", now + timedelta(days=1, hours=2), slots=[slot(1, "222", "리퍼짱", "리퍼", "dps"), slot(2, "444", "바드님", "바드", "support"), slot(3, "555", "건슬", "건슬링어", "dps")]),
        party("p3", "지평의 성당", "마스터", "888", now + timedelta(days=2), slots=[slot(1, "888", "스카", "스카우터", "dps")]),
        party("p4", "세르카", "나이트메어", "222", now + timedelta(days=1), slots=[slot(1, "222", "리퍼짱", "리퍼", "dps")]),
        party("p5", "벨가르딘", "마스터", "444", now + timedelta(days=1, hours=5), status="closed", slots=[slot(1, "444", "바드님", "바드", "support"), slot(2, "222", "리퍼짱", "리퍼", "dps")]),
        party("p6", "지평의 성당", "하드", ME, now - timedelta(hours=5), slots=[slot(1, ME, "워로드부캐", "워로드", "dps"), slot(2, "444", "바드님", "바드", "support")]),
    ]
INVITES = [{"message_id": "p2", "slot_number": 6, "invited_at": (datetime.utcnow() - timedelta(minutes=12)).strftime("%Y-%m-%dT%H:%M:%S"),
            "raid_name": PARTIES[1]["raid_name"], "difficulty": PARTIES[1]["difficulty"], "proficiency": "숙련", "scheduled_time": PARTIES[1]["scheduled_time"],
            "scheduled_datetime": PARTIES[1]["scheduled_datetime"], "leader_id": "222", "min_level": 1710, "status": "recruiting"}]

def j(x): return JSONResponse(x)
__import__("stub_exp").register(app)  # 원정대·더보기 확장 스텁(앞에 등록된 경로가 이긴다)

@app.get("/api/internal/verify-user")
async def verify(discord_id: str): return j({"discord_id": discord_id, "registered": True})
@app.get("/api/internal/guild-info")
async def guild(): return j({"name": "동물롱장", "icon_url": None})
@app.get("/api/internal/user-characters")
async def uc(discord_id: str): return j([{k: v for k, v in c.items() if k != "account_label"} for c in CHARS])
@app.get("/api/internal/user-characters-grouped")
async def ucg(discord_id: str): return j(CHARS)
@app.get("/api/internal/accounts/list")
async def accounts(discord_id: str): return j([{"id": 1, "label": "본계정", "added_at": now.isoformat(), "masked_key": "eyJ0eXAi****9fQ"}])
@app.get("/api/internal/raids")
async def raids(): return j(RAIDS)
@app.get("/api/internal/raid-categories")
async def cats(): return j(CATEGORIES)
@app.get("/api/internal/support-classes")
async def sup(): return j(["홀리나이트", "바드", "도화가", "발키리"])
@app.get("/api/internal/parties/proficiency-options")
async def prof(): return j([{"value": "트라이", "label": "트라이", "description": "처음 도전"}, {"value": "반숙", "label": "반숙", "description": ""}, {"value": "숙련", "label": "숙련", "description": "완전 숙지"}])
@app.get("/api/internal/parties")
async def parties(guild_id: str): return j(PARTIES)
@app.get("/api/internal/parties/calendar")
async def cal(): return j(PARTIES)
@app.get("/api/internal/parties/{mid}")
async def pdetail(mid: str):
    p = next((p for p in PARTIES if p["message_id"] == mid), None)
    return j(p)
@app.get("/api/internal/parties/{mid}/comments")
async def comments(mid: str): return j(COMMENTS)
@app.get("/api/internal/parties/{mid}/eligibility")
async def elig(mid: str, discord_id: str):
    if PART2:
        from webapp.raid_entry import check_difficulty
        p = next(x for x in PARTIES if x["message_id"] == mid)
        need = RAIDS[p["raid_name"]]["difficulties"][p["difficulty"]]
        seen = [(c, check_difficulty(c, need)) for c in CHARS]
        return j({"can_join": True, "party_split": need["party_split"], "total_slots": p["total_slots"], "gold_done": [], "in_other_party": [], "no_cache": [],
                  "min_level": need["min_level"], "min_combat_power": need["min_combat_power"],
                  "qualifying": [{"name": c["character_name"], "class": c["character_class"], "level": c["item_level"], "note": e["note"]} for c, e in seen if e["ok"]],
                  "level_too_low": [{"name": c["character_name"], "level": c["item_level"], "reason": e["reason"]} for c, e in seen if not e["ok"]]})
    return j({"can_join": True, "qualifying": [{"name": "워로드부캐", "class": "워로드", "level": 1722.5}, {"name": "발키리", "class": "홀리나이트", "level": 1735.0}],
              "party_split": 4, "total_slots": 8, "gold_done": [], "in_other_party": [], "level_too_low": [], "no_cache": [], "min_level": 1710})
@app.get("/api/internal/parties/{mid}/waitlist-status")
async def wl(mid: str, discord_id: str): return j({"on_waitlist": False, "count": 1})
@app.get("/api/internal/parties/{mid}/invitable-users")
async def inv_users(mid: str, discord_id: str): return j({"success": True, "users": [{"discord_id": "999", "representative": "기공사님"}, {"discord_id": "998", "representative": "창술사님"}], "available_slots": [4, 5, 6, 7, 8]})
@app.get("/api/internal/parties/{mid}/switch-eligibility")
async def sw(mid: str, discord_id: str): return j({"can_switch": True, "current_character": "발키리", "candidates": [{"name": "워로드부캐", "level": 1722.5, "class": "워로드", "in_other_party": None}], "gold_done": [], "level_too_low": [], "no_cache": []})
@app.get("/api/internal/completions")
async def comp(discord_id: str, character_name: str): return j({"week_key": "w", "completions": ["아르모체(4막)_하드"] if character_name == "발키리" else []})
@app.get("/api/internal/completions/extreme")
async def ext(discord_id: str): return j({"week_key": "w", "raids": [{"raid_name": "카멘 익스트림", "short_name": "익스", "icon": "🔥", "cleared": False, "character_name": None, "difficulty": None, "difficulties": RAIDS["카멘 익스트림"]["difficulties"], "available_from": RAIDS["카멘 익스트림"]["available_from"], "available_until": RAIDS["카멘 익스트림"]["available_until"]}]})
@app.get("/api/internal/completions/weeks")
async def weeks(discord_id: str): return j({"current_week": "2026-09-23", "weeks": ["2026-09-23", "2026-09-16"]})
@app.get("/api/internal/completions/week")
async def week(discord_id: str, week_key: str): return j({"week_key": week_key, "characters": [{"character_name": "발키리", "character_class": "홀리나이트", "completions": [{"raid_name": "아르모체(4막)", "difficulty": "하드"}, {"raid_name": "종막", "difficulty": "노말"}]}]})
@app.get("/api/internal/raid-selection")
async def sel(discord_id: str, character_name: str): return j({"customized": False, "selected_raids": []})
@app.get("/api/internal/raid-progress")
async def prog(discord_id: str):
    return j({"week_key": "w", "done": 3, "total": 8, "characters": [
        {"character_name": "발키리", "character_class": "홀리나이트", "item_level": 1735.0, "done_count": 2, "total_slots": 3, "remaining": 1},
        {"character_name": "워로드부캐", "character_class": "워로드", "item_level": 1722.5, "done_count": 1, "total_slots": 3, "remaining": 2},
        {"character_name": "소서리스", "character_class": "소서리스", "item_level": 1700.0, "done_count": 0, "total_slots": 2, "remaining": 2}],
        "extreme": [{"raid_name": "카멘 익스트림", "short_name": "익스", "cleared": True, "character_name": "발키리", "difficulty": "하드"}]})
@app.get("/api/internal/my-invites")
async def myinv(discord_id: str): return j(INVITES)
@app.get("/api/internal/user-party-history")
async def hist(discord_id: str, limit: int = 20, offset: int = 0):
    if PART2:
        entries = [{"message_id": m, "raid_name": r, "difficulty": d, "proficiency": "숙련", "scheduled_time": t, "status": "disbanded", "character_name": "발키리", "role": "support",
                    "created_at": now.isoformat(), "total_slots": 4, "memo": None, "leader_id": ME, "members": []}
                   for m, r, d, t in (("h1", "세르카", "마스터", "12/19 21:00"), ("h2", "벨가르딘", "하드", "12/20 20:00"))]
        return j({"entries": entries, "has_more": False, "total_count": len(entries)})
    return j({"entries": [{"message_id": "h1", "raid_name": "종막", "difficulty": "하드", "proficiency": "숙련", "scheduled_time": "09/20 21:00", "status": "disbanded", "character_name": "발키리", "role": "support", "created_at": now.isoformat(), "total_slots": 8, "memo": None, "leader_id": "222",
                          "members": [{"discord_id": "222", "character_name": "리퍼짱", "character_class": "리퍼", "role": "dps"}, {"discord_id": ME, "character_name": "발키리", "character_class": "홀리나이트", "role": "support"}]}], "has_more": False, "total_count": 1})
@app.get("/api/internal/ranking")
async def rank(metric: str = "combat_power", role: str = "dps", limit: int = 100):
    return j({"metric": metric, "role": role, "entries": [
        {"discord_id": ME, "character_name": "발키리", "character_class": "홀리나이트", "item_level": 1735.0, "combat_power": 4300000, "value": 4300000, "rank": 1},
        {"discord_id": "222", "character_name": "리퍼짱", "character_class": "리퍼", "item_level": 1730.0, "combat_power": 4100000, "value": 4100000, "rank": 2},
        {"discord_id": "444", "character_name": "바드님", "character_class": "바드", "item_level": 1720.0, "combat_power": 3900000, "value": 3900000, "rank": 3},
        {"discord_id": "555", "character_name": "건슬", "character_class": "건슬링어", "item_level": 1712.0, "combat_power": 3700000, "value": 3700000, "rank": 4}]})
@app.get("/api/internal/armory-detail")
async def armory(discord_id: str, character_name: str): return j({**ARMORY.get(character_name, _V11["dealer"]), "synced_at": (datetime.utcnow() - timedelta(hours=2)).isoformat()})
@app.get("/api/internal/subscriptions")
async def subs(discord_id: str): return j([{"raid_name": "종막", "difficulty": "전체", "created_at": now.isoformat()}])
@app.get("/api/internal/preferences")
async def prefs(discord_id: str): return j({"pre_notify_hours": 1.0, "choices": [0.0, 0.5, 1.0, 2.0, 3.0, 6.0, 12.0, 24.0]})
@app.get("/api/internal/web-notifications")
async def webn(): return j({"latest_id": 0, "items": []})
@app.get("/api/internal/admin/parties")
async def adm_parties(): return j({"open": PARTIES[:3], "closed": [{**PARTIES[3], "status": "disbanded", "is_live": True}]})
@app.get("/api/internal/admin/status")
async def adm_status(): return j({"is_online": True, "uptime_str": "3일 4시간", "user_count": 22, "active_party_count": 3, "subscription_count": 10, "latency_ms": 41.2})
@app.get("/api/internal/admin/forum-channel")
async def adm_forum(): return j({"forum_channel_id": "700", "forum_channel_name": "공대모집", "channels": [{"id": "700", "name": "공대모집"}]})
@app.get("/api/internal/admin/users")
async def adm_users(): return j([{"discord_id": ME, "representative": "발키리", "character_count": 3, "registered_at": now.isoformat(), "last_sync": now.isoformat(), "last_active_at": now.isoformat(), "is_admin": True}])
@app.get("/api/internal/admin/raids/references")
async def adm_refs(): return j({"parties_live": 1, "parties_all": 2, "party_history": 12, "raid_completions": 88, "raid_subscriptions": 3, "character_raid_selection": 5, "notification_logs": 4})
@app.get("/api/internal/job-classes")
async def jobs(): return j([{"name": "홀리나이트", "is_support": 1}, {"name": "워로드", "is_support": 0}, {"name": "바드", "is_support": 1}, {"name": "리퍼", "is_support": 0}])

__import__("stub_party").install(globals())  # 공대 화면용 데이터(여러 상태의 공대·요약·이력)
import stub_admin; stub_admin.register(app, globals())  # 관리 화면용 응답(새 파일)

# ── ED: 캘린더 일정 옮기기 + 알림 격자 (catch_all보다 앞에 있어야 잡힌다) ──
@app.get("/api/internal/calendar-move/movable")
async def ed_movable(guild_id: str, discord_id: str, start: str, end: str):
    return j([{"message_id": p["message_id"], "scheduled_datetime": p["scheduled_datetime"],
               "member_count": sum(1 for s in p["slots"] if s["discord_id"] != p["leader_id"])}
              for p in PARTIES if p["leader_id"] == discord_id and p["status"] not in ("disbanded", "expired")])
@app.post("/api/internal/parties/{mid}/reschedule")
async def ed_reschedule(mid: str, request: Request):
    body = await request.json()
    dt = datetime.fromisoformat(body["scheduled_datetime"]).replace(tzinfo=KST)
    if dt < datetime.now(KST):
        return j({"success": False, "reason": "과거 날짜로는 변경할 수 없습니다."})
    return j({"success": True, "reason": None, "scheduled_time": dt.strftime("%m/%d %H:%M")})
@app.post("/api/internal/subscriptions")
async def ed_sub_add(request: Request): return j({"success": True})
@app.post("/api/internal/subscriptions/remove")
async def ed_sub_remove(request: Request): return j({"success": True})

@app.api_route("/api/internal/{rest:path}", methods=["GET", "POST"])
async def catch_all(rest: str, request: Request):
    return j({"success": True} if request.method == "POST" else {})


# ── 공대 자리 배치(A) — 저장하면 스텁 공대 자리도 실제로 바뀌게(화면 새로 받기 확인용). catch_all보다 앞에 끼운다. ──
PA_CALLS = {"arrange": [], "invite": []}


async def _pa_arrange(mid: str, request: Request):
    body = await request.json()
    PA_CALLS["arrange"].append(body)
    p = next((x for x in PARTIES if x["message_id"] == mid), None)
    if not p:
        return j({"success": False, "reason": "파티를 찾을 수 없습니다."})
    by_id = {s["discord_id"]: s for s in p["slots"]}
    if {v for v in body["slots"].values() if v} != set(by_id):
        return j({"success": False, "reason": "공대 인원이 바뀌었습니다. 새로 불러온 뒤 다시 배치해 주세요."})
    p["slots"] = sorted(({**by_id[v], "slot_number": int(k)} for k, v in body["slots"].items() if v), key=lambda s: s["slot_number"])
    return j({"success": True, "reason": None, "changed": 1})


async def _pa_invite(mid: str, request: Request):
    PA_CALLS["invite"].append(await request.json())
    return j({"success": True, "reason": None})


async def _pa_calls():
    return j(PA_CALLS)


for _path, _fn, _methods in (("/api/internal/parties/{mid}/arrange", _pa_arrange, ["POST"]),
                             ("/api/internal/parties/{mid}/invite", _pa_invite, ["POST"]),
                             ("/api/internal/_pa_calls", _pa_calls, ["GET"])):
    app.add_api_route(_path, _fn, methods=_methods)
    app.router.routes.insert(0, app.router.routes.pop())  # catch_all보다 먼저 맞게

# ── B: 원정대 순서 + 골드 캐릭터 (order_check.py) ──
# catch_all보다 먼저 맞도록 맨 앞으로 옮긴다. SHOT_ORDER_MANY=1이면 캐릭터를 8개로 늘린다(6개 한도 확인용).
if os.environ.get("SHOT_ORDER_MANY") == "1":
    for _n, _c, _l in (("나이트메어도화가", "도화가", 1690.0), ("기상술사", "기상술사", 1680.0), ("블래스터", "블래스터", 1670.0),
                       ("데빌헌터", "데빌헌터", 1660.0), ("작은별", "바드", 1640.0)):
        CHARS.append({"character_name": _n, "character_class": _c, "item_level": _l, "account_label": "부계정", "cached_at": CHARS[0]["cached_at"]})
_ORDER_STATE = {"saved": False, "gold": {CHARS[0]["character_name"]} if os.environ.get("SHOT_ORDER_MANY") == "1" else set()}
if PART2:
    _ORDER_STATE["gold"] = {c["character_name"] for c in CHARS[:6]}


@app.get("/api/internal/char-order")
async def char_order(discord_id: str):
    return j({"saved": _ORDER_STATE["saved"], "representative": CHARS[0]["character_name"], "gold_count": len(_ORDER_STATE["gold"]), "gold_limit": 6,
              "characters": [{"character_name": c["character_name"], "is_gold": c["character_name"] in _ORDER_STATE["gold"]} for c in CHARS]})


@app.put("/api/internal/char-order")
async def char_order_save(request: Request):
    body = await request.json()
    _ORDER_STATE["saved"] = True
    _ORDER_STATE["gold"] = set(body.get("gold") or [])
    order = body.get("order") or []
    CHARS.sort(key=lambda c: order.index(c["character_name"]) if c["character_name"] in order else 999)
    for c in CHARS:
        c["is_gold"] = c["character_name"] in _ORDER_STATE["gold"]
    return j({"success": True})


for _c in CHARS:
    _c["is_gold"] = _c["character_name"] in _ORDER_STATE["gold"]
for _ in range(2):
    app.router.routes.insert(0, app.router.routes.pop())
# ── 2부 대비(관리 › 2부 대비) — catch_all보다 앞에 끼운다 ──
__import__("stub_part2").register(app)

# ── F4 공지 → 레이드 초안(관리 › 레이드 맨 위 카드) ── catch_all보다 먼저 맞도록 맨 앞에 끼운다
def _f4_drafts():
    link = "https://lostark.game.onstove.com/News/Notice/Views/13700"
    return [
        {"id": 1, "notice_link": link, "notice_title": "12월 2일(수) 업데이트 내역 안내", "kind": "new", "raid_name": "아브렐가",
         "status": "pending", "created_at": now.isoformat(),
         "payload": {"name": "아브렐가", "short_name": "아브렐가", "icon": "⚔️", "category": "그림자", "category_is_new": False,
                     "full_name": "심연의 군주, 아브렐가", "gates": 3, "total_slots": 8, "party_split": 4, "available_until": None,
                     "difficulties": [{"difficulty": "노말", "min_level": 1720, "clear_gold": 32000},
                                      {"difficulty": "하드", "min_level": 1740, "clear_gold": 41500},
                                      {"difficulty": "나이트메어", "min_level": None, "clear_gold": None}]},
         "evidence": {"name": "그림자 레이드 '심연의 군주, 아브렐가'가 새롭게 오픈됩니다.", "category": "그림자 레이드 '심연의 군주, 아브렐가'가 새롭게 오픈됩니다.",
                      "level:노말": "입장 가능 아이템 레벨 : 노말 1720, 하드 1740", "level:하드": "입장 가능 아이템 레벨 : 노말 1720, 하드 1740",
                      "gold:노말": "노말 | 1720 | 32,000 골드", "gold:하드": "하드 | 1740 | 41,500 골드", "gates": "1관문, 2관문, 3관문으로 구성"}},
        {"id": 2, "notice_link": link, "notice_title": "1월 7일(수) 업데이트 내역 안내", "kind": "new", "raid_name": "잊힌 왕좌 나이트메어 원정 아주 긴 이름",
         "status": "pending", "created_at": now.isoformat(),
         "payload": {"name": "잊힌 왕좌 나이트메어 원정 아주 긴 이름", "short_name": "잊힌 왕좌", "icon": "⚔️", "category": "심연", "category_is_new": True,
                     "gates": None, "total_slots": 8, "party_split": 4, "available_until": None,
                     "difficulties": [{"difficulty": "노말", "min_level": 1750, "clear_gold": None}]},
         "evidence": {"name": "심연 레이드 '잊힌 왕좌 나이트메어 원정 아주 긴 이름'이 추가됩니다.", "level:노말": "노말 난이도 입장 아이템 레벨 1750"}},
        {"id": 3, "notice_link": link, "notice_title": "업데이트 내역 안내", "kind": "change", "raid_name": "종막",
         "status": "pending", "created_at": now.isoformat(),
         "payload": {"name": "종막", "gates": None, "total_slots": 8, "party_split": 4,
                     "changes": [{"difficulty": "하드", "add": False, "min_level": 1730, "clear_gold": 52000, "current_level": 1730, "current_gold": 48000}]},
         "evidence": {"gold:하드": "하드 | 1730 | 52,000 골드"}},
        {"id": 4, "notice_link": link, "notice_title": "익스트림 레이드 운영 종료 안내", "kind": "end", "raid_name": "카멘 익스트림",
         "status": "pending", "created_at": now.isoformat(),
         "payload": {"name": "카멘 익스트림", "available_from": None, "available_until": "2026-12-10T06:00:00+09:00", "current_until": None},
         "evidence": {"name": "익스트림 레이드 '카멘 익스트림' 운영이 종료됩니다.", "until": "운영 기간 : 12월 10일(수) 오전 6:00까지"}},
    ]


async def _f4_list(discord_id: str):
    import os as _os
    return j({"items": [] if _os.environ.get("STUB_F4_EMPTY") else _f4_drafts()})


app.add_api_route("/api/internal/admin/raid-drafts", _f4_list, methods=["GET"])
app.router.routes.insert(0, app.router.routes.pop())


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="127.0.0.1", port=int(__import__("os").environ.get("SHOT_BOT_PORT", "8765")), log_level="warning")
