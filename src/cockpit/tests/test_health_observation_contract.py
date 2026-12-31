"""Read-only health summary evidence across split state and missing sources."""
from fastapi import FastAPI
from fastapi.testclient import TestClient

from cockpit.web import api_health


def _queue(root, count):
    directory = root / ".omo" / "tasks" / "active"
    directory.mkdir(parents=True)
    for index in range(count):
        (directory / f"{index}.yaml").write_text(f"id: {index}\n")
    return directory


def _read(monkeypatch, l4, signals, runtime, tasks):
    monkeypatch.setattr(api_health, "run_l4_script", lambda name, *_: l4 if name == "health_monitor.py" else signals)
    monkeypatch.setattr(api_health, "read_runtime_services", lambda: runtime)
    monkeypatch.setattr(api_health, "read_active_task_count", lambda: tasks)
    app = FastAPI()
    app.include_router(api_health.router)
    response = TestClient(app).get("/api/health/summary")
    assert response.status_code == 200
    return response.json()


def test_active_queue_call_time_a_b_a_no_fallback(monkeypatch, tmp_path):
    code = tmp_path / "code"
    a = tmp_path / "a"
    b = tmp_path / "b"
    _queue(code, 9)
    _queue(a, 2)
    _queue(b, 0)
    monkeypatch.setattr(api_health, "WORKSPACE_DIR", code)
    for root, expected in ((a, 2), (b, 0), (a, 2), (tmp_path / "missing", None)):
        monkeypatch.setenv("OMOSTATION_STATE_ROOT", str(root))
        assert api_health.read_active_task_count() == expected
    monkeypatch.delenv("OMOSTATION_STATE_ROOT")
    assert api_health.read_active_task_count() == 9
    assert not (tmp_path / "missing").exists()


def test_active_queue_rejects_outside_payload(monkeypatch, tmp_path):
    active = _queue(tmp_path / "state", 0)
    outside = tmp_path / "external.yaml"
    outside.write_text("id: external\n")
    (active / "external.yaml").symlink_to(outside)
    monkeypatch.setenv("OMOSTATION_STATE_ROOT", str(tmp_path / "state"))
    assert api_health.read_active_task_count() is None


def test_empty_observation_never_becomes_full_health_or_zero_requests(monkeypatch):
    l4 = {"schema": "l4-health-observation/v1", "total_domains": 0, "healthy_count": 0,
          "coverage": {"complete": False, "observed_document_domains": 0}, "data_quality": "unavailable"}
    data = _read(monkeypatch, l4, {"total_signals": 0}, [], 0)
    obs = data["observations"]
    assert obs["health_score"]["state"] == "unavailable"
    assert obs["health_score"]["value"] is None
    assert obs["today_requests"]["value"] is None
    assert obs["active_services"]["value"] is None
    assert obs["active_tasks"] == {"state": "observed", "source": "omo_active_queue", "value": 0}
    assert obs["health_score_change"]["value"] is None
    assert data["data_quality"] == "partial"


def test_partial_l4_uses_labeled_runtime_fallback_not_unknown_as_unhealthy(monkeypatch):
    l4 = {"schema": "l4-health-observation/v1", "total_domains": 100, "healthy_count": 1,
          "coverage": {"complete": False, "observed_document_domains": 1}, "data_quality": "degraded"}
    data = _read(monkeypatch, l4, {"total_signals": 37},
                 [{"status": "running", "port_listening": True}, {"status": "running", "port_listening": False}], None)
    assert data["observations"]["health_score"] == {"state": "observed", "source": "runtime_service_ratio", "value": 50}
    assert data["observations"]["active_services"]["value"] == {"active": 1, "total": 2}
    assert data["observations"]["today_requests"]["value"] is None
    assert data["observations"]["active_tasks"]["value"] is None
    assert data["data_quality"] == "partial"


def test_full_l4_uses_observed_document_denominator_and_zero_is_real(monkeypatch):
    l4 = {"schema": "l4-health-observation/v1", "total_domains": 14, "healthy_count": 2,
          "coverage": {"complete": True, "observed_document_domains": 4,
                       "declared_document_domains": 4, "unobserved_document_domains": 0},
          "data_quality": "live"}
    data = _read(monkeypatch, l4, {"today_requests": 0, "request_count": 99},
                 [{"port_listening": True}], 0)
    obs = data["observations"]
    assert obs["health_score"] == {"state": "observed", "source": "l4_document_freshness", "value": 50}
    assert obs["today_requests"] == {"state": "observed", "source": "l4_request_count", "value": 0}
    assert data["today_requests"] == 0
    assert data["data_quality"] == "complete"


def test_malformed_evidence_is_unavailable_not_server_error(monkeypatch):
    data = _read(monkeypatch, {"healthy_count": "bad", "total_domains": 0}, {"today_requests": "bad"},
                 [], None)
    assert data["data_quality"] == "unavailable"
    assert all(item["value"] is None for item in data["observations"].values())
