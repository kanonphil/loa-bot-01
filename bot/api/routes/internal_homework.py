"""숙제(레이드 완료) 묶음 저장 — 홈 숙제표 "문질러서 체크"와 관리자 숙제 격자가 같이 쓴다.

칸 하나 = (캐릭터, 레이드, 난이도, 완료 여부). 받은 칸을 순서대로 하나씩 처리하고 칸별 결과를
돌려준다(일부 실패 허용). 칸마다 "이 상태가 되게"라는 뜻이라 같은 요청을 두 번 보내도 결과가 같다.

- 본인 모드(target_discord_id 없음): 이번 주만, 본인 캐릭터만. 칸 하나는 셀프 토글
  (/completions/toggle)과 같은 검증(_toggle_validation_error — 익스트림 거절 포함)을 거친 뒤
  상태가 다를 때만 db.toggle_completion을 부른다. 다른 난이도로 켜면 기존 체크가 대체된다(한 칸 체크와 같음).
- 관리자 모드(target_discord_id 있음): 매 요청 require_admin으로 다시 검사, 과거 주차 가능.
  칸 하나는 관리자 단일 수정(/admin/completions/set)과 같은 add/remove_completion. 익스트림은
  원정대 단위 주 1회라, 다른 캐릭터·난이도 기록이 남아 있으면 켜지 않는다. 바뀐 칸이 있으면
  관리자 활동 기록 1줄(되돌리기 정보 포함).
"""
from __future__ import annotations

import re

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field

import bot.database.manager as db
from bot.api.auth import verify_webapp_key
from bot.api.routes.internal import _toggle_validation_error
from bot.data import raids as raids_module
from bot.services.admin_log import record_admin_action
from bot.services.permissions import require_admin

router = APIRouter(dependencies=[Depends(verify_webapp_key)])

MAX_ITEMS = 120
_WEEK_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


class HomeworkItem(BaseModel):
  character_name: str = Field(max_length=64)
  raid_name: str = Field(max_length=64)
  difficulty: str = Field(max_length=32)
  done: bool


class HomeworkBatchBody(BaseModel):
  discord_id: str
  items: list[HomeworkItem] = Field(max_length=MAX_ITEMS)
  target_discord_id: str | None = None
  week_key: str | None = None


def _result(item: HomeworkItem, ok: bool, changed: bool = False, reason: str | None = None) -> dict:
  return {
    "character_name": item.character_name, "raid_name": item.raid_name, "difficulty": item.difficulty,
    "done": item.done, "success": ok, "changed": changed, "reason": reason,
  }


def _admin_item_error(raid_name: str, difficulty: str) -> str | None:
  info = raids_module.RAIDS.get(raid_name)
  if not info:
    return "존재하지 않는 레이드입니다."
  if difficulty not in (info.get("difficulties") or {}):
    return "존재하지 않는 난이도입니다."
  return None


async def _self_batch(body: HomeworkBatchBody) -> list[dict]:
  owned = set(await db.get_user_characters(body.discord_id))
  week = db.get_week_key()
  done_by_char = await db.get_week_completions_by_character(body.discord_id, week)
  results = []
  for item in body.items:
    err = _toggle_validation_error(item.raid_name, item.difficulty)
    if err is None and item.character_name not in owned:
      err = "본인 캐릭터만 체크할 수 있습니다."
    if err:
      results.append(_result(item, False, reason=err))
      continue
    done = done_by_char.setdefault(item.character_name, set())
    key = f"{item.raid_name}_{item.difficulty}"
    if (key in done) == item.done:
      results.append(_result(item, True))  # 이미 그 상태 — 할 일 없음
      continue
    try:
      completed = await db.toggle_completion(body.discord_id, item.character_name, item.raid_name, item.difficulty)
    except Exception:
      results.append(_result(item, False, reason="저장하지 못했습니다."))
      continue
    # toggle_completion은 켤 때 같은 레이드의 다른 난이도를 지운다 — 기억해 둔 상태도 똑같이 맞춘다
    prefix = f"{item.raid_name}_"
    for k in [k for k in done if k.startswith(prefix)]:
      done.discard(k)
    if completed:
      done.add(key)
    results.append(_result(item, completed == item.done, changed=True,
                           reason=None if completed == item.done else "저장하지 못했습니다."))
  return results


