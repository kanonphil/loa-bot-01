"""SSE 스트림 공통 루프 — 공대 변경(/events/parties)과 알림(/events/notifications)이 같은 뼈대를 쓴다.
큐에서 항목을 하나씩 받아 render(item)이 돌려준 문자열을 내보내고(None이면 건너뜀), 15초마다
keep-alive 주석을 보내 프록시(Cloudflare)가 유휴 연결을 끊지 않게 한다."""
import asyncio
import inspect

from fastapi import Request

KEEPALIVE_INTERVAL_SECONDS = 15
# 한 사람이 같은 종류의 스트림을 동시에 열 수 있는 수 — 탭 여러 개는 되지만, 로그인한 계정 하나로
# 연결을 수천 개 열어 서버 메모리를 채우는 것은 막는다(/events/*는 요청 횟수 제한에서 빠져 있다).
MAX_STREAMS_PER_USER = 8
# 느린 연결에 쌓아 둘 이벤트 수 — 넘치면 그 연결의 새 이벤트를 버린다(다음 갱신 때 화면이 맞춰진다).
MAX_QUEUED_EVENTS = 200

_open: dict[tuple[str, str], int] = {}


def new_queue() -> asyncio.Queue:
    return asyncio.Queue(maxsize=MAX_QUEUED_EVENTS)


def publish(queues, item) -> None:
    for queue in list(queues):
        try:
            queue.put_nowait(item)
        except asyncio.QueueFull:
            pass


def has_room(kind: str, discord_id: str) -> bool:
    return _open.get((kind, discord_id), 0) < MAX_STREAMS_PER_USER


def reset() -> None:
    _open.clear()


async def stream(request: Request, queue: asyncio.Queue, unsubscribe, render, slot: tuple[str, str] | None = None):
    """slot=(종류, discord_id)를 주면 그 사람의 동시 연결 수를 센다. 한도를 넘은 연결은 바로 닫고
    브라우저(EventSource)가 1분 뒤에야 다시 붙게 한다."""
    held = False
    try:
        if slot is not None:
            if not has_room(*slot):
                yield "retry: 60000\n\n"
                return
            _open[slot] = _open.get(slot, 0) + 1
            held = True
        while True:
            if await request.is_disconnected():
                break
            try:
                item = await asyncio.wait_for(queue.get(), timeout=KEEPALIVE_INTERVAL_SECONDS)
            except asyncio.TimeoutError:
                yield ": keep-alive\n\n"
                continue
            chunk = render(item)
            if inspect.isawaitable(chunk):
                chunk = await chunk
            if chunk is not None:
                yield chunk
    finally:
        if held:
            left = _open.get(slot, 1) - 1
            if left > 0:
                _open[slot] = left
            else:
                _open.pop(slot, None)
        unsubscribe(queue)
