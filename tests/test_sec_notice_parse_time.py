"""공지 본문을 줄로 바꾸는 시간이 표의 빈 칸 수에 따라 폭증하지 않아야 한다(봇 전체가 멈춘다)."""
import os
import time

os.environ.setdefault("DISCORD_TOKEN", "test-token")
os.environ.setdefault("ADMIN_API_KEY", "test-admin-key")
os.environ.setdefault("WEBAPP_API_KEY", "test-webapp-key")

from bot.services.raid_drafts import html_to_lines


def _row(empty_cells: int) -> str:
    return "<article><table><tr>" + "<td></td>" * empty_cells + "<td>x</td></tr></table></article>"


def test_many_empty_cells_parse_quickly():
    started = time.perf_counter()
    lines, _ = html_to_lines(_row(24))
    assert time.perf_counter() - started < 1.0
    assert lines == ["x"]


def test_edge_pipes_are_still_trimmed():
    html = "<article><table><tr><td></td><td>가</td><td>나</td><td></td><td></td></tr></table></article>"
    assert html_to_lines(html)[0] == ["가 | 나"]
