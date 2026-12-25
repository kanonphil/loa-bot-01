"""캐릭터 상세 정보 — 장비 17칸(재련·마력 주입·연마), 스킬/트라이포드, 보석, 각인, 아크 패시브/그리드.

이전에는 페이지를 열 때(F5 포함)마다 로스트아크 API를 실시간 호출했다. 지금은 캐시된
정보를 보여주고, "동기화" 버튼을 눌러야만 최신 정보로 갱신된다(사용자 요청)."""
from fastapi import APIRouter, Depends, Request
from starlette.responses import RedirectResponse

from webapp.auth.dependencies import get_current_user
from webapp.character_view import build_tabs
from webapp.clients import bot_client, bot_exp
from webapp.flash import redirect_with_toast
from webapp.templating import templates
from webapp.utils import time_ago

router = APIRouter()


def build_cp_chart(history: list[dict] | None) -> dict | None:
    """전투력 기록 → 인라인 SVG 선 그래프용 좌표. 점이 2개 미만이면 None(빈 상태로 그린다).
    좌표는 0~100 비율(%)로 줘서 SVG(viewBox 100x100, preserveAspectRatio=none)와 끝점 표시(절대 위치 %)가 같은 값을 쓴다."""
    points = []
    for item in history or []:
        try:
            points.append((str(item["date"])[:10], float(item["combat_power"])))
        except (KeyError, TypeError, ValueError):
            continue
    if len(points) < 2:
        return None
    values = [v for _, v in points]
    lo, hi = min(values), max(values)
    span = (hi - lo) or 1.0
    n = len(points)
    coords = []
    for i, (_, v) in enumerate(points):
        x = 100.0 * i / (n - 1)
        # 위아래 8% 여백 — 선이 테두리에 붙지 않게
        y = 92.0 - 84.0 * (v - lo) / span if hi != lo else 50.0
        coords.append((x, y))
    line = " ".join(f"{x:.2f},{y:.2f}" for x, y in coords)
    first, last = points[0], points[-1]
    return {
        "line": line,
        "area": f"0,100 {line} 100,100",
        "end_x": coords[-1][0],
        "end_y": coords[-1][1],
        "first_date": first[0],
        "last_date": last[0],
        "first": first[1],
        "last": last[1],
        "delta": last[1] - first[1],
        "low": lo,
        "high": hi,
        "count": n,
    }


@router.get("/characters/{character_name}")
async def character_detail(
    request: Request,
    character_name: str,
    discord_id: str | None = None,
    back: str | None = None,
    user: dict = Depends(get_current_user),
):
    # discord_id를 안 넘기면(원정대 관리에서 들어온 경우) 내 캐릭터로 간주.
    # 공대 모집의 "자세히 보기"처럼 다른 사람 캐릭터를 볼 때만 명시적으로 넘어온다.
    owner_discord_id = discord_id or user["discord_id"]
    # 남의 캐릭터는 캐시만 읽는다 — 캐시가 비어 있을 때 봇이 그 사람의 로스트아크 API 키로 라이브 조회를
    # 하면 아무나 다른 길드원의 호출 한도를 소진시킬 수 있다(본인 캐릭터만 라이브 조회 허용).
    detail = await bot_client.get_armory_detail(
        owner_discord_id, character_name, cache_only=owner_discord_id != user["discord_id"],
    )
    # 동기화는 본인 캐릭터에서만 허용 — 남의 캐릭터 상세를 볼 때(discord_id 지정)는
    # 그 사람 대신 API를 호출시킬 권한이 없으므로 버튼 자체를 숨긴다.
    can_sync = discord_id is None
    # 전투력 기록은 보조 정보라 봇이 못 주면(404·지연) 카드만 빈 상태로 둔다
    cp_chart = build_cp_chart(
        None if detail.get("error") else await bot_exp.get_character_history(user["discord_id"], character_name, 90)
    )
    back_href, back_label, active = _back_target(back, discord_id is not None)
    return templates.TemplateResponse(
        request,
        "character_detail.html",
        {
            "user": user,
            "active": active,
            "character_name": character_name,
            "detail": detail,
            "can_sync": can_sync,
            "cp_chart": cp_chart,
            "synced_ago": time_ago(detail.get("synced_at")),
            "tabs": build_tabs(detail),
            "back_href": back_href,
            "back_label": back_label,
        },
    )


def _back_target(back: str | None, is_other: bool) -> tuple[str, str, str]:
    """랭킹/공대 상세/관리자 통계에서 들어왔는데 뒤로가기가 항상 "원정대 관리로"였다 — 온 곳으로 돌려보낸다.
    back 값: ranking | party:<message_id> | admin | (없음)"""
    if back == "ranking":
        return "/ranking", "원정대 랭킹으로", "ranking"
    if back and back.startswith("party:") and back[6:].isalnum():
        return f"/parties/{back[6:]}", "공대로", "parties"
    if back == "admin":
        return "/admin/stats", "통계로", "admin_stats"
    if is_other:
        return "/ranking", "원정대 랭킹으로", "ranking"
    return "/expedition", "원정대 관리로", "expedition"


@router.post("/characters/{character_name}/sync")
async def character_detail_sync(
    character_name: str, user: dict = Depends(get_current_user)
):
    """"동기화" 버튼 — 실제로 로스트아크 API를 호출해 캐시를 최신 정보로 갱신."""
    detail = await bot_client.sync_armory_detail(user["discord_id"], character_name)
    if isinstance(detail, dict) and detail.get("error"):
        return redirect_with_toast(f"/characters/{character_name}", detail["error"], "error")
    return redirect_with_toast(f"/characters/{character_name}", "최신 정보로 동기화했습니다.")


@router.get("/party-member-card")
async def party_member_card(
    request: Request, discord_id: str, character_name: str, message_id: str | None = None,
    user: dict = Depends(get_current_user),
):
    """공대 모집 화면에서 파티원 위에 마우스를 올렸을 때 뜨는 간단 요약 카드.
    전체 정보는 캐릭터 상세 페이지(/characters/{name})에 이미 있으니, 여기선 한눈에
    볼 핵심(전투력/아이템레벨)만 컴팩트하게 보여준다."""
    detail = await bot_client.get_armory_detail(
        discord_id, character_name, cache_only=discord_id != user["discord_id"],
    )
    return templates.TemplateResponse(
        request,
        "_party_member_card.html",
        {"discord_id": discord_id, "detail": detail, "message_id": message_id},
    )
