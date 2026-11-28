"""원정대 '순서·골드 캐릭터 정하기' 저장.

exp-order.js가 숨은 입력칸 order/gold에 JSON 배열을 채워 일반 폼으로 보낸다 → 303 + 토스트.
"""
import json

from fastapi import APIRouter, Depends, Form

from webapp.auth.dependencies import get_current_user
from webapp.clients import bot_char_order
from webapp.flash import redirect_result, redirect_with_toast

router = APIRouter()

_BAD = "보낸 목록을 읽지 못했습니다. 새로고침한 뒤 다시 정해 주세요."


def _names(raw: str) -> list[str] | None:
    try:
        value = json.loads(raw or "[]")
    except ValueError:
        return None
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        return None
    return value


@router.post("/expedition/order")
async def save_order(
    order: str = Form(...),
    gold: str = Form("[]"),
    user: dict = Depends(get_current_user),
):
    names, gold_names = _names(order), _names(gold)
    if not names or gold_names is None:
        return redirect_with_toast("/expedition", _BAD, "error")
    result = await bot_char_order.save_char_order(user["discord_id"], names, gold_names)
    if gold_names:
        msg = f"순서를 저장했습니다. 대표 {names[0]}, 골드 캐릭터 {len(gold_names)}개"
    else:
        msg = f"순서를 저장했습니다. 대표 {names[0]}, 골드 캐릭터는 정하지 않음(모든 캐릭터 계산)"
    return redirect_result("/expedition", result, msg, "순서를 저장하지 못했습니다.")
