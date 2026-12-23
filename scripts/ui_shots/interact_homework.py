"""숙제 문지르기·관리자 숙제 격자 실제 조작 점검 — 마우스로 3칸 문지르기 → 요청 1번, 되돌리기, 한 번 클릭은 그대로,
레이드별 칩 문지르기, 휴대폰 길게 누르기(CDP 터치) vs 빠른 스와이프, 관리자 격자 칸 고치기 → 저장 1번.
사용: SHOT_BOT_PORT=8789 SHOT_WEB_PORT=8790 python interact_homework.py  → out/interact-homework/*.jpg + PASS/FAIL"""
import base64, io, json, os, subprocess, sys, time, urllib.request
from pathlib import Path
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8")
HERE = Path(__file__).parent
ROOT = str(Path(__file__).resolve().parents[2])
OUT = HERE / "out" / "interact-homework"
OUT.mkdir(parents=True, exist_ok=True)
SECRET = "shot-secret"
BOT_PORT = os.environ.get("SHOT_BOT_PORT", "8765")
WEB_PORT = os.environ.get("SHOT_WEB_PORT", "8766")
ENV = {**os.environ, "SHOT_BOT_PORT": BOT_PORT, "DISCORD_CLIENT_ID": "x", "DISCORD_CLIENT_SECRET": "x", "DISCORD_REDIRECT_URI": f"http://127.0.0.1:{WEB_PORT}/callback",
       "BOT_API_BASE_URL": f"http://127.0.0.1:{BOT_PORT}", "BOT_API_WEBAPP_KEY": "k", "DISCORD_GUILD_ID": "1", "SESSION_SECRET": SECRET,
       "SESSION_HTTPS_ONLY": "false", "ADMIN_DISCORD_IDS": "111", "NOTIFICATION_DB_PATH": str(HERE / "out" / "notif-hw.db"), "PYTHONIOENCODING": "utf-8"}
BASE = f"http://127.0.0.1:{WEB_PORT}"
results = []


def check(name, ok, detail=""):
    results.append((name, ok))
    print(("PASS " if ok else "FAIL ") + name + (f"  ({detail})" if detail else ""))


def wait(url, tries=60):
    for _ in range(tries):
        try:
            urllib.request.urlopen(url, timeout=1); return True
        except Exception:
            time.sleep(0.5)
    return False


def tile(char, raid):
    return f'[data-hw-panel="char"] .hw-tile[data-char="{char}"][data-raid="{raid}"]'


def center(page, sel):
    b = page.locator(sel).first.bounding_box()
    return b["x"] + b["width"] / 2, b["y"] + b["height"] / 2


