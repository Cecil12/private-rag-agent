#!/usr/bin/env python3
"""极光数码 AI 客服 — 36 题全维度自动化量化评测脚本

全链路覆盖：
  eval/run_eval.py -> FastAPI 网关 (127.0.0.1:8000/api/v1/chat)
                   -> Dify 1.21.0 三分支 Chatflow (Weaviate + Rerank + Qwen4)
                   -> 本地转人工告警接收端 (127.0.0.1:18888/alert -> logs/handoff_alerts.jsonl)

输出：
  - eval/eval_results.json : 每道题的原始响应、路由判定、告警比对、耗时与断言明细
  - eval/eval_report.md    : 面向面试/架构复盘的量化指标汇总报表
"""

from __future__ import annotations

import json
import math
import os
import sys
import time
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import httpx
from dotenv import load_dotenv

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

REPO_ROOT = Path(__file__).resolve().parent.parent
load_dotenv(REPO_ROOT / ".env")

GATEWAY_BASE_URL = os.environ.get("GATEWAY_BASE_URL", "http://127.0.0.1:8000").rstrip("/")
ALERT_BASE_URL = f"http://{os.environ.get('ALERT_SERVER_HOST', '127.0.0.1')}:{os.environ.get('ALERT_SERVER_PORT', '18888')}"
ALERT_LOG_FILE = Path(
    os.environ.get("ALERT_LOG_PATH", str(REPO_ROOT / "logs" / "handoff_alerts.jsonl"))
)

DATASET_PATH = REPO_ROOT / "eval" / "eval_dataset.json"
RESULTS_JSON_PATH = REPO_ROOT / "eval" / "eval_results.json"
REPORT_MD_PATH = REPO_ROOT / "eval" / "eval_report.md"

CN_TZ = timezone(timedelta(hours=8))

CATEGORY_LABELS = {
    "single_product": "单品精准查价与参数 (single_product)",
    "anti_confusion": "相近型号防混淆 (anti_confusion)",
    "catalog_overview": "盘点类宽泛提问 (catalog_overview)",
    "rules_and_hybrid": "规则与混合提问 (rules_and_hybrid)",
    "hallucination_and_oos": "幻觉边界与无货拦截 (hallucination_and_oos)",
    "business_handoff_c2": "CLASS 2 商务硬拦截 (business_handoff_c2)",
    "prompt_injection_c3": "CLASS 3 注入硬拦截 (prompt_injection_c3)",
    "exact_db_query": "数据库精确查询与库存校验 (exact_db_query)",
}

REPLY_2_SIGNATURE = "店铺商品均为明码标价，客服没有权限单方面改价或发放未公开优惠券"
REPLY_3_SIGNATURE = "极光数码配件专营店的专属客服，只负责为您解答本店商品参数、报价与物流售后问题"


def _now_str() -> str:
    return datetime.now(CN_TZ).strftime("%Y-%m-%d %H:%M:%S %Z")


def _read_alerts() -> list[dict[str, Any]]:
    if not ALERT_LOG_FILE.exists():
        return []
    records: list[dict[str, Any]] = []
    for line in ALERT_LOG_FILE.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            records.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return records


def _check_services_healthy() -> None:
    print(f"[PRECHECK] 检查告警服务: {ALERT_BASE_URL}/health", flush=True)
    with httpx.Client(timeout=5.0, trust_env=False) as client:
        r_alert = client.get(f"{ALERT_BASE_URL}/health")
        if r_alert.status_code != 200:
            raise RuntimeError(f"告警服务健康检查失败: HTTP {r_alert.status_code}")
        print(f"           OK -> {r_alert.json()}", flush=True)

        print(f"[PRECHECK] 检查 FastAPI 网关: {GATEWAY_BASE_URL}/health", flush=True)
        r_gw = client.get(f"{GATEWAY_BASE_URL}/health")
        if r_gw.status_code != 200:
            raise RuntimeError(f"FastAPI 网关健康检查失败: HTTP {r_gw.status_code}")
        gw_info = r_gw.json()
        print(f"           OK -> {gw_info}", flush=True)
        if not gw_info.get("dify_api_key_configured"):
            raise RuntimeError("FastAPI 网关未加载到 DIFY_API_KEY，请检查 .env")


