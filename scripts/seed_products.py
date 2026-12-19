#!/usr/bin/env python3
"""极光数码 AI 客服 — 商品数据库初始化与导入脚本

功能：
- 从 data/products.txt 解析全部商品（型号、名称、价格、适用场景、质保）
- 自动建库/建表 products，并幂等同步数据到 .env 中 PRODUCT_DB_URL 指定的数据库（MySQL 或 SQLite）

⚠️ 演示数据说明：
  本脚本写入的库存（stock）字段为演示/测试模拟数据，并非真实 ERP/仓库库存：
  - 默认库存：50
  - 特殊测试型号 JG-C140：库存设为 0（专门用于验证缺货商品精确拦截）
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from services.product_repository import (  # noqa: E402
    DEFAULT_PRODUCTS_FILE,
    DEMO_DEFAULT_STOCK,
    DEMO_STOCK_OVERRIDES,
    create_repository,
    parse_products_file,
)


def seed_products(
    *,
    source_file: Path = DEFAULT_PRODUCTS_FILE,
    db_url: str | None = None,
) -> dict[str, object]:
    """解析商品文件并幂等导入数据库，返回导入统计摘要。"""
    # ⚠️ 库存为演示数据：默认 50，JG-C140 为 0（用于缺货测试）
    records = parse_products_file(
        source_file,
        default_stock=DEMO_DEFAULT_STOCK,
        stock_overrides=DEMO_STOCK_OVERRIDES,
    )
    repo = create_repository(db_url)
    count = repo.sync_products(records)
    out_of_stock = [r.model for r in records if r.stock == 0]
    return {
        "backend": repo.backend_name,
        "source_file": str(source_file),
        "imported_count": count,
        "demo_default_stock": DEMO_DEFAULT_STOCK,
        "out_of_stock_models": out_of_stock,
    }


def main() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    parser = argparse.ArgumentParser(description="从 data/products.txt 解析并导入商品到数据库")
    parser.add_argument(
        "--source",
        type=Path,
        default=DEFAULT_PRODUCTS_FILE,
        help="商品文本路径（默认 data/products.txt）",
    )
    parser.add_argument(
        "--db-url",
        type=str,
        default=None,
        help="覆盖 .env 中的 PRODUCT_DB_URL（支持 mysql+pymysql:// 或 sqlite:///）",
    )
    args = parser.parse_args()

    summary = seed_products(source_file=args.source, db_url=args.db_url)
    print(f"[SEED] 数据库后端: {summary['backend']}")
    print(f"[SEED] 来源文件  : {summary['source_file']}")
    print(f"[SEED] 成功同步  : {summary['imported_count']} 条商品")
    print(
        f"[SEED] 演示库存  : 默认 {summary['demo_default_stock']}，缺货测试型号={summary['out_of_stock_models']}"
    )


if __name__ == "__main__":
    main()