stub = subprocess.Popen([sys.executable, str(HERE / "stub_homework.py")], env=ENV, cwd=str(HERE), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
web = subprocess.Popen([sys.executable, "-m", "uvicorn", "webapp.main:app", "--host", "127.0.0.1", "--port", WEB_PORT, "--log-level", "warning"],
                       cwd=ROOT, env=ENV, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
try:
    assert wait(f"http://127.0.0.1:{BOT_PORT}/api/internal/raids") and wait(f"{BASE}/health")
    from itsdangerous import TimestampSigner
    cookie = TimestampSigner(SECRET).sign(base64.b64encode(json.dumps({"user": {"discord_id": "111", "username": "발키리", "is_admin": True, "avatar_url": None, "admin_mode": True}}).encode())).decode()
    from playwright.sync_api import sync_playwright
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        ctx = browser.new_context(viewport={"width": 1280, "height": 900})
        ctx.add_cookies([{"name": "session", "value": cookie, "domain": "127.0.0.1", "path": "/"}])
        page = ctx.new_page()
        errors, reqs = [], []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.on("request", lambda r: reqs.append((r.method, r.url.replace(BASE, ""), r.post_data)) if r.method == "POST" else None)
        page.goto(BASE + "/main", wait_until="networkidle"); page.wait_for_timeout(300)
        page.evaluate("() => { try { localStorage.removeItem('loa.homeHw'); } catch (e) {} }")
        page.reload(wait_until="networkidle"); page.wait_for_timeout(300)

        # 1) 마우스로 3칸 문지르기: 발키리 종막 → 세르카 → 워로드부캐 세르카(아래 줄). 발키리 4막은 이미 완료.
        path = [tile("발키리", "종막"), tile("발키리", "세르카"), tile("워로드부캐", "세르카")]
        check("문지르기 전 세 칸 모두 미완료", all(page.get_attribute(s, "data-done") == "" for s in path))
        x, y = center(page, path[0] + " .hw-hit")
        page.mouse.move(x, y); page.mouse.down()
        for s in path[1:]:
            nx, ny = center(page, s + " .hw-hit")
            page.mouse.move(nx, ny, steps=8)
        page.screenshot(path=str(OUT / "1-scrubbing.jpg"), quality=70)
        page.mouse.up()
        page.wait_for_timeout(900)
        batch = [r for r in reqs if r[1] == "/raid-check/batch"]
        toggles = [r for r in reqs if r[1] == "/raid-check/toggle"]
        check("손을 떼면 요청 1번(/raid-check/batch), 한 칸 토글 요청 없음", len(batch) == 1 and not toggles, f"batch={len(batch)} toggle={len(toggles)}")
        sent = json.loads(batch[0][2])["items"] if batch else []
        check("묶음에 3칸이 모두 완료로", [(i["character_name"], i["raid_name"], i["done"]) for i in sent] ==
              [("발키리", "종막", True), ("발키리", "세르카", True), ("워로드부캐", "세르카", True)], str(sent))
        check("세 칸이 완료로 그려짐", all(page.get_attribute(s, "data-done") for s in path))
        check("발키리 줄 진행률 3/N", page.locator('[data-hw-panel="char"] [data-row="발키리"] [data-char-count]').inner_text().startswith("3/"))
        toast = page.locator("#toast-container .toast").last
        check("토스트에 '3칸 완료' + 되돌리기", "3칸 완료" in toast.inner_text() and toast.locator("button").count() >= 1, toast.inner_text())
        page.screenshot(path=str(OUT / "2-after-scrub.jpg"), quality=70)

        # 2) 되돌리기 → 요청 1번 더, 원래 상태
        reqs.clear()
        toast.locator("button", has_text="되돌리기").click()
        page.wait_for_timeout(900)
        check("되돌리기도 요청 1번", len([r for r in reqs if r[1] == "/raid-check/batch"]) == 1)
        check("되돌린 뒤 세 칸 다시 미완료", all(page.get_attribute(s, "data-done") == "" for s in path))

        # 3) 한 번 클릭은 지금처럼 한 칸 토글
        reqs.clear()
        page.click(path[0] + " .hw-hit"); page.wait_for_timeout(700)
        check("한 번 클릭 = /raid-check/toggle 1번, 묶음 없음", [r[1] for r in reqs] == ["/raid-check/toggle"], str([r[1] for r in reqs]))
        check("클릭한 칸만 완료", page.get_attribute(path[0], "data-done") != "" and page.get_attribute(path[1], "data-done") == "")

        # 4) 켜진 칸에서 시작하면 지나간 칸을 끈다 (발키리 종막(켜짐) → 4막(켜짐))
        reqs.clear()
        a, b = tile("발키리", "종막"), tile("발키리", "아르모체(4막)")
        x, y = center(page, a + " .hw-hit"); page.mouse.move(x, y); page.mouse.down()
        nx, ny = center(page, b + " .hw-hit"); page.mouse.move(nx, ny, steps=6); page.mouse.up(); page.wait_for_timeout(900)
        sent = json.loads([r for r in reqs if r[1] == "/raid-check/batch"][0][2])["items"]
        check("켜진 칸에서 시작 → 모두 끔", [i["done"] for i in sent] == [False, False] and page.get_attribute(a, "data-done") == "" and page.get_attribute(b, "data-done") == "", str(sent))

        # 5) 일부 실패: 소서리스 세르카는 스텁이 실패시킨다 → 흔들고 원래대로, 나머지는 저장
        reqs.clear()
        s1, s2 = tile("소서리스", "아르모체(4막)"), tile("소서리스", "세르카")
        page.locator(s2).scroll_into_view_if_needed(); page.wait_for_timeout(200)  # 레이드가 늘면 아래 줄이 화면 밖일 수 있다
        x, y = center(page, s1 + " .hw-hit"); page.mouse.move(x, y); page.mouse.down()
        nx, ny = center(page, s2 + " .hw-hit"); page.mouse.move(nx, ny, steps=6); page.mouse.up(); page.wait_for_timeout(200)
        shook = page.evaluate(f"() => document.querySelector('{s2}').classList.contains('is-err')")
        page.wait_for_timeout(800)
        check("실패한 칸은 흔들고 원래대로, 성공한 칸은 유지", shook and page.get_attribute(s2, "data-done") == "" and page.get_attribute(s1, "data-done") != "")
        check("실패 토스트에 실패 칸 수", "1칸은 저장하지 못했습니다" in page.locator("#toast-container .toast").last.inner_text(), page.locator("#toast-container .toast").last.inner_text())

        # 6) 레이드별 보기(칩)에서도 문지르기
        page.click('[data-hw-view="raid"]'); page.wait_for_timeout(200)
        chips = page.locator('[data-hw-panel="raid"] [data-hw-raid="세르카"] .hw-chip')
        check("세르카 칩 3개", chips.count() == 3, str(chips.count()))
        reqs.clear()
        boxes = [chips.nth(i).bounding_box() for i in range(2)]
        page.mouse.move(boxes[0]["x"] + 10, boxes[0]["y"] + boxes[0]["height"] / 2); page.mouse.down()
        page.mouse.move(boxes[1]["x"] + 10, boxes[1]["y"] + boxes[1]["height"] / 2, steps=6); page.mouse.up(); page.wait_for_timeout(900)
        sent = [json.loads(r[2])["items"] for r in reqs if r[1] == "/raid-check/batch"]
        check("칩 문지르기도 요청 1번에 2칸", len(sent) == 1 and len(sent[0]) == 2, str(sent))
        check("칩과 캐릭터별 칸이 같이 바뀜", page.get_attribute(tile("발키리", "세르카"), "data-done") != "")
        page.screenshot(path=str(OUT / "3-chips.jpg"), quality=70)
        page.click('[data-hw-view="char"]')
        check("홈 JS 오류 없음", not errors, "; ".join(errors))
        ctx.close()

        # 7) 휴대폰: 빠른 스와이프는 문지르기 아님(스크롤), 0.35초 길게 누른 뒤 움직이면 문지르기
        m = browser.new_context(viewport={"width": 390, "height": 844}, has_touch=True, is_mobile=True, device_scale_factor=2)
        m.add_cookies([{"name": "session", "value": cookie, "domain": "127.0.0.1", "path": "/"}])
        mp = m.new_page()
        mreqs = []
        mp.on("request", lambda r: mreqs.append(r.url.replace(BASE, "")) if r.method == "POST" else None)
        mp.goto(BASE + "/main", wait_until="networkidle"); mp.wait_for_timeout(300)
        cdp = m.new_cdp_session(mp)

        def touch(kind, pts):
            cdp.send("Input.dispatchTouchEvent", {"type": kind, "touchPoints": [{"x": px, "y": py} for px, py in pts]})

        t1, t2 = tile("워로드부캐", "아르모체(4막)"), tile("워로드부캐", "세르카")
        mp.locator(t1).scroll_into_view_if_needed(); mp.wait_for_timeout(200)
        ax, ay = center(mp, t1 + " .hw-hit"); bx, by = center(mp, t2 + " .hw-hit")
        before = mp.evaluate("() => window.scrollY")
        touch("touchStart", [(ax, ay)])
        for k in range(1, 9):
            touch("touchMove", [(ax, ay - k * 12)]); mp.wait_for_timeout(16)
        touch("touchEnd", []); mp.wait_for_timeout(700)
        check("휴대폰 빠른 스와이프는 저장 요청 없음", not [u for u in mreqs if u.startswith("/raid-check/")], str(mreqs))
        mp.evaluate(f"() => window.scrollTo(0, {before})"); mp.wait_for_timeout(200)
        ax, ay = center(mp, t1 + " .hw-hit"); bx, by = center(mp, t2 + " .hw-hit")
        was = (mp.get_attribute(t1, "data-done"), mp.get_attribute(t2, "data-done"))
        touch("touchStart", [(ax, ay)]); mp.wait_for_timeout(450)
        for k in range(1, 11):
            touch("touchMove", [(ax + (bx - ax) * k / 10, ay + (by - ay) * k / 10)]); mp.wait_for_timeout(16)
        mp.screenshot(path=str(OUT / "4-mobile-scrub.jpg"), quality=70)
        touch("touchEnd", []); mp.wait_for_timeout(900)
        b_reqs = [u for u in mreqs if u == "/raid-check/batch"]
        now = (mp.get_attribute(t1, "data-done"), mp.get_attribute(t2, "data-done"))
        check("휴대폰 길게 누르고 문지르기 → 요청 1번, 두 칸 바뀜", len(b_reqs) == 1 and [bool(v) for v in now] == [not was[0]] * 2, f"{mreqs} {was}->{now}")
        check("한 칸 토글 요청이 따라 나가지 않음", "/raid-check/toggle" not in mreqs, str(mreqs))
        m.close()

        # 8) 관리자 격자: 칸 고치기 → 점선 → 저장 요청 1번
        a = browser.new_context(viewport={"width": 1280, "height": 900})
        a.add_cookies([{"name": "session", "value": cookie, "domain": "127.0.0.1", "path": "/"}])
        ap = a.new_page()
        aerr, areqs = [], []
        ap.on("pageerror", lambda e: aerr.append(str(e)))
        ap.on("request", lambda r: areqs.append((r.url.replace(BASE, ""), r.post_data)) if r.method == "POST" else None)
        ap.goto(BASE + "/admin/completions?target_discord_id=333&week_key=2026-09-16", wait_until="networkidle"); ap.wait_for_timeout(300)
        cells = ap.locator("[data-acg-cell]")
        check("격자: 캐릭터 2 × 레이드 6칸", cells.count() == 12, str(cells.count()))
        c1 = ap.locator('[data-acg-cell][data-char="버서커"][data-raid="종막"]')       # 노말 → 하드
        c2 = ap.locator('[data-acg-cell][data-char="버서커부캐"][data-raid="종막"]')   # 없음 → 노말
        c3 = ap.locator('[data-acg-cell][data-char="버서커부캐"][data-raid="카멘 익스트림"]')  # 없음 → 노말(스텁이 거절)
        c1.click(); c2.click(); c3.click()
        check("바뀐 칸 점선(.changed) 3개 + 저장 버튼 켜짐", ap.locator(".acg-cell.changed").count() == 3 and ap.locator("[data-acg-save]").is_enabled())
        check("칸 글자 = 고른 난이도", c1.inner_text() == "하드" and c2.inner_text() == "노말")
        ap.screenshot(path=str(OUT / "5-admin-grid-edited.jpg"), quality=70)
        ap.click("[data-acg-save]"); ap.wait_for_timeout(900)
        saves = [r for r in areqs if r[0] == "/admin/completions/batch"]
        check("저장은 요청 1번", len(saves) == 1, str(len(saves)))
        items = json.loads(saves[0][1])["items"] if saves else []
        check("하드로 바꾼 칸은 노말 해제 + 하드 체크", {"character_name": "버서커", "raid_name": "종막", "difficulty": "노말", "done": False} in items and
              {"character_name": "버서커", "raid_name": "종막", "difficulty": "하드", "done": True} in items, str(items))
        check("성공 칸은 점선이 사라지고 실패 칸(익스트림)만 남음", ap.locator(".acg-cell.changed").count() == 1 and "changed" in (c3.get_attribute("class") or ""))
        ap.screenshot(path=str(OUT / "6-admin-grid-saved.jpg"), quality=70)
        for w in (390, 1536):
            ap.set_viewport_size({"width": w, "height": 900}); ap.wait_for_timeout(200)
            over = ap.evaluate("() => document.documentElement.scrollWidth - document.documentElement.clientWidth")
            check(f"격자 {w}px 가로 넘침 없음(표 안에서만 스크롤)", over <= 1, str(over))
            ap.screenshot(path=str(OUT / f"7-admin-grid-w{w}.jpg"), quality=70, full_page=True)
        check("관리자 격자 JS 오류 없음", not aerr, "; ".join(aerr))
        a.close()
        browser.close()
finally:
    stub.terminate(); web.terminate()

failed = [n for n, ok in results if not ok]
print(f"\n{len(results) - len(failed)}/{len(results)} PASS")
sys.exit(1 if failed else 0)
