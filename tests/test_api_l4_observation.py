"""L4 observation response contract; all subprocess outcomes are synthetic."""

import json
import subprocess

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from cockpit.web import api_l4


def health_report(*, ready=True, legacy=False):
    row = {
        "id": "fixture",
        "name": "Fixture",
        "exists": True,
        "fresh": True,
        "issue_count": 0,
        "issues": [],
        "has_state": ready,
        "has_status": True,
        "signal_count": 1,
        "capabilities": [],
    }
    result = {
        "timestamp": "2026-01-01T00:00:00+00:00",
        "total_domains": 1,
        "document_domains": 1,
        "domains": [row],
        "healthy_count": 1,
        "unhealthy_count": 0,
        "health_rate": "100.0%",
    }
    if not legacy:
        row["observation_ready"] = ready
        result.update(
            schema="l4-health-observation/v1",
            unobserved_domains=[],
            data_quality="live" if ready else "degraded",
            degraded_reasons=[] if ready else ["required_state_or_status_evidence_missing"],
            coverage={
                "declared_document_domains": 1,
                "observed_document_domains": 1,
                "unobserved_document_domains": 0,
                "observed_ready_domains": int(ready),
                "observed_not_ready_domains": int(not ready),
                "complete": True,
            },
        )
    return result


def test_exit_one_preserves_valid_non_ready_report(tmp_path, monkeypatch):
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    (scripts / "health_monitor.py").touch()
    monkeypatch.setattr(api_l4, "L4_KERNEL_DIR", tmp_path)
    report = health_report(ready=False)
    monkeypatch.setattr(
        api_l4.subprocess, "run", lambda *args, **kwargs: subprocess.CompletedProcess(args, 1, json.dumps(report), "")
    )
    app = FastAPI()
    app.include_router(api_l4.router)
    with TestClient(app) as client:
        response = client.get("/api/l4/health")
    assert response.status_code == 200
    assert response.json()["coverage"]["observed_not_ready_domains"] == 1
    assert response.json()["data_quality"] == "degraded"


@pytest.mark.parametrize(
    "status,ready,expected", [(0, True, True), (1, True, False), (1, False, True), (2, False, False)]
)
def test_return_code_requires_matching_payload(tmp_path, monkeypatch, status, ready, expected):
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    (scripts / "health_monitor.py").touch()
    monkeypatch.setattr(api_l4, "L4_KERNEL_DIR", tmp_path)
    payload = health_report(ready=ready)
    monkeypatch.setattr(
        api_l4.subprocess,
        "run",
        lambda *args, **kwargs: subprocess.CompletedProcess(args, status, json.dumps(payload), ""),
    )
    assert (api_l4.run_l4_script("health_monitor.py") is not None) is expected


def test_legacy_healthy_and_unhealthy_valid():
    report = health_report(legacy=True)
    assert api_l4._valid_health_report(report)
    report["domains"][0]["fresh"] = False
    report.update(healthy_count=0, unhealthy_count=1, health_rate="0.0%")
    assert api_l4._valid_health_report(report)


@pytest.mark.parametrize(
    "key,value", [("observed_document_domains", 0), ("complete", 1), ("observed_not_ready_domains", 0)]
)
def test_invalid_coverage_not_accepted(key, value):
    report = health_report(ready=False)
    report["coverage"][key] = value
    assert not api_l4._valid_health_report(report)


def test_timeout_is_unavailable(tmp_path, monkeypatch):
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    (scripts / "health_monitor.py").touch()
    monkeypatch.setattr(api_l4, "L4_KERNEL_DIR", tmp_path)

    def timeout(*args, **kwargs):
        raise subprocess.TimeoutExpired(args, 30)

    monkeypatch.setattr(api_l4.subprocess, "run", timeout)
    assert api_l4.get_l4_health()["data_quality"] == "unavailable"
