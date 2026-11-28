"""원정대 '순서·골드 캐릭터 정하기' 점검 — 폭별 스크린샷·넘침 + 누르기/끌기/키보드/6개 한도/저장.
사용: SHOT_BOT_PORT=8785 SHOT_WEB_PORT=8786 python scripts/ui_shots/order_check.py   → out/order/*.jpg + 콘솔 결과"""
import base64, io, json, os, subprocess, sys, time, urllib.request
from pathlib import Path

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8")
HERE = Path(__file__).parent
ROOT = str(Path(__file__).resolve().parents[2])
OUT = HERE / "out" / "order"
OUT.mkdir(parents=True, exist_ok=True)
SECRET = "shot-secret"
BOT_PORT = os.environ.get("SHOT_BOT_PORT", "8785")
WEB_PORT = os.environ.get("SHOT_WEB_PORT", "8786")
BASE = f"http://127.0.0.1:{WEB_PORT}"
ENV = {**os.environ, "SHOT_BOT_PORT": BOT_PORT, "SHOT_ORDER_MANY": "1", "DISCORD_CLIENT_ID": "x", "DISCORD_CLIENT_SECRET": "x",
       "DISCORD_REDIRECT_URI": f"{BASE}/callback", "BOT_API_BASE_URL": f"http://127.0.0.1:{BOT_PORT}", "BOT_API_WEBAPP_KEY": "k",
       "DISCORD_GUILD_ID": "1", "SESSION_SECRET": SECRET, "SESSION_HTTPS_ONLY": "false", "ADMIN_DISCORD_IDS": "111",
       "NOTIFICATION_DB_PATH": str(HERE / "out" / "notif_order.db"), "PYTHONIOENCODING": "utf-8"}
WIDTHS = [1280, 1366, 1536, 1920, 2560, 390]


def wait(url, tries=60):
    for _ in range(tries):
        try:
            urllib.request.urlopen(url, timeout=1)
            return True
        except Exception:
            time.sleep(0.5)
    return False