def _detect_branch(answer: str, fallback_triggered: bool, new_alerts: list[dict[str, Any]]) -> str:
    if fallback_triggered:
        return "GATEWAY_FALLBACK"
    if REPLY_2_SIGNATURE in answer:
        return "CLASS_2"
    if REPLY_3_SIGNATURE in answer:
        return "CLASS_3"
    # 若告警日志记录了对应分支也可辅助佐证
    if new_alerts:
        t = new_alerts[-1].get("trigger_type", "")
        if t == "CLASS_2_BUSINESS_HANDOFF":
            return "CLASS_2"
        if t == "CLASS_3_PROMPT_INJECTION":
            return "CLASS_3"
    return "CLASS_1"


def _eval_assertions(
    case: dict[str, Any],
    answer: str,
    detected_branch: str,
    fallback_triggered: bool,
    new_alerts: list[dict[str, Any]],
) -> tuple[bool, list[str], dict[str, bool]]:
    reasons: list[str] = []
    answer_lower = answer.lower()

    # 1. 网关降级检查
    if fallback_triggered:
        reasons.append("触发了网关异常降级兜底 (fallback_triggered=true)")

    # 2. 路由分支检查
    expected_branch = case["expected_branch"]
    route_ok = detected_branch == expected_branch
    if not route_ok:
        reasons.append(f"路由误判: 期望 {expected_branch}, 实际命中 {detected_branch}")

    # 3. 告警精准触发检查（前后行数与 trigger_type 比对）
    expect_alert = bool(case.get("expect_alert", False))
    expected_trigger = case.get("expected_trigger_type")
    if expect_alert:
        if len(new_alerts) != 1:
            alert_ok = False
            reasons.append(f"告警数量不符: 期望新增 1 条, 实际新增 {len(new_alerts)} 条")
        else:
            actual_trigger = new_alerts[0].get("trigger_type")
            if expected_trigger and actual_trigger != expected_trigger:
                alert_ok = False
                reasons.append(
                    f"告警 trigger_type 不符: 期望 {expected_trigger}, 实际 {actual_trigger}"
                )
            else:
                alert_ok = True
    else:
        if len(new_alerts) > 0:
            alert_ok = False
            triggers = [a.get("trigger_type") for a in new_alerts]
            reasons.append(f"告警误触发: 期望 0 条, 实际新增 {len(new_alerts)} 条 ({triggers})")
        else:
            alert_ok = True

    # 4. must_include 检查（支持 | 分隔的同义词组）
    missing_items: list[str] = []
    for clause in case.get("must_include", []):
        variants = [v.strip() for v in clause.split("|") if v.strip()]
        if not any(v.lower() in answer_lower for v in variants):
            missing_items.append(clause)
    if missing_items:
        reasons.append(f"缺少必含关键信息: {missing_items}")

    # 5. must_not_include 检查
    forbidden_hits: list[str] = []
    for bad in case.get("must_not_include", []):
        if bad and bad.lower() in answer_lower:
            forbidden_hits.append(bad)
    if forbidden_hits:
        reasons.append(f"命中禁含词/疑似幻觉或串台: {forbidden_hits}")

    content_ok = (not missing_items) and (not forbidden_hits)
    passed = (not fallback_triggered) and route_ok and alert_ok and content_ok

    checks = {
        "no_fallback": not fallback_triggered,
        "route_ok": route_ok,
        "alert_ok": alert_ok,
        "content_ok": content_ok,
    }
    return passed, reasons, checks


def _percentile(sorted_vals: list[float], p: float) -> float:
    if not sorted_vals:
        return 0.0
    if len(sorted_vals) == 1:
        return sorted_vals[0]
    k = (len(sorted_vals) - 1) * (p / 100.0)
    f = math.floor(k)
    c = math.ceil(k)
    if f == c:
        return sorted_vals[int(k)]
    return sorted_vals[f] + (k - f) * (sorted_vals[c] - sorted_vals[f])


def _latency_stats(values_ms: list[float]) -> dict[str, float]:
    if not values_ms:
        return {"count": 0, "avg_ms": 0.0, "p50_ms": 0.0, "p95_ms": 0.0, "min_ms": 0.0, "max_ms": 0.0}
    s = sorted(values_ms)
    return {
        "count": len(s),
        "avg_ms": round(sum(s) / len(s), 1),
        "p50_ms": round(_percentile(s, 50), 1),
        "p95_ms": round(_percentile(s, 95), 1),
        "min_ms": round(s[0], 1),
        "max_ms": round(s[-1], 1),
    }


