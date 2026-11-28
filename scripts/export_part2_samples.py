"""2부 기준 샘플(api_samples)을 이름을 가린 테스트 자료로 내보낸다.

리포가 공개라 캐릭터·길드·영지 이름을 '캐릭터A', '길드A', '영지A'로 바꾸고, discord_id와 캐릭터 이미지는 뺀다.
DB에 있는 길드원 캐릭터 이름 전부를 같이 가린다(툴팁 문자열 안에 섞여 있어도). 내보낸 뒤 실제 이름이
하나라도 남아 있으면 파일을 지우고 종료 코드 1로 끝낸다.

사용법(봇 서버에서):
    python scripts/export_part2_samples.py [--db loa_bot.db] [--out tests/fixtures/part2_samples]
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import bot.database.manager as db  # noqa: E402
from bot.database import schema_part2  # noqa: E402
from bot.services import part2_samples  # noqa: E402


async def _all_character_names() -> list[str]:
    async with db._connect() as conn:
        cur = await conn.execute("SELECT DISTINCT character_name FROM user_characters")
        return [r[0] for r in await cur.fetchall() if r[0]]


async def export(out_dir: Path) -> tuple[list[Path], list[str]]:
    samples = []
    for phase in schema_part2.SAMPLE_PHASES:
        for s in await schema_part2.list_samples(phase, with_raw=True):
            samples.append(s)
    extra = await _all_character_names()
    exported = part2_samples.anonymize_samples(samples, extra_names=extra)

    real_names = set(extra)
    for s in samples:
        real_names.add(s.get("character_name"))
        prof = part2_samples._profile(s.get("raw"))
        real_names.update(prof.get(k) for k in ("CharacterName", "GuildName", "TownName"))
    leaks = part2_samples.leaked_names(exported, real_names)

    out_dir.mkdir(parents=True, exist_ok=True)
    written = []
    if leaks:
        return written, leaks
    for item in exported:
        path = out_dir / f"{item['phase']}_{item['sample_key']}.json"
        path.write_text(json.dumps(item, ensure_ascii=False, indent=1), encoding="utf-8")
        written.append(path)
    return written, []


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--db", default=os.environ.get("LOA_DB_PATH", db.DB_PATH))
    ap.add_argument("--out", default="tests/fixtures/part2_samples")
    args = ap.parse_args(argv)
    db.DB_PATH = args.db
    written, leaks = asyncio.run(export(Path(args.out)))
    if leaks:
        print(f"실제 이름이 남아 있어 내보내지 않았습니다: {len(leaks)}건")
        return 1
    print(f"{len(written)}개 파일을 {args.out}에 저장했습니다.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
