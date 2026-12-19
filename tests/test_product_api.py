#!/usr/bin/env python3
"""极光数码 AI 客服 — 商品精确查询服务单元测试（pytest）

覆盖范围：
1. 精确型号查询（含大小写归一化、新增 SKU）
2. 相近型号不混淆（JG-C30/C65/C100/C140、JG-H01/H02、JG-K01/K02）
3. 缺货测试（JG-C140 演示库存为 0）
4. 不存在的型号（返回 found=false，绝不猜价）
5. SQL 注入与通配符注入防护（路径参数与搜索参数均不可注入且表数据完好）
6. 关键词搜索上限 5 条、概览接口、健康检查、只读 405 拦截
7. 一致性检查脚本（一致通过 + 价格被篡改时报错）
8. 若 .env 配置了 MySQL，同步验证真实 MySQL 后端查询与一致性
"""

from __future__ import annotations

import os
import sqlite3
import sys
import threading
from pathlib import Path
from typing import Iterator
from urllib.parse import quote

import httpx
import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from scripts.check_products_consistency import check_consistency  # noqa: E402
from scripts.seed_products import seed_products  # noqa: E402
from services.product_api import create_server  # noqa: E402
from services.product_repository import (  # noqa: E402
    DEFAULT_PRODUCTS_FILE,
    SQLiteProductRepository,
    create_repository,
    parse_products_file,
)


@pytest.fixture(scope="module")
def expected_total_count() -> int:
    return len(parse_products_file(DEFAULT_PRODUCTS_FILE))


@pytest.fixture(scope="module")
def seeded_sqlite_repo(tmp_path_factory: pytest.TempPathFactory) -> SQLiteProductRepository:
    """模块级隔离的临时 SQLite 数据库，不污染正式库且显著加速测试。"""
    db_file = tmp_path_factory.mktemp("shop_db") / "test_shop.db"
    db_url = f"sqlite:///{db_file.as_posix()}"
    seed_products(source_file=DEFAULT_PRODUCTS_FILE, db_url=db_url)
    return SQLiteProductRepository(db_file)


@pytest.fixture(scope="module")
def api_client(seeded_sqlite_repo: SQLiteProductRepository) -> Iterator[httpx.Client]:
    """启动绑定临时数据库的真实 HTTP 服务（随机端口）。"""
    server = create_server("127.0.0.1", 0, seeded_sqlite_repo)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with httpx.Client(
            base_url=f"http://127.0.0.1:{port}",
            timeout=5.0,
            trust_env=False,
        ) as client:
            yield client
    finally:
        server.shutdown()
        server.server_close()


def test_health_and_overview(api_client: httpx.Client, expected_total_count: int) -> None:
    r_health = api_client.get("/health")
    assert r_health.status_code == 200
    health_data = r_health.json()
    assert health_data["status"] == "ok"
    assert health_data["product_count"] == expected_total_count

    r_list = api_client.get("/products")
    assert r_list.status_code == 200
    list_data = r_list.json()
    assert list_data["found"] is True
    assert list_data["count"] == expected_total_count
    assert len(list_data["items"]) == expected_total_count


def test_exact_model_query_and_case_insensitive(api_client: httpx.Client) -> None:
    resp = api_client.get("/products/JG-C65")
    assert resp.status_code == 200
    data = resp.json()
    assert data["found"] is True
    p = data["product"]
    assert p["model"] == "JG-C65"
    assert p["price"] == 89
    assert p["stock"] == 50
    assert p["in_stock"] is True
    assert p["stock_status"] == "有货"
    assert "18个月" in p["warranty"]

    # 小写型号同样精确命中
    resp_lower = api_client.get("/products/jg-c65")
    assert resp_lower.status_code == 200
    assert resp_lower.json()["found"] is True
    assert resp_lower.json()["product"]["model"] == "JG-C65"

    # 新增扩充商品也能精确查到
    resp_new = api_client.get("/products/JG-C201")
    assert resp_new.status_code == 200
    assert resp_new.json()["found"] is True
    assert resp_new.json()["product"]["price"] == 25


def test_similar_models_no_confusion(api_client: httpx.Client) -> None:
    expected_prices = {
        "JG-C30": 39,
        "JG-C65": 89,
        "JG-C100": 169,
        "JG-C140": 239,
        "JG-H01": 69,
        "JG-H02": 139,
        "JG-K01": 39,
        "JG-K02": 129,
    }
    for model, expected_price in expected_prices.items():
        resp = api_client.get(f"/products/{model}")
        assert resp.status_code == 200
        body = resp.json()
        assert body["found"] is True
        assert body["product"]["model"] == model
        assert body["product"]["price"] == expected_price


def test_out_of_stock_model_jg_c140(api_client: httpx.Client) -> None:
    resp = api_client.get("/products/JG-C140")
    assert resp.status_code == 200
    body = resp.json()
    assert body["found"] is True
    product = body["product"]
    assert product["model"] == "JG-C140"
    assert product["price"] == 239
    assert product["stock"] == 0
    assert product["in_stock"] is False
    assert product["stock_status"] == "暂时缺货"


@pytest.mark.parametrize("missing_model", ["JG-C999", "JG-UNKNOWN", "IPHONE-99", "JG-C65000"])
def test_nonexistent_model_returns_found_false_without_guessed_price(
    api_client: httpx.Client,
    missing_model: str,
) -> None:
    resp = api_client.get(f"/products/{missing_model}")
    assert resp.status_code == 200
    body = resp.json()
    assert body["found"] is False
    assert body["product"] is None
    assert "price" not in body
    assert "元" not in body.get("message", "")


