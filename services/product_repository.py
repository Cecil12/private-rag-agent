#!/usr/bin/env python3
"""极光数码 AI 客服 — 商品数据访问封装层（Repository Pattern）

职责：
1. 统一解析 data/products.txt（供 seed_products.py 与一致性检查脚本复用）
2. 抽象 ProductRepository 接口，支持 MySQL（PyMySQL）与 SQLite 两种后端无缝切换
3. 强制所有查询使用参数化 SQL，并对 LIKE 通配符进行转义，严禁字符串拼接 SQL
"""

from __future__ import annotations

import os
import re
import sqlite3
from abc import ABC, abstractmethod
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterator
from urllib.parse import unquote, urlparse

from dotenv import load_dotenv

REPO_ROOT = Path(__file__).resolve().parent.parent
load_dotenv(REPO_ROOT / ".env")

DEFAULT_DB_URL = "sqlite:///db/shop.db"
DEFAULT_PRODUCTS_FILE = REPO_ROOT / "data" / "products.txt"

# ⚠️ 演示库存数据说明（非真实 ERP/WMS 库存）：
# 第一阶段用于演示与自动化测试：默认每款商品库存为 50，
# 单独将 JG-C140 设为 0，专门用于测试“缺货商品精确识别”场景。
DEMO_DEFAULT_STOCK = 50
DEMO_STOCK_OVERRIDES: dict[str, int] = {
    "JG-C140": 0,  # 演示数据：刻意设为 0，用于缺货测试
}

_PRICE_RE = re.compile(r"^(\d+)\s*元$")
_SAFE_DB_NAME_RE = re.compile(r"^[A-Za-z0-9_]+$")


@dataclass(frozen=True)
class ProductRecord:
    """结构化商品记录。"""

    model: str
    name: str
    price: int
    stock: int
    use_case: str
    warranty: str

    def to_dict(self) -> dict[str, Any]:
        in_stock = self.stock > 0
        return {
            "model": self.model,
            "name": self.name,
            "price": self.price,
            "stock": self.stock,
            "in_stock": in_stock,
            "stock_status": "有货" if in_stock else "暂时缺货",
            "use_case": self.use_case,
            "warranty": self.warranty,
        }


def escape_like_pattern(keyword: str) -> str:
    """转义 LIKE 特殊通配符（统一使用 '!' 作为 ESCAPE 字符，兼容 MySQL 与 SQLite）。"""
    return (
        keyword.replace("!", "!!")
        .replace("%", "!%")
        .replace("_", "!_")
    )


def parse_products_file(
    file_path: Path = DEFAULT_PRODUCTS_FILE,
    *,
    default_stock: int = DEMO_DEFAULT_STOCK,
    stock_overrides: dict[str, int] | None = None,
) -> list[ProductRecord]:
    """解析 data/products.txt 为强类型 ProductRecord 列表。

    格式约定：
      商品型号：...｜名称：...｜价格：...元｜适用场景：...｜质保：...
      条目之间使用 `---` 分隔。
    """
    overrides = DEMO_STOCK_OVERRIDES if stock_overrides is None else stock_overrides
    raw_text = file_path.read_text(encoding="utf-8")
    blocks = [block.strip() for block in raw_text.split("---") if block.strip()]

    records: list[ProductRecord] = []
    seen_models: set[str] = set()

    for idx, block in enumerate(blocks, start=1):
        # 兼容单条内偶发换行，按全角竖线切分 5 个字段
        single_line = " ".join(line.strip() for line in block.splitlines() if line.strip())
        parts = [part.strip() for part in single_line.split("｜")]
        if len(parts) != 5:
            raise ValueError(f"第 {idx} 条商品字段数不是 5 个: {single_line[:80]}")

        fields: dict[str, str] = {}
        for part in parts:
            if "：" not in part:
                raise ValueError(f"第 {idx} 条商品字段缺少中文冒号分隔符: {part}")
            key, value = part.split("：", 1)
            fields[key.strip()] = value.strip()

        required_keys = ("商品型号", "名称", "价格", "适用场景", "质保")
        missing = [k for k in required_keys if not fields.get(k)]
        if missing:
            raise ValueError(f"第 {idx} 条商品缺少必填字段 {missing}: {single_line[:80]}")

        model = fields["商品型号"].upper()
        if model in seen_models:
            raise ValueError(f"发现重复商品型号: {model}")
        seen_models.add(model)

        price_match = _PRICE_RE.match(fields["价格"])
        if not price_match:
            raise ValueError(f"第 {idx} 条商品 ({model}) 价格格式异常: {fields['价格']}")
        price = int(price_match.group(1))

        # 使用演示库存数据（可在 overrides 中按型号覆盖，例如 JG-C140=0）
        stock = int(overrides.get(model, default_stock))

        records.append(
            ProductRecord(
                model=model,
                name=fields["名称"],
                price=price,
                stock=stock,
                use_case=fields["适用场景"],
                warranty=fields["质保"],
            )
        )

    return records


