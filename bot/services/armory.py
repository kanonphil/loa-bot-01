"""캐릭터 상세 정보(스킬/아크패시브/장신구/보석) 조회 — 웹 캐릭터 상세 페이지가 사용.

이전에는 페이지를 열 때(F5 포함)마다 로스트아크 API를 실시간 호출했다. 뷰당 1회
호출이라 API 한도(키당 분당 100건) 자체는 문제없었지만, 사용자 쪽에서 "동기화
버튼을 눌러야만 갱신되게 해달라"고 요청해 캐시 우선 조회 방식으로 바꿨다 —
get_character_armory_detail은 캐시가 있으면 그걸 그대로 반환하고, "동기화" 버튼이
호출하는 sync_character_armory_detail만 실제로 API를 호출한다.

부계정 지원 이후 캐릭터마다 API 키가 다를 수 있어서, expedition.resolve_character_account로
이 캐릭터가 실제로 속한 계정을 먼저 찾은 뒤 그 키로 아머리를 조회한다.
"""
import bot.api.lostark as loa
import bot.database.manager as db
from bot.api.armory_parser import ARMORY_SECTIONS, parse_armory_detail
from bot.services.expedition import resolve_character_account


async def _record_alert(kind: str, signature: str, detail: str, example: str) -> None:
    try:
        from bot.database import schema_part2
        await schema_part2.record_schema_alert(kind, signature, detail, example)
    except Exception as e:
        print(f"[armory] 변경 기록 저장 실패: {type(e).__name__}: {e}")


async def _merge_failed_sections(detail: dict, previous: dict | None, character_name: str) -> dict:
    """파싱에 실패한 구역은 이전 캐시의 같은 구역으로 되돌리고 stale_sections에 적는다.
    이전 캐시도 없으면 빈 값 그대로 두되, 화면이 '반영 중'으로 표시하도록 똑같이 적는다."""
    failed = detail.get("failed_sections") or []
    reasons = detail.pop("failed_reasons", {}) or {}
    stale: list[str] = []
    old = (previous or {}).get("detail") or {}
    for section in failed:
        for key in ARMORY_SECTIONS.get(section, ()):
            if key in old:
                detail[key] = old[key]
        stale.append(section)
        await _record_alert("section_failed", f"section_failed:{section}", reasons.get(section, ""), character_name)
    for t in detail.get("unknown_equipment_types") or []:
        await _record_alert("new_equipment_type", f"new_equipment_type:{t}", f"처음 보는 장비 부위: {t}", character_name)
    if stale:
        detail["stale_sections"] = stale
        detail["stale_since"] = (previous or {}).get("synced_at")
    else:
        detail.pop("stale_sections", None)
    return detail


async def _with_flags(detail: dict) -> dict:
    try:
        from bot.database import schema_part2
        detail["part2_mode"] = await schema_part2.get_part2_mode()
    except Exception:
        detail["part2_mode"] = False
    return detail


async def get_character_armory_detail(discord_id: str, character_name: str) -> dict:
    """반환: 성공 시 파싱된 아머리 정보 dict, 실패 시 {"error": "메시지"}.
    캐시가 있으면 API를 호출하지 않고 그대로 반환한다. 캐시가 아예 없는 최초 조회일 때만
    한 번 자동으로 채워준다(빈 화면을 보여주지 않기 위함) — 그 다음부터는 반드시
    "동기화" 버튼(sync_character_armory_detail)을 눌러야 최신 정보로 갱신된다."""
    cached = await db.get_character_armory_cache(discord_id, character_name)
    if cached:
        detail = cached["detail"]
        detail["synced_at"] = cached["synced_at"]
        return await _with_flags(detail)
    return await sync_character_armory_detail(discord_id, character_name)


async def sync_character_armory_detail(discord_id: str, character_name: str) -> dict:
    """로스트아크 API를 실제로 호출해 최신 정보로 캐시를 갱신한다. "동기화" 버튼 전용 —
    페이지를 그냥 열기만 해서는(캐시가 있는 한) 호출되지 않는다."""
    _, api_key_id, error = await resolve_character_account(discord_id, character_name)
    if error:
        return {"error": error}

    api_key = await db.get_user_api_key_by_id(api_key_id)
    if not api_key:
        return {"error": "API 키를 찾을 수 없습니다."}

    try:
        raw = await loa.get_armory(api_key, character_name, filters=loa.ARMORY_DETAIL_FILTERS)
    except RuntimeError as e:
        return {"error": str(e)}

    if raw is None:
        return {"error": "캐릭터 정보를 찾을 수 없습니다."}

    previous = await db.get_character_armory_cache(discord_id, character_name)
    try:
        detail = parse_armory_detail(raw)
    except Exception as e:
        # 응답 전체가 예상과 다른 모양 — 캐시는 건드리지 않고 기록만 남긴다.
        await _record_alert("parse_failed", f"parse_failed:{type(e).__name__}", f"{type(e).__name__}: {e}", character_name)
        return {"error": "캐릭터 정보 형식이 바뀌어 지금은 읽지 못했습니다. 이전 정보는 그대로 남아 있습니다."}

    detail = await _merge_failed_sections(detail, previous, character_name)
    try:
        from bot.services import part2_watch  # F3-c(응답 모양 감시) — 있으면 쓴다
        await part2_watch.observe_armory(raw, character_name)
    except ImportError:
        pass
    except Exception as e:
        print(f"[armory] 응답 모양 감시 실패(동기화는 계속): {type(e).__name__}: {e}")

    # 이 조회에는 이미 전투력이 들어있으니, 랭킹 캐시를 공짜로 최신화한다(추가 API 호출 없음).
    raw_cp = (raw.get("ArmoryProfile") or {}).get("CombatPower")
    cp = loa.parse_combat_power(raw_cp)
    if cp:
        updated = await db.update_character_combat_power(discord_id, character_name, cp)
        if not updated:
            # user_characters에 (discord_id, character_name) 행이 없어 갱신이 반영되지 않음
            # — 랭킹에서 이 캐릭터가 계속 안 보이는 원인이 될 수 있어 눈에 보이게 남긴다.
            print(
                f"[armory] combat_power 갱신 실패(매칭 행 없음): discord_id={discord_id}, "
                f"character_name={character_name!r} — 원정대에 등록되지 않은 캐릭터일 수 있음"
            )

    cached_ok = await db.set_character_armory_cache(discord_id, character_name, detail)
    if not cached_ok:
        print(
            f"[armory] 상세 캐시 저장 실패(매칭 행 없음): discord_id={discord_id}, "
            f"character_name={character_name!r}"
        )
        detail["synced_at"] = None
    else:
        cached = await db.get_character_armory_cache(discord_id, character_name)
        detail["synced_at"] = cached["synced_at"] if cached else None

    return await _with_flags(detail)
