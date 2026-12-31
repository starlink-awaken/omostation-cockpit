"""Knowledge Indexer — 订阅 card_updated 事件，触发增量向量索引.

Accepts both:
  - bos://memory/events/card_updated  (canonical, ADR-0372)
  - bos://brain/events/card_updated   (legacy ADR-0294, dual-accept during migration)


架构说明 (ADR-0294):
- 本模块是 api_knowledge.py PUT 写后事件的"消费者 (Consumer)"
- 启动时通过 Agora /v1/tools/call subscribe_event 注册 HTTP callback_url
- Agora EventBus 调用 POST /api/knowledge/indexer/callback 推送事件
- Callback handler 触发 KOS/LanceDB 增量 upsert

事件流:
  PUT /api/knowledge/put
    → /v1/tools/call publish_event(bos://memory/events/card_updated)
    → Agora EventBus → POST {cockpit}/api/knowledge/indexer/callback
    → dual-accept memory + brain card_updated
    → KOS HTTP upsert / LanceDB upsert

Agora 实际 HTTP 端点:
  /v1/tools/call    — 调用任意 MCP tool（含 publish_event, subscribe_event）
  /health           — 健康检查
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
import os
import time
from pathlib import Path

import httpx
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

logger = logging.getLogger("cockpit.web.knowledge_indexer")
# root logger 默认 WARNING 会吞掉 indexer 的 INFO (启动/订阅状态可观测性);
# 自带 handler + INFO 级, propagate=False 防止 root 重复输出。
logger.setLevel(logging.INFO)
if not logger.handlers:
    _ki_handler = logging.StreamHandler()
    _ki_handler.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s"))
    logger.addHandler(_ki_handler)
    logger.propagate = False

from cockpit.web._agora_ports import agora_http_endpoint

_AGORA_HTTP = agora_http_endpoint()
_COCKPIT_PORT = int(os.environ.get("COCKPIT_DASHBOARD_PORT", "8090"))
_COCKPIT_HOST = os.environ.get("COCKPIT_HOST", "127.0.0.1")
_KOS_HTTP = os.environ.get("KOS_HTTP_ENDPOINT", "http://127.0.0.1:7430")

# Router 暴露 callback 端点（在 dashboard_server.py 中 include）
callback_router = APIRouter()

_subscription_id: str | None = None
_indexer_task: asyncio.Task | None = None
_ever_started = False
_registration_in_progress = False
_registration_receipt: tuple[float, int | None] | None = None
_KEEPALIVE_SECONDS = 300
_PATTERNS = ("bos://memory/events/card_updated", "bos://brain/events/card_updated")


# ─── Callback endpoint (Agora → Cockpit push) ─────────────────────────────


@callback_router.post("/api/knowledge/indexer/callback")
async def knowledge_indexer_callback(request: Request):
    """接收 Agora EventBus 推送的 card_updated 事件，触发增量向量索引."""
    try:
        try:
            event = await request.json()
        except Exception:
            return JSONResponse({"status": "error", "error": "invalid JSON body"}, status_code=400)

        if not isinstance(event, dict):
            return JSONResponse({"status": "error", "error": "invalid event payload"}, status_code=400)

        event_type = event.get("type", "")
        payload = event.get("data", {})

        # Dual-accept memory (canonical) + brain (legacy) card_updated URIs
        card_updated = {
            "bos://memory/events/card_updated",
            "bos://brain/events/card_updated",
        }
        if event_type not in card_updated:
            # 其他事件类型静默忽略（容错：订阅 pattern 可能宽泛）
            return JSONResponse({"status": "ok", "action": "ignored", "event_type": event_type})

        slug = payload.get("slug", "")
        if slug:
            asyncio.get_running_loop().create_task(_upsert_card(slug, payload))

        return JSONResponse({"status": "ok", "action": "upsert_queued", "slug": slug})
    except Exception as e:
        logger.warning("knowledge_indexer_callback error: %s", e)
        return JSONResponse({"status": "error", "error": str(e)}, status_code=500)


# ─── KOS upsert ────────────────────────────────────────────────────────────


async def _upsert_card(slug: str, payload: dict) -> None:
    """将 card 推入 KOS/LanceDB 增量向量索引."""
    from cockpit.compat import WORKSPACE_ROOT

    card_path = WORKSPACE_ROOT / "data" / "cards" / f"{slug}.md"
    if not card_path.exists():
        logger.warning("upsert_card: card not found at %s", card_path)
        return

    content = card_path.read_text(encoding="utf-8")
    title = payload.get("title", slug)

    # 优先通过 KOS HTTP PUT /api/index/upsert（若 KOS 可用）
    try:
        async with httpx.AsyncClient(timeout=5.0) as client:
            resp = await client.post(
                f"{_KOS_HTTP}/api/index/upsert",
                json={"slug": slug, "title": title, "content": content},
            )
            if resp.status_code < 300:
                logger.info("kos_upsert ok: slug=%s", slug)
                return
    except Exception as e:
        logger.debug("KOS upsert network error, trying LanceDB direct: %s", e)

    # 降级：直接写 LanceDB（进程内）
    try:
        from cockpit.kos_proxy import _get_kos_client  # type: ignore[import-not-found]

        kos = _get_kos_client()
        if kos:
            await asyncio.to_thread(kos.upsert, slug=slug, title=title, content=content)
            logger.info("lancedb_direct_upsert ok: slug=%s", slug)
    except Exception as e:
        logger.warning("knowledge_indexer upsert all paths failed for %s: %s", slug, e)


# ─── Subscription lifecycle ─────────────────────────────────────────────────


async def _register_subscription() -> None:
    """Observe the existing dual-pattern registration attempts, without asserting remote liveness."""
    global _subscription_id, _registration_in_progress, _registration_receipt
    callback_url = f"http://{_COCKPIT_HOST}:{_COCKPIT_PORT}/api/knowledge/indexer/callback"
    _registration_in_progress = True
    try:
        for attempt in range(5):
            try:
                async with httpx.AsyncClient(timeout=5.0) as client:
                    last_sub_id = None
                    acknowledged = 0
                    agora_api_key = os.environ.get("AGORA_API_KEY", "").strip()
                    headers = {"Authorization": f"Bearer {agora_api_key}"} if agora_api_key else {}
                    for pattern in _PATTERNS:
                        body = {
                            "name": "subscribe_event",
                            "arguments": {"pattern": pattern, "callback_url": callback_url},
                        }
                        resp = await client.post(f"{_AGORA_HTTP}/v1/tools/call", json=body, headers=headers)
                        if resp.status_code == 200:
                            data = resp.json()
                            sub_id = data.get("result", {}).get("subscription_id") or data.get("subscription_id")
                            if isinstance(sub_id, str) and sub_id:
                                last_sub_id = sub_id
                                acknowledged += 1
                                logger.info("knowledge_indexer: subscription acknowledged for pattern=%s", pattern)
                    if last_sub_id:
                        _subscription_id = last_sub_id  # compatibility; never exposed in the observation
                        _registration_receipt = (time.time(), acknowledged)
                        return
            except Exception as e:
                wait = 2**attempt
                logger.info("knowledge_indexer: registration unconfirmed (attempt %d), retry in %ds: %s",
                            attempt + 1, wait, type(e).__name__)
                await asyncio.sleep(wait)
        # No reliable receipt, not an observation of zero remote subscriptions.
        _subscription_id = None
        _registration_receipt = (time.time(), None)
        logger.warning("knowledge_indexer: registration unconfirmed after existing retry window")
    finally:
        _registration_in_progress = False


async def _keepalive_loop() -> None:
    """定期续订 subscription（防止 Agora TTL 清理），每 5 分钟一次."""
    while True:
        await asyncio.sleep(_KEEPALIVE_SECONDS)
        try:
            await _register_subscription()
        except Exception as e:
            logger.debug("knowledge_indexer keepalive error: %s", e)


# ─── Public lifecycle API ────────────────────────────────────────────────────


async def _owned_indexer_loop() -> None:
    # The initial registration and all existing keepalive attempts belong to one task.
    await _register_subscription()
    await _keepalive_loop()


def _observe_task_exit(task: asyncio.Task) -> None:
    if not task.cancelled() and task.exception() is not None:
        logger.warning("knowledge_indexer: owned task exited unexpectedly")


def indexer_lifecycle_observation(*, now: float | None = None) -> dict:
    """Report process-local task and registration-response evidence; never call Agora."""
    clock = time.time() if now is None else now
    task = _indexer_task
    if task is None:
        local = "STOPPED" if _ever_started else "NOT_STARTED"
    elif task.done():
        local = "ENDED" if task.cancelled() or task.exception() is None else "FAILED"
    else:
        local = "RUNNING"
    receipt = _registration_receipt
    state = "PENDING" if _registration_in_progress else "UNMEASURED"
    observed_at = None
    expires_at = None
    count = None
    if receipt is not None and local not in {"STOPPED", "ENDED", "FAILED"}:
        at, acknowledged = receipt
        if (isinstance(clock, (int, float)) and not isinstance(clock, bool)
                and (isinstance(clock, int) or math.isfinite(clock)) and 0 < at <= clock):
            observed_at = at
            expires_at = at + _KEEPALIVE_SECONDS
            if clock >= expires_at:
                state = "STALE"
            elif acknowledged is None:
                state = "UNCONFIRMED"
            else:
                count = acknowledged
                state = "ACKNOWLEDGED" if count == len(_PATTERNS) else "PARTIAL"
    return {
        "schema": "cockpit.knowledge-indexer-observation/v1",
        "local_task_state": local,
        "registration": {"state": state, "expected_patterns": len(_PATTERNS),
                         "acknowledged_patterns": count, "observed_at_epoch": observed_at,
                         "expires_at_epoch": expires_at, "refresh_in_progress": _registration_in_progress},
        "business_health": "UNKNOWN", "execution_authority": False,
    }


async def start_knowledge_indexer() -> None:
    """Start one owned background task; repeated starts do not register again."""
    global _indexer_task, _ever_started, _subscription_id, _registration_receipt
    if _indexer_task is not None and not _indexer_task.done():
        return
    _subscription_id = None
    _registration_receipt = None
    _ever_started = True
    _indexer_task = asyncio.get_running_loop().create_task(_owned_indexer_loop(), name="knowledge_indexer_owned")
    _indexer_task.add_done_callback(_observe_task_exit)
    logger.info("knowledge_indexer: owned task started")


async def stop_knowledge_indexer() -> None:
    """Cancel and await the owned task, including a pending initial registration."""
    global _indexer_task, _subscription_id, _registration_receipt
    task = _indexer_task
    if task is None:
        return
    if not task.done():
        task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        # Preserve cancellation of the caller; the owned task was already cancelled.
        caller = asyncio.current_task()
        if caller is not None and caller.cancelling():
            raise
    except Exception:
        logger.warning("knowledge_indexer: owned task already failed")
    finally:
        if _indexer_task is task:
            _indexer_task = None
            _subscription_id = None
            _registration_receipt = None