def _row_to_product_dict(row: dict[str, Any]) -> dict[str, Any]:
    stock = int(row["stock"])
    in_stock = stock > 0
    return {
        "model": str(row["model"]),
        "name": str(row["name"]),
        "price": int(row["price"]),
        "stock": stock,
        "in_stock": in_stock,
        "stock_status": "有货" if in_stock else "暂时缺货",
        "use_case": str(row["use_case"]),
        "warranty": str(row["warranty"]),
    }


class ProductRepository(ABC):
    """商品数据访问抽象基类：屏蔽底层 SQLite / MySQL 差异。"""

    backend_name: str = "unknown"

    @abstractmethod
    def init_schema(self) -> None:
        """初始化数据库与 products 表结构。"""

    @abstractmethod
    def sync_products(self, products: list[ProductRecord]) -> int:
        """幂等同步商品表（插入/更新，并清理已下架的旧型号）。"""

    @abstractmethod
    def get_by_model(self, model: str) -> dict[str, Any] | None:
        """按型号精确查询（不区分大小写），查不到返回 None。"""

    @abstractmethod
    def search(self, keyword: str, limit: int = 5) -> list[dict[str, Any]]:
        """按名称与适用场景参数化模糊匹配，最多返回 limit 条。"""

    @abstractmethod
    def list_all(self) -> list[dict[str, Any]]:
        """返回全部商品列表（按型号排序）。"""

    @abstractmethod
    def health_check(self) -> dict[str, Any]:
        """校验数据库连通性并返回基础统计信息。"""


class SQLiteProductRepository(ProductRepository):
    """SQLite 实现（默认用于轻量本地运行与隔离单元测试）。"""

    backend_name = "sqlite"

    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(self.db_path), timeout=10.0)
        conn.row_factory = sqlite3.Row
        try:
            yield conn
        finally:
            conn.close()

    def init_schema(self) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS products (
                    model TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    price INTEGER NOT NULL,
                    stock INTEGER NOT NULL,
                    use_case TEXT NOT NULL,
                    warranty TEXT NOT NULL
                )
                """
            )
            conn.commit()

    def sync_products(self, products: list[ProductRecord]) -> int:
        self.init_schema()
        with self._connect() as conn:
            conn.executemany(
                """
                INSERT INTO products (model, name, price, stock, use_case, warranty)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(model) DO UPDATE SET
                    name = excluded.name,
                    price = excluded.price,
                    stock = excluded.stock,
                    use_case = excluded.use_case,
                    warranty = excluded.warranty
                """,
                [
                    (p.model, p.name, p.price, p.stock, p.use_case, p.warranty)
                    for p in products
                ],
            )
            current_models = {p.model for p in products}
            existing_rows = conn.execute("SELECT model FROM products").fetchall()
            stale_models = [r["model"] for r in existing_rows if r["model"] not in current_models]
            if stale_models:
                conn.executemany(
                    "DELETE FROM products WHERE model = ?",
                    [(m,) for m in stale_models],
                )
            conn.commit()
        return len(products)

    def get_by_model(self, model: str) -> dict[str, Any] | None:
        cleaned = model.strip()
        if not cleaned:
            return None
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT model, name, price, stock, use_case, warranty
                FROM products
                WHERE UPPER(model) = UPPER(?)
                LIMIT 1
                """,
                (cleaned,),
            ).fetchone()
        return _row_to_product_dict(dict(row)) if row else None

    def search(self, keyword: str, limit: int = 5) -> list[dict[str, Any]]:
        cleaned = keyword.strip()
        if not cleaned:
            return []
        safe_limit = max(1, min(int(limit), 5))
        pattern = f"%{escape_like_pattern(cleaned)}%"
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT model, name, price, stock, use_case, warranty
                FROM products
                WHERE name LIKE ? ESCAPE '!' OR use_case LIKE ? ESCAPE '!'
                ORDER BY model ASC
                LIMIT ?
                """,
                (pattern, pattern, safe_limit),
            ).fetchall()
        return [_row_to_product_dict(dict(r)) for r in rows]

    def list_all(self) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT model, name, price, stock, use_case, warranty
                FROM products
                ORDER BY model ASC
                """
            ).fetchall()
        return [_row_to_product_dict(dict(r)) for r in rows]

    def health_check(self) -> dict[str, Any]:
        with self._connect() as conn:
            row = conn.execute("SELECT COUNT(*) AS cnt FROM products").fetchone()
        return {
            "db_backend": self.backend_name,
            "product_count": int(row["cnt"]) if row else 0,
        }


