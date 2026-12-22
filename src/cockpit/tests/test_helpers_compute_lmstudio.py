"""Read-only LM Studio runtime discovery for the compute dashboard."""

import json
from pathlib import Path

import pytest

from cockpit.dashboard.helpers_compute import _read_lmstudio_catalog, _read_magpie_runtime


class _Response:
    def __init__(self, payload: object):
        self._payload = json.dumps(payload).encode("utf-8")

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def read(self):
        return self._payload


def test_lmstudio_catalog_distinguishes_loaded_instance(monkeypatch):
    payload = {
        "models": [
            {
                "id": "qwen4-35b-a3b-splash",
                "architecture": "qwen4_moe",
                "size_bytes": 30_421_598_262,
                "context_length": 1_048_576,
                "engine": "splash",
                "loaded_instances": [{"id": "instance-1"}],
            },
            {
                "id": "qwen4-35b-a3b-dflash2",
                "architecture": "qwen4_moe",
                "loaded_instances": [],
            },
        ]
    }
    monkeypatch.setattr(
        "urllib.request.urlopen",
        lambda request, timeout: _Response(payload),
    )

    result = _read_lmstudio_catalog()

    assert result["status"] == "fresh"
    assert result["catalog_count"] == 2
    assert result["loaded_count"] == 1
    assert result["models"][0]["status"] == "loaded"
    assert result["models"][0]["loaded_instance_count"] == 1
    assert result["models"][1]["status"] == "catalog"


def test_lmstudio_catalog_ignores_malformed_loaded_instance(monkeypatch):
    monkeypatch.setattr(
        "urllib.request.urlopen",
        lambda request, timeout: _Response(
            {"models": [{"id": "qwen4-splash", "loaded_instances": [{"engine": "splash"}, "bad"]}]}
        ),
    )

    result = _read_lmstudio_catalog()

    assert result["loaded_count"] == 0
    assert result["models"][0]["status"] == "catalog"
    assert result["models"][0]["loaded_instance_count"] == 0


def test_lmstudio_catalog_timeout_is_non_fatal(monkeypatch):
    def fail(_request, timeout):
        raise TimeoutError("fixture timeout")

    monkeypatch.setattr("urllib.request.urlopen", fail)

    result = _read_lmstudio_catalog()

    assert result["status"] == "unreachable"
    assert result["loaded_count"] == 0
    assert result["models"] == []
    assert result["error"] == "TimeoutError"


def test_lmstudio_catalog_rejects_invalid_shape(monkeypatch):
    monkeypatch.setattr(
        "urllib.request.urlopen",
        lambda request, timeout: _Response({"models": {"id": "wrong-shape"}}),
    )

    result = _read_lmstudio_catalog()

    assert result["status"] == "invalid"
    assert result["error"] == "models_not_list"


def test_lmstudio_catalog_blocks_non_loopback_endpoint(monkeypatch):
    monkeypatch.setenv("COCKPIT_LMSTUDIO_API_BASE_URL", "https://example.test:1234")

    result = _read_lmstudio_catalog()

    assert result["status"] == "blocked"
    assert result["error"] == "non_loopback_endpoint"


def test_magpie_runtime_reads_catalog_and_quotas(monkeypatch):
    responses = {
        "/v1/models": {"data": [{"id": "router-brain", "display_name": "Router Brain"}]},
        "/v1/magpie/quotas?kept=1": {"data": [{"provider": "codex"}, {"provider": "grok"}]},
    }

    def fake_urlopen(request, timeout):
        return _Response(responses[request.full_url.removeprefix("http://127.0.0.1:3425")])

    monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)

    result = _read_magpie_runtime()

    assert result["status"] == "fresh"
    assert result["catalog_count"] == 1
    assert result["quota_count"] == 2
    assert result["providers"] == ["codex", "grok"]
    assert result["replacements"] == {"cc-switch": "magpie", "codexbar": "magpie"}
    assert result["models"][0]["inference_qualified"] is None


def test_magpie_runtime_blocks_non_loopback_endpoint(monkeypatch):
    monkeypatch.setenv("MAGPIE_BASE_URL", "https://example.test:3425")

    result = _read_magpie_runtime()

    assert result["status"] == "blocked"
    assert result["error"] == "non_loopback_endpoint"


