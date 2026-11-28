"""F2 · 기준 샘플 — 대표 캐릭터 6명의 아머리 원본을 개편 전(before)·직후(after)에 저장하고 비교한다.

- 대표 선택: 딜러·서포터 각각 아이템 레벨 가장 높은/가운데/가장 낮은 캐릭터(모자라면 있는 만큼).
  서포터 여부는 job_classes.is_support. API 키를 등록한 주인의 캐릭터만 고른다.
- 조회: 그 캐릭터 주인의 키로 상세 조회 1회씩, 1.5초 간격(최대 6회).
- before가 이미 있으면 confirm=True 없이는 덮어쓰지 않는다.
- 내보내기(anonymize_samples): 리포가 공개라 캐릭터·길드·영지 이름을 '캐릭터A' 식으로 바꾼다.
"""
from __future__ import annotations

import asyncio
import json
import re

import bot.api.lostark as loa
import bot.database.manager as db
from bot.database import schema_part2
from bot.services import part2_shape

SAMPLE_INTERVAL_SECONDS = 1.5
ROLE_LABELS = {"dealer": "딜러", "support": "서포터"}
LEVEL_LABELS = {"high": "높음", "mid": "가운데", "low": "낮음"}


def sample_label(sample_key: str) -> str:
    role, _, level = sample_key.partition("_")
    return f"{ROLE_LABELS.get(role, role)} · {LEVEL_LABELS.get(level, level)}"


# ── 대표 캐릭터 고르기 ─────────────────────────────────────────