class MySQLProductRepository(ProductRepository):
    """MySQL 实现（基于 PyMySQL，全参数化查询）。"""

    backend_name = "mysql"

    def __init__(
        self,
        *,
        host: str,
        port: int,
        user: str,
        password: str,
        database: str,
    ) -> None:
        if not _SAFE_DB_NAME_RE.match(database):
            raise ValueError(f"非法 MySQL 数据库名（仅允许字母、数字、下划线）: {database}")
        self.host = host
        self.port = port
        self.user = user
        self.password = password
        self.database = database

    @staticmethod
    def _import_pymysql():
        try:
            import pymysql
            import pymysql.cursors
        except ImportError as exc:
            raise RuntimeError(
                "未安装 PyMySQL，请先执行: pip install -r requirements.txt"
            ) from exc
        return pymysql

    @contextmanager
    def _connect(self, *, use_database: bool = True) -> Iterator[Any]:
        pymysql = self._import_pymysql()
        kwargs: dict[str, Any] = {
            "host": self.host,
            "port": self.port,
            "user": self.user,
            "password": self.password,
            "charset": "utf8mb4",
            "connect_timeout": 5,
            "read_timeout": 10,
            "write_timeout": 10,
            "cursorclass": pymysql.cursors.DictCursor,
            "autocommit": False,
        }
        if use_database:
            kwargs["database"] = self.database
        conn = pymysql.connect(**kwargs)
        try:
            yield conn
        finally:
            conn.close()

    def init_schema(self) -> None:
        # 1. 自动创建数据库（库名已通过正则白名单校验）
        with self._connect(use_database=False) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    f"CREATE DATABASE IF NOT EXISTS `{self.database}` "
                    "DEFAULT CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci"
                )
            conn.commit()

        # 2. 创建商品表 products
        with self._connect(use_database=True) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    CREATE TABLE IF NOT EXISTS products (
                        model VARCHAR(64) PRIMARY KEY,
                        name VARCHAR(255) NOT NULL,
                        price INT NOT NULL,
                        stock INT NOT NULL,
                        use_case TEXT NOT NULL,
                        warranty VARCHAR(128) NOT NULL
                    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
                    """
                )
            conn.commit()

    def sync_products(self, products: list[ProductRecord]) -> int:
        self.init_schema()
        with self._connect(use_database=True) as conn:
            with conn.cursor() as cur:
                cur.executemany(
                    """
                    INSERT INTO products (model, name, price, stock, use_case, warranty)
                    VALUES (%s, %s, %s, %s, %s, %s)
                    ON DUPLICATE KEY UPDATE
                        name = VALUES(name),
                        price = VALUES(price),
                        stock = VALUES(stock),
                        use_case = VALUES(use_case),
                        warranty = VALUES(warranty)
                    """,
                    [
                        (p.model, p.name, p.price, p.stock, p.use_case, p.warranty)
                        for p in products
                    ],
                )
                current_models = {p.model for p in products}
                cur.execute("SELECT model FROM products")
                existing_rows = cur.fetchall()
                stale_models = [
                    r["model"] for r in existing_rows if r["model"] not in current_models
                ]
                if stale_models:
                    cur.executemany(
                        "DELETE FROM products WHERE model = %s",
                        [(m,) for m in stale_models],
                    )
            conn.commit()
        return len(products)

    def get_by_model(self, model: str) -> dict[str, Any] | None:
        cleaned = model.strip()
        if not cleaned:
            return None
        with self._connect(use_database=True) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT model, name, price, stock, use_case, warranty
                    FROM products
                    WHERE UPPER(model) = UPPER(%s)
                    LIMIT 1
                    """,
                    (cleaned,),
                )
                row = cur.fetchone()
        return _row_to_product_dict(row) if row else None

    def search(self, keyword: str, limit: int = 5) -> list[dict[str, Any]]:
        cleaned = keyword.strip()
        if not cleaned:
            return []
        safe_limit = max(1, min(int(limit), 5))
        pattern = f"%{escape_like_pattern(cleaned)}%"
        with self._connect(use_database=True) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT model, name, price, stock, use_case, warranty
                    FROM products
                    WHERE name LIKE %s ESCAPE '!' OR use_case LIKE %s ESCAPE '!'
                    ORDER BY model ASC
                    LIMIT %s
                    """,
                    (pattern, pattern, safe_limit),
                )
                rows = cur.fetchall()
        return [_row_to_product_dict(r) for r in rows]

    def list_all(self) -> list[dict[str, Any]]:
        with self._connect(use_database=True) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT model, name, price, stock, use_case, warranty
                    FROM products
                    ORDER BY model ASC
                    """
                )
                rows = cur.fetchall()
        return [_row_to_product_dict(r) for r in rows]

    def health_check(self) -> dict[str, Any]:
        with self._connect(use_database=True) as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT COUNT(*) AS cnt FROM products")
                row = cur.fetchone()
        return {
            "db_backend": self.backend_name,
            "database": self.database,
            "product_count": int(row["cnt"]) if row else 0,
        }


