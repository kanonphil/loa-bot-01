from __future__ import annotations

import discord
from discord.ext import commands, tasks
from datetime import datetime, time, timezone, timedelta

import bot.database.manager as db
import bot.api.lostark as loa
from bot.services.expedition import sync_all_accounts_daily
from bot.ui.views import (
    PartyView, _refresh_party_embed_with_reserved, _send_dm, _notify_members_web, _party_url,
    _finalize_invite_dm, INVITE_EXPIRED_DM_TEXT, restore_invite_views,
)
from bot.ui.embeds import party_embed
from bot.data import raids as raids_module

import asyncio
import os
import traceback
import uvicorn

KST = timezone(timedelta(hours=9))


def _format_remaining(minutes: int) -> str:
    """사전 알림 문구용 남은 시간 — '30분', '1시간', '1시간 30분'."""
    hours, mins = divmod(max(int(minutes), 0), 60)
    if hours and mins:
        return f"{hours}시간 {mins}분"
    if hours:
        return f"{hours}시간"
    return f"{max(mins, 1)}분"

COGS = [
    "bot.cogs.account",
    "bot.cogs.dashboard",
    "bot.cogs.expedition",
    "bot.cogs.raid",
    "bot.cogs.party",
    "bot.cogs.admin",
    "bot.cogs.subscription",
    "bot.cogs.guide",
]