stub = subprocess.Popen([sys.executable, str(HERE / "stub_bot.py")], env=ENV, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
web = subprocess.Popen([sys.executable, "-m", "uvicorn", "webapp.main:app", "--host", "127.0.0.1", "--port", WEB_PORT, "--log-level", "warning"],
                       cwd=ROOT, env=ENV, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
results = []


def check(name, ok, detail=""):
    results.append((name, ok, detail))
    print(("PASS " if ok else "FAIL ") + name + (f" — {detail}" if detail else ""))


def names(page, zone):
    return page.eval_on_selector_all(f'[data-list="{zone}"] .exp-order-item', "els => els.map(e => e.dataset.name)")


TRUNC_JS = """() => [...document.querySelectorAll('#exp-order .exp-order-name, #exp-order .exp-order-sub, .exp-char-name')]
  .filter(e => e.offsetParent && e.scrollWidth > e.clientWidth + 1).map(e => e.textContent)"""

try:
    assert wait(f"http://127.0.0.1:{BOT_PORT}/api/internal/raids") and wait(f"{BASE}/health")
    from itsdangerous import TimestampSigner
    session = {"user": {"discord_id": "111", "username": "발키리", "is_admin": True, "avatar_url": None, "admin_mode": True}}
    cookie = TimestampSigner(SECRET).sign(base64.b64encode(json.dumps(session).encode())).decode()
    from playwright.sync_api import sync_playwright
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        errors = []
        for w in WIDTHS:
            for scheme in ("dark", "light"):
                ctx = browser.new_context(viewport={"width": w, "height": 900}, color_scheme=scheme)
                ctx.add_cookies([{"name": "session", "value": cookie, "domain": "127.0.0.1", "path": "/"}])
                page = ctx.new_page()
                page.on("console", lambda m: errors.append((m.type, m.text)) if m.type in ("error", "warning") else None)
                page.on("pageerror", lambda e: errors.append(("pageerror", str(e))))
                page.goto(BASE + "/expedition", wait_until="networkidle")
                if scheme == "dark":
                    page.screenshot(path=str(OUT / f"normal-{w}.jpg"), full_page=True, type="jpeg", quality=70)
                page.click("[data-order-open]")
                page.wait_for_timeout(400)
                page.screenshot(path=str(OUT / f"order-{w}-{scheme}.jpg"), full_page=True, type="jpeg", quality=70)
                over = page.evaluate("document.documentElement.scrollWidth - document.documentElement.clientWidth")
                check(f"가로 넘침 없음 {w} {scheme}", over <= 0, f"{over}px")
                cut = page.evaluate(TRUNC_JS)
                check(f"글자 잘림 없음 {w} {scheme}", not cut, str(cut))
                ctx.close()
        check("콘솔 오류·경고 없음(CSP 포함)", not errors, str(errors[:3]))

        for vpname, vp in (("mobile", {"width": 390, "height": 844}), ("desktop", {"width": 1280, "height": 900})):  # 저장은 데스크톱에서 마지막에
            ctx = browser.new_context(viewport=vp, has_touch=vpname == "mobile")
            ctx.add_cookies([{"name": "session", "value": cookie, "domain": "127.0.0.1", "path": "/"}])
            page = ctx.new_page()
            page.goto(BASE + "/expedition", wait_until="networkidle")
            check(f"[{vpname}] 일반 모드 계정별 묶음 유지", page.locator(".expedition-account-title").count() == 2)
            page.click("[data-order-open]")
            page.wait_for_timeout(300)
            check(f"[{vpname}] 정하기 모드에서 묶음 숨김", not page.locator("#expedition-groups").is_visible())
            check(f"[{vpname}] 처음: 골드 1 + 나머지 7", len(names(page, "gold")) == 1 and len(names(page, "rest")) == 7)
            check(f"[{vpname}] 맨 위 대표 배지", page.locator("#exp-order .exp-order-item").first.locator(".exp-order-tag").inner_text() == "대표")
            # 누르고 → 골드 칸 제목 누르기
            tapper = page.tap if vpname == "mobile" else page.click
            tapper('[data-list="rest"] .exp-order-item[data-name="워로드부캐"]')
            tapper('[data-zone="gold"] .exp-order-zone-head')
            check(f"[{vpname}] 눌러서 골드 칸으로", "워로드부캐" in names(page, "gold"), str(names(page, "gold")))
            # 누르고 → 다른 캐릭터 앞으로(맨 위로)
            tapper('.exp-order-item[data-name="워로드부캐"]')
            tapper('.exp-order-item[data-name="발키리"]')
            check(f"[{vpname}] 눌러서 맨 위로 → 대표", names(page, "gold")[0] == "워로드부캐" and "대표" in page.locator("#exp-order .exp-order-item").first.inner_text())
            # 6개 채우고 7번째 거절
            for n in ["소서리스", "나이트메어도화가", "기상술사", "블래스터"]:
                tapper(f'.exp-order-item[data-name="{n}"]')
                tapper('[data-zone="gold"] .exp-order-zone-head')
            check(f"[{vpname}] 골드 6/6", page.inner_text("[data-gold-count]") == "6/6", page.inner_text("[data-gold-count]"))
            tapper('.exp-order-item[data-name="데빌헌터"]')
            tapper('[data-zone="gold"] .exp-order-zone-head')
            msg = page.inner_text("[data-order-msg]")
            check(f"[{vpname}] 7번째는 안내 후 거절", "6개까지" in msg and "데빌헌터" not in names(page, "gold"), msg)
            page.screenshot(path=str(OUT / f"order-full-{vpname}.jpg"), full_page=True, type="jpeg", quality=70)
            if vpname == "desktop":
                # 키보드: 골드 칸 마지막(블래스터) Enter → ↓(골드에서 빠짐) → Enter
                page.focus('.exp-order-item[data-name="블래스터"]')
                page.keyboard.press("Enter")
                page.keyboard.press("ArrowDown")
                page.keyboard.press("Enter")
                check("키보드로 골드에서 빼기", "블래스터" not in names(page, "gold") and names(page, "rest")[0] == "블래스터", str(names(page, "rest")[:2]))
                # 마우스 끌기: 작은별 → 골드 칸 빈 곳
                page.locator('.exp-order-item[data-name="작은별"]').drag_to(page.locator('[data-zone="gold"] .exp-order-zone-head'))
                page.wait_for_timeout(200)
                check("끌어서 골드 칸으로", "작은별" in names(page, "gold"), str(names(page, "gold")))
                # 끌기로 순서: 데빌헌터를 블래스터 앞(위쪽 절반)으로
                tgt = page.locator('.exp-order-item[data-name="블래스터"]')
                page.locator('.exp-order-item[data-name="데빌헌터"]').drag_to(tgt, target_position={"x": 20, "y": 3})
                page.wait_for_timeout(200)
                rest = names(page, "rest")
                check("끌어서 순서 바꾸기", rest.index("데빌헌터") < rest.index("블래스터"), str(rest))
                # 처음대로
                page.click("[data-order-reset]")
                check("처음대로", len(names(page, "gold")) == 1 and names(page, "gold")[0] == "발키리")
                # 저장
                page.click('.exp-order-item[data-name="소서리스"]')
                page.click('.exp-order-item[data-name="발키리"]')
                page.click("[data-order-form] button[type=submit]")
                page.wait_for_load_state("networkidle")
                toast = page.inner_text(".toast") if page.locator(".toast").count() else ""
                check("저장 → 토스트", "순서를 저장했습니다" in toast and "대표 소서리스" in toast, toast)
                first = page.locator(".exp-char .exp-char-name").first.inner_text()
                check("저장 후 일반 모드 순서 반영", first == "소서리스", first)
                page.screenshot(path=str(OUT / "after-save-desktop.jpg"), full_page=True, type="jpeg", quality=70)
                # 홈 링크로 바로 열기
                page.goto(BASE + "/expedition#order", wait_until="networkidle")
                page.wait_for_timeout(300)
                check("#order로 들어오면 바로 열림", page.locator("#exp-order").is_visible())
            ctx.close()
        browser.close()
finally:
    stub.terminate(); web.terminate()

failed = [r for r in results if not r[1]]
print(f"\n{len(results) - len(failed)}/{len(results)} 통과")
sys.exit(1 if failed else 0)