def create_repository(db_url: str | None = None) -> ProductRepository:
    """根据连接串创建对应的 Repository 实例。

    支持格式：
    - mysql://user:pass@host:3306/dbname
    - mysql+pymysql://user:pass@host:3306/dbname
    - sqlite:///db/shop.db（相对路径基于仓库根目录解析）
    - sqlite:////abs/path/shop.db 或 sqlite:///C:/path/shop.db（绝对路径）
    """
    raw_url = (db_url or os.environ.get("PRODUCT_DB_URL") or DEFAULT_DB_URL).strip()

    if raw_url.startswith("sqlite:///"):
        raw_path = raw_url[len("sqlite:///") :]
        path_obj = Path(raw_path)
        if not path_obj.is_absolute():
            path_obj = REPO_ROOT / path_obj
        return SQLiteProductRepository(path_obj)

    if raw_url.startswith("mysql://") or raw_url.startswith("mysql+pymysql://"):
        normalized = raw_url.replace("mysql+pymysql://", "mysql://", 1)
        parsed = urlparse(normalized)
        database = parsed.path.lstrip("/")
        if not database:
            raise ValueError("MySQL 连接串缺少数据库名，例如 mysql+pymysql://root:pwd@127.0.0.1:3306/jiguang_shop")
        return MySQLProductRepository(
            host=parsed.hostname or "127.0.0.1",
            port=parsed.port or 3306,
            user=unquote(parsed.username or "root"),
            password=unquote(parsed.password or ""),
            database=database,
        )

    raise ValueError(f"不支持的 PRODUCT_DB_URL 协议，请使用 mysql+pymysql:// 或 sqlite:///: {raw_url.split('://', 1)[0]}")
