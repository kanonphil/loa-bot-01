"""공대 열기 화면의 레이드 카드·난이도 버튼 실측 — 잘린 버튼(글자가 버튼보다 김)과 카드 폭을 폭별로 보고.

사용: python scripts/ui_shots/measure_party_create.py
스텁(stub_bot.py)의 2부 값(SHOT_PART2=1)으로 실제 데이터의 난이도 이름·입장 조건 글자(전투력 · 레벨)를 재현한다.
공대에 뜨는 난이도는 3개까지지만(노말은 동료 전용), 넷이 될 때도 버티는지 --four로 확인한다(노말도 공대 가능으로).
선택된 상태(앞에 ✓가 붙음)도 확인하려고 각 카드의 마지막 활성 버튼을 눌러 본다.
"""
import base64, json, os, subprocess, sys, time, urllib.request
from pathlib import Path

HERE = Path(__file__).parent
ROOT = str(Path(__file__).resolve().parents[2])
SECRET = "shot-secret"
BOT_PORT = os.environ.get("SHOT_BOT_PORT", "8765")
WEB_PORT = os.environ.get("SHOT_WEB_PORT", "8766")
ENV = {**os.environ, "SHOT_PART2": "1", "SHOT_FOUR": "1" if "--four" in sys.argv else "", "SHOT_BOT_PORT": BOT_PORT, "DISCORD_CLIENT_ID": "x", "DISCORD_CLIENT_SECRET": "x",
       "DISCORD_REDIRECT_URI": f"http://127.0.0.1:{WEB_PORT}/callback", "BOT_API_BASE_URL": f"http://127.0.0.1:{BOT_PORT}",
       "BOT_API_WEBAPP_KEY": "k", "DISCORD_GUILD_ID": "1", "SESSION_SECRET": SECRET, "SESSION_HTTPS_ONLY": "false",
       "ADMIN_DISCORD_IDS": "111", "NOTIFICATION_DB_PATH": str(HERE / "out" / "notif.db"), "PYTHONIOENCODING": "utf-8"}
WIDTHS = [(1280, 1), (1366, 1), (1536, 1.25), (1920, 1), (2560, 1), (390, 3)]

JS = """() => {
  const out = {cards: [], cut: []};
  document.querySelectorAll('.pt-rcard').forEach(card => {
    const name = card.querySelector('.pt-rcard-top b').textContent.trim();
    out.cards.push([name, Math.round(card.getBoundingClientRect().width)]);
    card.querySelectorAll('.seg > button').forEach(b => {
      if (b.scrollWidth > b.clientWidth + 1) out.cut.push(`${name}:${b.textContent.trim()} (${b.clientWidth}px < ${b.scrollWidth}px)`);
    });
    const top = card.querySelector('.pt-rcard-top');
    if (top.scrollWidth > top.clientWidth + 1) out.cut.push(`${name}: 제목줄 넘침`);
  });
  out.pageOverflow = document.documentElement.scrollWidth > window.innerWidth;
  return out;
}"""


def wait(url):
    for _ in range(60):
        try:
            urllib.request.urlopen(url, timeout=1); return True
        except Exception:
            time.sleep(0.5)
    return False


stub = subprocess.Popen([sys.executable, str(HERE / "stub_bot.py")], env=ENV, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
web = subprocess.Popen([sys.executable, "-m", "uvicorn", "webapp.main:app", "--host", "127.0.0.1", "--port", WEB_PORT, "--log-level", "warning"],
                       cwd=ROOT, env=ENV, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
bad = 0
try:
    assert wait(f"http://127.0.0.1:{BOT_PORT}/api/internal/raids") and wait(f"http://127.0.0.1:{WEB_PORT}/health")
    from itsdangerous import TimestampSigner
    session = {"user": {"discord_id": "111", "username": "발키리", "is_admin": True, "avatar_url": None, "admin_mode": True}}
    cookie = TimestampSigner(SECRET).sign(base64.b64encode(json.dumps(session).encode())).decode()
    from playwright.sync_api import sync_playwright
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        for w, dpr in WIDTHS:
            ctx = browser.new_context(viewport={"width": w, "height": 900}, device_scale_factor=dpr)
            ctx.add_cookies([{"name": "session", "value": cookie, "domain": "127.0.0.1", "path": "/"}])
            page = ctx.new_page()
            page.goto(f"http://127.0.0.1:{WEB_PORT}/parties/create", wait_until="networkidle")
            for state in ("기본", "선택"):
                if state == "선택":
                    # 카드마다 마지막 활성 난이도를 눌러 ✓가 붙은 폭도 잰다(한 번에 하나만 선택되므로 카드별로 측정)
                    results = {"cards": [], "cut": [], "pageOverflow": False}
                    for i in range(page.locator(".pt-rcard").count()):
                        btns = page.locator(".pt-rcard").nth(i).locator(".seg > button:not([disabled])")
                        if btns.count():
                            btns.nth(btns.count() - 1).click()
                            r = page.evaluate(JS)
                            results["cut"] += [c for c in r["cut"] if c not in results["cut"]]
                            results["pageOverflow"] |= r["pageOverflow"]
                    r = results
                else:
                    r = page.evaluate(JS)
                if state == "기본":
                    print(f"[{w}] 카드 폭: " + ", ".join(f"{n} {px}px" for n, px in r["cards"]))
                print(f"[{w}] {state}: 잘림 {len(r['cut'])}건{' · 페이지 가로 넘침' if r['pageOverflow'] else ''}")
                for c in r["cut"]:
                    print("    -", c)
                bad += len(r["cut"]) + (1 if r["pageOverflow"] else 0)
            page.screenshot(path=str(HERE / "out" / f"party-create-measure{'-four' if '--four' in sys.argv else ''}-w{w}.jpg"), full_page=False, type="jpeg", quality=70)
            ctx.close()
        browser.close()
finally:
    web.terminate(); stub.terminate()
print("문제 합계:", bad)
sys.exit(1 if bad else 0)