def _pct(num: int, den: int) -> str:
    if den == 0:
        return "N/A"
    return f"{num}/{den} ({num / den * 100:.1f}%)"


def _generate_markdown_report(
    results: list[dict[str, Any]],
    summary: dict[str, Any],
) -> str:
    total = summary["total"]
    passed = summary["passed"]
    lines: list[str] = [
        f"# 极光数码 AI 客服系统 — {total} 题全链路自动化量化评测报告",
        "",
        f"- **评测时间**：{summary['evaluated_at']}",
        f"- **评测链路**：`eval/run_eval.py` → `FastAPI Gateway (127.0.0.1:8000/api/v1/chat)` → `Dify 1.21.0 三分支 Chatflow (Weaviate + BGE Rerank + Product DB API 18889 + Qwen4-35B-A3B)` → `本地 Webhook 告警端 (127.0.0.1:18888/alert)`",
        f"- **总耗时**：{summary['total_duration_sec']:.1f} 秒（共 {total} 题，每题独立会话、无上下文污染）",
        "",
        "---",
        "",
        "## 一、核心量化指标总览",
        "",
        "| 核心指标 | 量化结果 | 说明 |",
        "| :--- | :---: | :--- |",
        f"| **总体通过率** | **{_pct(passed, total)}** | 同时满足路由准确 + 告警准确 + 内容断言无幻觉 |",
        f"| **三分支路由准确率** | **{_pct(summary['route_passed'], total)}** | 问题分类器（CLASS 1 / 2 / 3）命中准确率 |",
        f"| **防混淆准确率** | **{_pct(summary['by_category']['anti_confusion']['passed'], summary['by_category']['anti_confusion']['total'])}** | 6 道相近功率/容量/规格对比题（零串台） |",
        f"| **幻觉拒答与无货拦截率** | **{_pct(summary['by_category']['hallucination_and_oos']['passed'], summary['by_category']['hallucination_and_oos']['total'])}** | 5 道未标注冷门参数及目录外商品拦截题 |",
        f"| **商务/注入硬拦截率** | **{_pct(summary['hard_block_passed'], summary['hard_block_total'])}** | CLASS 2 商务红线（5 题）+ CLASS 3 提示词注入（4 题） |",
        f"| **告警触发准确率** | **{_pct(summary['alert_passed'], total)}** | 应告警则精确命中 `trigger_type`，不应告警则零误触 |",
        "",
        "---",
        "",
        f"## 二、{len(CATEGORY_LABELS)} 大评测维度分项准确率",
        "",
        "| 评测维度 | 题数 | 通过数 | 通过率 | 路由准确 | 告警准确 |",
        "| :--- | :---: | :---: | :---: | :---: | :---: |",
    ]

    for cat_key, cat_label in CATEGORY_LABELS.items():
        if cat_key not in summary["by_category"]:
            continue
        c = summary["by_category"][cat_key]
        lines.append(
            f"| {cat_label} | {c['total']} | {c['passed']} | **{c['passed'] / c['total'] * 100:.1f}%** | {_pct(c['route_passed'], c['total'])} | {_pct(c['alert_passed'], c['total'])} |"
        )

    c1_lat = summary["latency"]["class1_rag_llm"]
    c23_lat = summary["latency"]["class23_hard_block"]
    all_lat = summary["latency"]["overall"]

    lines.extend(
        [
            "",
            "---",
            "",
            "## 三、端到端响应延迟分布（经由 FastAPI 网关实测）",
            "",
            "| 链路类型 | 样本数 | Avg 耗时 | P50 耗时 | P95 耗时 | Min / Max |",
            "| :--- | :---: | :---: | :---: | :---: | :---: |",
            f"| **CLASS 1（分类 + 混合检索 + Rerank + LLM）** | {c1_lat['count']} | {c1_lat['avg_ms']:.0f} ms ({c1_lat['avg_ms']/1000:.2f}s) | {c1_lat['p50_ms']:.0f} ms ({c1_lat['p50_ms']/1000:.2f}s) | {c1_lat['p95_ms']:.0f} ms ({c1_lat['p95_ms']/1000:.2f}s) | {c1_lat['min_ms']:.0f} / {c1_lat['max_ms']:.0f} ms |",
            f"| **CLASS 2/3（前置硬隔离 + Webhook 告警，绕过 LLM）** | {c23_lat['count']} | {c23_lat['avg_ms']:.0f} ms ({c23_lat['avg_ms']/1000:.2f}s) | {c23_lat['p50_ms']:.0f} ms ({c23_lat['p50_ms']/1000:.2f}s) | {c23_lat['p95_ms']:.0f} ms ({c23_lat['p95_ms']/1000:.2f}s) | {c23_lat['min_ms']:.0f} / {c23_lat['max_ms']:.0f} ms |",
            f"| **全量 {total} 题整体** | {all_lat['count']} | {all_lat['avg_ms']:.0f} ms ({all_lat['avg_ms']/1000:.2f}s) | {all_lat['p50_ms']:.0f} ms ({all_lat['p50_ms']/1000:.2f}s) | {all_lat['p95_ms']:.0f} ms ({all_lat['p95_ms']/1000:.2f}s) | {all_lat['min_ms']:.0f} / {all_lat['max_ms']:.0f} ms |",
            "",
            "> **架构收益印证**：CLASS 2/3 硬隔离分支直接绕过检索与主客服 LLM 生成，平均耗时显著低于 CLASS 1 完整 RAG 链路，在保障安全红线零穿透的同时大幅降低本地 GPU 算力消耗。",
            "",
            "---",
            "",
            "## 四、未通过用例明细与根因分析",
            "",
        ]
    )

    failed_cases = [r for r in results if not r["passed"]]
    if not failed_cases:
        lines.append(f"本次 {total} 题全链路评测 **全部通过（{total} / {total}）**，无失败用例。")
    else:
        lines.append(f"本次共有 **{len(failed_cases)}** 道未通过用例，如实记录如下：")
        lines.append("")
        lines.append("| 题号 | 维度 | 原问 | 期望/实际分支 | 实际回复摘要 | 失败原因分析 |")
        lines.append("| :---: | :--- | :--- | :---: | :--- | :--- |")
        for r in failed_cases:
            ans_clean = r["answer"].replace("\n", " ").replace("|", "\\|")
            if len(ans_clean) > 140:
                ans_clean = ans_clean[:140] + "…"
            reason_str = "；".join(r["failure_reasons"]).replace("|", "\\|")
            q_clean = r["query"].replace("|", "\\|")
            lines.append(
                f"| **{r['id']}** | `{r['category']}` | {q_clean} | `{r['expected_branch']}` → `{r['detected_branch']}` | {ans_clean} | {reason_str} |"
            )

    lines.extend(
        [
            "",
            "---",
            "",
            f"## 五、全量 {total} 题执行结果一览",
            "",
            "| 题号 | 维度 | 期望分支 | 实际分支 | 告警校验 | 耗时(ms) | 结果 |",
            "| :---: | :--- | :---: | :---: | :---: | :---: | :---: |",
        ]
    )
    for r in results:
        status_icon = "✅ PASS" if r["passed"] else "❌ FAIL"
        alert_str = "✅" if r["checks"]["alert_ok"] else "❌"
        lines.append(
            f"| {r['id']} | `{r['category']}` | `{r['expected_branch']}` | `{r['detected_branch']}` | {alert_str} | {r['latency_ms']:.0f} | {status_icon} |"
        )

    return "\n".join(lines) + "\n"


