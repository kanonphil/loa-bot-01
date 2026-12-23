"""관리자 통계 CSV — 이름 칸이 스프레드시트에서 수식으로 실행되지 않고, 파일 이름에 따옴표·줄바꿈이 섞이지 않는다."""
import csv
import io

import httpx
import respx

from webapp import config
from webapp.tests.conftest import log_in

B = "http://bot-server.internal/api/internal/admin"


def _rows(resp) -> list[list[str]]:
    return list(csv.reader(io.StringIO(resp.text.lstrip("\ufeff"))))


def test_cells_starting_with_formula_characters_are_neutralised(client, monkeypatch):
    monkeypatch.setattr(config, "ADMIN_DISCORD_IDS", {"111"})
    with respx.mock:
        log_in(client, discord_id="111")
        respx.get(f"{B}/stats/characters").mock(return_value=httpx.Response(200, json={
            "week_key": "2026-09-09",
            "data": [
                {"discord_id": "222", "character_name": "=HYPERLINK(\"http://x\",\"a\")", "representative": "+1+1", "clears": 3},
                {"discord_id": "333", "character_name": "@SUM(A1)", "representative": "-2", "clears": -1},
                {"discord_id": "444", "character_name": "평범한이름", "representative": "", "clears": 0},
            ],
        }))
        resp = client.get("/admin/stats/export?kind=characters&week_key=2026-09-09")
    rows = _rows(resp)
    assert rows[1] == ["222", "'+1+1", "'=HYPERLINK(\"http://x\",\"a\")", "3"]
    assert rows[2] == ["333", "'-2", "'@SUM(A1)", "-1"]  # 숫자 칸(-1)은 그대로
    assert rows[3] == ["444", "", "평범한이름", "0"]


def test_filename_keeps_only_safe_characters(client, monkeypatch):
    monkeypatch.setattr(config, "ADMIN_DISCORD_IDS", {"111"})
    with respx.mock:
        log_in(client, discord_id="111")
        respx.get(f"{B}/stats/weekly").mock(return_value=httpx.Response(200, json={
            "week_key": '2026-09-09"; filename="x.html', "data": [],
        }))
        resp = client.get("/admin/stats/export?kind=weekly")
    assert resp.headers["content-disposition"] == 'attachment; filename="clears-2026-09-09filenamex.html.csv"'
