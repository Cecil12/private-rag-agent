#!/usr/bin/env python3
"""极光数码 AI 客服 — 数据库与 data/products.txt 一致性检查脚本

功能：
- 对比数据库 products 表与 data/products.txt 中的全部商品及价格（并核对型号缺漏、名称与质保）
- 发现任何价格不一致、缺漏或多余记录时输出明细并以非零退出码（exit 1）报错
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
    ProductRepository,
    create_repository,
    parse_products_file,
)


def check_consistency(
    *,
    source_file: Path = DEFAULT_PRODUCTS_FILE,
    repository: ProductRepository | None = None,
    db_url: str | None = None,
) -> tuple[bool, list[str], dict[str, int]]:
    """对比文本与数据库中的商品价格及关键字段。

    返回:
        (is_consistent, errors, stats)
    """
    expected_records = parse_products_file(source_file)
    expected_map = {r.model: r for r in expected_records}

    repo = repository or create_repository(db_url)
    actual_rows = repo.list_all()
    actual_map = {str(r["model"]).upper(): r for r in actual_rows}

    errors: list[str] = []

    missing_in_db = sorted(set(expected_map) - set(actual_map))
    for model in missing_in_db:
        errors.append(f"[缺失型号] {model} 存在于 products.txt，但数据库中未找到")

    extra_in_db = sorted(set(actual_map) - set(expected_map))
    for model in extra_in_db:
        errors.append(f"[多余型号] {model} 存在于数据库，但 products.txt 中不存在")

    for model in sorted(set(expected_map) & set(actual_map)):
        exp = expected_map[model]
        act = actual_map[model]
        if int(act["price"]) != exp.price:
            errors.append(
                f"[价格不一致] {model}: products.txt={exp.price}元 vs db={act['price']}元"
            )
        if str(act["name"]) != exp.name:
            errors.append(
                f"[名称不一致] {model}: products.txt={exp.name} vs db={act['name']}"
            )
        if str(act["warranty"]) != exp.warranty:
            errors.append(
                f"[质保不一致] {model}: products.txt={exp.warranty} vs db={act['warranty']}"
            )

    stats = {
        "txt_count": len(expected_map),
        "db_count": len(actual_map),
        "error_count": len(errors),
    }
    return len(errors) == 0, errors, stats


def main() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    parser = argparse.ArgumentParser(description="检查数据库与 data/products.txt 的价格一致性")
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
        help="覆盖 .env 中的 PRODUCT_DB_URL",
    )
    args = parser.parse_args()

    repo = create_repository(args.db_url)
    ok, errors, stats = check_consistency(source_file=args.source, repository=repo)

    print(
        f"[CONSISTENCY] 后端={repo.backend_name} | "
        f"products.txt={stats['txt_count']} 条 | db={stats['db_count']} 条"
    )
    if ok:
        print("[CONSISTENCY] OK: 数据库与 data/products.txt 全部商品及价格完全一致。")
        sys.exit(0)

    print(f"[CONSISTENCY] FAIL: 发现 {len(errors)} 处不一致：")
    for err in errors:
        print(f"  - {err}")
    sys.exit(1)


if __name__ == "__main__":
    main()
