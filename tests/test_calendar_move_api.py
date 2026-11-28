"""캘린더 일정 옮기기 — 내가 파티장인 공대 조회(/api/internal/calendar-move/movable)."""
import os

os.environ.setdefault("DISCORD_TOKEN", "test-token")
os.environ.setdefault("ADMIN_API_KEY", "test-admin-key")
os.environ.setdefault("WEBAPP_API_KEY", "test-webapp-key")

import asyncio

import pytest
from fastapi.testclient import TestClient

import bot.database.manager as db

HEADERS = {"X-Webapp-Key": "test-webapp-key"}
GUILD_ID = "1"
RANGE = {"start": "2026-05-01T00:00:00", "end": "2026-06-01T00:00:00"}


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "test.db"))
    asyncio.run(db.init_db())

    async def _seed():
        common = dict(channel_id="555", guild_id=GUILD_ID, proficiency="숙련", total_slots=8, min_level=1620)
        await db.create_party(message_id="mine-1", leader_id="111", raid_name="카멘", difficulty="노말",
                              scheduled_time="05/10 20:00", scheduled_datetime="2026-05-10T20:00:00+09:00", **common)
        await db.create_party(message_id="other-1", leader_id="222", raid_name="카멘", difficulty="하드",
                              scheduled_time="05/11 20:00", scheduled_datetime="2026-05-11T20:00:00+09:00", **common)
        await db.create_party(message_id="mine-cleared", leader_id="111", raid_name="종막", difficulty="노말",
                              scheduled_time="05/12 20:00", scheduled_datetime="2026-05-12T20:00:00+09:00", **common)
        await db.disband_party("mine-cleared")
        await db.create_party(message_id="mine-june", leader_id="111", raid_name="종막", difficulty="하드",
                              scheduled_time="06/03 20:00", scheduled_datetime="2026-06-03T20:00:00+09:00", **common)
        # 파티장 본인 + 파티원 2명 — DM은 파티장 빼고 2명
        for i, did in enumerate(["111", "333", "444"]):
            await db.auto_assign_slot("mine-1", did, f"캐릭{i}", "버서커", "dps", 8)

    asyncio.run(_seed())
    from bot.api.server import app

    return TestClient(app)


def test_movable_lists_only_my_active_parties_in_range(client):
    resp = client.get("/api/internal/calendar-move/movable",
                      params={"guild_id": GUILD_ID, "discord_id": "111", **RANGE}, headers=HEADERS)
    assert resp.status_code == 200
    rows = resp.json()
    assert [r["message_id"] for r in rows] == ["mine-1"]  # 남의 공대·클리어·다른 달 제외
    assert rows[0]["member_count"] == 2  # 파티장 제외


def test_movable_requires_webapp_key(client):
    resp = client.get("/api/internal/calendar-move/movable", params={"guild_id": GUILD_ID, "discord_id": "111", **RANGE})
    assert resp.status_code in (401, 403)
