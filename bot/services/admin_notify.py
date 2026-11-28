"""관리자(config.ADMIN_DISCORD_IDS 전원)에게 디스코드 DM + 웹 알림(kind=admin_notice)을 보낸다.

2부 대비 감시(공지 감지·API 변경 기록·응답 모양·개편 스위치 확인)가 같이 쓴다. DM이 막혀 있거나 봇이
아직 준비 전이어도 웹 알림은 남긴다(bot.ui.views._send_dm과 같은 원칙). 버튼이 달린 DM은 나중에
만료 안내로 고칠 수 있도록 (채널 ID, 메시지 ID)를 돌려준다.
"""
from __future__ import annotations

import config
import bot.database.manager as db

WEB_KIND = "admin_notice"


def admin_ids() -> list[str]:
    return sorted(config.ADMIN_DISCORD_IDS)


def _web_text(text: str) -> str:
    try:
        from bot.ui.views import _web_text as clean

        return clean(text)
    except Exception:
        return " ".join(line.strip() for line in text.splitlines() if line.strip())


async def _deliver(bot, discord_id: str, text: str, view=None):
    """DM 1통. 성공하면 보낸 메시지, 실패하면 None."""
    if bot is None:
        return None
    try:
        from bot.ui.views import _get_user

        user = await _get_user(bot, discord_id)
        if view is not None:
            return await user.send(text, view=view)
        return await user.send(text)
    except Exception as e:
        print(f"[admin_notify] DM 실패 (discord_id={discord_id}): {type(e).__name__}: {e}")
        return None


async def notify_admins(bot, text: str, *, web_text: str | None = None, view_factory=None) -> list[list[str]]:
    """반환: 버튼 DM을 고칠 때 쓸 [[channel_id, message_id], ...]."""
    if bot is None:
        try:
            from bot.api import bot_ref

            bot = bot_ref.get_bot()
        except Exception:
            bot = None
    refs: list[list[str]] = []
    for discord_id in admin_ids():
        msg = await _deliver(bot, discord_id, text, view_factory() if view_factory else None)
        if msg is not None and getattr(msg, "channel", None) is not None:
            refs.append([str(msg.channel.id), str(msg.id)])
        try:
            await db.add_web_notification(discord_id, WEB_KIND, None, web_text or _web_text(text))
        except Exception as e:
            print(f"[admin_notify] 웹 알림 저장 실패: {type(e).__name__}: {e}")
    return refs


async def edit_messages(bot, refs, text: str) -> int:
    """버튼 DM들을 버튼 없는 문구로 바꾼다(만료·다른 관리자가 처리함). 실패는 조용히 넘어간다."""
    if bot is None:
        return 0
    done = 0
    for channel_id, message_id in refs or []:
        try:
            channel = bot.get_partial_messageable(int(channel_id))
            await channel.get_partial_message(int(message_id)).edit(content=text, view=None)
            done += 1
        except Exception:
            pass
    return done
