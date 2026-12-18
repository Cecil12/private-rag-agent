#!/usr/bin/env python3
"""极光数码 AI 客服 — 本地转人工告警 Webhook 接收服务（纯 Python 标准库）

监听 127.0.0.1:18888，提供 GET /health 与 POST /alert 接口：
- 接收来自 Dify HTTP 请求节点（CLASS 2 / CLASS 3）或 FastAPI 网关（GATEWAY_FALLBACK）的告警 JSON
- 终端高亮打印【老板/人工告警通知】
- 追加写入 logs/handoff_alerts.jsonl（已被 .gitignore 忽略）
"""

from __future__ import annotations

import json
import os
import sys
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
LOGS_DIR = REPO_ROOT / "logs"
LOGS_DIR.mkdir(parents=True, exist_ok=True)

HOST = os.environ.get("ALERT_SERVER_HOST", "127.0.0.1")
PORT = int(os.environ.get("ALERT_SERVER_PORT", "18888"))
LOG_FILE = Path(os.environ.get("ALERT_LOG_PATH", str(LOGS_DIR / "handoff_alerts.jsonl")))
CN_TZ = timezone(timedelta(hours=8))

ANSI_RED_BOLD = "\033[1;31m"
ANSI_YELLOW_BOLD = "\033[1;33m"
ANSI_CYAN = "\033[36m"
ANSI_RESET = "\033[0m"


def _now_iso() -> str:
    return datetime.now(CN_TZ).isoformat(timespec="seconds")


class AlertHandler(BaseHTTPRequestHandler):
    def log_message(self, format: str, *args) -> None:
        sys.stdout.write(f"[{_now_iso()}] HTTP {self.address_string()} - {format % args}\n")
        sys.stdout.flush()

    def _send_json(self, status_code: int, payload: dict) -> None:
        raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status_code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self) -> None:
        path = self.path.split("?", 1)[0]
        if path in ("/health", "/alert"):
            self._send_json(
                200,
                {
                    "status": "ok",
                    "service": "jiguang-handoff-alert-server",
                    "log_file": str(LOG_FILE),
                    "timestamp": _now_iso(),
                },
            )
            return
        self._send_json(404, {"status": "error", "message": "Not Found"})

    def do_POST(self) -> None:
        path = self.path.split("?", 1)[0]
        if path != "/alert":
            self._send_json(404, {"status": "error", "message": "Not Found"})
            return

        content_length = int(self.headers.get("Content-Length", "0") or "0")
        raw_body = self.rfile.read(content_length) if content_length > 0 else b""
        body_text = raw_body.decode("utf-8", errors="replace").strip()

        try:
            data = json.loads(body_text) if body_text else {}
            parsed = data if isinstance(data, dict) else {"raw_payload": data}
        except json.JSONDecodeError:
            parsed = {"raw_body": body_text}

        now_str = _now_iso()
        record: dict = {
            "trigger_type": parsed.get("trigger_type", "unknown"),
            "user_query": parsed.get("user_query", ""),
            "timestamp": parsed.get("timestamp") or now_str,
            "received_at": now_str,
        }
        extra = {
            k: v
            for k, v in parsed.items()
            if k not in ("trigger_type", "user_query", "timestamp")
        }
        if extra:
            record["extra"] = extra

        LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
        with LOG_FILE.open("a", encoding="utf-8") as f:
            f.write(json.dumps(record, ensure_ascii=False) + "\n")

        banner = (
            f"\n{ANSI_RED_BOLD}{'=' * 64}{ANSI_RESET}\n"
            f"{ANSI_YELLOW_BOLD}🚨 【老板/人工告警通知】 极光数码客服触发人工接管/安全拦截{ANSI_RESET}\n"
            f"{ANSI_CYAN}  触发类型 (trigger_type): {record['trigger_type']}{ANSI_RESET}\n"
            f"{ANSI_CYAN}  客户原话 (user_query)  : {record['user_query']}{ANSI_RESET}\n"
            f"{ANSI_CYAN}  触发时间 (timestamp)   : {record['timestamp']}{ANSI_RESET}\n"
            f"{ANSI_CYAN}  落盘日志               : {LOG_FILE}{ANSI_RESET}\n"
            f"{ANSI_RED_BOLD}{'=' * 64}{ANSI_RESET}\n"
        )
        sys.stdout.write(banner)
        sys.stdout.flush()

        self._send_json(200, {"status": "ok", "alert_recorded": True, "record": record})


def main() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    server = ThreadingHTTPServer((HOST, PORT), AlertHandler)
    sys.stdout.write(
        f"[{_now_iso()}] 极光数码转人工告警服务已启动: http://{HOST}:{PORT}/alert\n"
        f"[{_now_iso()}] 告警日志路径: {LOG_FILE}\n"
    )
    sys.stdout.flush()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        sys.stdout.write("\n告警服务已停止。\n")
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
