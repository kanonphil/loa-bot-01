"""F4 공지 → 레이드 초안.

로스트아크 공식 공지 본문을 규칙으로 읽어 "추가할 레이드 / 바뀐 레이드 / 끝나는 익스트림" 초안을 만든다.
자동으로 저장하지 않는다 — 관리자가 레이드 관리 화면의 초안 카드에서 승인해야 기존 레이드·카테고리·
난이도 추가 함수(bot.database.manager)로 저장되고, 관리자 활동 기록에 되돌리기 정보와 함께 남는다.

흐름: 주소 검사(공식 공지 주소만, 요청 전에 거절) → 본문 GET 1회(10초·2MB) → 표준 html.parser로
텍스트 줄 → 기준점 `([가-힣]{2,8}) (레이드|던전) '이름'`마다 문단을 잘라 값 뽑기 → 지금 레이드와 비교 →
raid_drafts 저장(UNIQUE로 중복 방지).

계약: 공지 감지(F3-b)가 try-import로 `create_drafts_from_notice(link, title) -> int`를 부른다.
이 함수는 예외를 밖으로 던지지 않는다.
"""
from __future__ import annotations

import logging
import re
from collections import Counter
from datetime import datetime, timedelta, timezone
from html.parser import HTMLParser
from urllib.parse import urlsplit

import bot.database.manager as db
from bot.database import schema_raid_drafts as store

log = logging.getLogger(__name__)

KST = timezone(timedelta(hours=9))

NOTICE_HOST = "lostark.game.onstove.com"
_NOTICE_PATH = re.compile(r"^/News/Notice/Views/(\d{1,12})$")
FETCH_TIMEOUT = 10
MAX_BYTES = 2 * 1024 * 1024

DIFFICULTIES = ("노말", "하드", "나이트메어", "싱글", "익스트림")  # + 어비스 던전의 "N단계"
_DIFF_ORDER = {d: i for i, d in enumerate(DIFFICULTIES)}
# 기준점 앞말이 이런 말이면 카테고리 후보가 아니다("신규 레이드 '…'").
NOT_CATEGORY = {"신규", "새로운", "해당", "기존", "이번", "다음", "모든", "일부", "전체", "특정", "추가", "각"}

_ANCHOR = re.compile(r"([가-힣]{2,8}) (레이드|던전) '([^'\n]{1,40})'")
_LEVEL_KEY = re.compile(r"입장 ?(가능 ?)?(아이템 ?)?레벨")
_LEVEL_NUM = re.compile(r"(?<![\d,.])(1\d{3}|2\d{3})(?!\d|,\d)(?!\s*골드)")
_GOLD = re.compile(r"(?<![\d,])(\d{1,3}(?:,\d{3})+|\d+)\s*골드")
_GATE = re.compile(r"(\d{1,2})\s*관문")
_DIFF = re.compile("|".join(DIFFICULTIES) + r"|(?<!\d)[1-9]단계")


def _found_difficulties(info: dict) -> list[str]:
    """문단에서 본 난이도 — 노말 → 하드 → 나이트메어 … → 1단계 → 2단계 순."""
    names = set(info["difficulties"]) | set(info["levels"]) | set(info["golds"])
    return sorted(names, key=lambda d: (_DIFF_ORDER.get(d, 10), d))
_BUGFIX = re.compile(r"현상[을이]?\s*수정(하였|했|되었|됐)습니다")
_SENTENCE_END = re.compile(r"(니다|요)\.")
_UNTIL = re.compile(
    r"(\d{1,2})월\s*(\d{1,2})일(?:\s*\([^)]{1,3}\))?\s*(?:(오전|오후)\s*)?(?:(\d{1,2}):(\d{2})|(\d{1,2})시)?[^\n]{0,8}?까지"
)
_NEW_SIGNAL = re.compile(r"신규|새로운|오픈|추가됩니다|추가되었습니다|등장|입장할 수 있")
# 레이드 정보가 아닌 큰 묶음 머리말 — 여기서 문단을 끊는다. 입장·보상처럼 레이드 안 소제목은 끊지 않는다.
_HEADER = re.compile(r"^\s*\[([^\]]{1,20})\]\s*$")
_INNER_HEADER_WORDS = ("입장", "보상", "골드", "난이도", "조건", "레벨", "관문", "기간", "일정", "안내", "정보", "오픈")
_MAX_SEGMENT_LINES = 60


# ── 주소 검사 ─────────────────────────────────────────────────

