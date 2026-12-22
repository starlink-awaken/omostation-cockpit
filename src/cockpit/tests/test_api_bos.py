"""BOS metrics must expose evidence quality instead of synthetic values."""

from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient


def test_bos_metrics_is_unavailable_without_evidence(monkeypatch, tmp_path: Path):
    from cockpit.web import api_bos

    monkeypatch.setattr(api_bos, "WORKSPACE_ROOT", tmp_path)
    app = FastAPI()
    app.include_router(api_bos.router)

    response = TestClient(app).get("/api/bos/metrics")

    assert response.status_code == 503
    assert response.json()["data_quality"] == "unavailable"
    assert response.json()["summary"]["total_calls"] == 0


def test_bos_metrics_route_is_unique_in_dashboard_app():
    from cockpit.dashboard_server import app

    routes = []
    for route in app.routes:
        effective_contexts = getattr(route, "effective_route_contexts", None)
        if callable(effective_contexts):
            routes.extend(
                context
                for context in effective_contexts()  # type: ignore[reportGeneralTypeIssues]
                if getattr(context, "path", None) == "/api/bos/metrics"
            )
            continue
        nested_routes = getattr(route, "routes", None)
        candidates = nested_routes if nested_routes else [route]
        routes.extend(candidate for candidate in candidates if getattr(candidate, "path", None) == "/api/bos/metrics")

    assert len(routes) == 1


def test_compute_wakeup_route_returns_command_result(monkeypatch, tmp_path: Path):
    from cockpit.web import api_compute

    class Result:
        returncode = 0
        stdout = "wake sent"
        stderr = ""

    monkeypatch.setattr(api_compute, "get_workspace_root", lambda: tmp_path)
    monkeypatch.setattr(api_compute.subprocess, "run", lambda *args, **kwargs: Result())
    app = FastAPI()
    app.include_router(api_compute.router)

    response = TestClient(app).post("/api/governance/compute/wakeup", json={"node_id": "node-offline"})

    assert response.status_code == 200
    assert response.json()["success"] is True


def test_compute_status_reports_missing_capability_as_unavailable(monkeypatch, tmp_path: Path):
    from cockpit.web import api_compute

    monkeypatch.setattr(api_compute, "get_workspace_root", lambda: tmp_path)
    app = FastAPI()
    app.include_router(api_compute.router)

    response = TestClient(app).get("/api/governance/compute/status")

    assert response.status_code == 503
    assert "not mounted" in response.json()["detail"]


def test_compute_onboard_script_prefers_legacy_mount(tmp_path: Path):
    from cockpit.web import api_compute

    legacy = tmp_path / "bin" / "gac-compute-onboard.py"
    nested = tmp_path / "bin" / "gac" / "gac-compute-onboard.py"
    legacy.parent.mkdir(parents=True)
    nested.parent.mkdir(parents=True)
    legacy.write_text("# legacy\n")
    nested.write_text("# nested\n")

    assert api_compute.resolve_compute_onboard_script(tmp_path) == legacy


def test_compute_onboard_script_accepts_nested_gac_mount(tmp_path: Path):
    from cockpit.web import api_compute

    nested = tmp_path / "bin" / "gac" / "gac-compute-onboard.py"
    nested.parent.mkdir(parents=True)
    nested.write_text("# nested\n")

    assert api_compute.resolve_compute_onboard_script(tmp_path) == nested


def test_compute_onboard_script_returns_none_when_unmounted(tmp_path: Path):
    from cockpit.web import api_compute

    assert api_compute.resolve_compute_onboard_script(tmp_path) is None


def test_compute_status_executes_nested_gac_mount(monkeypatch, tmp_path: Path):
    from cockpit.web import api_compute

    nested = tmp_path / "bin" / "gac" / "gac-compute-onboard.py"
    nested.parent.mkdir(parents=True)
    nested.write_text("#!/usr/bin/env python3\n")
    calls = []

    class Result:
        returncode = 0
        stdout = '{"status": "ok", "source": "fixture"}'
        stderr = ""

    def fake_run(cmd, **kwargs):
        calls.append((cmd, kwargs))
        return Result()

    monkeypatch.setattr(api_compute, "get_workspace_root", lambda: tmp_path)
    monkeypatch.setattr(api_compute.subprocess, "run", fake_run)
    app = FastAPI()
    app.include_router(api_compute.router)

    response = TestClient(app).get("/api/governance/compute/status")

    assert response.status_code == 200
    assert response.json() == {"status": "ok", "source": "fixture"}
    assert calls[0][0][-3:] == [str(nested), "--json", "--magpie-only"]
