from __future__ import annotations

from fastapi import FastAPI
from fastapi.testclient import TestClient

from cockpit.web import api_knowledge_actions


def _app() -> FastAPI:
    app = FastAPI()
    app.include_router(api_knowledge_actions.router)
    return app


def test_knowledge_action_operations_is_log_derived(monkeypatch, tmp_path):
    monkeypatch.delenv("OMOSTATION_STATE_ROOT", raising=False)
    projection = {"schema_version": "knowledge-action-operations/v1", "status": "live", "summary": {"task_count": 1}}
    calls = []

    def fake_build(omo_dir, *, scene_id=None):
        calls.append((omo_dir, scene_id))
        return projection

    monkeypatch.setattr(api_knowledge_actions, "_REPO_ROOT", tmp_path)
    monkeypatch.setattr(api_knowledge_actions, "build_knowledge_action_snapshot", fake_build)
    response = TestClient(_app()).get("/api/knowledge/action-operations?scene_id=engineering-delivery")

    assert response.status_code == 200
    assert response.json() == {"ok": True, "status": "live", "operations": projection}
    assert calls == [(tmp_path / ".omo", "engineering-delivery")]


def test_knowledge_action_receipt_removes_actor_ref(monkeypatch, tmp_path):
    monkeypatch.delenv("OMOSTATION_STATE_ROOT", raising=False)
    captured = []

    def fake_record(omo_dir, payload, *, actor):
        captured.append((omo_dir, payload, actor))
        return {"status": "recorded", "action": {"action_id": "knowledge-action:test"}}

    monkeypatch.setattr(api_knowledge_actions, "_REPO_ROOT", tmp_path)
    monkeypatch.setattr(api_knowledge_actions, "record_knowledge_action", fake_record)
    response = TestClient(_app()).post(
        "/api/knowledge/action-receipt",
        json={
            "action_kind": "retrieved",
            "query": "治理",
            "knowledge_refs": [{"ref": "kos:1"}],
            "actor_ref": "cockpit-ui://test",
        },
    )

    assert response.status_code == 200
    assert response.json()["status"] == "recorded"
    assert captured == [
        (
            tmp_path / ".omo",
            {"action_kind": "retrieved", "query": "治理", "knowledge_refs": [{"ref": "kos:1"}]},
            "cockpit-ui://test",
        )
    ]


def test_knowledge_action_receipt_reports_invalid_payload(monkeypatch):
    def fail_record(*_args, **_kwargs):
        raise ValueError("scene binding is required")

    monkeypatch.setattr(api_knowledge_actions, "record_knowledge_action", fail_record)
    response = TestClient(_app()).post("/api/knowledge/action-receipt", json={"action_kind": "task_created"})

    assert response.status_code == 200
    assert response.json()["status"] == "invalid"
    assert response.json()["error"] == "knowledge_action_invalid"


def test_receipts_use_explicit_state_across_release_roots(monkeypatch, tmp_path):
    """Standalone path contract: the write and read must select the same root."""
    import json

    release_a = tmp_path / "release-a"
    release_b = tmp_path / "release-b"
    state = tmp_path / "state"
    for directory in (release_a, release_b, state):
        directory.mkdir()
    monkeypatch.setenv("OMOSTATION_STATE_ROOT", str(state))

    def fake_record(omo_dir, payload, *, actor):
        log = omo_dir / "fixture.json"
        log.parent.mkdir(parents=True, exist_ok=True)
        action = {"action_id": "knowledge-action:fixture"}
        log.write_text(json.dumps(action))
        return {"status": "recorded", "action": action}

    def fake_build(omo_dir, *, scene_id=None):
        log = omo_dir / "fixture.json"
        return {"recent_actions": [json.loads(log.read_text())] if log.exists() else []}

    monkeypatch.setattr(api_knowledge_actions, "record_knowledge_action", fake_record)
    monkeypatch.setattr(api_knowledge_actions, "build_knowledge_action_snapshot", fake_build)
    monkeypatch.setattr(api_knowledge_actions, "_REPO_ROOT", release_a)
    client = TestClient(_app())
    result = client.post("/api/knowledge/action-receipt", json={"action_kind": "retrieved", "query": "fixture"})
    assert result.json()["ok"]
    expected = result.json()["action"]
    for root in (release_b, release_a):
        monkeypatch.setattr(api_knowledge_actions, "_REPO_ROOT", root)
        operations = client.get("/api/knowledge/action-operations").json()
        assert operations["operations"]["recent_actions"] == [expected]
        assert list(root.iterdir()) == []
    assert (state / ".omo" / "fixture.json").is_file()


