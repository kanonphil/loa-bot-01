"""2부 레이드 데이터 이관 되돌리기 — 이관 때 만든 part2_backup_* 테이블로 복구한다.

사용법(봇을 멈춘 뒤, 봇 서버의 ~/loa-bot-01에서):
    sudo systemctl stop loabot
    venv/bin/python scripts/part2_rollback.py loa_bot.db          # 무엇이 바뀔지 보기만
    venv/bin/python scripts/part2_rollback.py loa_bot.db --apply  # 실제로 되돌리기

레이드·난이도·구독·선호 난이도·직업 테이블이 이관 직전으로 돌아간다. 이관 뒤에 이 테이블에서 바꾼 것(새 구독,
관리자의 레이드 수정)도 함께 사라지므로, 되돌리기 전 내용은 part2_undone_* 테이블에 남긴다.
완료 기록·공대 이력은 이관이 건드리지 않아 그대로다. 다시 켜도 이관이 또 돌지 않는다. 다시 이관하려면
app_settings에서 key='part2_raid_migration' 행을 지우고 봇을 재시작한다.
"""
import json
import sqlite3
import sys
from pathlib import Path

FLAG_KEY = "part2_raid_migration"
TABLES = ("raids_data", "raid_difficulties", "raid_subscriptions", "raid_difficulty_prefs", "job_classes")


def rollback(path: str, apply: bool) -> list[str]:
    con = sqlite3.connect(path, isolation_level=None)
    try:
        have = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        missing = [t for t in TABLES if f"part2_backup_{t}" not in have]
        if missing:
            raise SystemExit(f"백업 테이블이 없습니다: {', '.join(missing)} — 이관이 돌지 않은 DB입니다.")
        lines = []
        con.execute("BEGIN IMMEDIATE")
        for t in TABLES:
            backup = f"part2_backup_{t}"
            cols = [r[1] for r in con.execute(f"PRAGMA table_info({backup})") if r[1] != "_rowid"]
            names = ", ".join(cols)
            now = con.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
            old = con.execute(f"SELECT COUNT(*) FROM {backup}").fetchone()[0]
            con.execute(f"DROP TABLE IF EXISTS part2_undone_{t}")
            con.execute(f"CREATE TABLE part2_undone_{t} AS SELECT * FROM {t}")
            con.execute(f"DELETE FROM {t}")
            con.execute(f"INSERT INTO {t} (rowid, {names}) SELECT _rowid, {names} FROM {backup}")
            lines.append(f"{t}: {now}행 → {old}행")
        con.execute(
            "INSERT INTO app_settings (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (FLAG_KEY, json.dumps({"rolled_back": True}, ensure_ascii=False)),
        )
        con.execute("COMMIT" if apply else "ROLLBACK")
        return lines
    finally:
        con.close()


if __name__ == "__main__":
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    if len(args) != 1 or not Path(args[0]).is_file():
        raise SystemExit("사용법: python scripts/part2_rollback.py <DB 파일> [--apply]")
    do_apply = "--apply" in sys.argv
    for line in rollback(args[0], do_apply):
        print(line)
    print("되돌렸습니다." if do_apply else "확인만 했습니다(바뀐 것 없음). 실제로 되돌리려면 --apply를 붙이세요.")
