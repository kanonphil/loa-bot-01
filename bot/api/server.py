from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from bot.api.body_limit import BodySizeLimitMiddleware
from bot.api.routes import raids, parties, users, stats, status, completions, subscriptions, internal

app = FastAPI(
  title="로아봇 관리자 API",
  version="1.0.0",
  docs_url=None,
  redoc_url=None,
  openapi_url=None,
)

app.add_middleware(
  CORSMiddleware,
  allow_origins=[
    "http://localhost:5173",   # Vite 개발 서버
    "http://localhost:4173",   # Vite 프리뷰
    "http://localhost:3000",   # 기타 로컬 개발
    "null",                    # 패키징된 Electron (file:// origin)
  ],
  allow_methods=["*"],
  allow_headers=["*"],
)

# 요청 본문 64KB 상한 — bot/api/body_limit.py
app.add_middleware(BodySizeLimitMiddleware)

app.include_router(raids.router,         prefix="/api/raids",         tags=["raids"])
app.include_router(parties.router,       prefix="/api/parties",       tags=["parties"])
app.include_router(users.router,         prefix="/api/users",         tags=["users"])
app.include_router(stats.router,         prefix="/api/stats",         tags=["stats"])
app.include_router(status.router,        prefix="/api/status",        tags=["status"])
app.include_router(completions.router,   prefix="/api/completions",   tags=["completions"])
app.include_router(subscriptions.router, prefix="/api/subscriptions", tags=["subscriptions"])
app.include_router(internal.router,      prefix="/api/internal",      tags=["internal"])

# 기능별 내부 API는 bot/api/routes/internal_*.py에 따로 둔다(internal.py가 2천 줄이 넘어 여러 작업이
# 동시에 고치면 충돌이 잦았다). 각 모듈의 router는 internal.router와 같은 X-Webapp-Key 검사를 직접 단다.
import importlib as _importlib
import pkgutil as _pkgutil

import bot.api.routes as _routes_pkg

for _m in sorted(m.name for m in _pkgutil.iter_modules(_routes_pkg.__path__) if m.name.startswith("internal_")):
  app.include_router(_importlib.import_module(f"bot.api.routes.{_m}").router, prefix="/api/internal", tags=["internal"])


@app.get("/api/health")
async def health():
  return {"status": "ok"}
