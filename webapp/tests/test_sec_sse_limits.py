"""실시간 연결(SSE) 한도 — 계정 하나로 연결을 끝없이 열거나, 안 읽는 연결에 이벤트가 끝없이 쌓이지 않는다."""
import asyncio

import pytest
import respx

from webapp import party_events, sse
from webapp.tests.conftest import log_in


@pytest.fixture(autouse=True)
def _clean():
    sse.reset()
    party_events._subscribers.clear()
    party_events._notification_subscribers.clear()
    yield
    sse.reset()
    party_events._subscribers.clear()
    party_events._notification_subscribers.clear()


class _Request:
    async def is_disconnected(self):
        return False


async def _open_streams(count: int, discord_id: str = "111"):
    """스트림 count개를 열어 첫 조각까지 받은 상태로 둔다. (열린 제너레이터 목록, 한도에 걸려 닫힌 수)"""
    opened, refused = [], 0
    for _ in range(count):
        queue = party_events.subscribe()
        queue.put_nowait({"type": "slots", "message_id": "m1"})
        gen = sse.stream(_Request(), queue, party_events.unsubscribe, lambda e: "data: x\n\n", slot=("parties", discord_id))
        first = await gen.__anext__()
        if first.startswith("retry:"):
            refused += 1
            with pytest.raises(StopAsyncIteration):
                await gen.__anext__()
        else:
            opened.append(gen)
    return opened, refused


def test_one_user_cannot_hold_unlimited_streams():
    async def run():
        opened, refused = await _open_streams(sse.MAX_STREAMS_PER_USER + 5)
        assert len(opened) == sse.MAX_STREAMS_PER_USER and refused == 5
        assert len(party_events._subscribers) == sse.MAX_STREAMS_PER_USER  # 거절된 연결은 구독도 남기지 않는다
        # 다른 사람은 영향받지 않는다
        others, refused_other = await _open_streams(1, discord_id="222")
        assert len(others) == 1 and refused_other == 0
        # 닫으면 자리가 돌아온다
        await opened[0].aclose()
        assert sse.has_room("parties", "111")
        for gen in opened[1:] + others:
            await gen.aclose()
        assert sse._open == {} and not party_events._subscribers

    asyncio.run(run())


def test_route_answers_429_when_user_is_at_the_limit(client):
    with respx.mock:
        log_in(client, discord_id="111")
        sse._open[("parties", "111")] = sse.MAX_STREAMS_PER_USER
        sse._open[("notifications", "111")] = sse.MAX_STREAMS_PER_USER
        assert client.get("/events/parties", headers={"Accept": "text/event-stream"}).status_code == 429
        assert client.get("/events/notifications", headers={"Accept": "text/event-stream"}).status_code == 429


def test_stalled_connection_does_not_queue_events_forever():
    async def run():
        queue = party_events.subscribe()
        for i in range(sse.MAX_QUEUED_EVENTS * 3):
            party_events._broadcast({"type": "slots", "message_id": str(i)})
        assert queue.qsize() == sse.MAX_QUEUED_EVENTS

    asyncio.run(run())


def test_party_stream_counts_the_logged_in_user():
    """실제 라우트가 쓰는 제너레이터(events._stream)가 세션의 유저로 연결 수를 센다."""
    from webapp.routes import events

    class _SessionRequest(_Request):
        session = {"user": {"discord_id": "111"}}

    async def run():
        gen = events._stream(_SessionRequest())
        task = asyncio.ensure_future(gen.__anext__())
        await asyncio.sleep(0)
        for queue in list(party_events._subscribers):
            queue.put_nowait({"type": "slots", "message_id": "m1"})
        await task
        assert sse._open == {("parties", "111"): 1}
        await gen.aclose()
        assert sse._open == {}

    asyncio.run(run())
