"""홈 화면용 스텁 엔드포인트 — 숙제 체크가 실제로 상태를 바꾸도록 메모리에 들고 있는다.
stub_bot.py가 RAIDS·CHARS 정의 직후 register(app, RAIDS, CHARS)로 불러온다(먼저 등록돼야 같은 경로의 정적 스텁을 덮는다)."""
from datetime import datetime, timedelta, timezone

from fastapi import Request
from fastapi.responses import JSONResponse

KST = timezone(timedelta(hours=9))


def _real_responses():
    """SHOT_REAL_HOME=<파일> — 운영 봇에서 받은 응답(한 줄에 JSON 하나: raid-check-summary, loa/overview, loa/prices)을
    그대로 돌려준다. 가짜 데이터로는 안 보이는 것(긴 난이도 이름, 난이도 4개)을 화면에서 확인하는 용도.
    파일에는 실제 캐릭터 이름이 들어 있으니 리포 밖(scratchpad)에 둘 것."""
    import json
    import os
    path = os.environ.get("SHOT_REAL_HOME")
    if not path:
        return None
    lines = [ln for ln in open(path, encoding="utf-8").read().splitlines() if ln.strip()]
    keys = ["raid-check-summary", "loa/overview", "loa/prices"]
    return {k: json.loads(v) for k, v in zip(keys, lines)}