def test_load_compute_marks_magpie_node_active(monkeypatch, tmp_path: Path):
    from cockpit.dashboard.helpers import load_compute

    runtime_home = tmp_path / "runtime"
    quota_path = runtime_home / "data" / "llm_quota_summary.json"
    cost_path = runtime_home / "data" / "llm_cost.jsonl"
    provider_plane_path = tmp_path / ".omo" / "state" / "provider-plane.yaml"
    quota_path.parent.mkdir(parents=True)
    provider_plane_path.parent.mkdir(parents=True)
    quota_path.write_text("{}", encoding="utf-8")
    cost_path.write_text("", encoding="utf-8")
    provider_plane_path.write_text("{}", encoding="utf-8")
    monkeypatch.setattr("cockpit.dashboard.constants.LLM_QUOTA_SUMMARY_PATH", quota_path)
    monkeypatch.setattr("cockpit.dashboard.constants.LLM_COST_LOG_PATH", cost_path)
    monkeypatch.setattr("cockpit.dashboard.constants.PROVIDER_PLANE_PATH", provider_plane_path)
    monkeypatch.setattr(
        "cockpit.dashboard.helpers_compute._read_lmstudio_catalog",
        lambda: {
            "endpoint": "http://127.0.0.1:1234/api/v1/models",
            "status": "unreachable",
            "catalog_count": 0,
            "loaded_count": 0,
            "models": [],
        },
    )
    monkeypatch.setattr(
        "cockpit.dashboard.helpers_compute._read_magpie_runtime",
        lambda: {
            "endpoint": "http://127.0.0.1:3425",
            "status": "fresh",
            "catalog_count": 378,
            "quota_count": 27,
            "models": [],
            "providers": ["codex"],
            "replacements": {"cc-switch": "magpie", "codexbar": "magpie"},
        },
    )

    result = load_compute()

    node = next(item for item in result["topology"] if item["id"] == "cloud-magpie")
    assert node["active"] is True
    assert result["magpie"]["catalog_count"] == 378
    assert result["live_runtime"]["magpie"]["quota_count"] == 27


def test_load_compute_marks_lmstudio_node_active_for_loaded_model(monkeypatch, tmp_path: Path):
    from cockpit.dashboard.helpers import load_compute

    runtime_home = tmp_path / "runtime"
    quota_path = runtime_home / "data" / "llm_quota_summary.json"
    cost_path = runtime_home / "data" / "llm_cost.jsonl"
    provider_plane_path = tmp_path / ".omo" / "state" / "provider-plane.yaml"
    quota_path.parent.mkdir(parents=True)
    provider_plane_path.parent.mkdir(parents=True)
    quota_path.write_text("{}", encoding="utf-8")
    cost_path.write_text("", encoding="utf-8")
    provider_plane_path.write_text("{}", encoding="utf-8")
    monkeypatch.setattr("cockpit.dashboard.constants.LLM_QUOTA_SUMMARY_PATH", quota_path)
    monkeypatch.setattr("cockpit.dashboard.constants.LLM_COST_LOG_PATH", cost_path)
    monkeypatch.setattr("cockpit.dashboard.constants.PROVIDER_PLANE_PATH", provider_plane_path)
    monkeypatch.setattr(
        "cockpit.dashboard.helpers_compute._read_lmstudio_catalog",
        lambda: {
            "endpoint": "http://127.0.0.1:1234/api/v1/models",
            "status": "fresh",
            "observed_at": "2026-12-22T11:00:00+00:00",
            "catalog_count": 2,
            "loaded_count": 1,
            "models": [
                {"model_id": "qwen4-splash", "status": "loaded", "loaded_instance_count": 1},
                {"model_id": "qwen4-dflash", "status": "catalog", "loaded_instance_count": 0},
            ],
        },
    )

    result = load_compute()

    node = next(item for item in result["topology"] if item["id"] == "y7000p-lmstudio")
    assert node["active"] is True
    assert result["live_runtime"]["loaded_models"][0]["inference_qualified"] is None
    assert result["live_runtime"]["catalog_models"][0]["inference_qualified"] is None


@pytest.mark.parametrize("runtime_status", ["unreachable", "invalid", "blocked"])
def test_load_compute_keeps_lmstudio_node_inactive_on_bad_runtime_snapshot(
    monkeypatch, tmp_path: Path, runtime_status: str
):
    from cockpit.dashboard.helpers import load_compute

    runtime_home = tmp_path / "runtime"
    quota_path = runtime_home / "data" / "llm_quota_summary.json"
    cost_path = runtime_home / "data" / "llm_cost.jsonl"
    provider_plane_path = tmp_path / ".omo" / "state" / "provider-plane.yaml"
    quota_path.parent.mkdir(parents=True)
    provider_plane_path.parent.mkdir(parents=True)
    quota_path.write_text("{}", encoding="utf-8")
    cost_path.write_text("", encoding="utf-8")
    provider_plane_path.write_text("{}", encoding="utf-8")
    monkeypatch.setattr("cockpit.dashboard.constants.LLM_QUOTA_SUMMARY_PATH", quota_path)
    monkeypatch.setattr("cockpit.dashboard.constants.LLM_COST_LOG_PATH", cost_path)
    monkeypatch.setattr("cockpit.dashboard.constants.PROVIDER_PLANE_PATH", provider_plane_path)
    monkeypatch.setattr(
        "cockpit.dashboard.helpers_compute._read_lmstudio_catalog",
        lambda: {
            "endpoint": "http://127.0.0.1:1234/api/v1/models",
            "status": runtime_status,
            "observed_at": "2026-12-22T11:00:00+00:00",
            "catalog_count": 0,
            "loaded_count": 0,
            "models": [],
        },
    )

    result = load_compute()

    node = next(item for item in result["topology"] if item["id"] == "y7000p-lmstudio")
    assert node["active"] is False
    assert result["live_runtime"]["loaded_models"] == []
