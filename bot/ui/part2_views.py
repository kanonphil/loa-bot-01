"""2부 개편 스위치 확인 DM의 버튼(F5). 영속 뷰(timeout=None + 고정 custom_id)라 setup_hook에서
add_view로 한 번 등록하면 봇이 재시작돼도 예전 DM의 버튼이 동작한다(초대 DM 수락/거절과 같은 방식).

실제 판단(권한·만료·'1시간 뒤' 3회 한도)은 bot.services.part2_watch가 하고, 여기서는 응답만 한다.
"""
from __future__ import annotations

import discord
from discord.ui import Button, View

from bot.services import part2_watch


class Part2SwitchView(View):
    def __init__(self) -> None:
        super().__init__(timeout=None)

    async def _reply(self, interaction: discord.Interaction, result: dict) -> bool:
        """처리 결과 응답. 버튼을 지운 최종 문구로 바꿨으면 True."""
        if result.get("ephemeral"):
            await interaction.response.send_message(result["message"], ephemeral=True)
            return False
        await interaction.response.edit_message(content=result["message"], view=None)
        return True

    async def _others(self, interaction: discord.Interaction, result: dict) -> None:
        if result.get("ok") and result.get("others_text"):
            try:
                await part2_watch.edit_other_prompts(
                    interaction.client, getattr(interaction.message, "id", None), result["others_text"],
                )
            except Exception:
                pass

    @discord.ui.button(label="지금 켜기", style=discord.ButtonStyle.success, custom_id="part2:switch:on")
    async def turn_on(self, interaction: discord.Interaction, button: Button) -> None:
        actor = str(interaction.user.id)
        result = await part2_watch.press_on(actor, bot=interaction.client)
        await self._reply(interaction, result)
        if not result.get("ok"):
            return
        await self._others(interaction, result)
        report = await part2_watch.finish_turn_on(interaction.client, actor)
        try:
            await interaction.followup.send(report)
        except Exception:
            from bot.services import admin_notify

            await admin_notify._deliver(interaction.client, actor, report)

    @discord.ui.button(label="1시간 뒤", style=discord.ButtonStyle.secondary, custom_id="part2:switch:later")
    async def later(self, interaction: discord.Interaction, button: Button) -> None:
        result = await part2_watch.press_later(str(interaction.user.id), bot=interaction.client)
        await self._reply(interaction, result)
        await self._others(interaction, result)

    @discord.ui.button(label="이번 아님", style=discord.ButtonStyle.secondary, custom_id="part2:switch:skip")
    async def skip(self, interaction: discord.Interaction, button: Button) -> None:
        result = await part2_watch.press_skip(str(interaction.user.id), bot=interaction.client)
        await self._reply(interaction, result)
        await self._others(interaction, result)
