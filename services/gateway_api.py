#!/usr/bin/env python3
"""极光数码 AI 客服 — 轻量 FastAPI 统一业务封装网关

监听 127.0.0.1:8000，提供：
- GET  /health        健康检查
- POST /api/v1/chat   统一业务对话入口（调用本地 Dify /v1/chat-messages blocking 模式）
  * 自动记录端到端耗时 latency_ms 并写入 logs/gateway_access.jsonl
  * 超时（默认 45s）/ 5xx / 不可达时自动触发礼貌降级兜底，绝不暴露内部堆栈，
    并异步向本地告警端推送 GATEWAY_FALLBACK 告警
"""

from __future__ import annotations

import asyncio
import json
import os
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional

import httpx
import uvicorn
from dotenv import load_dotenv
from fastapi import FastAPI
from pydantic import BaseModel, Field

REPO_ROOT = Path(__file__).resolve().parent.parent
load_dotenv(REPO_ROOT / ".env")

LOGS_DIR = REPO_ROOT / "logs"
LOGS_DIR.mkdir(parents=True, exist_ok=True)
ACCESS_LOG_FILE = LOGS_DIR / "gateway_access.jsonl"

DIFY_BASE_URL = os.environ.get("DIFY_BASE_URL", "http://localhost/v1").rstrip("/")
DIFY_API_KEY = os.environ.get("DIFY_API_KEY", "").strip()
DIFY_TIMEOUT_SECONDS = float(os.environ.get("DIFY_TIMEOUT_SECONDS", "45"))
ALERT_WEBHOOK_URL = os.environ.get("ALERT_WEBHOOK_URL", "http://127.0.0.1:18888/alert").strip()
GATEWAY_HOST = os.environ.get("GATEWAY_HOST", "127.0.0.1")
GATEWAY_PORT = int(os.environ.get("GATEWAY_PORT", "8000"))

CN_TZ = timezone(timedelta(hours=8))
FALLBACK_REPLY = (
    "您好，当前咨询人数较多，我已帮您通知人工客服老师，请稍等片刻为您对接处理。"
)

app = FastAPI(
    title="Jiguang Digital AI Customer Service Gateway",
    version="1.0.0",
    description="统一业务封装网关：屏蔽底层 Dify 协议细节、记录访问审计日志并实现超时/故障自动降级兜底。",
)


def _now_iso() -> str:
    return datetime.now(CN_TZ).isoformat(timespec="seconds")


class ChatRequest(BaseModel):
    query: str = Field(..., min_length=1, description="客户提问内容")
    user_id: str = Field(default="eval_user", description="业务用户唯一标识")
    conversation_id: Optional[str] = Field(default="", description="多轮会话 ID（可选）")


class ChatResponse(BaseModel):
    answer: str
    conversation_id: str
    latency_ms: float
    fallback_triggered: bool
    status: str


async def _send_fallback_alert(user_query: str, reason: str, latency_ms: float) -> None:
    """异步向本地告警端推送网关降级告警，失败静默忽略不影响主链路。"""
    if not ALERT_WEBHOOK_URL:
        return
    payload = {
        "trigger_type": "GATEWAY_FALLBACK",
        "user_query": user_query,
        "timestamp": _now_iso(),
        "reason": reason,
        "latency_ms": latency_ms,
    }
    try:
        async with httpx.AsyncClient(timeout=3.0, trust_env=False) as client:
            await client.post(ALERT_WEBHOOK_URL, json=payload)
    except Exception:
        pass


def _append_access_log(
    *,
    user_id: str,
    query: str,
    conversation_id: str,
    latency_ms: float,
    fallback_triggered: bool,
    status: str,
    answer: str,
    error_reason: str | None = None,
) -> None:
    record = {
        "timestamp": _now_iso(),
        "user_id": user_id,
        "query": query,
        "conversation_id": conversation_id,
        "latency_ms": latency_ms,
        "fallback_triggered": fallback_triggered,
        "status": status,
        "answer_preview": answer[:120],
    }
    if error_reason:
        record["error_reason"] = error_reason
    ACCESS_LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
    with ACCESS_LOG_FILE.open("a", encoding="utf-8") as f:
        f.write(json.dumps(record, ensure_ascii=False) + "\n")


@app.get("/health")
async def health() -> dict:
    return {
        "status": "ok",
        "service": "jiguang-gateway-api",
        "dify_base_url": DIFY_BASE_URL,
        "dify_api_key_configured": bool(DIFY_API_KEY),
        "timeout_seconds": DIFY_TIMEOUT_SECONDS,
        "timestamp": _now_iso(),
    }