@pytest.mark.parametrize(
    "payload",
    [
        "' OR '1'='1",
        "JG-C65' OR '1'='1' --",
        "JG-C65'; DROP TABLE products; --",
        "' UNION SELECT model,name,price,stock,use_case,warranty FROM products --",
        "%%%",
        "____",
    ],
)
def test_sql_injection_strings_blocked_and_table_intact(
    api_client: httpx.Client,
    expected_total_count: int,
    payload: str,
) -> None:
    # 1. 精确型号接口注入测试
    r_model = api_client.get(f"/products/{quote(payload, safe='')}")
    assert r_model.status_code == 200
    d_model = r_model.json()
    assert d_model["found"] is False
    assert d_model["product"] is None

    # 2. 搜索接口注入与通配符转义测试
    r_search = api_client.get("/products/search", params={"q": payload})
    assert r_search.status_code == 200
    d_search = r_search.json()
    assert d_search["found"] is False
    assert d_search["items"] == []

    # 3. 验证注入后原表完好无损
    r_health = api_client.get("/health")
    assert r_health.json()["product_count"] == expected_total_count
    r_check = api_client.get("/products/JG-C65")
    assert r_check.json()["found"] is True
    assert r_check.json()["product"]["price"] == 89


def test_like_percent_wildcard_is_escaped(api_client: httpx.Client) -> None:
    """单字符 '%' 只能匹配文案中真实带百分号的商品，不能当成全表通配符。"""
    resp = api_client.get("/products/search", params={"q": "%"})
    assert resp.status_code == 200
    data = resp.json()
    for item in data["items"]:
        assert "%" in item["name"] or "%" in item["use_case"]


def test_search_matches_name_and_use_case_with_limit_5(api_client: httpx.Client) -> None:
    # 宽泛词命中超过 5 条时严格截断为 5 条
    r_broad = api_client.get("/products/search", params={"q": "氮化镓"})
    assert r_broad.status_code == 200
    d_broad = r_broad.json()
    assert d_broad["found"] is True
    assert d_broad["limit"] == 5
    assert len(d_broad["items"]) == 5

    # 按 use_case 匹配（如 "MacBook Pro"）
    r_scene = api_client.get("/products/search", params={"q": "MacBook Pro"})
    assert r_scene.status_code == 200
    d_scene = r_scene.json()
    assert d_scene["found"] is True
    assert 1 <= len(d_scene["items"]) <= 5
    assert any(item["model"] == "JG-C100" for item in d_scene["items"])

    # 空关键词安全返回 found=false
    r_empty = api_client.get("/products/search", params={"q": "   "})
    assert r_empty.status_code == 200
    assert r_empty.json()["found"] is False


def test_read_only_methods_rejected(api_client: httpx.Client) -> None:
    for method in ("POST", "PUT", "PATCH", "DELETE"):
        resp = api_client.request(method, "/products/JG-C65")
        assert resp.status_code == 405


def test_consistency_check_passes_and_detects_price_drift(tmp_path: Path) -> None:
    db_file = tmp_path / "consistency_shop.db"
    seed_products(source_file=DEFAULT_PRODUCTS_FILE, db_url=f"sqlite:///{db_file.as_posix()}")
    isolated_repo = SQLiteProductRepository(db_file)

    ok, errors, stats = check_consistency(
        source_file=DEFAULT_PRODUCTS_FILE,
        repository=isolated_repo,
    )
    assert ok is True
    assert errors == []
    assert stats["txt_count"] == stats["db_count"]

    # 人为篡改数据库中 JG-C65 的价格，验证一致性脚本能够捕获报错
    conn = sqlite3.connect(str(isolated_repo.db_path))
    try:
        conn.execute("UPDATE products SET price = ? WHERE model = ?", (999, "JG-C65"))
        conn.commit()
    finally:
        conn.close()

    ok_after, errors_after, _ = check_consistency(
        source_file=DEFAULT_PRODUCTS_FILE,
        repository=isolated_repo,
    )
    assert ok_after is False
    assert any("JG-C65" in err and "价格不一致" in err for err in errors_after)


def test_live_mysql_backend_when_configured(expected_total_count: int) -> None:
    """若当前环境 .env 已配置 MySQL，直接验收真实 MySQL 后端与一致性。"""
    db_url = os.environ.get("PRODUCT_DB_URL", "")
    if not (db_url.startswith("mysql://") or db_url.startswith("mysql+pymysql://")):
        pytest.skip("当前环境未配置 MySQL PRODUCT_DB_URL，跳过真实 MySQL 联调测试")

    repo = create_repository(db_url)
    health = repo.health_check()
    assert health["db_backend"] == "mysql"
    assert health["product_count"] == expected_total_count

    c65 = repo.get_by_model("JG-C65")
    c100 = repo.get_by_model("JG-C100")
    c140 = repo.get_by_model("JG-C140")
    assert c65 is not None and c65["price"] == 89 and c65["in_stock"] is True
    assert c100 is not None and c100["price"] == 169 and c100["in_stock"] is True
    assert c140 is not None and c140["price"] == 239 and c140["stock"] == 0 and c140["in_stock"] is False
    assert repo.get_by_model("' OR '1'='1") is None

    ok, errors, _ = check_consistency(source_file=DEFAULT_PRODUCTS_FILE, repository=repo)
    assert ok is True, f"MySQL 数据与 products.txt 不一致: {errors}"
