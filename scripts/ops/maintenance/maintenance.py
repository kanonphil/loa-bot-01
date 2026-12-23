"""점검 화면 서버 — 웹앱(loa-webapp) 대신 8080에서 모든 요청에 503 + 안내 화면을 준다.

표준 라이브러리만 쓴다. loa-maintenance.service가 loa-webapp.service와 Conflicts 관계라
웹앱을 켜거나 배포하면 이 화면은 자동으로 내려간다. 켜고 끄기: loa-maint on|off|status
"""
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

PAGE = (Path(__file__).parent / "maintenance.html").read_bytes()
BUSY = json.dumps({"success": False, "reason": "점검 중입니다. 잠시 후 다시 시도해 주세요."}, ensure_ascii=False).encode()


class Handler(BaseHTTPRequestHandler):
    timeout = 10
    server_version = "maintenance"
    sys_version = ""

    def _reply(self):
        wants_json = "application/json" in (self.headers.get("Accept") or "")
        body = BUSY if wants_json else PAGE
        self.send_response(503)
        self.send_header("Content-Type", ("application/json" if wants_json else "text/html") + "; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Retry-After", "600")
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Content-Security-Policy", "default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'")
        self.send_header("Connection", "close")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)
        self.close_connection = True

    do_GET = do_HEAD = do_POST = do_PUT = do_PATCH = do_DELETE = do_OPTIONS = _reply

    def log_message(self, *args):
        pass


if __name__ == "__main__":
    ThreadingHTTPServer.daemon_threads = True
    ThreadingHTTPServer(("0.0.0.0", 8080), Handler).serve_forever()
