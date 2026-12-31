"""An unavailable router must not turn dashboard import into a crash."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from cockpit.web import router_health


@pytest.mark.parametrize("rows,expected", [
    ([], "attention"),
    ([{"module": "cockpit.web.api_tasks", "status": "loaded"}], "ready"),
    ([{"module": "cockpit.web.api_proposals", "status": "unavailable"}], "attention"),
    ([{"module": "cockpit.web.api_scene_lifecycle", "status": "critical_unavailable"}], "degraded"),
])
def test_readiness_distinguishes_missing_optional_and_critical(monkeypatch, rows, expected):
    monkeypatch.setattr(router_health, "ROUTER_LOAD_REPORT", rows)
    assert router_health.router_health_snapshot()["status"] == expected


_PROCESS = """
import importlib
import json
import sys
from fastapi.testclient import TestClient

failures = set(sys.argv[1:])
real_import = importlib.import_module
def controlled_import(name, package=None):
    if name in failures:
        raise ImportError("synthetic unavailable router")
    return real_import(name, package)
importlib.import_module = controlled_import

from cockpit.dashboard_server import app
# No lifespan startup, background service, or mutation routes invoked.
client = TestClient(app)
health = client.get("/api/health")
report = client.get("/api/cockpit/router-health")
print("RESULT:" + json.dumps({
    "health_http": health.status_code,
    "report_http": report.status_code,
    "report": report.json(),
}))
"""


@pytest.mark.parametrize("critical", [False, True])
def test_actual_dashboard_import_survives_router_error(tmp_path, critical):
    failures = ["cockpit.web.api_proposals"]
    if critical:
        failures.append("cockpit.web.api_scene_lifecycle")
    root = tmp_path / "empty-workspace"
    home = tmp_path / "home"
    root.mkdir()
    home.mkdir()
    source = Path(__file__).resolve().parents[2]
    env = {
        "PATH": os.environ.get("PATH", ""),
        "HOME": str(home),
        "WORKSPACE": str(root),
        "WORKSPACE_ROOT": str(root),
        "PYTHONPATH": os.pathsep.join(filter(None, (str(source), os.environ.get("PYTHONPATH")))),
        "PYTHONDONTWRITEBYTECODE": "1",
    }
    result = subprocess.run(
        [sys.executable, "-c", _PROCESS, *failures],
        cwd=root, env=env, capture_output=True, text=True, timeout=45,
    )
    assert result.returncode == 0, result.stderr[-3000:]
    line = next(x for x in result.stdout.splitlines() if x.startswith("RESULT:"))
    payload = json.loads(line.removeprefix("RESULT:"))
    observation = payload["report"]["background_observations"]["knowledge_indexer"]
    assert observation["local_task_state"] == "NOT_STARTED"
    assert observation["registration"]["acknowledged_patterns"] is None
    assert observation["business_health"] == "UNKNOWN" and observation["execution_authority"] is False
    assert payload["health_http"] == payload["report_http"] == 200
    report = payload["report"]
    items = report["items"]
    optional = next(x for x in items if x["module"] == failures[0])
    assert optional["status"] == "unavailable"
    assert optional["error_type"] == "ImportError"
    assert len([x for x in items if x["module"] == "cockpit.web.api_flight_deck"]) == 1
    if critical:
        failed = next(x for x in items if x["module"] == failures[1])
        assert failed["status"] == "critical_unavailable"
        assert report["status"] == "degraded"
    else:
        assert report["status"] in {"attention", "degraded"}
    assert report["summary"]["total"] == report["summary"]["loaded"] + report["summary"]["critical_failed"] + report["summary"]["degraded"]
