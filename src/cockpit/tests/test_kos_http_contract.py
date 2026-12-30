"""KOS v1 readiness and scoped search across the CLI and HTTP front door."""
from __future__ import annotations

import argparse
import json
from unittest.mock import MagicMock, patch

import httpx
import pytest
from fastapi.testclient import TestClient

from cockpit import kos_proxy
from cockpit.commands import knowledge


def health(count: int = 1) -> dict:
    return {
        "service": "kos", "api_version": "v1", "version": "2.0",
        "ready": True, "status": "healthy",
        "data_state": "populated" if count else "empty",
        "checks": {
            "integrity": {"status": "pass"}, "index_schema": {"status": "pass"},
            "document_count": {"status": "pass" if count else "warn", "count": count},
        },
    }


@pytest.mark.parametrize("count", [0, 1])
def test_cli_uses_exact_v1_health_contract(count, capsys):
    response = MagicMock(status=200)
    response.__enter__.return_value = response
    response.read.return_value = json.dumps(health(count)).encode()
    with patch.object(knowledge, "_safe_urlopen", return_value=response) as open_url:
        assert knowledge._kos_available()
        assert knowledge.cmd_knowledge_status(argparse.Namespace()) == 0
        assert all(call.args[0].endswith("/api/v1/health") for call in open_url.call_args_list)
    assert ("empty" if count == 0 else "populated") in capsys.readouterr().out


@pytest.mark.parametrize("payload", [
    None, [], {"status": "ok", "version": "1.0.0"}, {"agents": 0},
    {**health(), "ready": False},
    {**health(), "checks": {**health()["checks"], "index_schema": {"status": "error"}}},
    {**health(), "data_state": "empty"},
])
def test_cli_and_proxy_reject_unproven_readiness(payload):
    with patch.object(knowledge, "_kos_health", return_value=(200, payload)):
        assert not knowledge._kos_available()
    with http_client(lambda _: httpx.Response(200, json=payload)) as client:
        assert client.get("/api/kos/health").status_code == 503


def http_client(handler):
    """Create the real proxy routes with a deterministic upstream transport."""
    from contextlib import contextmanager

    @contextmanager
    def managed():
        upstream = httpx.AsyncClient(base_url="http://kos.test", transport=httpx.MockTransport(handler))
        with patch.object(kos_proxy, "_client", upstream):
            with TestClient(kos_proxy.create_kos_app()) as client:
                yield client
    return managed()


def test_proxy_health_and_unavailable():
    with http_client(lambda _: httpx.Response(200, json=health(0))) as client:
        assert client.get("/api/kos/health").json()["data_state"] == "empty"
    with http_client(lambda _: httpx.Response(503, json={**health(), "ready": False})) as client:
        response = client.get("/api/kos/health")
        assert response.status_code == 503
        assert response.json()["ready"] is False


def test_proxy_zone_scope_and_validation():
    def handler(request):
        zone = request.url.params.get("zone")
        if zone == "unknown":
            return httpx.Response(422, json={"detail": "unknown"})
        results = [{"zone": "alpha", "doc_id": "synthetic"}] if zone != "beta" else []
        return httpx.Response(200, json={"results": results, "count": len(results)})

    with http_client(handler) as client:
        assert client.get("/api/kos/search?q=test&zone=alpha").json()["count"] == 1
        assert client.get("/api/kos/search?q=test&zone=beta").json()["count"] == 0
        assert client.get("/api/kos/search?q=test&zone=unknown").status_code == 422
        assert client.get("/api/kos/search?q=test&zone=").status_code == 422
        assert client.get("/api/kos/search?q=test").status_code == 200


def test_proxy_rejects_upstream_that_ignores_zone():
    with http_client(lambda _: httpx.Response(200, json={"results": [{"zone": "alpha"}]})) as client:
        response = client.get("/api/kos/search?q=test&zone=beta")
        assert response.status_code == 502
        assert "alpha" not in response.text


def test_transport_offline_is_not_empty():
    def offline(request):
        raise httpx.ConnectError("offline", request=request)

    with http_client(offline) as client:
        assert client.get("/api/kos/health").status_code == 503
        assert client.get("/api/kos/search?q=test&zone=alpha").status_code == 503


def test_cli_missing_service_reports_real_web_entrypoint(capsys):
    with patch.object(knowledge, "_kos_health", return_value=(None, None)):
        assert knowledge.cmd_knowledge_status(argparse.Namespace()) == 1
    output = capsys.readouterr().out
    assert "uvicorn kos.web.app:app" in output
    assert "kos web" not in output
