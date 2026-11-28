"""숙제 묶음 저장 봇 호출 — 홈 숙제표 문지르기(본인)와 관리자 숙제 격자(관리자 모드)."""
from webapp import config
from webapp.clients.bot_client import _get_client, _headers  # 같은 연결·헤더 재사용


async def admin_week(discord_id: str, target_discord_id: str, week_key: str | None) -> dict:
    """관리자 격자용 — {success, week_key, completions: {캐릭터: ["레이드_난이도", ...]}}."""
    params = {"discord_id": discord_id, "target_discord_id": target_discord_id}
    if week_key:
        params["week_key"] = week_key
    resp = await _get_client().get(
        f"{config.BOT_API_BASE_URL}/api/internal/homework/admin-week", params=params, headers=_headers(), timeout=10,
    )
    resp.raise_for_status()
    return resp.json()


async def save_batch(
    discord_id: str, items: list[dict], target_discord_id: str | None = None, week_key: str | None = None,
) -> dict:
    """items: [{character_name, raid_name, difficulty, done}]. 응답 {success, reason, saved, failed, results[]}.
    target_discord_id를 주면 관리자 모드(봇이 관리자 권한을 다시 검사하고 활동 기록을 남긴다)."""
    body: dict = {"discord_id": discord_id, "items": items}
    if target_discord_id:
        body["target_discord_id"] = target_discord_id
        if week_key:
            body["week_key"] = week_key
    resp = await _get_client().post(
        f"{config.BOT_API_BASE_URL}/api/internal/homework/batch", json=body, headers=_headers(), timeout=20,
    )
    resp.raise_for_status()
    return resp.json()
