"""Only the configured typed Agora readiness is a green indicator."""

import json
from unittest.mock import MagicMock

import pytest

from cockpit.commands import base
from cockpit.tui import health_probe


@pytest.mark.parametrize(
    "body, code, expected",
    [
        ({"service": "agora-mcp", "status": "ready", "ready": True}, 200, True),
        ({"service": "agora-mcp", "status": "unknown", "ready": False}, 503, False),
        ({"service": "cockpit", "status": "ready", "ready": True}, 200, False),
        ({"service": "agora-mcp", "status": "ready", "ready": "true"}, 200, False),
        ({"status": "healthy"}, 200, False),
        ({"service": "agora-mcp", "status": "degraded", "ready": True}, 200, False),
    ],
)
def test_typed_configured_readiness(monkeypatch, body, code, expected):
    monkeypatch.setenv("AGORA_SSE_ENDPOINT", "http://127.0.0.1:17221/")
    fake = MagicMock()
    fake.__enter__.return_value.status = code
    fake.__enter__.return_value.read.return_value = json.dumps(body).encode()
    opener = MagicMock(return_value=fake)
    monkeypatch.setattr(health_probe.urllib.request, "urlopen", opener)
    monkeypatch.setattr(health_probe, "check_port_open", MagicMock(side_effect=AssertionError("unrelated port")))
    assert health_probe.check_agora_health() is expected
    opener.assert_called_once_with("http://127.0.0.1:17221/readyz", timeout=0.4)


def test_configured_port_and_unavailable(monkeypatch):
    monkeypatch.delenv("AGORA_SSE_ENDPOINT", raising=False)
    monkeypatch.setenv("AGORA_MCP_SSE_PORT", "17222")
    opener = MagicMock(side_effect=OSError("fixture"))
    monkeypatch.setattr(health_probe.urllib.request, "urlopen", opener)
    assert health_probe.check_agora_health() is False
    opener.assert_called_once_with("http://localhost:17222/readyz", timeout=0.4)
    assert base._status_services()[0][3] == "http://localhost:17222/readyz"
    assert base._status_services()[1][3].endswith("/health")