def pick_samples(rows: list[dict]) -> list[dict]:
    """rows: discord_id, character_name, item_level, is_support(+ api_key_id).
    역할별로 레벨 높은 순으로 세우고 맨 위·가운데·맨 아래를 고른다. 같은 캐릭터는 한 번만."""
    picked: list[dict] = []
    for role, is_support in (("dealer", False), ("support", True)):
        group = sorted(
            (r for r in rows if bool(r.get("is_support")) == is_support and r.get("item_level") is not None),
            key=lambda r: (-float(r["item_level"]), r["character_name"]),
        )
        if not group:
            continue
        slots = [("high", 0)]
        if len(group) >= 3:
            slots.append(("mid", len(group) // 2))
        if len(group) >= 2:
            slots.append(("low", len(group) - 1))
        for level, idx in slots:
            picked.append({**group[idx], "sample_key": f"{role}_{level}"})
    return picked


async def _candidate_rows() -> list[dict]:
    async with db._connect() as conn:
        cur = await conn.execute(
            "SELECT uc.discord_id, uc.character_name, uc.item_level, uc.api_key_id, "
            "COALESCE(jc.is_support, 0) "
            "FROM user_characters uc LEFT JOIN job_classes jc ON jc.name = uc.character_class "
            "WHERE uc.item_level IS NOT NULL AND uc.item_level > 0 "
            "AND (uc.discord_id IN (SELECT discord_id FROM user_api_keys) "
            "     OR uc.discord_id IN (SELECT discord_id FROM users))"
        )
        rows = await cur.fetchall()
    keys = ("discord_id", "character_name", "item_level", "api_key_id", "is_support")
    return [dict(zip(keys, r)) for r in rows]


async def choose_samples() -> list[dict]:
    return pick_samples(await _candidate_rows())


async def api_key_for(discord_id: str, api_key_id: int | None = None) -> str | None:
    """그 캐릭터 주인의 키 — 캐릭터에 묶인 계정 키, 없으면 첫 계정, 그것도 없으면 옛 단일 키."""
    if api_key_id:
        key = await db.get_user_api_key_by_id(api_key_id)
        if key:
            return key
    for acc in await db.list_user_api_keys(discord_id):
        key = await db.get_user_api_key_by_id(acc["id"])
        if key:
            return key
    return await db.get_user_api_key(discord_id)


async def fetch_raw(discord_id: str, character_name: str, api_key_id: int | None = None) -> dict | None:
    key = await api_key_for(discord_id, api_key_id)
    if not key:
        return None
    try:
        raw = await loa.get_armory(key, character_name, filters=loa.ARMORY_DETAIL_FILTERS)
    except Exception as e:  # 점검(503)·한도·네트워크 — 이 캐릭터만 건너뛴다
        print(f"[part2_samples] {character_name} 조회 실패: {type(e).__name__}: {e}")
        return None
    return raw if isinstance(raw, dict) else None


# ── 저장 ──────────────────────────────────────────────────────

async def capture_samples(phase: str, *, confirm: bool = False, sleep=asyncio.sleep) -> dict:
    """반환: {success, reason?, needs_confirm?, saved: [{sample_key, character_name}], failed: [이름]}"""
    if phase not in schema_part2.SAMPLE_PHASES:
        return {"success": False, "reason": "알 수 없는 샘플 구분입니다."}
    if phase == "before" and not confirm and await schema_part2.has_samples("before"):
        return {
            "success": False, "needs_confirm": True,
            "reason": "이미 개편 전 기준 샘플이 있습니다. 덮어쓰려면 한 번 더 확인해 주세요.",
        }
    picks = await choose_samples()
    if not picks:
        return {"success": False, "reason": "샘플로 쓸 캐릭터가 없습니다. 원정대 동기화가 된 캐릭터가 있어야 합니다."}

    rows, failed = [], []
    for i, p in enumerate(picks):
        if i:
            await sleep(SAMPLE_INTERVAL_SECONDS)
        raw = await fetch_raw(p["discord_id"], p["character_name"], p.get("api_key_id"))
        if raw is None:
            failed.append(p["character_name"])
            continue
        rows.append({
            "sample_key": p["sample_key"], "character_name": p["character_name"],
            "discord_id": p["discord_id"], "raw": raw, "shape": part2_shape.shape_of(raw),
        })
    if not rows:
        return {"success": False, "reason": "캐릭터 정보를 하나도 받지 못했습니다. 점검 중이거나 API 한도일 수 있습니다.",
                "failed": failed}
    await schema_part2.replace_samples(phase, rows)
    try:
        from bot.services import part2_watch

        part2_watch.invalidate_baseline()
    except Exception:
        pass
    return {
        "success": True,
        "saved": [{"sample_key": r["sample_key"], "character_name": r["character_name"]} for r in rows],
        "failed": failed,
    }


# ── 비교 리포트 ────────────────────────────────────────────────

async def compare_report() -> dict:
    before = await schema_part2.list_samples("before")
    after = await schema_part2.list_samples("after")
    if not before or not after:
        missing = "개편 전" if not before else "개편 후"
        return {"available": False, "reason": f"{missing} 기준 샘플이 아직 없습니다.", "changes": [], "lines": []}
    diffs = part2_shape.diff_shapes(
        part2_shape.union_shapes(s["shape"] for s in before),
        part2_shape.union_shapes(s["shape"] for s in after),
    )
    return {"available": True, "same": not diffs, "changes": diffs, "lines": part2_shape.describe(diffs)}


async def samples_status() -> dict:
    out = {}
    for phase in schema_part2.SAMPLE_PHASES:
        rows = await schema_part2.list_samples(phase)
        out[phase] = {
            "count": len(rows),
            "captured_at": max((r["captured_at"] for r in rows), default=None),
            "items": [
                {"sample_key": r["sample_key"], "label": sample_label(r["sample_key"]),
                 "character_name": r["character_name"], "captured_at": r["captured_at"]}
                for r in rows
            ],
        }
    return out


# ── 이름 가리기(테스트 자료 내보내기) ────────────────────────────

def _letters(i: int) -> str:
    s = ""
    i += 1
    while i:
        i, r = divmod(i - 1, 26)
        s = chr(65 + r) + s
    return s


def _profile(raw) -> dict:
    p = raw.get("ArmoryProfile") if isinstance(raw, dict) else None
    return p if isinstance(p, dict) else {}


def build_name_map(samples: list[dict], extra_names=()) -> dict[str, str]:
    """실제 이름 → 가린 이름. 샘플 캐릭터를 먼저 A, B… 순서로, 나머지 길드원 이름은 그 뒤에."""
    mapping: dict[str, str] = {}

    def add(name, prefix, counter):
        name = (name or "").strip() if isinstance(name, str) else ""
        if len(name) < 2 or name in mapping:
            return
        mapping[name] = f"{prefix}{_letters(counter[0])}"
        counter[0] += 1

    chars, guilds, towns = [0], [0], [0]
    for s in samples:
        add(s.get("character_name"), "캐릭터", chars)
        add(_profile(s.get("raw")).get("CharacterName"), "캐릭터", chars)
    for s in samples:
        add(_profile(s.get("raw")).get("GuildName"), "길드", guilds)
        add(_profile(s.get("raw")).get("TownName"), "영지", towns)
    for n in sorted(set(extra_names)):
        add(n, "캐릭터", chars)
    return mapping


def _replace_all(value, pattern, mapping):
    if isinstance(value, str):
        return pattern.sub(lambda m: mapping[m.group(0)], value) if pattern else value
    if isinstance(value, list):
        return [_replace_all(v, pattern, mapping) for v in value]
    if isinstance(value, dict):
        return {_replace_all(k, pattern, mapping): _replace_all(v, pattern, mapping) for k, v in value.items()}
    return value


def anonymize_samples(samples: list[dict], extra_names=()) -> list[dict]:
    """samples: phase, sample_key, character_name, raw(dict), shape(dict). discord_id·캐릭터 이미지는 버리고,
    모든 문자열(툴팁 JSON 문자열 안까지)에서 이름을 한 번에(겹침 없이) 바꾼다."""
    mapping = build_name_map(samples, extra_names)
    names = sorted(mapping, key=len, reverse=True)
    pattern = re.compile("|".join(re.escape(n) for n in names)) if names else None
    out = []
    for s in samples:
        raw = json.loads(json.dumps(s.get("raw")))
        prof = _profile(raw)
        if "CharacterImage" in prof:
            prof["CharacterImage"] = ""
        out.append({
            "phase": s.get("phase"),
            "sample_key": s.get("sample_key"),
            "character_name": mapping.get(s.get("character_name"), "캐릭터"),
            "raw": _replace_all(raw, pattern, mapping),
            "shape": _replace_all(s.get("shape") or {}, pattern, mapping),
        })
    return out


def leaked_names(exported, names) -> list[str]:
    text = json.dumps(exported, ensure_ascii=False)
    return sorted(n for n in set(names) if isinstance(n, str) and len(n) >= 2 and n in text)
