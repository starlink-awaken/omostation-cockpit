"""Split-root task observation is authoritative and writes fail closed."""
from pathlib import Path

import pytest
import yaml
from fastapi import FastAPI
from fastapi.testclient import TestClient

from cockpit.web import api_tasks, api_tasks_common


def _task(root: Path, identifier: str) -> None:
    path = root / ".omo" / "tasks" / "planned" / f"{identifier}.yaml"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump({
        "id": identifier, "title": identifier, "description": "Synthetic fixture",
        "status": "pending", "created_at": "2026-01-01T00:00:00Z",
        "updated_at": "2026-01-01T00:00:00Z",
        "metadata": {"created_at": "2026-01-01T00:00:00Z"},
    }), encoding="utf-8")


def _files(root: Path) -> dict[str, bytes]:
    return {str(p.relative_to(root)): p.read_bytes() for p in root.rglob("*") if p.is_file()}


def _client(monkeypatch, workspace: Path, state: Path | None) -> TestClient:
    monkeypatch.setattr(api_tasks_common, "WORKSPACE_DIR", workspace)
    if state is None:
        monkeypatch.delenv("OMOSTATION_STATE_ROOT", raising=False)
    else:
        monkeypatch.setenv("OMOSTATION_STATE_ROOT", str(state))
    app = FastAPI()
    app.include_router(api_tasks.router)
    return TestClient(app)


def test_split_root_reads_real_state_and_does_not_touch_code_trees(tmp_path, monkeypatch):
    state = tmp_path / "state"
    a, b = tmp_path / "code_a", tmp_path / "code_b"
    b.mkdir()
    _task(state, "state-task")
    _task(a, "stale-decoy")
    before = {root: _files(root) for root in (state, a, b)}
    for workspace in (a, b, a):
        client = _client(monkeypatch, workspace, state)
        result = client.get("/api/tasks")
        assert result.status_code == 200
        assert [r["id"] for r in result.json()["items"]] == ["state-task"]
        assert result.json()["mutations_available"] is False
        assert client.get("/api/tasks/state-task").status_code == 200
        assert client.get("/api/tasks/stale-decoy").status_code == 404
        history = client.get("/api/tasks/state-task/history")
        assert history.status_code == 200
        assert history.json()["items"][0]["action"] == "created"
    assert {root: _files(root) for root in (state, a, b)} == before


@pytest.mark.parametrize("shape", ["missing", "file", "uninitialized", "escape"])
def test_explicit_unavailable_state_is_not_an_empty_list(tmp_path, monkeypatch, shape):
    code = tmp_path / "code"
    _task(code, "stale-decoy")
    state = tmp_path / "state"
    if shape == "file":
        state.write_text("not a root")
    elif shape == "uninitialized":
        state.mkdir()
    elif shape == "escape":
        state.mkdir()
        (state / ".omo").symlink_to(code / ".omo", target_is_directory=True)
    before = _files(code)
    client = _client(monkeypatch, code, state)
    for url in ("/api/tasks", "/api/tasks/stale-decoy", "/api/tasks/stale-decoy/history"):
        response = client.get(url)
        assert response.status_code == 503
    assert _files(code) == before


def test_split_root_mutation_fails_closed_before_body_validation(tmp_path, monkeypatch):
    state, code = tmp_path / "state", tmp_path / "code"
    _task(state, "state-task")
    _task(code, "stale-decoy")
    before = {root: _files(root) for root in (state, code)}
    client = _client(monkeypatch, code, state)
    # Intentionally invalid input; the state-plane fence must reject first.
    response = client.post("/api/tasks", json={})
    assert response.status_code == 503
    assert "read-only" in response.json()["detail"].lower()
    assert {root: _files(root) for root in (state, code)} == before


def test_legacy_unconfigured_root_keeps_task_listing(tmp_path, monkeypatch):
    _task(tmp_path, "legacy-task")
    client = _client(monkeypatch, tmp_path, None)
    result = client.get("/api/tasks")
    assert result.status_code == 200
    assert [r["id"] for r in result.json()["items"]] == ["legacy-task"]
    assert result.json()["mutations_available"] is True


def test_split_root_history_and_approval_projection_use_only_state(tmp_path, monkeypatch):
    import json

    code, state = tmp_path / "code", tmp_path / "state"
    _task(code, "state-task")
    _task(state, "state-task")
    approval_ref = "runtime/omo/approvals/synthetic.yaml"
    for root, marker in ((state, "requested"), (code, "stale-decoy")):
        record = root / ".omo" / "tasks" / "planned" / "state-task.yaml"
        task = yaml.safe_load(record.read_text())
        task.update({"human_approval_required": True, "approval_ref": approval_ref})
        record.write_text(yaml.safe_dump(task))
        approval = root / approval_ref
        approval.parent.mkdir(parents=True)
        approval.write_text(yaml.safe_dump({"approval_status": marker}))
        trail = root / "runtime" / "omo" / "_delivery" / "ingress" / "ingress-trail.jsonl"
        trail.parent.mkdir(parents=True)
        trail.write_text(json.dumps({"task_id": "state-task", "action": marker, "ts": "2026-01-01T01:00:00Z"}) + "\n")

    before = {root: _files(root) for root in (state, code)}
    client = _client(monkeypatch, code, state)
    detail = client.get("/api/tasks/state-task").json()
    assert detail["execution_contract"]["approval_state"] == "requested"
    assert detail["execution_contract"]["mutations_available"] is False
    assert "仅可读取" in detail["execution_contract"]["next_action"]
    history = client.get("/api/tasks/state-task/history").json()["items"]
    assert any(entry["action"] == "requested" for entry in history)
    assert not any(entry["action"] == "stale-decoy" for entry in history)
    assert {root: _files(root) for root in (state, code)} == before


def test_task_router_has_shared_state_fence_on_all_mutation_routes():
    routes = [route for route in api_tasks.router.routes if not route.methods.issubset({"GET", "HEAD", "OPTIONS"})]
    assert routes
    assert all(
        any(dependency.call is api_tasks_common._sync_task_workspace for dependency in route.dependant.dependencies)
        for route in routes
    )


def test_split_root_rejects_symlinked_queue_outside_state(tmp_path, monkeypatch):
    code, state = tmp_path / "code", tmp_path / "state"
    _task(code, "stale-decoy")
    (state / ".omo" / "tasks").mkdir(parents=True)
    (state / ".omo" / "tasks" / "planned").symlink_to(code / ".omo" / "tasks" / "planned", target_is_directory=True)
    before = _files(code)
    client = _client(monkeypatch, code, state)
    assert client.get("/api/tasks").status_code == 503
    assert _files(code) == before