async def _admin_batch(body: HomeworkBatchBody, target: str, week: str) -> tuple[list[dict], list[dict]]:
  owned = set(await db.get_user_characters(target))
  done_by_char = await db.get_week_completions_by_character(target, week)
  results: list[dict | None] = [None] * len(body.items)
  undo_items: list[dict] = []
  # 해제를 먼저 — 격자에서 난이도를 바꾸면 "기존 해제 + 새 체크" 두 칸이 같이 오는데,
  # 익스트림(원정대 1줄) 검사가 지우기 전 상태를 보고 막지 않게.
  order = sorted(range(len(body.items)), key=lambda i: body.items[i].done)
  for i in order:
    item = body.items[i]
    err = _admin_item_error(item.raid_name, item.difficulty)
    if err is None and item.character_name not in owned:
      err = "이 유저의 캐릭터가 아닙니다."
    key = f"{item.raid_name}_{item.difficulty}"
    done = done_by_char.setdefault(item.character_name, set())
    if err is None and item.done and key not in done and (raids_module.RAIDS.get(item.raid_name) or {}).get("is_extreme"):
      prefix = f"{item.raid_name}_"
      if any(k.startswith(prefix) for keys in done_by_char.values() for k in keys):
        err = "익스트림은 원정대 단위 주 1회입니다. 기존 기록을 먼저 해제해주세요."
    if err:
      results[i] = _result(item, False, reason=err)
      continue
    if (key in done) == item.done:
      results[i] = _result(item, True)
      continue
    try:
      if item.done:
        changed = await db.add_completion(target, item.character_name, item.raid_name, item.difficulty, week)
      else:
        changed = await db.remove_completion(target, item.character_name, item.raid_name, item.difficulty, week)
    except Exception:
      results[i] = _result(item, False, reason="저장하지 못했습니다.")
      continue
    if item.done:
      done.add(key)
    else:
      done.discard(key)
    if changed:
      undo_items.append({"character_name": item.character_name, "raid_name": item.raid_name,
                         "difficulty": item.difficulty, "done": not item.done})
    results[i] = _result(item, True, changed=bool(changed))
  return results, undo_items


@router.get("/homework/admin-week")
async def homework_admin_week(discord_id: str, target_discord_id: str, week_key: str | None = None):
  """관리자 숙제 격자 — 한 사람의 모든 캐릭터 그 주 완료 기록을 한 번에 {캐릭터: ["레이드_난이도", ...]}."""
  err = require_admin(discord_id)
  if err:
    return {"success": False, "reason": err, "week_key": None, "completions": {}}
  week = week_key or db.get_week_key()
  if not _WEEK_RE.match(week):
    return {"success": False, "reason": "주차 형식이 올바르지 않습니다.", "week_key": None, "completions": {}}
  by_char = await db.get_week_completions_by_character(target_discord_id, week)
  return {"success": True, "reason": None, "week_key": week,
          "completions": {name: sorted(keys) for name, keys in by_char.items()}}


@router.post("/homework/batch")
async def homework_batch(body: HomeworkBatchBody):
  """여러 칸을 한 번에 저장. 응답: {success, reason, saved, failed, results[], week_key}.
  success는 요청 자체가 처리됐는지(권한·형식) — 칸별 실패는 results[].success로 본다."""
  if not body.items:
    return {"success": False, "reason": "바꿀 칸이 없습니다.", "results": [], "saved": 0, "failed": 0}

  if body.target_discord_id:
    err = require_admin(body.discord_id)
    if err:
      return {"success": False, "reason": err, "results": [], "saved": 0, "failed": 0}
    week = body.week_key or db.get_week_key()
    if not _WEEK_RE.match(week):
      return {"success": False, "reason": "주차 형식이 올바르지 않습니다.", "results": [], "saved": 0, "failed": 0}
    results, undo_items = await _admin_batch(body, body.target_discord_id, week)
    if undo_items:
      on = sum(1 for u in undo_items if not u["done"])
      off = len(undo_items) - on
      chars = sorted({u["character_name"] for u in undo_items})
      who = ", ".join(chars[:3]) + (f" 외 {len(chars) - 3}명" if len(chars) > 3 else "")
      await record_admin_action(
        body.discord_id, "web", "completion.batch",
        f"{who} 클리어 기록 {len(undo_items)}칸 수정 (체크 {on} · 해제 {off}, {week} 주차)",
        target=body.target_discord_id,
        detail={"week_key": week, "items": [{**u, "done": not u["done"]} for u in undo_items]},
        undo={"type": "completion_batch", "target": body.target_discord_id, "week_key": week, "items": undo_items},
      )
  else:
    week = db.get_week_key()
    results = await _self_batch(body)

  failed = sum(1 for r in results if not r["success"])
  saved = sum(1 for r in results if r["success"] and r["changed"])
  ok = failed < len(results)
  return {
    "success": ok,
    "reason": None if ok else (results[0]["reason"] or "저장하지 못했습니다."),
    "saved": saved, "failed": failed, "results": results, "week_key": week,
  }
