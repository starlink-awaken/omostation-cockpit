"""Strict, passive external coverage consumer, never runtime authority."""

import copy
import json
from datetime import UTC, datetime, timedelta

from fastapi import FastAPI
from fastapi.testclient import TestClient

from cockpit.web import api_health
from cockpit.web import work_agent_coverage as c

NOW = datetime(2026, 12, 31, 10, 0, tzinfo=UTC)
HEAD = "a" * 40
SCRIPT = "b" * 64


def envelope():
    at = NOW - timedelta(hours=2)
    return {
        "schema": c.SCHEMA,
        "generated_at": NOW.isoformat(),
        "scope": "PASSIVE_LOCAL_COUNT_ONLY",
        "provenance": {"source_head": HEAD, "script_sha256": SCRIPT},
        "registry": {"state": "CURRENT", "observed_at": at.isoformat(), "ttl_seconds": None, "expires_at": None},
        "snapshot": {
            "state": "CURRENT",
            "observed_at": at.isoformat(),
            "ttl_seconds": 86400,
            "expires_at": (at + timedelta(days=1)).isoformat(),
        },
        "coverage": dict(zip(c.KEYS, [2, 1, 1, 1, 1, 1, 0], strict=True)),
        "denominator_semantics": "declared_assets_not_required_probe_targets",
        "business_health": "UNKNOWN",
        "execution_authority": False,
    }


def project(data, now=NOW):
    return c.project(data, expected_head=HEAD, expected_script=SCRIPT, now=now)


def configured(root):
    return {
        "OMOSTATION_STATE_ROOT": str(root),
        "COCKPIT_WORK_AGENT_COVERAGE_SOURCE_HEAD": HEAD,
        "COCKPIT_WORK_AGENT_COVERAGE_SCRIPT_SHA256": SCRIPT,
    }


def test_original_expiry_not_generation_refresh():
    data = envelope()
    r = project(data)
    assert r["state"] == "OBSERVED" and r["coverage"]["declared_missing_count"] == 1
    assert r["business_health"] == "UNKNOWN" and r["execution_authority"] is False
    later = project(data, NOW + timedelta(hours=23))
    assert later["state"] == "STALE" and all(v is None for v in later["coverage"].values())
    assert later["expires_at"] == r["expires_at"]


def test_zero_counts_and_missing_registry_partial():
    data = envelope()
    data["coverage"] = dict.fromkeys(c.KEYS, 0)
    assert project(data)["coverage"]["current_successful_ssh_observation_count"] == 0
    data = envelope()
    data["registry"] = {"state": "MISSING", "observed_at": None, "ttl_seconds": None, "expires_at": None}
    for k in (
        "declared_asset_count",
        "declared_assets_in_selected_snapshot",
        "declared_assets_with_current_successful_ssh_observation",
        "declared_missing_count",
        "unexpected_snapshot_count",
    ):
        data["coverage"][k] = None
    result = project(data)
    assert result["state"] == "PARTIAL" and result["coverage"]["current_successful_ssh_observation_count"] == 1
    assert result["coverage"]["declared_missing_count"] is None


def test_forged_authority_denominator_and_bad_times_rejected():
    for change in ("authority", "extra", "denominator", "provenance", "future", "expiry", "bool"):
        data = envelope()
        if change == "authority":
            data["execution_authority"] = True
        elif change == "extra":
            data["private_field"] = "must never be exposed"
        elif change == "denominator":
            data["coverage"]["declared_missing_count"] = 0
        elif change == "provenance":
            data["provenance"]["source_head"] = "c" * 40
        elif change == "future":
            data["generated_at"] = (NOW + timedelta(days=1)).isoformat()
        elif change == "expiry":
            data["snapshot"]["expires_at"] = (NOW + timedelta(days=9)).isoformat()
        elif change == "bool":
            data["coverage"]["declared_asset_count"] = True
        result = project(data)
        assert result["state"] in {"NOT_MEASURED", "INVALID"} and all(v is None for v in result["coverage"].values())
        assert result["business_health"] == "UNKNOWN" and result["execution_authority"] is False
        assert "private_field" not in json.dumps(result)


def test_newer_invalid_snapshot_cannot_promote_previous_counts():
    data = envelope()
    data["snapshot"]["state"] = "INVALID"
    data["coverage"]["current_successful_ssh_observation_count"] = None
    data["coverage"]["declared_assets_with_current_successful_ssh_observation"] = None
    result = project(data)
    assert result["state"] == "NOT_MEASURED" and all(v is None for v in result["coverage"].values())


def test_explicit_state_read_only_and_no_implicit_fallback(tmp_path):
    p = tmp_path.joinpath(*c.RELATIVE)
    p.parent.mkdir(parents=True)
    p.write_text(json.dumps(envelope()))
    before = (p.read_bytes(), p.stat().st_mtime_ns)
    env = configured(tmp_path)
    assert c.read(env, NOW)["state"] == "OBSERVED"
    assert (p.read_bytes(), p.stat().st_mtime_ns) == before
    env.pop("OMOSTATION_STATE_ROOT")
    assert c.read(env, NOW)["reason"] == "STATE_ROOT_NOT_EXPLICIT"
    env = configured(tmp_path)
    env.pop("COCKPIT_WORK_AGENT_COVERAGE_SCRIPT_SHA256")
    assert c.read(env, NOW)["reason"] == "PRODUCER_IDENTITY_NOT_CONFIGURED"
    p.write_text('{"schema":"one","schema":"two"}')
    assert c.read(configured(tmp_path), NOW)["state"] == "NOT_MEASURED"


def test_symlink_and_oversized_inputs_do_not_produce_current(tmp_path):
    state = tmp_path / "state"
    state.mkdir()
    p = state.joinpath(*c.RELATIVE)
    p.parent.mkdir(parents=True)
    outside = tmp_path / "outside"
    outside.write_text(json.dumps(envelope()))
    p.symlink_to(outside)
    assert c.read(configured(state), NOW)["state"] == "NOT_MEASURED"
    p.unlink()
    p.write_text("x" * (c.MAX_BYTES + 1))
    assert c.read(configured(state), NOW)["state"] == "NOT_MEASURED"


def test_existing_health_score_and_quality_not_affected(monkeypatch):
    monkeypatch.setattr(api_health, "run_l4_script", lambda *_: None)
    monkeypatch.setattr(api_health, "read_runtime_services", lambda: [{"status": "running", "port_listening": True}])
    monkeypatch.setattr(api_health, "read_active_task_count", lambda: 0)
    monkeypatch.setattr(api_health, "read_work_agent_coverage", lambda: project(envelope()))
    app = FastAPI()
    app.include_router(api_health.router)
    response = TestClient(app).get("/api/health/summary")
    assert response.status_code == 200
    d = response.json()
    assert d["health_score"] == 100 and d["data_quality"] == "partial"
    assert d["external_observations"]["work_agent_coverage"]["state"] == "OBSERVED"
    assert "work_agent_coverage" not in d["observations"]


def test_nonregular_input_and_unverified_clock(tmp_path):
    location = tmp_path.joinpath(*c.RELATIVE)
    location.mkdir(parents=True)
    for _ in range(3):
        result = c.read(configured(tmp_path), NOW)
        assert result["reason"] == "INPUT_UNSAFE" and result["state"] == "NOT_MEASURED"
    assert project(envelope(), NOW.replace(tzinfo=None))["reason"] == "CLOCK_NOT_VERIFIED"
