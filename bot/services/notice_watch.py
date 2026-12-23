"""F3-b · 공지 감지 DM — loa_content.refresh_content가 이미 받아 온 공지 제목만 본다(추가 API 호출 0).

- 본 목록: app_settings.notice_seen_links에 최근 300개 링크(JSON, 최신이 앞).
- 첫 실행: 지금 떠 있는 공지를 전부 '봤음'으로 처리하고 DM을 보내지 않는다(배포 직후 DM 폭탄 방지).
- 분류(제목 키워드, app_settings.notice_keywords에서 바꿀 수 있음):
    raid  — 레이드·업데이트 내역·익스트림·신규 → DM + 레이드 초안(bot.services.raid_drafts가 있으면)
    alert — 2부·개편·점검 연장·임시 점검·API   → DM만
    log   — 그 외                              → 기록만
  상점 공지(상품·확률·상점·패키지·판매)는 "신규"가 들어 있어도 raid로 보지 않는다.
- 한 번에 여러 개면 DM 1통(최대 5개 + '외 N건'). 받는 사람: 관리자 전원 + 웹 알림(admin_notice).
- 제목에 '점검 완료'나 '업데이트 내역'이 있으면 개편 스위치 확인(part2_watch.request_check) — 응답이 실제로
  바뀌었을 때만 버튼 DM이 간다. 점검 완료 공지 없이 업데이트 내역만 올라오는 날이 있다(2026-12-23).
- '(내용 수정)'으로 제목만 바뀐 공지는 링크가 같아서 다시 오지 않는다.
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import bot.database.manager as db
from bot.services import admin_notify

KST = timezone(timedelta(hours=9))

SEEN_KEY = "notice_seen_links"
KEYWORDS_KEY = "notice_keywords"
RECENT_KEY = "notice_recent"
SEEN_LIMIT = 300
RECENT_LIMIT = 50
DM_ITEM_LIMIT = 5
UPDATE_SIGNALS = ("점검 완료", "업데이트 내역")
SHOP_WORDS = ("상품", "확률", "상점", "패키지", "판매")

DEFAULT_KEYWORDS: dict[str, list[str]] = {
    "raid": ["레이드", "업데이트 내역", "익스트림", "신규"],
    "alert": ["2부", "개편", "점검 연장", "임시 점검", "API"],
}
CATEGORY_LABELS = {"raid": "레이드", "alert": "알림", "log": "기록만"}


def notice_key(n: dict) -> str:
    return str(n.get("link") or n.get("title") or "")


def classify(title: str, keywords: dict[str, list[str]]) -> str:
    low = (title or "").lower()
    for category in ("raid", "alert"):
        if category == "raid" and any(w in low for w in SHOP_WORDS):
            continue
        if any(k and k.lower() in low for k in keywords.get(category) or []):
            return category
    return "log"


def merge_seen(seen: list[str], new_keys: list[str], limit: int = SEEN_LIMIT) -> list[str]:
    out, have = [], set()
    for k in list(new_keys) + list(seen):
        if k and k not in have:
            have.add(k)
            out.append(k)
    return out[:limit]


def build_dm(items: list[dict], drafts: int = 0) -> str:
    lines = [f"새 공지 {len(items)}건"]
    for n in items[:DM_ITEM_LIMIT]:
        lines.append(f"· {n.get('title')}")
        if n.get("link"):
            lines.append(f"  <{n['link']}>")
    if len(items) > DM_ITEM_LIMIT:
        lines.append(f"외 {len(items) - DM_ITEM_LIMIT}건")
    if drafts:
        lines.append(f"레이드 초안 {drafts}건을 만들었습니다. 관리자 › 레이드에서 확인해 주세요.")
    return "\n".join(lines)


def build_web_text(items: list[dict], drafts: int = 0) -> str:
    head = ", ".join(str(n.get("title")) for n in items[:3])
    more = f" 외 {len(items) - 3}건" if len(items) > 3 else ""
    tail = f" · 레이드 초안 {drafts}건" if drafts else ""
    return f"새 공지 {len(items)}건: {head}{more}{tail}"


# ── 저장값 ────────────────────────────────────────────────────

async def _load_json(key: str):
    raw = await db.get_setting(key)
    if raw is None:
        return None
    try:
        return json.loads(raw)
    except (TypeError, ValueError):
        return None


async def load_seen() -> list[str] | None:
    value = await _load_json(SEEN_KEY)
    return [str(x) for x in value] if isinstance(value, list) else None


async def get_keywords() -> dict[str, list[str]]:
    value = await _load_json(KEYWORDS_KEY)
    out = {k: list(v) for k, v in DEFAULT_KEYWORDS.items()}
    if isinstance(value, dict):
        for k in out:
            if isinstance(value.get(k), list):
                out[k] = [str(x) for x in value[k]]
    return out


def clean_keywords(values) -> list[str]:
    if isinstance(values, str):
        values = values.replace("\n", ",").split(",")
    out = []
    for v in values or []:
        v = str(v).strip()[:30]
        if v and v not in out:
            out.append(v)
    return out[:30]


async def set_keywords(raid, alert) -> dict[str, list[str]]:
    value = {"raid": clean_keywords(raid), "alert": clean_keywords(alert)}
    await db.set_setting(KEYWORDS_KEY, json.dumps(value, ensure_ascii=False))
    return value


async def recent_notices() -> list[dict]:
    value = await _load_json(RECENT_KEY)
    return value if isinstance(value, list) else []


async def _append_recent(entries: list[dict]) -> None:
    merged = (entries + await recent_notices())[:RECENT_LIMIT]
    await db.set_setting(RECENT_KEY, json.dumps(merged, ensure_ascii=False))


# ── 본체 ──────────────────────────────────────────────────────

async def _create_drafts(link: str, title: str) -> int:
    try:
        import importlib

        # sys.modules를 보는 import_module — 테스트에서 가짜 모듈로 바꿔 끼울 수 있다
        raid_drafts = importlib.import_module("bot.services.raid_drafts")
    except ImportError:
        return 0
    fn = getattr(raid_drafts, "create_drafts_from_notice", None)
    if fn is None:
        return 0
    try:
        return int(await fn(link, title) or 0)
    except Exception as e:
        print(f"[notice_watch] 레이드 초안 만들기 실패: {type(e).__name__}: {e}")
        return 0


async def on_notices(notices: list[dict], bot=None, now: datetime | None = None) -> dict:
    """반환: {"first_run", "new": [...분류 붙은 공지], "dm": bool, "drafts": int}"""
    now = now or datetime.now(KST)
    notices = [n for n in notices or [] if isinstance(n, dict) and notice_key(n)]
    keys = [notice_key(n) for n in notices]
    seen = await load_seen()
    if seen is None:
        await db.set_setting(SEEN_KEY, json.dumps(merge_seen([], keys), ensure_ascii=False))
        return {"first_run": True, "new": [], "dm": False, "drafts": 0}

    have = set(seen)
    new, new_keys = [], []
    for n, k in zip(notices, keys):
        if k not in have and k not in new_keys:
            new.append(n)
            new_keys.append(k)
    if not new:
        return {"first_run": False, "new": [], "dm": False, "drafts": 0}
    await db.set_setting(SEEN_KEY, json.dumps(merge_seen(seen, new_keys), ensure_ascii=False))

    keywords = await get_keywords()
    classified = [{**n, "category": classify(n.get("title", ""), keywords)} for n in new]
    await _append_recent([
        {"title": n.get("title"), "link": n.get("link"), "date": n.get("date"),
         "category": n["category"], "seen_at": now.replace(microsecond=0).isoformat()}
        for n in classified
    ])

    drafts = 0
    for n in classified:
        if n["category"] == "raid" and n.get("link"):
            drafts += await _create_drafts(n["link"], n.get("title", ""))
    dm_items = [n for n in classified if n["category"] in ("raid", "alert")]
    if dm_items:
        await admin_notify.notify_admins(
            bot, build_dm(dm_items, drafts), web_text=build_web_text(dm_items, drafts),
        )

    if any(s in (n.get("title") or "") for n in classified for s in UPDATE_SIGNALS):
        try:
            from bot.services import part2_watch

            await part2_watch.request_check(bot, now)
        except Exception as e:
            print(f"[notice_watch] 개편 스위치 확인 실패: {type(e).__name__}: {e}")
    return {"first_run": False, "new": classified, "dm": bool(dm_items), "drafts": drafts}
