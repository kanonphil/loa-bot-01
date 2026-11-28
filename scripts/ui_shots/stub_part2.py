"""관리 › 2부 대비 스크린샷용 스텁 — stub_bot.py가 한 줄로 불러온다. catch_all보다 앞에 오도록 맨 앞에 끼운다.
STUB_PART2_EMPTY=1이면 샘플·기록이 하나도 없는 첫 상태로 찍는다."""
import os

from fastapi.responses import JSONResponse

FULL = {
    "mode": False,
    "prompt": {"status": "snoozed", "created_at": "2026-12-09T10:07:00+09:00", "snoozes": 1,
               "lines": ["새 장비 부위: 완갑, 성물, 인장", "없어진 스탯: 제압, 인내, 숙련", "새 스탯: 기량",
                         "없어진 ArmoryEquipment의 키: Quality"]},
    "samples": {
        "before": {"count": 6, "captured_at": "2026-11-28 03:00:00", "items": [
            {"sample_key": k, "label": l, "character_name": n, "captured_at": "2026-11-28 03:00:00"}
            for k, l, n in [("dealer_high", "딜러 · 높음", "버서커일이삼사오육"), ("dealer_mid", "딜러 · 가운데", "워로드"),
                            ("dealer_low", "딜러 · 낮음", "슬레이어"), ("support_high", "서포터 · 높음", "바드"),
                            ("support_mid", "서포터 · 가운데", "홀리나이트"), ("support_low", "서포터 · 낮음", "도화가")]
        ]},
        "after": {"count": 0, "captured_at": None, "items": []},
    },
    "report": {"available": True, "same": False, "changes": [], "lines": [
        "새 최상위 항목: ArmoryRelic, ArmorySeal", "새 장비 부위: 완갑, 성물, 인장",
        "없어진 장비 부위: 어빌리티 스톤, 팔찌", "새 스탯: 기량", "없어진 스탯: 숙련, 인내, 제압"]},
    "alerts": [
        {"signature": "shape:equipment_types+완갑", "kind": "shape", "detail": "새 장비 부위: 완갑", "example": "버서커일이삼사오육",
         "count": 23, "first_seen": "2026-12-09 01:00:00", "last_seen": "2026-12-09 19:00:00", "notified_at": None},
        {"signature": "new_equipment_type:성물", "kind": "new_equipment_type", "detail": "처음 보는 장비 부위: 성물", "example": "바드",
         "count": 4, "first_seen": "2026-12-09 01:00:00", "last_seen": "2026-12-09 05:00:00", "notified_at": "2026-12-09 19:10:00"},
        {"signature": "section_failed:gems", "kind": "section_failed",
         "detail": "KeyError: 'Gems' — 보석 구역 응답이 비어 있거나 모양이 바뀌었습니다",
         "example": "워로드", "count": 1, "first_seen": "2026-12-09 02:00:00", "last_seen": "2026-12-09 02:00:00", "notified_at": None},
    ],
    "notices": [
        {"title": "12월 10일(수) 업데이트 내역 안내", "link": "https://lostark.game.onstove.com/News/Notice/Views/1",
         "category": "raid", "seen_at": "2026-12-09T10:02:00+09:00"},
        {"title": "12월 10일(수) 정기 점검 연장 안내 (06:00 ~ 12:00)", "link": "https://lostark.game.onstove.com/News/Notice/Views/2",
         "category": "alert", "seen_at": "2026-12-09T09:40:00+09:00"},
        {"title": "상점 판매 상품 안내", "link": "https://lostark.game.onstove.com/News/Notice/Views/3",
         "category": "log", "seen_at": "2026-12-08T15:00:00+09:00"},
    ],
    "notices_started": True,
    "keywords": {"raid": ["레이드", "업데이트 내역", "익스트림", "신규"], "alert": ["2부", "개편", "점검 연장", "임시 점검", "API"]},
    "changelog_version": "V1.4.0",
}
EMPTY = {
    **FULL, "prompt": None,
    "samples": {"before": {"count": 0, "captured_at": None, "items": []}, "after": {"count": 0, "captured_at": None, "items": []}},
    "report": {"available": False, "reason": "개편 전 기준 샘플이 아직 없습니다.", "changes": [], "lines": []},
    "alerts": [], "notices": [], "notices_started": False, "changelog_version": None,
}


def register(app):
    async def overview(discord_id: str = ""):
        return JSONResponse(EMPTY if os.environ.get("STUB_PART2_EMPTY") else FULL)

    app.add_api_route("/api/internal/admin/part2", overview, methods=["GET"])
    app.router.routes.insert(0, app.router.routes.pop())
