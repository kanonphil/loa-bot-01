"""원정대 캐릭터 순서 + 골드 캐릭터 (웹 원정대 화면의 '순서·골드 캐릭터 정하기').

부계정이 있어도 원정대(discord_id) 전체가 한 순서다. 저장은 전체 순서와 골드 표시를 한 번에 받는다.
"""
from typing import Annotated

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field

from bot.api.auth import verify_webapp_key
from bot.database import schema_char_order as store

router = APIRouter(dependencies=[Depends(verify_webapp_key)])

_Name = Annotated[str, Field(max_length=40)]


@router.get("/char-order")
async def get_char_order(discord_id: str):
  return await store.get_order_state(discord_id)


class CharOrderBody(BaseModel):
  discord_id: str
  order: list[_Name] = Field(max_length=200)
  gold: list[_Name] = Field(default_factory=list, max_length=200)


@router.put("/char-order")
@router.post("/char-order")
async def save_char_order(body: CharOrderBody):
  return await store.save_order(body.discord_id, body.order, body.gold)
