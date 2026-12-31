"""Synthetic lifecycle ownership and passive observation; no network or real workers."""
import asyncio
from unittest.mock import AsyncMock, MagicMock

import pytest

from cockpit.web import knowledge_indexer as ki


@pytest.fixture(autouse=True)
def local_indexer_state(monkeypatch):
    for name, value in (("_indexer_task", None), ("_ever_started", False), ("_registration_receipt", None),
                        ("_subscription_id", None), ("_registration_in_progress", False)):
        monkeypatch.setattr(ki, name, value)


def test_repeated_start_owns_one_registration_and_cancels_it_on_stop(monkeypatch):
    async def scenario():
        entered = asyncio.Event()
        cancelled = asyncio.Event()
        calls = 0

        async def register():
            nonlocal calls
            calls += 1
            entered.set()
            try:
                await asyncio.Future()
            finally:
                cancelled.set()

        monkeypatch.setattr(ki, "_register_subscription", register)
        await ki.start_knowledge_indexer()
        await entered.wait()
        first = ki._indexer_task
        await ki.start_knowledge_indexer()
        await asyncio.sleep(0)
        try:
            assert ki._indexer_task is first and calls == 1
        finally:
            await ki.stop_knowledge_indexer()
        assert cancelled.is_set()
        assert first.done()
        assert ki._indexer_task is None
        assert ki.indexer_lifecycle_observation()["local_task_state"] == "STOPPED"
    asyncio.run(scenario())


def test_partial_acknowledgement_stays_distinct_and_expires(monkeypatch):
    async def scenario():
        first = MagicMock(status_code=200)
        first.json.return_value = {"result": {"subscription_id": "private-id"}}
        second = MagicMock(status_code=503)
        fake = AsyncMock()
        fake.__aenter__.return_value.post.side_effect = [first, second]
        monkeypatch.setattr(ki.httpx, "AsyncClient", lambda **_: fake)
        monkeypatch.setattr(ki.time, "time", lambda: 1000.0)
        await ki._register_subscription()
        r = ki.indexer_lifecycle_observation(now=1001.0)
        assert r["registration"]["state"] == "PARTIAL"
        assert r["registration"]["acknowledged_patterns"] == 1
        assert r["registration"]["expected_patterns"] == 2
        assert r["business_health"] == "UNKNOWN" and r["execution_authority"] is False
        assert "private-id" not in str(r)
        assert ki.indexer_lifecycle_observation(now=1301.0)["registration"]["state"] == "STALE"
        assert ki.indexer_lifecycle_observation(now=1301.0)["registration"]["acknowledged_patterns"] is None
        assert ki.indexer_lifecycle_observation(now=999.0)["registration"]["state"] == "UNMEASURED"
    asyncio.run(scenario())


def test_failed_refresh_does_not_reuse_prior_acknowledgement(monkeypatch):
    async def scenario():
        ack = MagicMock(status_code=200)
        ack.json.return_value = {"result": {"subscription_id": "private-id"}}
        failure = MagicMock(status_code=503)
        fake = AsyncMock()
        fake.__aenter__.return_value.post.side_effect = [ack, ack] + [failure] * 10
        monkeypatch.setattr(ki.httpx, "AsyncClient", lambda **_: fake)
        monkeypatch.setattr(ki.time, "time", lambda: 1000.0)
        await ki._register_subscription()
        assert ki.indexer_lifecycle_observation(now=1001.0)["registration"]["state"] == "ACKNOWLEDGED"
        await ki._register_subscription()
        r = ki.indexer_lifecycle_observation(now=1001.0)
        assert r["registration"]["state"] == "UNCONFIRMED"
        assert r["registration"]["acknowledged_patterns"] is None and ki._subscription_id is None
    asyncio.run(scenario())


def test_stop_then_restart_has_new_owned_task_and_unknown_old_evidence(monkeypatch):
    async def scenario():
        registered = asyncio.Event()

        async def register():
            registered.set()

        monkeypatch.setattr(ki, "_register_subscription", register)
        await ki.start_knowledge_indexer()
        await registered.wait()
        first = ki._indexer_task
        await ki.stop_knowledge_indexer()
        await ki.stop_knowledge_indexer()
        registered.clear()
        await ki.start_knowledge_indexer()
        await registered.wait()
        assert ki._indexer_task is not first and first.done()
        await ki.stop_knowledge_indexer()
        assert ki.indexer_lifecycle_observation()["registration"]["acknowledged_patterns"] is None
    asyncio.run(scenario())


def test_unexpected_task_exit_is_not_reported_as_remote_health(monkeypatch):
    async def scenario():
        async def register():
            raise RuntimeError("synthetic failure")
        monkeypatch.setattr(ki, "_register_subscription", register)
        await ki.start_knowledge_indexer()
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        r = ki.indexer_lifecycle_observation()
        assert r["local_task_state"] == "FAILED"
        assert r["registration"]["acknowledged_patterns"] is None
        assert r["business_health"] == "UNKNOWN" and not r["execution_authority"]
        await ki.stop_knowledge_indexer()
    asyncio.run(scenario())