def test_real_omo_receipt_survives_two_release_roots(monkeypatch, tmp_path):
    """Exact OMO integration when the sibling runtime is installed."""
    import pytest

    omo = pytest.importorskip("omo.knowledge_action")
    release_a = tmp_path / "release-a"
    release_b = tmp_path / "release-b"
    state = tmp_path / "state"
    for directory in (release_a, release_b, state):
        directory.mkdir()
    monkeypatch.setenv("OMOSTATION_STATE_ROOT", str(state))
    monkeypatch.setattr(api_knowledge_actions, "record_knowledge_action", omo.record_knowledge_action)
    monkeypatch.setattr(api_knowledge_actions, "build_knowledge_action_snapshot", omo.build_knowledge_action_snapshot)
    monkeypatch.setattr(api_knowledge_actions, "KnowledgeActionError", omo.KnowledgeActionError)
    monkeypatch.setattr(api_knowledge_actions, "_REPO_ROOT", release_a)
    payload = {"action_kind": "retrieved", "query": "isolated receipt fixture"}
    client = TestClient(_app())
    result = client.post("/api/knowledge/action-receipt", json=payload).json()
    assert result["ok"] and result["status"] == "recorded"
    action_id = result["action"]["action_id"]
    for root in (release_b, release_a):
        monkeypatch.setattr(api_knowledge_actions, "_REPO_ROOT", root)
        operations = client.get("/api/knowledge/action-operations").json()["operations"]
        assert operations["summary"]["action_count"] == 1
        assert operations["recent_actions"][0]["action_id"] == action_id
        retry = client.post("/api/knowledge/action-receipt", json=payload).json()
        assert retry["status"] == "deduplicated"
        assert retry["action"]["action_id"] == action_id
        assert list(root.iterdir()) == []
    log = state / ".omo" / omo.KNOWLEDGE_ACTION_LOG
    assert len(log.read_text().splitlines()) == 1


def test_state_root_resolves_at_the_time_of_call(monkeypatch, tmp_path):
    roots = [tmp_path / "state-one", tmp_path / "state-two"]
    for root in roots:
        root.mkdir()
    monkeypatch.setattr(api_knowledge_actions, "_REPO_ROOT", tmp_path / "release")
    calls = []
    monkeypatch.setattr(api_knowledge_actions, "build_knowledge_action_snapshot",
                        lambda omo_dir, **kw: calls.append(omo_dir) or {})
    client = TestClient(_app())
    for state in roots:
        monkeypatch.setenv("OMOSTATION_STATE_ROOT", str(state))
        assert client.get("/api/knowledge/action-operations").json()["ok"]
    assert calls == [root / ".omo" for root in roots]

def test_invalid_explicit_state_does_not_fall_back_to_code_root(monkeypatch, tmp_path):
    code = tmp_path / "release"
    code.mkdir()
    invalid = tmp_path / "not-directory"
    invalid.write_text("fixture")
    monkeypatch.setenv("OMOSTATION_STATE_ROOT", str(invalid))
    monkeypatch.setattr(api_knowledge_actions, "_REPO_ROOT", code)

    def unexpected(*args, **kwargs):
        raise AssertionError("invalid state root must not reach the receipt store")

    monkeypatch.setattr(api_knowledge_actions, "record_knowledge_action", unexpected)
    monkeypatch.setattr(api_knowledge_actions, "build_knowledge_action_snapshot", unexpected)
    client = TestClient(_app())
    result = client.post("/api/knowledge/action-receipt", json={"action_kind": "retrieved"})
    assert result.json()["status"] == "unavailable"
    operations = client.get("/api/knowledge/action-operations").json()
    assert operations["status"] == "unavailable"
    assert list(code.iterdir()) == []
    # A missing explicit root should not be created by an API request either.
    missing = tmp_path / "missing-state"
    monkeypatch.setenv("OMOSTATION_STATE_ROOT", str(missing))
    assert client.get("/api/knowledge/action-operations").json()["status"] == "unavailable"
    assert client.post("/api/knowledge/action-receipt", json={"action_kind": "retrieved"}).json()["status"] == "unavailable"
    assert not missing.exists()