def normalize_notice_link(link: str) -> str | None:
    """공식 공지 본문 주소면 쿼리·조각을 뗀 표준 주소, 아니면 None. 요청을 보내기 전에 부른다."""
    if not isinstance(link, str):
        return None
    link = link.strip()
    if not link or len(link) > 500 or any(c.isspace() or c == "\\" for c in link):
        return None
    try:
        parts = urlsplit(link)
        port = parts.port
    except ValueError:
        return None
    if parts.scheme != "https" or parts.username or parts.password or port not in (None, 443):
        return None
    if (parts.hostname or "").lower() != NOTICE_HOST:
        return None
    m = _NOTICE_PATH.match(parts.path)
    if not m:
        return None
    return f"https://{NOTICE_HOST}/News/Notice/Views/{m.group(1)}"


# ── 본문 받기 ─────────────────────────────────────────────────

class FetchError(Exception):
    pass


async def _http_get(url: str) -> str:
    """본문 1회 GET. 리다이렉트는 따라가지 않는다(다른 주소로 새지 않게). 2MB 넘으면 중단."""
    import aiohttp

    timeout = aiohttp.ClientTimeout(total=FETCH_TIMEOUT)
    headers = {"User-Agent": "Mozilla/5.0 (guild-bot notice reader)", "Accept": "text/html"}
    async with aiohttp.ClientSession(timeout=timeout) as session:
        async with session.get(url, headers=headers, allow_redirects=False) as resp:
            if resp.status != 200:
                raise FetchError(f"공지 페이지가 응답하지 않았습니다 (HTTP {resp.status}).")
            if resp.content_length and resp.content_length > MAX_BYTES:
                raise FetchError("공지 본문이 너무 큽니다.")
            chunks: list[bytes] = []
            total = 0
            async for chunk in resp.content.iter_chunked(64 * 1024):
                total += len(chunk)
                if total > MAX_BYTES:
                    raise FetchError("공지 본문이 너무 큽니다.")
                chunks.append(chunk)
            charset = resp.charset or "utf-8"
    return b"".join(chunks).decode(charset, errors="replace")


# ── HTML → 텍스트 줄 ───────────────────────────────────────────

_BLOCK_TAGS = {
    "p", "div", "li", "ul", "ol", "br", "h1", "h2", "h3", "h4", "h5", "h6", "tr", "table",
    "section", "article", "blockquote", "dd", "dt", "hr",
}
_SKIP_TAGS = {"script", "style", "noscript", "template", "svg", "head"}
_VOID_TAGS = {"br", "hr", "img", "input", "meta", "link", "area", "base", "col", "embed", "source", "wbr"}


