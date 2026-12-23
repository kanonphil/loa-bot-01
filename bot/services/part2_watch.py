"""2부 대비 감시 — F3-a(API 변경 기록), F3-c(응답 모양 감시), F5(개편 스위치 확인 DM).

F3-c observe_armory: 캐릭터 동기화가 이미 받아 온 원본의 모양을 개편 전 기준 샘플(before)들의 합집합과
  비교해 처음 보는 차이만 schema_alerts(kind='shape')에 남긴다. 추가 API 호출 0. before가 없으면 아무것도 안 한다.
F3-a check_changelog: 개발자 사이트 변경 기록에서 가장 큰 버전 번호를 읽어 저장값과 다르면 관리자 DM.
  첫 실행은 저장만. 페이지를 못 읽으면 조용히 넘기고 다음 날 다시 본다.
daily_watch: 매일 04:10 — 위 변경 기록 확인 + 대기 중인 schema_alerts를 DM 1통으로 묶어 보낸다.
F5 request_check: '점검 완료'·'업데이트 내역' 공지나 변경 기록의 새 버전을 보면 확인을 시작한다. 공지가 점검이 끝나기
  전에 올라오거나 기준 캐릭터가 아직 접속하지 않아 응답이 비어 있을 수 있어, 24시간 동안 1시간마다 다시 본다.
  check_after_maintenance: 기준 캐릭터를 차례로(첫 응답이 올 때까지) 다시 받아 모양을 비교하고, 바뀌었을 때만 관리자에게 [지금 켜기]/[1시간 뒤]/[이번 아님] 버튼 DM(bot/ui/part2_views.py)을 보낸다.
  상태는 app_settings.part2_prompt(JSON)에 둔다 — 봇이 재시작돼도 버튼·다시 묻기·만료가 이어진다.
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timedelta, timezone

import config
import bot.database.manager as db
from bot.database import schema_part2
from bot.services import admin_notify, part2_shape

KST = timezone(timedelta(hours=9))

CHANGELOG_URL = "https://developer-lostark.game.onstove.com/changelog"
CHANGELOG_KEY = "dev_changelog_version"
PROMPT_KEY = "part2_prompt"
PROMPT_TTL = timedelta(hours=24)
SNOOZE = timedelta(hours=1)
MAX_SNOOZES = 3
DIGEST_LIMIT = 10
CHECK_KEY = "part2_check"
CHECK_EVERY = timedelta(hours=1)
CHECK_FOR = timedelta(hours=24)

ACTIVE = ("waiting", "snoozed")
EXPIRED_TEXT = "개편 스위치 확인이 24시간이 지나 만료됐습니다. 필요하면 관리자 화면(관리 › 2부 대비)에서 켜 주세요."

_baseline: dict = {"loaded": False, "union": None}


def _now() -> datetime:
    return datetime.now(KST)


# ── F3-c 응답 모양 감시 ─────────────────────────────────────────

def invalidate_baseline() -> None:
    _baseline.update({"loaded": False, "union": None})


async def _before_union() -> dict | None:
    if not _baseline["loaded"]:
        rows = await schema_part2.list_samples("before")
        _baseline["union"] = part2_shape.union_shapes(r["shape"] for r in rows) if rows else None
        _baseline["loaded"] = True
    return _baseline["union"]


async def observe_armory(raw, character_name: str) -> int:
    """처음 기록된 차이 수를 돌려준다."""
    base = await _before_union()
    if not base:
        return 0
    created = 0
    for d in part2_shape.added_only(base, part2_shape.shape_of(raw)):
        for item in d["added"]:
            if await schema_part2.record_schema_alert(
                "shape", f"shape:{d['category']}+{item}", f"새 {d['label']}: {item}", character_name,
            ):
                created += 1
    return created


# ── F3-a 개발자 사이트 변경 기록 ─────────────────────────────────

_VERSION = re.compile(r"V(\d+)\.(\d+)\.(\d+)")


def parse_changelog_version(html: str | None) -> str | None:
    if not html:
        return None
    found = [tuple(int(x) for x in m) for m in _VERSION.findall(html)]
    if not found:
        return None
    return "V" + ".".join(str(x) for x in max(found))


async def fetch_changelog() -> str | None:
    import aiohttp

    try:
        timeout = aiohttp.ClientTimeout(total=10)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.get(CHANGELOG_URL, headers={"User-Agent": "Mozilla/5.0 (guild-bot)"}) as resp:
                if resp.status != 200:
                    return None
                return await resp.text()
    except Exception as e:
        print(f"[part2_watch] 변경 기록 페이지 읽기 실패(다음 날 다시): {type(e).__name__}: {e}")
        return None


async def check_changelog(bot) -> str | None:
    """새 버전이면 그 버전 문자열(DM 보냄), 아니면 None."""
    version = parse_changelog_version(await fetch_changelog())
    if not version:
        return None
    stored = await db.get_setting(CHANGELOG_KEY)
    if stored == version:
        return None
    await db.set_setting(CHANGELOG_KEY, version)
    if stored is None:
        return None  # 첫 실행은 저장만
    await admin_notify.notify_admins(
        bot,
        f"로스트아크 개발자 사이트 변경 기록에 새 버전이 올라왔습니다: {stored} → {version}\n<{CHANGELOG_URL}>",
        web_text=f"로스트아크 API 변경 기록 새 버전: {stored} → {version}",
    )
    await request_check(bot)
    return version


# ── 대기 중인 응답 모양 알림 묶음 DM ─────────────────────────────

_KIND_LABELS = {
    "shape": "응답 모양",
    "new_equipment_type": "새 장비 부위",
    "section_failed": "구역 파싱 실패",
    "parse_failed": "전체 파싱 실패",
}


def digest_text(alerts: list[dict]) -> str:
    lines = [f"캐릭터 정보 응답에서 처음 보는 변화 {len(alerts)}건"]
    for a in alerts[:DIGEST_LIMIT]:
        label = _KIND_LABELS.get(a["kind"], a["kind"])
        detail = a.get("detail") or a["signature"]
        lines.append(f"· [{label}] {detail}" + (f" (예: {a['example']})" if a.get("example") else ""))
    if len(alerts) > DIGEST_LIMIT:
        lines.append(f"외 {len(alerts) - DIGEST_LIMIT}건")
    lines.append("관리 › 2부 대비에서 전체 목록을 볼 수 있습니다.")
    return "\n".join(lines)


async def send_alert_digest(bot) -> int:
    alerts = await schema_part2.pending_schema_alerts()
    if not alerts:
        return 0
    await admin_notify.notify_admins(bot, digest_text(alerts))
    await schema_part2.mark_schema_alerts_notified([a["signature"] for a in alerts])
    return len(alerts)


async def daily_watch(bot) -> None:
    """04:10 루프 본문 — 두 일은 서로 실패에 영향받지 않게 따로 감싼다."""
    try:
        await check_changelog(bot)
    except Exception as e:
        print(f"[part2_watch] 변경 기록 확인 실패: {type(e).__name__}: {e}")
    try:
        await send_alert_digest(bot)
    except Exception as e:
        print(f"[part2_watch] 응답 모양 알림 DM 실패: {type(e).__name__}: {e}")


# ── 개편 스위치 ───────────────────────────────────────────────

async def set_mode(on: bool, actor_id: str | None, source: str) -> bool:
    """켜기/끄기 + 관리자 활동 기록(되돌리기 가능). 바뀌었으면 True."""
    previous = await schema_part2.get_part2_mode()
    if previous == on:
        return False
    await schema_part2.set_part2_mode(on)
    from bot.services.admin_log import record_admin_action

    await record_admin_action(
        actor_id, source, "part2.mode", "2부 개편 스위치 켜기" if on else "2부 개편 스위치 끄기",
        detail={"before": previous, "after": on}, undo={"type": "part2_mode", "on": previous},
    )
    return True


# ── F5 개편 스위치 확인 DM ──────────────────────────────────────

async def get_prompt() -> dict | None:
    raw = await db.get_setting(PROMPT_KEY)
    if not raw:
        return None
    try:
        state = json.loads(raw)
    except (TypeError, ValueError):
        return None
    return state if isinstance(state, dict) else None


async def save_prompt(state: dict) -> None:
    await db.set_setting(PROMPT_KEY, json.dumps(state, ensure_ascii=False))


def _parse(value) -> datetime | None:
    try:
        return datetime.fromisoformat(value) if value else None
    except (TypeError, ValueError):
        return None


def is_active(state: dict | None, now: datetime) -> bool:
    if not state or state.get("status") not in ACTIVE:
        return False
    expires = _parse(state.get("expires_at"))
    return bool(expires and now < expires)


def prompt_text(lines: list[str]) -> str:
    body = "\n".join(f"· {line}" for line in lines[:8]) or "· (세부 항목 없음)"
    return (
        "정기 점검이 끝났고, 캐릭터 정보 응답 모양이 바뀌었습니다.\n"
        f"{body}\n"
        "개편 스위치를 켤까요? 켜면 없어진 항목을 화면에서 숨기고, 비교용 샘플 6개를 저장합니다."
    )


async def _send_prompt(bot, state: dict) -> None:
    from bot.ui.part2_views import Part2SwitchView

    state["messages"] = await admin_notify.notify_admins(
        bot, prompt_text(state.get("lines") or []), view_factory=Part2SwitchView,
        web_text="정기 점검 뒤 캐릭터 정보 응답 모양이 바뀌었습니다. 디스코드 DM이나 관리 › 2부 대비에서 개편 스위치를 켤 수 있습니다.",
    )


async def request_check(bot, now: datetime | None = None) -> dict:
    """개편 확인을 지금 한 번 하고, 아직 모르면(응답 없음·변화 없음) check_tick이 1시간마다 이어 간다."""
    now = now or _now()
    result = await check_after_maintenance(bot, now)
    again = result.get("skipped") == "fetch_failed" or result.get("changed") is False
    await db.set_setting(CHECK_KEY, json.dumps({
        "until": (now + CHECK_FOR).isoformat(), "next_at": (now + CHECK_EVERY).isoformat(),
    }) if again else "")
    return result


async def check_tick(bot, now: datetime | None = None) -> dict | None:
    """1분 루프 — request_check가 남긴 확인이 있고 때가 됐으면 한 번 더 본다."""
    now = now or _now()
    raw = await db.get_setting(CHECK_KEY)
    if not raw:
        return None
    try:
        state = json.loads(raw)
    except (TypeError, ValueError):
        state = {}
    until, next_at = _parse(state.get("until")), _parse(state.get("next_at"))
    if not until or not next_at or now >= until:
        await db.set_setting(CHECK_KEY, "")
        return None
    if now < next_at:
        return None
    result = await check_after_maintenance(bot, now)
    again = result.get("skipped") == "fetch_failed" or result.get("changed") is False
    state["next_at"] = (now + CHECK_EVERY).isoformat()
    await db.set_setting(CHECK_KEY, json.dumps(state) if again else "")
    return result


async def check_after_maintenance(bot, now: datetime | None = None) -> dict:
    now = now or _now()
    if await schema_part2.get_part2_mode():
        return {"skipped": "already_on"}
    if is_active(await get_prompt(), now):
        return {"skipped": "pending"}
    before = await schema_part2.list_samples("before")
    if not before:
        return {"skipped": "no_baseline"}
    from bot.services import part2_samples

    # 개편 뒤 접속하지 않은 캐릭터는 응답이 비어 있다 — 값이 오는 첫 기준 캐릭터로 비교한다
    raw = sample = None
    for sample in before:
        raw = await part2_samples.fetch_raw(sample.get("discord_id") or "", sample["character_name"])
        if raw is not None:
            break
    if raw is None:
        return {"skipped": "fetch_failed"}
    try:
        await observe_armory(raw, sample["character_name"])
    except Exception:
        pass
    diffs = part2_shape.diff_shapes(sample["shape"], part2_shape.shape_of(raw))
    if not diffs:
        return {"changed": False}
    state = {
        "status": "waiting",
        "created_at": now.isoformat(),
        "expires_at": (now + PROMPT_TTL).isoformat(),
        "next_at": None,
        "snoozes": 0,
        "lines": part2_shape.describe(diffs),
        "messages": [],
    }
    await _send_prompt(bot, state)
    await save_prompt(state)
    return {"changed": True, "lines": state["lines"]}


def is_admin(discord_id: str) -> bool:
    return str(discord_id) in config.ADMIN_DISCORD_IDS


def _closed_reply(state: dict | None) -> dict:
    status = (state or {}).get("status")
    if status == "on":
        return {"ok": False, "close": True, "message": "개편 스위치는 이미 켜졌습니다."}
    if status == "declined":
        return {"ok": False, "close": True, "message": "이번 확인은 '이번 아님'으로 처리됐습니다. 필요하면 관리자 화면에서 켜 주세요."}
    return {"ok": False, "close": True, "message": EXPIRED_TEXT}


async def _expire_if_needed(state: dict | None, now: datetime, bot=None) -> dict | None:
    if state and state.get("status") in ACTIVE and not is_active(state, now):
        state["status"] = "expired"
        await save_prompt(state)
        await admin_notify.edit_messages(bot, state.get("messages"), EXPIRED_TEXT)
    return state


async def press_on(actor_id: str, now: datetime | None = None, bot=None) -> dict:
    """[지금 켜기] — 빠른 부분만(스위치·기록·상태). 샘플 저장·리포트는 finish_turn_on."""
    now = now or _now()
    if not is_admin(actor_id):
        return {"ok": False, "ephemeral": True, "message": "권한이 없습니다."}
    state = await _expire_if_needed(await get_prompt(), now, bot)
    if not is_active(state, now):
        return _closed_reply(state)
    state["status"] = "on"
    state["decided_by"] = str(actor_id)
    state["decided_at"] = now.isoformat()
    await save_prompt(state)
    await set_mode(True, str(actor_id), "discord")
    return {"ok": True, "message": "개편 스위치를 켰습니다. 비교용 샘플을 저장하는 중입니다(10초쯤 걸립니다).",
            "others_text": "다른 관리자가 개편 스위치를 켰습니다. 관리 › 2부 대비에서 비교 리포트를 볼 수 있습니다."}


async def _pending_draft_count() -> int | None:
    try:
        from bot.services import raid_drafts  # 에이전트 R(레이드 초안) — 있으면 쓴다
    except ImportError:
        return None
    for name in ("count_pending_drafts", "pending_count", "count_pending"):
        fn = getattr(raid_drafts, name, None)
        if fn:
            try:
                return int(await fn())
            except Exception:
                return None
    return None


async def finish_turn_on(bot, actor_id: str, *, sleep=None) -> str:
    """after 샘플 6개 저장 + 비교 리포트 문구. 켠 관리자 외의 버튼 DM은 '처리됨'으로 바꾼다."""
    from bot.services import part2_samples

    kwargs = {"confirm": True}
    if sleep is not None:
        kwargs["sleep"] = sleep
    try:
        result = await part2_samples.capture_samples("after", **kwargs)
    except Exception as e:
        result = {"success": False, "reason": f"{type(e).__name__}: {e}"}
    report = await part2_samples.compare_report()
    return report_text(result, report, await _pending_draft_count())


def report_text(capture: dict, report: dict, drafts: int | None) -> str:
    lines = ["2부 개편 스위치를 켰습니다."]
    if capture.get("success"):
        lines.append(f"개편 후 샘플 {len(capture.get('saved') or [])}개를 저장했습니다."
                     + (f" (못 받은 캐릭터 {len(capture['failed'])}명)" if capture.get("failed") else ""))
    else:
        lines.append(f"개편 후 샘플을 저장하지 못했습니다: {capture.get('reason') or '알 수 없는 오류'}")
    if report.get("available"):
        if report.get("same"):
            lines.append("개편 전과 비교해 바뀐 항목이 없습니다.")
        else:
            lines.append("바뀐 항목:")
            lines.extend(f"· {line}" for line in report["lines"][:15])
            if len(report["lines"]) > 15:
                lines.append(f"외 {len(report['lines']) - 15}건")
    if drafts:
        lines.append(f"확인을 기다리는 레이드 초안 {drafts}건이 있습니다. 관리자 › 레이드에서 확인해 주세요.")
    return "\n".join(lines)


async def press_later(actor_id: str, now: datetime | None = None, bot=None) -> dict:
    now = now or _now()
    if not is_admin(actor_id):
        return {"ok": False, "ephemeral": True, "message": "권한이 없습니다."}
    state = await _expire_if_needed(await get_prompt(), now, bot)
    if not is_active(state, now):
        return _closed_reply(state)
    if int(state.get("snoozes") or 0) >= MAX_SNOOZES:
        return {"ok": False, "ephemeral": True,
                "message": f"'1시간 뒤'는 {MAX_SNOOZES}번까지만 미룰 수 있습니다. 지금 켜거나 '이번 아님'을 골라 주세요."}
    state["snoozes"] = int(state.get("snoozes") or 0) + 1
    state["status"] = "snoozed"
    state["next_at"] = (now + SNOOZE).isoformat()
    await save_prompt(state)
    text = f"1시간 뒤에 다시 묻겠습니다. ({state['snoozes']}/{MAX_SNOOZES})"
    return {"ok": True, "message": text, "others_text": text}


async def press_skip(actor_id: str, now: datetime | None = None, bot=None) -> dict:
    now = now or _now()
    if not is_admin(actor_id):
        return {"ok": False, "ephemeral": True, "message": "권한이 없습니다."}
    state = await _expire_if_needed(await get_prompt(), now, bot)
    if not is_active(state, now):
        return _closed_reply(state)
    state["status"] = "declined"
    state["decided_by"] = str(actor_id)
    state["decided_at"] = now.isoformat()
    await save_prompt(state)
    from bot.services.admin_log import record_admin_action

    await record_admin_action(str(actor_id), "discord", "part2.prompt_skip", "개편 스위치 확인 DM: 이번 아님",
                              detail={"lines": state.get("lines")})
    text = "이번에는 켜지 않습니다. 필요하면 관리자 화면(관리 › 2부 대비)에서 켤 수 있습니다."
    return {"ok": True, "message": text, "others_text": text}


async def edit_other_prompts(bot, exclude_message_id, text: str) -> int:
    """누른 DM은 상호작용 응답으로 이미 고쳤으니, 다른 관리자에게 간 같은 버튼 DM만 고친다."""
    state = await get_prompt() or {}
    refs = [r for r in state.get("messages") or [] if str(r[1]) != str(exclude_message_id)]
    return await admin_notify.edit_messages(bot, refs, text)


async def prompt_tick(bot, now: datetime | None = None) -> str | None:
    """1분 루프 — 만료 처리와 '1시간 뒤' 다시 묻기. 한 일을 돌려준다('expired'/'reasked'/None)."""
    now = now or _now()
    state = await get_prompt()
    if not state or state.get("status") not in ACTIVE:
        return None
    if not is_active(state, now):
        await _expire_if_needed(state, now, bot)
        return "expired"
    if state["status"] == "snoozed":
        next_at = _parse(state.get("next_at"))
        if next_at and now >= next_at:
            if await schema_part2.get_part2_mode():  # 그사이 관리자 화면에서 켰다
                state["status"] = "on"
                await save_prompt(state)
                return None
            state["status"] = "waiting"
            state["next_at"] = None
            await _send_prompt(bot, state)
            await save_prompt(state)
            return "reasked"
    return None
