#!/usr/bin/env python3
"""极光数码 AI 客服 — 商品价格/库存精确查询只读服务（纯 Python 标准库 HTTP）

监听 127.0.0.1:18889（可通过 .env 中 PRODUCT_API_HOST / PRODUCT_API_PORT 配置），
风格对齐 services/webhook_alert_server.py，严格只读（非 GET 请求统一返回 405）：

- GET /health                 数据库连通性与服务健康检查
- GET /products               全部商品概览列表
- GET /products/search?q=xxx  按名称与适用场景参数化模糊匹配（最多返回 5 条）
- GET /products/{model}       按型号精确查询（忽略大小写；查不到返回 found=false，绝不猜价）
"""

from __future__ import annotations

import json
import os
import sys
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urlsplit

from dotenv import load_dotenv

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

load_dotenv(REPO_ROOT / ".env")

from services.product_repository import ProductRepository, create_repository  # noqa: E402

HOST = os.environ.get("PRODUCT_API_HOST", "127.0.0.1")
PORT = int(os.environ.get("PRODUCT_API_PORT", "18889"))
CN_TZ = timezone(timedelta(hours=8))
SERVICE_NAME = "jiguang-product-api"
MAX_SEARCH_LIMIT = 5


def _now_iso() -> str:
    return datetime.now(CN_TZ).isoformat(timespec="seconds")


def _to_overview_item(product: dict[str, Any]) -> dict[str, Any]:
    """商品概览精简视图，保留精确价格、库存与质保字段。"""
    return {
        "model": product["model"],
        "name": product["name"],
        "price": product["price"],
        "stock": product["stock"],
        "in_stock": product["in_stock"],
        "stock_status": product["stock_status"],
        "warranty": product["warranty"],
    }


def make_handler_class(repo: ProductRepository) -> type[BaseHTTPRequestHandler]:
    """生成绑定指定 Repository 的请求处理器（方便单元测试注入隔离数据库）。"""

    class ProductAPIHandler(BaseHTTPRequestHandler):
        repository: ProductRepository = repo

        def log_message(self, format: str, *args: Any) -> None:
            sys.stdout.write(
                f"[{_now_iso()}] HTTP {self.address_string()} - {format % args}\n"
            )
            sys.stdout.flush()

        def _send_json(self, status_code: int, payload: dict[str, Any]) -> None:
            raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(status_code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def _reject_write_method(self) -> None:
            self._send_json(
                405,
                {
                    "status": "error",
                    "message": "Read-only API: only GET method is allowed",
                },
            )

        def do_POST(self) -> None:  # noqa: N802
            self._reject_write_method()

        def do_PUT(self) -> None:  # noqa: N802
            self._reject_write_method()

        def do_PATCH(self) -> None:  # noqa: N802
            self._reject_write_method()

        def do_DELETE(self) -> None:  # noqa: N802
            self._reject_write_method()

        def do_GET(self) -> None:  # noqa: N802
            parsed = urlsplit(self.path)
            path = parsed.path.rstrip("/") or "/"
            query_params = parse_qs(parsed.query, keep_blank_values=True)

            try:
                if path == "/health":
                    self._handle_health()
                    return

                if path == "/products":
                    self._handle_list_products()
                    return

                if path == "/products/search":
                    q_values = query_params.get("q", [""])
                    keyword = q_values[0] if q_values else ""
                    self._handle_search_products(keyword)
                    return

                if path.startswith("/products/"):
                    raw_model = path[len("/products/") :]
                    model = unquote(raw_model).strip()
                    self._handle_get_product(model)
                    return

                self._send_json(404, {"status": "error", "message": "Not Found"})
            except Exception as exc:
                # 仅记录错误类型，避免日志或响应中泄露数据库连接凭证
                sys.stderr.write(
                    f"[{_now_iso()}] [ERROR] 处理请求 {path} 失败: {type(exc).__name__}\n"
                )
                sys.stderr.flush()
                self._send_json(
                    500,
                    {"status": "error", "message": "internal server error"},
                )

        def _handle_health(self) -> None:
            try:
                info = self.repository.health_check()
            except Exception as exc:
                sys.stderr.write(
                    f"[{_now_iso()}] [ERROR] 数据库健康检查失败: {type(exc).__name__}\n"
                )
                sys.stderr.flush()
                self._send_json(
                    503,
                    {
                        "status": "error",
                        "service": SERVICE_NAME,
                        "message": "database unavailable",
                        "timestamp": _now_iso(),
                    },
                )
                return

            payload: dict[str, Any] = {
                "status": "ok",
                "service": SERVICE_NAME,
                "timestamp": _now_iso(),
            }
            payload.update(info)
            self._send_json(200, payload)

        def _handle_list_products(self) -> None:
            products = self.repository.list_all()
            items = [_to_overview_item(p) for p in products]
            self._send_json(
                200,
                {
                    "found": len(items) > 0,
                    "count": len(items),
                    "items": items,
                },
            )

        def _handle_search_products(self, keyword: str) -> None:
            cleaned = keyword.strip()
            if not cleaned:
                self._send_json(
                    200,
                    {
                        "found": False,
                        "query": "",
                        "count": 0,
                        "limit": MAX_SEARCH_LIMIT,
                        "items": [],
                        "message": "搜索关键词不能为空",
                    },
                )
                return

            items = self.repository.search(cleaned, limit=MAX_SEARCH_LIMIT)
            if not items:
                self._send_json(
                    200,
                    {
                        "found": False,
                        "query": cleaned,
                        "count": 0,
                        "limit": MAX_SEARCH_LIMIT,
                        "items": [],
                        "message": "未找到匹配商品，绝不提供猜测价格，请核对型号或联系人工客服。",
                    },
                )
                return

            self._send_json(
                200,
                {
                    "found": True,
                    "query": cleaned,
                    "count": len(items),
                    "limit": MAX_SEARCH_LIMIT,
                    "items": items,
                },
            )

        def _handle_get_product(self, model: str) -> None:
            if not model:
                self._send_json(
                    200,
                    {
                        "found": False,
                        "query_model": "",
                        "product": None,
                        "message": "商品型号不能为空",
                    },
                )
                return

            product = self.repository.get_by_model(model)
            if product is None:
                self._send_json(
                    200,
                    {
                        "found": False,
                        "query_model": model,
                        "product": None,
                        "message": "未查到该型号商品，请核对型号或联系人工客服确认。",
                    },
                )
                return

            self._send_json(
                200,
                {
                    "found": True,
                    "product": product,
                },
            )

    return ProductAPIHandler


def create_server(
    host: str = HOST,
    port: int = PORT,
    repository: ProductRepository | None = None,
) -> ThreadingHTTPServer:
    """创建商品只读 HTTP 服务实例。"""
    repo = repository or create_repository()
    handler_cls = make_handler_class(repo)
    return ThreadingHTTPServer((host, port), handler_cls)


def main() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    repo = create_repository()
    server = create_server(HOST, PORT, repo)
    sys.stdout.write(
        f"[{_now_iso()}] 极光数码商品精确查询服务（只读）已启动: http://{HOST}:{PORT}\n"
        f"[{_now_iso()}] 数据库后端: {repo.backend_name} | 健康检查: http://{HOST}:{PORT}/health\n"
    )
    sys.stdout.flush()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        sys.stdout.write("\n商品精确查询服务已停止。\n")
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