def register(app, RAIDS, CHARS, part2=False):
    from webapp.raid_entry import check_difficulty, weekly_gold  # 봇과 같은 판정·골드 함수
    now = datetime.now(KST)
    real = _real_responses()
    if real:
        for path, body in real.items():
            app.add_api_route(f"/api/internal/{path}", (lambda b: (lambda: JSONResponse(b)))(body), methods=["GET"])
    done = {c["character_name"]: set() for c in CHARS}
    if part2:
        done["발키리"] = {"벨가르딘_마스터"}
        done["워로드부캐"] = {"세르카_노말"}
        done["블래스터"] = {"세르카_하드"}
    else:
        done.update({"발키리": {"아르모체(4막)_하드"}, "워로드부캐": {"종막_노말"}})
    ext = {"cleared": None}
    # 난이도 저장값(봇 raid_difficulty_prefs) — 계약: applicable_raids[].preferred_difficulty, POST /raid-difficulty-pref
    prefs = {("소서리스", "아르모체(4막)"): "노말"}

    def live():
        return [(n, i) for n, i in RAIDS.items() if i["is_active"] and not i["is_extreme"]]

    def applicable(c):
        out = []
        for name, info in live():
            diffs = [d for d, v in info["difficulties"].items() if check_difficulty(c, v)["ok"]]
            if diffs:
                out.append({"raid_name": name, "short_name": info["short_name"], "icon": info["icon"], "category": info["category"],
                            "difficulties": diffs, "difficulty_gold": {d: info["difficulties"][d].get("clear_gold") for d in diffs}})
        return out

    def power_state(c):
        note, locked = None, []
        for name, info in live():
            for d, v in info["difficulties"].items():
                e = check_difficulty(c, v)
                if e["ok"]:
                    note = note or e["note"]
                elif e["cp_short"] and not e["level_short"]:
                    locked.append({"raid_name": name, "difficulty": d, "reason": e["reason"]})
        return {"power_note": note, "power_locked": locked}

    def with_prefs(char_name, raids):
        for r in raids:
            p = prefs.get((char_name, r["raid_name"]))
            r["preferred_difficulty"] = p if p in r["difficulties"] else None
        return raids

    def char_row(c):
        app_raids = with_prefs(c["character_name"], applicable(c))
        mine = done.setdefault(c["character_name"], set())
        done_raids = {k.rsplit("_", 1)[0] for k in mine}
        role = "gold" if not part2 or c.get("is_gold") else "bound"
        gold = weekly_gold([RAIDS[k.rsplit("_", 1)[0]]["difficulties"][k.rsplit("_", 1)[1]] for k in mine],
                           [[RAIDS[r["raid_name"]]["difficulties"][d] for d in r["difficulties"]] for r in app_raids if r["raid_name"] not in done_raids], role)
        # 서포터 직업은 공대 화면 점검(interact_party.py)이 역할 추론을 확인하므로 실제 직업대로
        return {**c, "is_support": c["character_class"] in ("홀리나이트", "바드", "도화가"), "completions": sorted(mine), "selection": {"customized": False, "selected_raids": []},
                "applicable_raids": app_raids, "visible_raid_names": [r["raid_name"] for r in app_raids], **power_state(c),
                "done_count": len(done_raids), "total_slots": len(app_raids), "gold_role": role, "gold_left": gold["left"],
                **{f"gold_{k}": gold[k] for k in ("earned", "total", "earned_bound", "total_bound")}}

    def extreme_payload():
        if not RAIDS["카멘 익스트림"]["is_active"]:
            return []
        info = RAIDS["카멘 익스트림"]
        c = ext["cleared"]
        return [{"raid_name": "카멘 익스트림", "short_name": "익스", "icon": info["icon"], "available_from": info["available_from"],
                 "available_until": info["available_until"], "difficulties": info["difficulties"],
                 "cleared": c is not None, "character_name": c[0] if c else None, "difficulty": c[1] if c else None}]

    @app.get("/api/internal/raid-check-summary")
    async def summary(discord_id: str):
        rows = [char_row(c) for c in CHARS]
        return JSONResponse({"week_key": "w", "characters": rows, "raids": RAIDS, "categories": [], "support_classes": [],
                             "extreme": extreme_payload(),
                             "gold": {k: sum(r[f"gold_{k}"] for r in rows) for k in ("earned", "total", "earned_bound", "total_bound")},
                             "gold_designated": sum(1 for r in rows if r.get("is_gold")), "gold_limit": 6, "gold_raids_per_week": 2})

    @app.post("/api/internal/raid-difficulty-pref")
    async def difficulty_pref(request: Request):
        b = await request.json()
        c = next((c for c in CHARS if c["character_name"] == b.get("character_name")), None)
        r = next((r for r in applicable(c) if r["raid_name"] == b.get("raid_name")), None) if c else None
        d = b.get("difficulty")
        if r is None or (d is not None and d not in r["difficulties"]):
            return JSONResponse({"success": False, "reason": "그 캐릭터는 이 난이도에 갈 수 없습니다."}, status_code=400)
        if d is None:
            prefs.pop((c["character_name"], r["raid_name"]), None)
        else:
            prefs[(c["character_name"], r["raid_name"])] = d
        return JSONResponse({"success": True, "difficulty": d})

    @app.get("/api/internal/completions")
    async def completions(discord_id: str, character_name: str):
        return JSONResponse({"week_key": "w", "completions": sorted(done.get(character_name, set()))})

    @app.post("/api/internal/completions/toggle")
    async def toggle(request: Request):
        b = await request.json()
        key = f"{b['raid_name']}_{b['difficulty']}"
        mine = done.setdefault(b["character_name"], set())
        if key in mine:
            mine.discard(key)
            return JSONResponse({"success": True, "completed": False})
        for k in [k for k in mine if k.rsplit("_", 1)[0] == b["raid_name"]]:
            mine.discard(k)
        mine.add(key)
        return JSONResponse({"success": True, "completed": True})

    @app.get("/api/internal/completions/extreme")
    async def extreme_status(discord_id: str):
        return JSONResponse({"week_key": "w", "raids": extreme_payload()})

    @app.post("/api/internal/completions/extreme/set")
    async def extreme_set(request: Request):
        b = await request.json()
        ext["cleared"] = (b["character_name"], b["difficulty"])
        return JSONResponse({"success": True})

    @app.post("/api/internal/completions/extreme/clear")
    async def extreme_clear(request: Request):
        ext["cleared"] = None
        return JSONResponse({"success": True})

    @app.get("/api/internal/loa/overview")
    async def overview(discord_id: str):
        return JSONResponse({
            "available": True, "reason": None, "fetched_at": now.isoformat(),
            "maintenance": {"active": True, "title": f"{now.month}월 {now.day}일 정기 점검 안내", "starts_at": now.replace(hour=6, minute=0).isoformat(),
                            "ends_at": now.replace(hour=10, minute=0).isoformat(), "link": "https://example.com/notice"},
            "notices": [],
            "events": [{"title": "이벤트 A", "thumbnail": "", "link": "https://example.com/a", "start": now.isoformat(), "end": (now + timedelta(days=3)).isoformat()},
                       {"title": "이벤트 B", "thumbnail": "", "link": "https://example.com/b", "start": now.isoformat(), "end": (now + timedelta(days=12)).isoformat()},
                       {"title": "이벤트 C", "thumbnail": "", "link": "", "start": now.isoformat(), "end": (now + timedelta(days=20)).isoformat()}]})

    @app.get("/api/internal/loa/prices")
    async def prices():
        def hist(vals):
            return [{"date": f"2026-11-{10 + i}", "avg": v} for i, v in enumerate(vals)]
        return JSONResponse({"available": True, "fetched_at": now.isoformat(), "items": [
            {"id": 1, "name": "재련 재료 A", "icon": "", "current": 105, "yday_avg": 92, "change_pct": 13.6, "history": hist([95, 92, 94, 99, 108, 104, 112])},
            {"id": 2, "name": "재련 재료 B", "icon": "", "current": 90, "yday_avg": 99, "change_pct": -9.5, "history": hist([110, 104, 118, 100, 94, 90, 90])},
            {"id": 3, "name": "보석 (경매장 최저)", "icon": "", "current": 1500, "yday_avg": 1420, "change_pct": 5.5, "history": hist([1380, 1400, 1450, 1430, 1460, 1480, 1500])},
            # 원정대 점검(exp_check.py)의 계산기 시세 채우기가 고르는 항목 — 홈 스텁이 먼저 등록돼 stub_exp 값을 덮으므로 여기에도 둔다
            {"id": 4, "name": "유물 각인서 · 원한", "icon": "", "current": 143000, "yday_avg": 139000, "change_pct": 2.9, "history": hist([139000, 140000, 141000, 139500, 142000, 142500, 143000])}]})
