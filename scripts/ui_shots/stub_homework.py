"""숙제 묶음 저장 화면 점검용 스텁 — stub_bot.py의 앱에 /homework/batch·/homework/admin-week를 맨 앞에 끼워 띄운다.
(stub_bot.py 끝의 catch_all보다 먼저 잡혀야 해서 그 파일을 고치지 않고 라우트 순서만 바꾼다.)
본인 모드는 stub_home의 상태(/completions·/completions/toggle)를 그대로 써서 홈 화면과 맞는다.
사용: python stub_homework.py (SHOT_BOT_PORT) — interact_homework.py가 띄운다."""
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import httpx  # noqa: E402
from fastapi import Request  # noqa: E402
from fastapi.responses import JSONResponse  # noqa: E402

import stub_bot  # noqa: E402

app = stub_bot.app
CALLS: list[dict] = []
# 관리자 격자 — 유저별 {주차: {캐릭터: set("레이드_난이도")}}
ADMIN_DONE: dict[str, dict[str, set[str]]] = {"버서커": {"종막_노말", "아르모체(4막)_하드"}, "버서커부캐": {"세르카_노말"}}


async def _self_call(method: str, path: str, **kw):
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://stub") as c:
        return (await c.request(method, path, **kw)).json()


async def batch(request: Request):
    b = await request.json()
    CALLS.append(b)
    results = []
    if b.get("target_discord_id"):
        results = [None] * len(b["items"])
        for i in sorted(range(len(b["items"])), key=lambda i: b["items"][i]["done"]):  # 해제 먼저(봇과 같게)
            it = b["items"][i]
            mine = ADMIN_DONE.setdefault(it["character_name"], set())
            key = f"{it['raid_name']}_{it['difficulty']}"
            if it["raid_name"] == "카멘 익스트림" and it["done"]:  # 일부 실패 재현용
                results[i] = {**it, "success": False, "changed": False, "reason": "익스트림은 원정대 단위 주 1회입니다."}
                continue
            changed = (key in mine) != it["done"]
            (mine.add if it["done"] else mine.discard)(key)
            results[i] = {**it, "success": True, "changed": changed, "reason": None}
    else:
        for it in b["items"]:
            if it["character_name"] == "소서리스" and it["raid_name"] == "세르카":  # 일부 실패 재현용
                results.append({**it, "success": False, "changed": False, "reason": "저장하지 못했습니다."})
                continue
            cur = await _self_call("GET", "/api/internal/completions", params={"discord_id": b["discord_id"], "character_name": it["character_name"]})
            key = f"{it['raid_name']}_{it['difficulty']}"
            if (key in cur["completions"]) == it["done"]:
                results.append({**it, "success": True, "changed": False, "reason": None})
                continue
            await _self_call("POST", "/api/internal/completions/toggle", json={"discord_id": b["discord_id"], **{k: it[k] for k in ("character_name", "raid_name", "difficulty")}})
            results.append({**it, "success": True, "changed": True, "reason": None})
    failed = sum(1 for r in results if not r["success"])
    return JSONResponse({"success": failed < len(results), "reason": None, "results": results, "failed": failed,
                         "saved": sum(1 for r in results if r["changed"]), "week_key": b.get("week_key") or "w"})


async def admin_week(discord_id: str, target_discord_id: str, week_key: str | None = None):
    return JSONResponse({"success": True, "week_key": week_key, "completions": {k: sorted(v) for k, v in ADMIN_DONE.items()}})


async def calls():
    return JSONResponse(CALLS)


before = len(app.router.routes)
app.add_api_route("/api/internal/homework/batch", batch, methods=["POST"])
app.add_api_route("/api/internal/homework/admin-week", admin_week, methods=["GET"])
app.add_api_route("/_stub/homework-calls", calls, methods=["GET"])
new = app.router.routes[before:]
del app.router.routes[before:]
app.router.routes[0:0] = new

if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="127.0.0.1", port=int(os.environ.get("SHOT_BOT_PORT", "8765")), log_level="warning")