class LoABot(commands.Bot):
    def __init__(self) -> None:
        intents = discord.Intents.default()
        # 파티 스레드 댓글을 웹에도 보여주려면 메시지 "내용"을 읽어야 한다 — 특권
        # 인텐트라 Discord 개발자 포털에서 이 봇 앱에 대해 별도로 켜야 코드와 무관하게
        # 실제로 켜진다(코드만 True로 바꿔도 포털에서 안 켜져 있으면 계속 빈 문자열이 옴).
        intents.message_content = True
        intents.members = True
        # 봇 메시지에 사용자 글(공대 메모·제목 등)이 섞여도 @everyone·@here·역할 멘션은 알림이 가지 않게 —
        # 봇이 의도적으로 부르는 건 유저 멘션(파티원 호출)뿐이다.
        super().__init__(
            command_prefix="!", intents=intents, help_command=None,
            allowed_mentions=discord.AllowedMentions(everyone=False, roles=False, users=True, replied_user=True),
        )
        self._thread_purge_failures: dict[str, int] = {}  # channel_id → 실패 횟수
        self._api_server_task: asyncio.Task | None = None

    async def setup_hook(self) -> None:
        import config
        config.validate_required_settings()
        await db.init_db()
        await raids_module.reload()
        # PartyView 버튼(party:join/leave/waitlist/manage/switch)을 custom_id 기준으로
        # 전역 등록 — timeout=None이라 가능하다. _restore_party_views가 재시작 시 활성
        # 파티 메시지를 일일이 edit해서 View를 재연결하는데, 그 edit이 실패(레이트리밋,
        # 일시적 네트워크 오류 등)한 메시지의 버튼은 살아있는 View에 안 묶여서 죽는다.
        # 이 등록은 total_slots/closed 값과 무관하게(실제 검증은 핸들러가 매번 DB에서
        # 다시 조회) 모든 파티 메시지의 버튼 클릭을 항상 받아낼 수 있게 하는 이중
        # 안전장치 — _restore_party_views의 embed 최신화 자체는 계속 그대로 수행한다.
        self.add_view(PartyView(total_slots=8))
        # 2부 개편 스위치 확인 DM 버튼(고정 custom_id) — 재시작 뒤에도 예전 DM의 버튼이 동작한다
        from bot.ui.part2_views import Part2SwitchView
        self.add_view(Part2SwitchView())
        # 대기 중인 초대 DM의 수락/거절 버튼도 재시작 뒤 살아 있도록 다시 붙인다
        restored = await restore_invite_views(self)
        if restored:
            print(f"[LoABot] 초대 DM 버튼 {restored}개 복구")
        for cog in COGS:
            await self.load_extension(cog)
        await self.tree.sync()
        print("[LoABot] 슬래시 커맨드 동기화 완료")
        # FastAPI 서버 시작 ────────────────────────────────────
        from bot.api.server import app
        from bot.api import bot_ref
        bot_ref.set_bot(self)
        # BOT_API_TLS_CERT/KEY가 있으면 HTTPS로 연다 — 웹 서버(다른 클라우드)와의 구간이 인터넷이라
        # 평문이면 API 키·로아 API 키가 그대로 보인다. 웹앱은 BOT_API_CA_CERT로 이 인증서만 믿는다.
        tls_cert = os.environ.get("BOT_API_TLS_CERT") or None
        tls_key = os.environ.get("BOT_API_TLS_KEY") or None
        config = uvicorn.Config(
            app,
            host="0.0.0.0",
            port=8000,
            log_level="warning",
            ssl_certfile=tls_cert if tls_cert and tls_key else None,
            ssl_keyfile=tls_key if tls_cert and tls_key else None,
        )
        server = uvicorn.Server(config)
        # 태스크 참조를 인스턴스에 보관 — asyncio는 태스크를 약한 참조로만 들고 있어서,
        # 참조를 안 잡아두면 실행 중에도 가비지 컬렉션될 수 있다(공식 문서에 명시된
        # 함정). done_callback으로 예외 발생 시 로그를 남겨, API 서버가 조용히
        # 죽어버려도(포트 충돌 등) 알아챌 수 있게 한다.
        self._api_server_task = asyncio.get_event_loop().create_task(server.serve())
        self._api_server_task.add_done_callback(self._on_api_server_done)
        print("[LoABot] FastAPI 서버 시작 완료 (port 8000)")

    def _on_api_server_done(self, task: asyncio.Task) -> None:
        if task.cancelled():
            return
        exc = task.exception()
        if exc is not None:
            print(f"[LoABot] FastAPI 서버가 예외로 종료됨: {type(exc).__name__}: {exc}")

    async def on_message(self, message: discord.Message) -> None:
        # 봇 자신(웹 댓글을 웹훅으로 릴레이한 메시지 포함)이 보낸 메시지가 다시
        # 저장되면 무한 중복이 생긴다 — webhook_id가 있으면(웹훅으로 온 메시지)
        # 무조건 무시하고, author.bot도 별도로 걸러 다른 봇의 메시지도 막는다.
        if message.author.bot or message.webhook_id is not None:
            await self.process_commands(message)
            return

        # 공대 댓글은 포럼 스레드에서만 생긴다 — 일반 채널/DM 메시지마다 DB를 조회하지 않는다
        party = None
        if not isinstance(message.channel, (discord.DMChannel, discord.TextChannel, discord.VoiceChannel)):
            party = await db.get_party_by_channel(str(message.channel.id))
        if party and not db.is_ended(party):
            await db.add_party_comment(
                party["message_id"], str(message.author.id), message.author.display_name,
                message.content, source="discord", discord_message_id=str(message.id),
            )
        await self.process_commands(message)

    async def on_ready(self) -> None:
        print(f"[LoABot] {self.user} 로그인 완료")
        await self._restore_party_views()
        if not self.party_notification_task.is_running():
            self.party_notification_task.start()
        if not self.account_sync_task.is_running():
            self.account_sync_task.start()
        if not self.loa_content_task.is_running():
            self.loa_content_task.start()
        if not self.part2_watch_task.is_running():
            self.part2_watch_task.start()
        await self.change_presence(
            activity=discord.Activity(
                type=discord.ActivityType.playing,
                name="로스트아크 | /원정대",
            )
        )

    # hours=24 대신 KST 새벽 4시 고정 시각 실행 — hours=24는 루프의 첫 실행이 .start()를
    # 호출한 "그 즉시"라서, 봇이 재시작될 때마다(하루에도 여러 번일 수 있음) 등록된 모든
    # 유저의 모든 캐릭터를 다시 전부 동기화하는 낭비가 있었다. time= 방식은 하루 중
    # 지정된 시각에 한 번만 실행되므로 재시작 횟수와 무관하다.
    @tasks.loop(time=time(hour=4, minute=0, tzinfo=KST))
    async def account_sync_task(self) -> None:
        """등록된 모든 유저의 모든 계정(부계정 포함) 캐릭터 정보를 매일 새벽 4시(KST)에
        자동 동기화. 수동 "동기화" 버튼/웹 sync API와 동일한 핵심 로직을 공유한다
        (bot.services.expedition.sync_all_accounts_daily)."""
        print("[LoABot] 일일 계정 동기화 시작")
        await sync_all_accounts_daily()
        print("[LoABot] 일일 계정 동기화 완료")

    @account_sync_task.before_loop
    async def before_account_sync(self) -> None:
        await self.wait_until_ready()

    @tasks.loop(seconds=60)
    async def loa_content_task(self) -> None:
        """로스트아크 공용 데이터(공지/이벤트/캘린더 30분·수요일 점검 시간대 5분, 시세 1시간)
        갱신과 골드 섬 10분 전 DM. 실제 갱신 주기는 loa_content.tick이 판단한다.
        party_notification_task와 같은 이유로 한 주기를 통째로 감싼다(예외 한 번에 루프가
        영영 멈추지 않게)."""
        from bot.services import loa_content

        try:
            await loa_content.tick()
        except Exception:
            traceback.print_exc()
            print("[LoABot] 로아 공용 데이터 갱신 중 오류 — 다음 주기에 재시도")
        try:
            await loa_content.gold_island_dm_tick(self)
        except Exception:
            traceback.print_exc()
            print("[LoABot] 골드 섬 알림 처리 중 오류 — 다음 주기에 재시도")
        try:
            from bot.services import part2_watch

            await part2_watch.prompt_tick(self)  # 개편 스위치 확인 DM: '1시간 뒤' 다시 묻기·24시간 만료
        except Exception:
            traceback.print_exc()
            print("[LoABot] 개편 스위치 확인 처리 중 오류 — 다음 주기에 재시도")

    @tasks.loop(time=time(hour=4, minute=10, tzinfo=KST))
    async def part2_watch_task(self) -> None:
        """매일 04:10 — 로스트아크 개발자 사이트 변경 기록 확인 + 대기 중인 응답 모양 알림을 DM 1통으로.
        예외 한 번에 루프가 멈추지 않게 통째로 감싼다."""
        try:
            from bot.services import part2_watch

            await part2_watch.daily_watch(self)
        except Exception:
            traceback.print_exc()
            print("[LoABot] 2부 대비 일일 감시 중 오류 — 다음 날 재시도")

    @part2_watch_task.before_loop
    async def before_part2_watch(self) -> None:
        await self.wait_until_ready()

    @loa_content_task.before_loop
    async def before_loa_content(self) -> None:
        await self.wait_until_ready()

    @tasks.loop(seconds=30)
    async def party_notification_task(self) -> None:
        """30초마다 일정 알림 발송 + 24시간 지난 파티 자동 정리.

        tasks.loop은 본문에서 예외가 한 번 새어나가면 루프를 영영 멈춘다(다음 on_ready까지
        시작 알림·사전 DM·초대 만료·주간 리셋 전부 정지). 디스코드 5xx나 "database is locked"
        한 번으로 그렇게 되지 않도록 한 주기를 통째로 감싸고, 실패한 주기는 로그만 남기고
        30초 뒤 다음 주기에서 다시 시도한다."""
        try:
            await self._party_notification_tick()
        except Exception:
            traceback.print_exc()
            print("[LoABot] 일정 알림 주기 처리 중 오류 — 다음 주기에 재시도")

    async def _party_notification_tick(self) -> None:
        now     = datetime.now(KST)
        now_iso = now.isoformat()

        # 시작 시각 알림 (채널 멘션)
        # 파티 하나에서 채널을 못 찾거나 전송이 실패해도(아카이브된 스레드, 권한 문제 등)
        # 이 루프 자체가 죽어서 이후 처리(주간 정리 등)까지 멈추지 않도록
        # 각 파티를 개별적으로 감싼다. get_channel만 쓰면 캐시에 없는(아카이브된) 스레드는
        # 알림이 영영 안 나가고 notified도 안 찍혀 매 30초 재시도만 반복하므로
        # fetch_channel fallback도 함께 추가.
        for party in await db.get_parties_due_notification(now_iso):
            try:
                channel = self.get_channel(int(party["channel_id"]))
                if channel is None:
                    channel = await self.fetch_channel(int(party["channel_id"]))
                slots      = await db.get_party_slots(party["message_id"])
                mentions   = " ".join(f"<@{s['discord_id']}>" for s in slots)
                raid_title = f"{party['raid_name']} {party['difficulty']} {party['proficiency']}"
                leader_mention = f"<@{party['leader_id']}>"
                await channel.send(
                    f"⏰ **{raid_title}** 공격대 시작 시간입니다!\n"
                    f"{mentions or leader_mention}"
                )
                await _notify_members_web(party["message_id"], "party_starting", f"{raid_title} 공격대 시작 시간입니다.")
                await db.mark_notified(party["message_id"])
            except (discord.NotFound, discord.Forbidden, discord.HTTPException) as e:
                print(f"[시작 알림] 발송 실패 (message_id={party.get('message_id')}): {type(e).__name__}: {e}")
                await db.mark_notified(party["message_id"])

        # 사전 알림(N시간 전) — 참여자별로 설정한 시간 안으로 시작이 들어오면 DM 한 번.
        # 일정 변경(update_party_schedule)은 party_pre_notifications를 비우므로 새 시각에 다시 간다.
        for row in await db.get_due_pre_notifications(now):
            try:
                raid_title = f"{row['raid_name']} {row['difficulty']} {row['proficiency']}"
                await _send_dm(
                    self, row["discord_id"],
                    f"⏰ **{raid_title}** 공대 시작 {_format_remaining(row['remaining_minutes'])} 전입니다.\n"
                    f"일정: **{row['scheduled_time']}** | {_party_url(row)}",
                    kind="party_soon", message_id=row["message_id"],
                )
            except Exception as e:
                print(f"[사전 알림] 발송 실패 (message_id={row.get('message_id')}): {type(e).__name__}: {e}")
            finally:
                await db.mark_pre_notified(row["message_id"], row["discord_id"])

        # 초대(예약 슬롯) 만료 정리 — InviteResponseView의 1시간 timeout은 메모리(뷰
        # 인스턴스)에만 있어서 봇이 재시작되면 사라진다. 그러면 party_invites 행이
        # 영구히 남아 슬롯 하나가 계속 "예약중"으로 막히는 문제가 있었다. DB의
        # invited_at 기준으로 1시간 지난 초대를 여기서 주기적으로 정리한다.
        for invite in await db.get_expired_invites(hours=1):
            try:
                await db.delete_invite(invite["message_id"], invite["discord_id"])
                await _finalize_invite_dm(self, invite, INVITE_EXPIRED_DM_TEXT)
                party = await db.get_party(invite["message_id"])
                if party and not db.is_ended(party):
                    await _refresh_party_embed_with_reserved(self, party)
            except Exception as e:
                print(f"[초대 만료] 정리 실패 (message_id={invite.get('message_id')}): {type(e).__name__}: {e}")

        # 익스트림 레이드 운영 기간 만료 → 알림만 발송, 파티는 유지
        # embed/버튼/스레드 잠금 없음 — 공대장이 직접 클리어/해체 처리하도록
        for party in await db.get_expired_extreme_parties(now_iso):
            await db.mark_extreme_period_notified(party["message_id"])
            thread = self.get_channel(int(party["channel_id"]))
            if thread is None:
                try:
                    thread = await self.fetch_channel(int(party["channel_id"]))
                except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                    thread = None
            if thread is None:
                continue
            raid_title = f"{party['raid_name']} {party['difficulty']}"
            try:
                await thread.send(
                    f"⏰ **{raid_title}** 익스트림 레이드 운영 기간이 종료되었습니다.\n"
                    f"클리어 또는 파티 해체를 처리해 주세요."
                )
            except discord.HTTPException:
                pass

        # 시작 +6시간이 지났는데 클리어/취소가 안 된 공대 — 파티장에게 정리 요청 DM 1회
        for party in await db.get_overdue_parties(now):
            try:
                raid_title = f"{party['raid_name']} {party['difficulty']}"
                await _send_dm(
                    self, party["leader_id"],
                    f"**{raid_title}** 공대 시작 시각({party['scheduled_time']})에서 "
                    f"{db.OVERDUE_NOTIFY_HOURS}시간이 지났습니다.\n"
                    f"레이드를 마쳤다면 관리에서 클리어 처리를, 진행하지 않았다면 공대 취소를 해주세요.\n"
                    f"{_party_url(party)}",
                    kind="party_overdue", message_id=party["message_id"],
                )
            except Exception as e:
                print(f"[정리 요청] 발송 실패 (message_id={party.get('message_id')}): {type(e).__name__}: {e}")
            finally:
                await db.mark_overdue_notified(party["message_id"])

        week_start = db.get_week_start_iso()

        # 이전 주차 파티 자동 종료 (recruiting/full/closed → expired + archive).
        # 클리어 없이 기한이 지난 것이라 'disbanded'(클리어 등)와 구분해 'expired'로 남긴다.
        # 스레드 삭제/purge는 ended_at 기준이라 다음 주간 리셋 때 이뤄진다.
        expired = await db.get_prev_week_active_parties(week_start)
        for party in expired:
            if not await db.expire_party(party["message_id"]):
                continue
            thread = self.get_channel(int(party["channel_id"]))
            if thread is None:
                try:
                    thread = await self.fetch_channel(int(party["channel_id"]))
                except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                    thread = None
            if thread is None:
                continue
            try:
                msg   = await thread.fetch_message(int(party["message_id"]))
                party["status"] = "expired"
                slots = await db.get_party_slots(party["message_id"])
                await msg.edit(embed=party_embed(party, slots), view=None)
            except discord.HTTPException:
                pass
            raid_title = f"{party['raid_name']} {party['difficulty']}"
            try:
                await thread.send(f"🔒 **{raid_title}** 공대가 클리어 처리 없이 기한이 지나 자동 종료되었습니다.")
            except discord.HTTPException:
                pass
            try:
                await thread.edit(archived=True, locked=True)
            except discord.HTTPException:
                pass

        # 이번 주가 시작되기 전에 끝난(disbanded/expired) 파티 스레드 삭제 + DB 레코드 정리.
        # 끝난 시각(ended_at) 기준이라 방금 자동 종료된 파티는 다음 주간 리셋까지 남는다.
        old_disbanded = await db.get_prev_week_disbanded_parties(week_start)
        for party in old_disbanded:
            raid_title = f"{party['raid_name']} {party['difficulty']}"
            print(f"[스레드 정리] {raid_title} / channel_id={party['channel_id']}")
            # 아카이브된 스레드는 캐시에 없으므로 fetch_channel fallback 사용
            thread = self.get_channel(int(party["channel_id"]))
            if thread is None:
                try:
                    thread = await self.fetch_channel(int(party["channel_id"]))
                    print(f"[스레드 정리] fetch_channel 성공: {thread}")
                except (discord.NotFound, discord.Forbidden, discord.HTTPException) as e:
                    print(f"[스레드 정리] fetch_channel 실패: {type(e).__name__}: {e}")
                    thread = None
            if thread is not None:
                try:
                    await thread.delete()
                    print(f"[스레드 정리] 삭제 성공: {raid_title}")
                    self._thread_purge_failures.pop(party["channel_id"], None)
                    await db.purge_party(party["message_id"])
                except discord.NotFound:
                    # 이미 삭제된 스레드 → DB도 정리
                    await db.purge_party(party["message_id"])
                except (discord.Forbidden, discord.HTTPException) as e:
                    ch_key   = party["channel_id"]
                    failures = self._thread_purge_failures.get(ch_key, 0) + 1
                    self._thread_purge_failures[ch_key] = failures
                    if failures >= 3:
                        print(f"[스레드 정리] 3회 연속 실패, DB만 정리: {raid_title}")
                        await db.purge_party(party["message_id"])
                        self._thread_purge_failures.pop(ch_key, None)
                    else:
                        print(f"[스레드 정리] 삭제 실패 ({failures}/3회, 재시도 예정): {type(e).__name__}: {e}")
            else:
                # 스레드 자체를 찾을 수 없음 → DB만 정리
                await db.purge_party(party["message_id"])

    @party_notification_task.before_loop
    async def before_party_notification(self) -> None:
        await self.wait_until_ready()

    async def _restore_party_views(self) -> None:
        """봇 재시작 후 활성 파티 메시지에 View 재연결"""
        active = await db.get_all_active_party_ids()
        for msg_id, channel_id in active:
            channel = self.get_channel(int(channel_id))
            if channel is None:
                try:
                    channel = await self.fetch_channel(int(channel_id))
                except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                    continue
            try:
                msg   = await channel.fetch_message(int(msg_id))
                party = await db.get_party(msg_id)
                slots = await db.get_party_slots(msg_id)
                if not party:
                    continue
                reserved = await db.get_reserved_slots(msg_id)
                view  = PartyView(total_slots=party["total_slots"], closed=(party["status"] == "closed"))
                embed = party_embed(party, slots, reserved)
                await msg.edit(embed=embed, view=view)
            except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                pass

    async def close(self) -> None:
        await loa.close_session()
        await super().close()