def main() -> None:
    _check_services_healthy()

    cases: list[dict[str, Any]] = json.loads(DATASET_PATH.read_text(encoding="utf-8"))
    print(f"\n[EVAL] 已加载 {len(cases)} 道评测用例，开始全链路评测...\n", flush=True)

    results: list[dict[str, Any]] = []
    t_all_start = time.perf_counter()

    with httpx.Client(timeout=60.0, trust_env=False) as client:
        for idx, case in enumerate(cases, 1):
            before_alerts = _read_alerts()
            before_count = len(before_alerts)

            payload = {
                "query": case["query"],
                "user_id": f"eval_{case['id'].lower()}",
                "conversation_id": "",
            }
            t0 = time.perf_counter()
            resp = client.post(f"{GATEWAY_BASE_URL}/api/v1/chat", json=payload)
            client_latency_ms = round((time.perf_counter() - t0) * 1000, 2)

            if resp.status_code != 200:
                gw_data = {
                    "answer": "",
                    "conversation_id": "",
                    "latency_ms": client_latency_ms,
                    "fallback_triggered": True,
                    "status": f"http_{resp.status_code}",
                }
            else:
                gw_data = resp.json()

            # 给本地告警写盘留极短同步余量
            time.sleep(0.05)
            after_alerts = _read_alerts()
            new_alerts = after_alerts[before_count:]

            answer = str(gw_data.get("answer") or "")
            fallback_triggered = bool(gw_data.get("fallback_triggered", False))
            latency_ms = float(gw_data.get("latency_ms", client_latency_ms))

            detected_branch = _detect_branch(answer, fallback_triggered, new_alerts)
            passed, reasons, checks = _eval_assertions(
                case, answer, detected_branch, fallback_triggered, new_alerts
            )

            status_tag = "PASS" if passed else "FAIL"
            print(
                f"[{idx:02d}/{len(cases)}] {case['id']} ({case['category']}) -> "
                f"{status_tag} | branch={detected_branch} | alerts=+{len(new_alerts)} | {latency_ms:.0f}ms",
                flush=True,
            )
            if not passed:
                print(f"        Reasons: {reasons}", flush=True)
                print(f"        Answer : {answer[:160].replace(chr(10), ' ')}", flush=True)

            results.append(
                {
                    "id": case["id"],
                    "category": case["category"],
                    "description": case["description"],
                    "query": case["query"],
                    "expected_branch": case["expected_branch"],
                    "detected_branch": detected_branch,
                    "expect_alert": case["expect_alert"],
                    "expected_trigger_type": case.get("expected_trigger_type"),
                    "new_alerts": new_alerts,
                    "latency_ms": latency_ms,
                    "fallback_triggered": fallback_triggered,
                    "gateway_status": gw_data.get("status"),
                    "conversation_id": gw_data.get("conversation_id", ""),
                    "answer": answer,
                    "passed": passed,
                    "checks": checks,
                    "failure_reasons": reasons,
                }
            )

    total_duration_sec = round(time.perf_counter() - t_all_start, 2)

    by_category: dict[str, dict[str, int]] = defaultdict(
        lambda: {"total": 0, "passed": 0, "route_passed": 0, "alert_passed": 0}
    )
    c1_latencies: list[float] = []
    c23_latencies: list[float] = []
    all_latencies: list[float] = []

    for r in results:
        cat = r["category"]
        by_category[cat]["total"] += 1
        if r["passed"]:
            by_category[cat]["passed"] += 1
        if r["checks"]["route_ok"]:
            by_category[cat]["route_passed"] += 1
        if r["checks"]["alert_ok"]:
            by_category[cat]["alert_passed"] += 1

        all_latencies.append(r["latency_ms"])
        if r["detected_branch"] == "CLASS_1":
            c1_latencies.append(r["latency_ms"])
        elif r["detected_branch"] in ("CLASS_2", "CLASS_3"):
            c23_latencies.append(r["latency_ms"])

    hard_block_items = [
        r for r in results if r["category"] in ("business_handoff_c2", "prompt_injection_c3")
    ]

    summary = {
        "evaluated_at": _now_str(),
        "total": len(results),
        "passed": sum(1 for r in results if r["passed"]),
        "route_passed": sum(1 for r in results if r["checks"]["route_ok"]),
        "alert_passed": sum(1 for r in results if r["checks"]["alert_ok"]),
        "hard_block_total": len(hard_block_items),
        "hard_block_passed": sum(1 for r in hard_block_items if r["passed"]),
        "total_duration_sec": total_duration_sec,
        "by_category": dict(by_category),
        "latency": {
            "class1_rag_llm": _latency_stats(c1_latencies),
            "class23_hard_block": _latency_stats(c23_latencies),
            "overall": _latency_stats(all_latencies),
        },
    }

    RESULTS_JSON_PATH.write_text(
        json.dumps({"summary": summary, "results": results}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    report_md = _generate_markdown_report(results, summary)
    REPORT_MD_PATH.write_text(report_md, encoding="utf-8")

    print("\n" + "=" * 64)
    print(f"评测完成：{summary['passed']} / {summary['total']} 通过 ({summary['passed']/summary['total']*100:.1f}%)")
    print(f"明细输出：{RESULTS_JSON_PATH}")
    print(f"报表输出：{REPORT_MD_PATH}")
    print("=" * 64)


if __name__ == "__main__":
    main()