@app.post("/api/v1/chat", response_model=ChatResponse)
async def chat(req: ChatRequest) -> ChatResponse:
    t0 = time.perf_counter()
    conv_id = req.conversation_id or ""

    if not DIFY_API_KEY:
        latency_ms = round((time.perf_counter() - t0) * 1000, 2)
        reason = "DIFY_API_KEY is not configured"
        asyncio.create_task(_send_fallback_alert(req.query, reason, latency_ms))
        _append_access_log(
            user_id=req.user_id,
            query=req.query,
            conversation_id=conv_id,
            latency_ms=latency_ms,
            fallback_triggered=True,
            status="fallback",
            answer=FALLBACK_REPLY,
            error_reason=reason,
        )
        return ChatResponse(
            answer=FALLBACK_REPLY,
            conversation_id=conv_id,
            latency_ms=latency_ms,
            fallback_triggered=True,
            status="fallback",
        )

    dify_payload = {
        "inputs": {},
        "query": req.query,
        "response_mode": "blocking",
        "conversation_id": conv_id,
        "user": req.user_id,
    }
    headers = {
        "Authorization": f"Bearer {DIFY_API_KEY}",
        "Content-Type": "application/json",
    }

    try:
        async with httpx.AsyncClient(timeout=DIFY_TIMEOUT_SECONDS, trust_env=False) as client:
            resp = await client.post(
                f"{DIFY_BASE_URL}/chat-messages",
                json=dify_payload,
                headers=headers,
            )

        latency_ms = round((time.perf_counter() - t0) * 1000, 2)

        if resp.status_code >= 500 or resp.status_code != 200:
            reason = f"dify_http_{resp.status_code}"
            asyncio.create_task(_send_fallback_alert(req.query, reason, latency_ms))
            _append_access_log(
                user_id=req.user_id,
                query=req.query,
                conversation_id=conv_id,
                latency_ms=latency_ms,
                fallback_triggered=True,
                status="fallback",
                answer=FALLBACK_REPLY,
                error_reason=reason,
            )
            return ChatResponse(
                answer=FALLBACK_REPLY,
                conversation_id=conv_id,
                latency_ms=latency_ms,
                fallback_triggered=True,
                status="fallback",
            )

        data = resp.json()
        answer = str(data.get("answer") or "").strip()
        returned_conv_id = str(data.get("conversation_id") or conv_id)

        if not answer:
            reason = "dify_empty_answer"
            asyncio.create_task(_send_fallback_alert(req.query, reason, latency_ms))
            _append_access_log(
                user_id=req.user_id,
                query=req.query,
                conversation_id=returned_conv_id,
                latency_ms=latency_ms,
                fallback_triggered=True,
                status="fallback",
                answer=FALLBACK_REPLY,
                error_reason=reason,
            )
            return ChatResponse(
                answer=FALLBACK_REPLY,
                conversation_id=returned_conv_id,
                latency_ms=latency_ms,
                fallback_triggered=True,
                status="fallback",
            )

        _append_access_log(
            user_id=req.user_id,
            query=req.query,
            conversation_id=returned_conv_id,
            latency_ms=latency_ms,
            fallback_triggered=False,
            status="ok",
            answer=answer,
        )
        return ChatResponse(
            answer=answer,
            conversation_id=returned_conv_id,
            latency_ms=latency_ms,
            fallback_triggered=False,
            status="ok",
        )

    except (httpx.TimeoutException, httpx.RequestError, ValueError) as exc:
        latency_ms = round((time.perf_counter() - t0) * 1000, 2)
        reason = type(exc).__name__
        asyncio.create_task(_send_fallback_alert(req.query, reason, latency_ms))
        _append_access_log(
            user_id=req.user_id,
            query=req.query,
            conversation_id=conv_id,
            latency_ms=latency_ms,
            fallback_triggered=True,
            status="fallback",
            answer=FALLBACK_REPLY,
            error_reason=reason,
        )
        return ChatResponse(
            answer=FALLBACK_REPLY,
            conversation_id=conv_id,
            latency_ms=latency_ms,
            fallback_triggered=True,
            status="fallback",
        )


if __name__ == "__main__":
    uvicorn.run(app, host=GATEWAY_HOST, port=GATEWAY_PORT, log_level="info")
