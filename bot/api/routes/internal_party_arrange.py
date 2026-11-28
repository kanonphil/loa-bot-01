"""공대 자리 배치 저장 — 웹 공대 상세의 "자리 배치" 모드가 부른다(bot/services/party_arrange.py)."""
from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field

from bot.api.auth import verify_webapp_key

router = APIRouter(dependencies=[Depends(verify_webapp_key)])


class ArrangeBody(BaseModel):
    discord_id: str
    # slot_number(문자열 키) → discord_id 또는 None(빈칸). 8인 공대라도 넉넉히 상한을 둔다.
    slots: dict[str, str | None] = Field(max_length=64)
    # 웹 사이드바의 관리자 모드 — 꺼져 있으면 관리자라도 남의 공대는 못 바꾼다.
    admin_mode: bool = False


@router.post("/parties/{message_id}/arrange")
async def arrange_party(message_id: str, body: ArrangeBody):
    from bot.api import bot_ref
    from bot.services.party_arrange import arrange_party_slots

    return await arrange_party_slots(
        bot_ref.get_bot(), message_id, body.discord_id, body.slots,
        admin_mode=body.admin_mode, source="web",
    )