class _TextParser(HTMLParser):
    """본문 영역(.fr-view → article)만 텍스트로. 표는 칸을 " | "로 이어 행 단위 한 줄로 만든다."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.stack: list[tuple[str, str | None]] = []  # (tag, region) region='fr'|'article'|None
        self.buf = {"fr": [], "article": [], "all": []}
        self.skip = 0
        self.in_title = False
        self.title = ""
        self.cell_open = False

    def _regions(self) -> set[str]:
        return {r for _, r in self.stack if r}

    def _emit(self, text: str) -> None:
        regions = self._regions()
        for key in regions | {"all"}:
            self.buf[key].append(text)

    def handle_starttag(self, tag, attrs):
        if tag in _SKIP_TAGS:
            if tag not in _VOID_TAGS:
                self.skip += 1
            if tag == "head":
                pass
            return
        if tag == "title":
            self.in_title = True
        classes = (dict(attrs).get("class") or "").split()
        region = "fr" if "fr-view" in classes else ("article" if tag == "article" else None)
        if tag not in _VOID_TAGS:
            self.stack.append((tag, region))
        if self.skip:
            return
        if tag in ("td", "th"):
            if self.cell_open:
                self._emit(" | ")
            self.cell_open = True
        elif tag in _BLOCK_TAGS:
            if tag == "tr":
                self.cell_open = False
            self._emit("\n")

    def handle_endtag(self, tag):
        if tag in _SKIP_TAGS and tag not in _VOID_TAGS:
            self.skip = max(0, self.skip - 1)
            return
        if tag == "title":
            self.in_title = False
        # 짝이 안 맞는 HTML도 견디게 가장 가까운 같은 태그까지 닫는다
        for i in range(len(self.stack) - 1, -1, -1):
            if self.stack[i][0] == tag:
                del self.stack[i:]
                break
        if self.skip:
            return
        if tag in _BLOCK_TAGS:
            if tag == "tr":
                self.cell_open = False
            self._emit("\n")

    def handle_data(self, data):
        if self.in_title:
            self.title += data
        if self.skip:
            return
        self._emit(data)


def html_to_lines(html: str) -> tuple[list[str], str]:
    """(본문 텍스트 줄, <title>). 본문 영역이 없으면 페이지 전체."""
    p = _TextParser()
    try:
        p.feed(html)
        p.close()
    except Exception:  # html.parser는 거의 안 깨지지만 공지 하나 때문에 봇이 멈추면 안 된다
        log.debug("html parse error", exc_info=True)
    for key in ("fr", "article", "all"):
        text = "".join(p.buf[key])
        if text.strip():
            break
    lines = []
    for raw in text.split("\n"):
        line = re.sub(r"[ \t ​]+", " ", raw).strip()
        # 양 끝의 빈 칸 구분자 제거 — 묶음 반복((\s*\|\s*)+)은 빈 칸이 많은 줄에서 시간이 폭증한다
        line = re.sub(r"[\s|]+$", "", line)
        line = re.sub(r"^[\s|]+", "", line)
        if line:
            lines.append(_normalize_quotes(line))
    return lines, re.sub(r"\s+", " ", p.title).strip()


def _normalize_quotes(s: str) -> str:
    return (s.replace("‘", "'").replace("’", "'").replace("“", "'").replace("”", "'")
            .replace("「", "'").replace("」", "'").replace("`", "'"))


# ── 문단 자르기 + 값 뽑기 ──────────────────────────────────────

def _is_outer_header(line: str) -> bool:
    m = _HEADER.match(line)
    return bool(m) and not any(w in m.group(1) for w in _INNER_HEADER_WORDS)


def _segments(lines: list[str]) -> list[dict]:
    """기준점 줄마다 문단 하나. 다음 기준점(다른 레이드)·큰 머리말·최대 줄 수에서 끊는다."""
    segs: list[dict] = []
    cur: dict | None = None
    for line in lines:
        anchors = list(_ANCHOR.finditer(line))
        if anchors:
            m = anchors[0]
            prefix, kind_word, name = m.group(1), m.group(2), m.group(3).strip()
            if cur is not None and cur["name"] == name and not _BUGFIX.search(line):
                cur["lines"].append(line)
                continue
            cur = {"prefix": prefix, "kind_word": kind_word, "name": name, "lines": [line]}
            segs.append(cur)
            continue
        if cur is None:
            continue
        if _is_outer_header(line) or len(cur["lines"]) >= _MAX_SEGMENT_LINES:
            cur = None
            continue
        cur["lines"].append(line)
    return segs


def _is_bugfix_segment(seg: dict) -> bool:
    """기준점이 들어간 문장이 "…현상을 수정하였습니다"로 끝나면 버그 수정 문단."""
    text = " ".join(seg["lines"])
    start = text.find(f"'{seg['name']}'")
    rest = text[start:] if start >= 0 else text
    end = _SENTENCE_END.search(rest)
    sentence = rest[: end.end()] if end else rest
    return bool(_BUGFIX.search(sentence))


def _clip(line: str) -> str:
    return line if len(line) <= 200 else line[:197] + "…"


def _infer_until(m: re.Match, now: datetime) -> str:
    month, day = int(m.group(1)), int(m.group(2))
    ampm, hh, mm, h_only = m.group(3), m.group(4), m.group(5), m.group(6)
    if hh is not None:
        hour, minute = int(hh), int(mm)
    elif h_only is not None:
        hour, minute = int(h_only), 0
    else:
        hour, minute = 6, 0  # 정기 점검 시각
    if ampm == "오후" and hour < 12:
        hour += 12
    year = now.year
    if month < now.month - 6:
        year += 1
    elif month > now.month + 6:
        year -= 1
    try:
        return datetime(year, month, day, min(hour, 23), min(minute, 59), tzinfo=KST).isoformat()
    except ValueError:
        return ""


def extract_segment(seg: dict, now: datetime | None = None) -> dict:
    """문단 하나에서 값과 근거 문장. 못 찾은 값은 None."""
    now = now or datetime.now(KST)
    lines = [ln for ln in seg["lines"] if not (_BUGFIX.search(ln) and ln is not seg["lines"][0])]
    prefix = seg["prefix"]
    category = None if prefix in NOT_CATEGORY else prefix
    out: dict = {
        "quoted": seg["name"], "category": category, "kind_word": seg["kind_word"],
        "levels": {}, "golds": {}, "gates": None, "difficulties": [],
        "extreme": None, "until": None, "has_numbers": False,
        "evidence": {"name": _clip(seg["lines"][0])},
    }
    ev = out["evidence"]
    if category:
        ev["category"] = _clip(seg["lines"][0])

    def add_diff(d: str, line: str):
        if d not in out["difficulties"]:
            out["difficulties"].append(d)
            ev.setdefault(f"diff:{d}", _clip(line))

    gate_max = 0
    for line in lines:
        is_row = " | " in line
        diffs = [(m.start(), m.group(0)) for m in _DIFF.finditer(line)]
        # 익스트림은 난이도로도 쓰이지만 "익스트림 레이드 '…' 종료"처럼 종류 말로도 쓰인다 — 숫자와 짝일 때만 난이도
        for _, d in diffs:
            if d != "익스트림":
                add_diff(d, line)
        has_level_key = bool(_LEVEL_KEY.search(line))
        if has_level_key or is_row:
            nums = [(m.start(), int(m.group(1))) for m in _LEVEL_NUM.finditer(line)]
            if nums:
                if diffs:
                    for i, (pos, d) in enumerate(diffs):
                        nxt = diffs[i + 1][0] if i + 1 < len(diffs) else len(line)
                        cand = [n for p, n in nums if pos < p < nxt]
                        if cand and d not in out["levels"]:
                            out["levels"][d] = cand[0]
                            ev[f"level:{d}"] = _clip(line)
                            add_diff(d, line)
                elif has_level_key and len(nums) == 1 and "" not in out["levels"]:
                    out["levels"][""] = nums[0][1]  # 난이도 없이 레벨 하나 — 난이도가 하나뿐이면 그쪽
                    ev["level:"] = _clip(line)
        golds = [int(m.group(1).replace(",", "")) for m in _GOLD.finditer(line)]
        if golds and diffs and (is_row or len({d for _, d in diffs}) == 1):
            d = diffs[0][1]
            if d not in out["golds"]:
                out["golds"][d] = golds[-1]
                ev[f"gold:{d}"] = _clip(line)
                add_diff(d, line)
        for m in _GATE.finditer(line):
            n = int(m.group(1))
            if 0 < n <= 10 and n > gate_max:
                gate_max = n
                ev["gates"] = _clip(line)
        if "익스트림" in line:
            if re.search(r"종료", line):
                out["extreme"] = "end"
                ev["extreme"] = _clip(line)
            elif re.search(r"오픈|시작|추가|등장", line) and out["extreme"] is None:
                out["extreme"] = "open"
                ev["extreme"] = _clip(line)
        um = _UNTIL.search(line)
        if um and out["until"] is None:
            iso = _infer_until(um, now)
            if iso:
                out["until"] = iso
                ev["until"] = _clip(line)
    if "" in out["levels"]:
        lone = out["levels"].pop("")
        if len(out["difficulties"]) == 1 and out["difficulties"][0] not in out["levels"]:
            d = out["difficulties"][0]
            out["levels"][d] = lone
            ev[f"level:{d}"] = ev.pop("level:")
        elif not out["difficulties"]:
            out["levels"]["노말"] = lone
            out["difficulties"].append("노말")
            ev["level:노말"] = ev.pop("level:")
        else:
            ev.pop("level:", None)
    out["gates"] = gate_max or None
    out["has_numbers"] = bool(out["levels"] or out["golds"])
    out["text"] = " ".join(lines)
    return out


def parse_notice(html: str, now: datetime | None = None) -> tuple[list[dict], str]:
    """공지 HTML → (레이드별 뽑은 값 목록, 제목). 같은 레이드가 여러 문단에 나오면 합친다."""
    lines, title = html_to_lines(html)
    merged: dict[str, dict] = {}
    for seg in _segments(lines):
        if _is_bugfix_segment(seg):
            continue
        info = extract_segment(seg, now)
        prev = merged.get(info["quoted"])
        if prev is None:
            merged[info["quoted"]] = info
            continue
        for key in ("levels", "golds"):
            for d, v in info[key].items():
                if d not in prev[key]:
                    prev[key][d] = v
                    prev["evidence"][f"{key[:-1]}:{d}"] = info["evidence"].get(f"{key[:-1]}:{d}")
        for d in info["difficulties"]:
            if d not in prev["difficulties"]:
                prev["difficulties"].append(d)
        if (info["gates"] or 0) > (prev["gates"] or 0):
            prev["gates"] = info["gates"]
            prev["evidence"]["gates"] = info["evidence"].get("gates")
        for key in ("extreme", "until", "category"):
            if prev[key] is None and info[key] is not None:
                prev[key] = info[key]
                if key in info["evidence"]:
                    prev["evidence"][key] = info["evidence"][key]
        prev["has_numbers"] = prev["has_numbers"] or info["has_numbers"]
        prev["text"] += " " + info["text"]
    return list(merged.values()), title


# ── 지금 레이드와 비교 ─────────────────────────────────────────

def _core_name(quoted: str) -> str:
    """'고통의 마녀, 세르카' → '세르카'. 쉼표가 없으면 그대로."""
    return quoted.rsplit(",", 1)[-1].strip() if "," in quoted else quoted.strip()


def match_existing_raid(quoted: str, raids: dict) -> str | None:
    if quoted in raids:
        return quoted
    core = _core_name(quoted)
    if core in raids:
        return core
    compact = quoted.replace(" ", "")
    for name in raids:
        if len(name) >= 2 and name.replace(" ", "") in compact:
            return name
    for name in raids:
        if len(core) >= 2 and core.replace(" ", "") in name.replace(" ", ""):
            return name
    for name, info in raids.items():
        short = (info.get("short_name") or "").replace(" ", "")
        if len(short) >= 2 and re.search(rf"(?<![가-힣0-9]){re.escape(short)}(?![가-힣0-9])", quoted.replace(" ", "")):
            return name
    return None


def match_category(candidate: str | None, categories: list[dict]) -> str | None:
    if not candidate:
        return None
    names = [c["name"] for c in categories]
    for n in names:
        if n == candidate or n.replace(" ", "") in (candidate + "레이드", candidate + "던전"):
            return n
    for n in names:
        if n.startswith(candidate):
            return n
    return None


def _category_slots(category: str | None, kind_word: str, raids: dict) -> tuple[int, int | None]:
    """새 레이드의 인원 기본값 — 같은 카테고리 레이드에서 가장 흔한 값, 없으면 레이드 8인(4분할)·던전 4인."""
    counter: Counter = Counter()
    for info in raids.values():
        if info.get("category") == category:
            for d in (info.get("difficulties") or {}).values():
                counter[(d.get("total_slots"), d.get("party_split"))] += 1
    if counter:
        (total, split), _ = counter.most_common(1)[0]
        if total:
            return int(total), (int(split) if split else None)
    return (4, None) if kind_word == "던전" else (8, 4)


def build_drafts(infos: list[dict], raids: dict, categories: list[dict]) -> list[dict]:
    """뽑은 값 → 초안 목록 [{kind, raid_name, payload, evidence}]."""
    drafts = []
    for info in infos:
        ev = {k: v for k, v in info["evidence"].items() if v}
        existing = match_existing_raid(info["quoted"], raids)
        if existing:
            cur = raids[existing]
            if info["extreme"] == "end":
                # 종료 시각을 못 찾았으면 빈칸으로 두고 관리자가 채운다
                drafts.append({
                    "kind": "end", "raid_name": existing,
                    "payload": {
                        "name": existing,
                        "available_from": cur.get("available_from"),
                        "available_until": info["until"],
                        "current_until": cur.get("available_until"),
                    },
                    "evidence": ev,
                })
                continue
            if not info["has_numbers"]:
                continue
            diffs_now = cur.get("difficulties") or {}
            gold_now = cur.get("difficulty_gold") or {}
            changes = []
            for d in _found_difficulties(info):
                lv, gd = info["levels"].get(d), info["golds"].get(d)
                if lv is None and gd is None:
                    continue
                now_d = diffs_now.get(d)
                if now_d is None:
                    changes.append({"difficulty": d, "add": True, "min_level": lv, "clear_gold": gd,
                                    "current_level": None, "current_gold": None})
                    continue
                cur_gold = now_d.get("clear_gold", gold_now.get(d))
                if (lv is not None and lv != now_d.get("min_level")) or (gd is not None and gd != cur_gold):
                    changes.append({
                        "difficulty": d, "add": False,
                        "min_level": lv if lv is not None else now_d.get("min_level"),
                        "clear_gold": gd if gd is not None else cur_gold,
                        "current_level": now_d.get("min_level"), "current_gold": cur_gold,
                    })
            if changes:
                total, split = _category_slots(cur.get("category"), info["kind_word"], raids)
                drafts.append({
                    "kind": "change", "raid_name": existing,
                    "payload": {"name": existing, "changes": changes, "gates": info["gates"],
                                "total_slots": total, "party_split": split},
                    "evidence": ev,
                })
            continue
        # 새 레이드 — 숫자나 "신규/오픈" 같은 말이 없으면 단순 언급일 수 있어 만들지 않는다
        if info["extreme"] == "end":
            continue
        if not (info["has_numbers"] or _NEW_SIGNAL.search(info["text"])):
            continue
        cat_existing = match_category(info["category"], categories)
        category_is_new = bool(info["category"]) and cat_existing is None
        category = cat_existing or info["category"] or ""
        total, split = _category_slots(cat_existing, info["kind_word"], raids)
        diff_names = _found_difficulties(info)
        if not diff_names:
            diff_names = ["노말"]
        name = _core_name(info["quoted"])
        payload = {
            "name": name,
            "short_name": name[:20],
            "icon": "⚔️",
            "category": category,
            "category_is_new": category_is_new,
            "category_is_extreme": category_is_new and "익스트림" in category,
            "gates": info["gates"],
            "total_slots": total,
            "party_split": split,
            "difficulties": [
                {"difficulty": d, "min_level": info["levels"].get(d), "clear_gold": info["golds"].get(d)}
                for d in diff_names
            ],
            "available_until": info["until"] if info["extreme"] == "open" else None,
        }
        if info["quoted"] != name:
            payload["full_name"] = info["quoted"]
        drafts.append({"kind": "new", "raid_name": name, "payload": payload, "evidence": ev})
    return drafts


# ── 공지 → 초안 저장 ───────────────────────────────────────────

async def _current_state() -> tuple[dict, list[dict]]:
    return await db.get_raids_dict(), await db.get_categories()


async def drafts_from_html(link: str, title: str, html: str) -> dict:
    infos, page_title = parse_notice(html)
    raids, categories = await _current_state()
    drafts = build_drafts(infos, raids, categories)
    created = 0
    for d in drafts:
        if await store.insert_draft(link, title or page_title, d["kind"], d["raid_name"], d["payload"], d["evidence"]):
            created += 1
    return {"success": True, "found": len(drafts), "created": created, "reason": None}


async def build_from_link(link: str, title: str = "") -> dict:
    """주소 검사 → 본문 1회 GET → 초안 저장. {success, found, created, reason}."""
    canonical = normalize_notice_link(link)
    if canonical is None:
        return {"success": False, "found": 0, "created": 0,
                "reason": "로스트아크 공식 공지 주소(lostark.game.onstove.com/News/Notice/Views/번호)만 읽을 수 있습니다."}
    try:
        html = await _http_get(canonical)
    except FetchError as e:
        return {"success": False, "found": 0, "created": 0, "reason": str(e)}
    except Exception as e:
        log.warning("raid draft fetch failed: %s: %s", type(e).__name__, e)
        return {"success": False, "found": 0, "created": 0, "reason": "공지 페이지를 읽지 못했습니다. 잠시 후 다시 시도해주세요."}
    return await drafts_from_html(canonical, title, html)


async def create_drafts_from_notice(link: str, title: str) -> int:
    """F3-b 공지 감지의 계약 함수 — 만든 초안 수. 예외를 던지지 않는다."""
    try:
        result = await build_from_link(link, title)
        if not result["success"]:
            log.info("raid drafts skipped for %s: %s", link, result["reason"])
        return int(result.get("created") or 0)
    except Exception:
        log.exception("create_drafts_from_notice failed: %s", link)
        return 0


# ── 승인 · 무시 ────────────────────────────────────────────────

def _int_or_none(v) -> int | None:
    if v is None or v == "":
        return None
    if isinstance(v, bool):
        return None
    if isinstance(v, int):
        return v
    s = str(v).strip().replace(",", "")
    return int(s) if s.isascii() and s.isdigit() else None


def _validation_error(min_level, total_slots, party_split, gates, clear_gold) -> str | None:
    from bot.api.routes.internal import _difficulty_validation_error

    err = _difficulty_validation_error(min_level, total_slots, party_split, gates)
    if err:
        return err
    if clear_gold is not None and clear_gold < 0:
        return "클리어 골드는 0 이상이어야 합니다."
    return None


async def _log(discord_id: str, action: str, summary: str, **kw) -> None:
    from bot.services.admin_log import record_admin_action

    await record_admin_action(discord_id, "web", action, summary, **kw)


async def _apply_new(draft: dict, p: dict, discord_id: str) -> dict:
    from bot.data import raids as raids_module

    name = str(p.get("name") or "").strip()[:40]
    short = str(p.get("short_name") or "").strip()[:20]
    icon = str(p.get("icon") or "").strip()[:8] or "⚔️"
    category = str(p.get("category") or "").strip()[:30]
    if not name or not short:
        return {"success": False, "reason": "이름과 약칭은 비울 수 없습니다."}
    if not category:
        return {"success": False, "reason": "카테고리를 골라주세요."}
    total = _int_or_none(p.get("total_slots"))
    split = _int_or_none(p.get("party_split"))
    gates = _int_or_none(p.get("gates")) or 1
    if not total:
        return {"success": False, "reason": "인원을 입력해주세요."}
    diffs = []
    for d in p.get("difficulties") or []:
        dn = str(d.get("difficulty") or "").strip()[:20]
        if not dn:
            continue
        lv = _int_or_none(d.get("min_level"))
        if lv is None:
            return {"success": False, "reason": f"{dn} 입장 레벨을 입력하거나 그 난이도를 빼주세요."}
        gold = _int_or_none(d.get("clear_gold"))
        err = _validation_error(lv, total, split, gates, gold)
        if err:
            return {"success": False, "reason": err}
        diffs.append((dn, lv, gold))
    if not diffs:
        return {"success": False, "reason": "난이도를 하나 이상 넣어주세요."}
    if len({d[0] for d in diffs}) != len(diffs):
        return {"success": False, "reason": "같은 난이도가 두 번 들어 있습니다."}
    until = p.get("available_until") or None
    if until:
        _, until, err = raids_module.normalize_period(None, until)
        if err:
            return {"success": False, "reason": err}

    if await db.raid_exists(name):
        return {"success": False, "reason": f'이미 "{name}" 레이드가 있습니다.'}
    cats = await db.get_categories()
    created_category = None
    if category not in {c["name"] for c in cats}:
        if not p.get("category_is_new"):
            return {"success": False, "reason": f"{category} 카테고리가 없습니다."}
        next_sort = max((c["sort_order"] for c in cats), default=-1) + 1
        if not await db.add_category(category, next_sort):
            return {"success": False, "reason": "카테고리를 만들지 못했습니다."}
        if p.get("category_is_extreme"):
            await db.update_category_extreme(category, True)
        created_category = category
    try:
        if not await db.add_raid(name, short, icon, category):
            raise RuntimeError(f'"{name}" 레이드를 추가하지 못했습니다. (이미 있는 이름일 수 있어요)')
        for dn, lv, gold in diffs:
            next_sort = await db.get_next_difficulty_sort_order(name)
            if not await db.add_difficulty(name, dn, lv, total, split, gates, next_sort, gold):
                raise RuntimeError(f"{dn} 난이도를 추가하지 못했습니다.")
        if until:
            await db.set_raid_period(name, None, until)
    except Exception as e:
        # 반쯤 만든 레이드·카테고리가 남지 않게 되돌린다
        await db.remove_raid(name)
        if created_category:
            await db.remove_category(created_category)
        await raids_module.reload()
        return {"success": False, "reason": str(e) if isinstance(e, RuntimeError) else "레이드를 추가하지 못했습니다."}
    await raids_module.reload()
    diff_text = ", ".join(f"{dn} {lv}" for dn, lv, _ in diffs)
    summary = f'공지 초안 승인: 레이드 "{name}" 추가 ({category}{" · 새 카테고리" if created_category else ""}, {diff_text})'
    await _log(
        discord_id, "raid.create", summary, target=name,
        detail={"draft_id": draft["id"], "notice_link": draft["notice_link"]},
        undo={"type": "raid_draft_create", "raid": name, "category": created_category, "draft_id": draft["id"]},
    )
    return {"success": True, "reason": None, "raid": name}


async def _apply_change(draft: dict, p: dict, discord_id: str) -> dict:
    from bot.data import raids as raids_module

    name = draft["raid_name"]
    raids = await db.get_raids_dict()
    cur = raids.get(name)
    if cur is None:
        return {"success": False, "reason": f'"{name}" 레이드를 찾을 수 없습니다.'}
    diffs_now = cur.get("difficulties") or {}
    gold_now = cur.get("difficulty_gold") or {}
    before, added, plan = [], [], []
    for c in p.get("changes") or []:
        dn = str(c.get("difficulty") or "").strip()
        lv = _int_or_none(c.get("min_level"))
        gold = _int_or_none(c.get("clear_gold"))
        now_d = diffs_now.get(dn)
        if now_d is None:
            total = _int_or_none(p.get("total_slots")) or 8
            split = _int_or_none(p.get("party_split"))
            gates = _int_or_none(p.get("gates")) or max([d.get("gates") or 1 for d in diffs_now.values()] or [1])
            if lv is None:
                return {"success": False, "reason": f"{dn} 입장 레벨을 입력하거나 그 줄을 빼주세요."}
            err = _validation_error(lv, total, split, gates, gold)
            if err:
                return {"success": False, "reason": err}
            plan.append(("add", dn, lv, total, split, gates, gold))
            continue
        lv = lv if lv is not None else now_d.get("min_level")
        err = _validation_error(lv, now_d["total_slots"], now_d.get("party_split"), now_d.get("gates") or 1, gold)
        if err:
            return {"success": False, "reason": err}
        plan.append(("update", dn, lv, now_d["total_slots"], now_d.get("party_split"), now_d.get("gates") or 1, gold))
        before.append({
            "difficulty": dn, "min_level": now_d.get("min_level"), "total_slots": now_d["total_slots"],
            "party_split": now_d.get("party_split"), "gates": now_d.get("gates") or 1,
            "clear_gold": now_d.get("clear_gold", gold_now.get(dn)),
        })
    if not plan:
        return {"success": False, "reason": "바꿀 난이도가 없습니다."}
    texts = []
    for op, dn, lv, total, split, gates, gold in plan:
        if op == "add":
            next_sort = await db.get_next_difficulty_sort_order(name)
            if not await db.add_difficulty(name, dn, lv, total, split, gates, next_sort, gold):
                await raids_module.reload()
                return {"success": False, "reason": f"{dn} 난이도를 추가하지 못했습니다."}
            added.append(dn)
            texts.append(f"{dn} 추가 {lv}")
        else:
            await db.update_difficulty(name, dn, lv, total, split, gates, clear_gold=gold)
            texts.append(f"{dn} 입장 {lv} · 골드 {gold if gold is not None else '미입력'}")
    await raids_module.reload()
    await _log(
        discord_id, "difficulty.update", f'공지 초안 승인: {name} 난이도 변경 ({", ".join(texts)})', target=name,
        detail={"draft_id": draft["id"], "notice_link": draft["notice_link"]},
        undo={"type": "raid_draft_change", "raid": name, "before": before, "added": added, "draft_id": draft["id"]},
    )
    return {"success": True, "reason": None, "raid": name}


async def _apply_end(draft: dict, p: dict, discord_id: str) -> dict:
    from bot.data import raids as raids_module

    name = draft["raid_name"]
    raids = await db.get_raids_dict()
    cur = raids.get(name)
    if cur is None:
        return {"success": False, "reason": f'"{name}" 레이드를 찾을 수 없습니다.'}
    until_raw = p.get("available_until")
    if not until_raw:
        return {"success": False, "reason": "종료 시각을 입력해주세요."}
    start, end, err = raids_module.normalize_period(cur.get("available_from"), until_raw)
    if err:
        return {"success": False, "reason": err}
    await db.set_raid_period(name, start, end)
    await raids_module.reload()
    await _log(
        discord_id, "raid.period", f'공지 초안 승인: 레이드 "{name}" 운영 종료 {end}', target=name,
        detail={"draft_id": draft["id"], "available_from": start, "available_until": end},
        undo={"type": "raid_draft_end", "raid": name,
              "available_from": cur.get("available_from"), "available_until": cur.get("available_until")},
    )
    return {"success": True, "reason": None, "raid": name}


async def apply_draft(draft_id: int, discord_id: str, payload: dict | None) -> dict:
    """관리자가 칸을 고친 값(payload)으로 승인. payload가 없으면 초안 값 그대로."""
    draft = await store.get_draft(draft_id)
    if draft is None:
        return {"success": False, "reason": "초안을 찾을 수 없습니다."}
    if draft["status"] != "pending":
        return {"success": False, "reason": "이미 처리한 초안입니다."}
    if not await store.claim_draft(draft_id, "applied", discord_id):
        return {"success": False, "reason": "이미 처리한 초안입니다."}
    p = {**draft["payload"], **(payload or {})}
    handler = {"new": _apply_new, "change": _apply_change, "end": _apply_end}.get(draft["kind"])
    try:
        result = await handler(draft, p, discord_id) if handler else {"success": False, "reason": "알 수 없는 초안입니다."}
    except Exception as e:
        log.exception("apply raid draft failed")
        result = {"success": False, "reason": f"처리하지 못했습니다: {type(e).__name__}"}
    if not result.get("success"):
        await store.release_draft(draft_id)
    return result


async def dismiss_draft(draft_id: int, discord_id: str) -> dict:
    draft = await store.get_draft(draft_id)
    if draft is None:
        return {"success": False, "reason": "초안을 찾을 수 없습니다."}
    if not await store.claim_draft(draft_id, "dismissed", discord_id):
        return {"success": False, "reason": "이미 처리한 초안입니다."}
    return {"success": True, "reason": None}


async def list_pending() -> list[dict]:
    return await store.list_drafts("pending")


async def count_pending_drafts() -> int:
    """대기 중인 초안 수 — 개편 스위치를 켠 뒤 보내는 리포트 DM(part2_watch)이 쓴다."""
    return len(await store.list_drafts("pending", limit=500))


# ── 되돌리기(관리자 활동 기록) ─────────────────────────────────

async def perform_undo(undo: dict) -> tuple[bool, str | None]:
    """admin_log._perform_undo가 type이 raid_draft_*인 기록을 여기로 넘긴다."""
    from bot.data import raids as raids_module

    kind = undo.get("type")
    name = undo.get("raid") or ""
    if kind == "raid_draft_create":
        if not await db.raid_exists(name):
            return False, f'"{name}" 레이드를 찾을 수 없습니다.'
        live = await db.count_live_parties_for_raid(name)
        if live:
            return False, f"진행 중인 공대가 {live}개 있어 되돌릴 수 없습니다."
        await db.remove_raid(name)
        category = undo.get("category")
        if category and not await db.count_raids_in_category(category):
            await db.remove_category(category)
        await raids_module.reload()
        return True, None
    if kind == "raid_draft_change":
        if not await db.raid_exists(name):
            return False, f'"{name}" 레이드를 찾을 수 없습니다.'
        for dn in undo.get("added") or []:
            await db.remove_difficulty(name, dn)
        for b in undo.get("before") or []:
            await db.update_difficulty(
                name, b["difficulty"], b["min_level"], b["total_slots"], b.get("party_split"), b.get("gates") or 1,
                clear_gold=b.get("clear_gold"),
            )
        await raids_module.reload()
        return True, None
    if kind == "raid_draft_end":
        if not await db.set_raid_period(name, undo.get("available_from"), undo.get("available_until")):
            return False, f'"{name}" 레이드를 찾을 수 없습니다.'
        await raids_module.reload()
        return True, None
    return False, "되돌릴 수 없는 기록입니다."
