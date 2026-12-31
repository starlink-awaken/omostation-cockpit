"""Health Summary API endpoints.

提供系统健康概览数据。

Routes:
    GET /api/health/summary  → 系统健康概览
"""

from __future__ import annotations

import json
import stat
import subprocess
import sys
from pathlib import Path

from fastapi import APIRouter

from cockpit.compat import WORKSPACE_ROOT
from cockpit.env_resolver import get_state_root
from cockpit.web.work_agent_coverage import read as read_work_agent_coverage

router = APIRouter()

# L4-kernel 项目路径
WORKSPACE_DIR = WORKSPACE_ROOT
L4_KERNEL_DIR = WORKSPACE_DIR / "projects" / "l4-kernel"


def run_l4_script(script_name: str, args: list[str] | None = None) -> dict | None:
    """运行 L4-kernel 脚本并返回 JSON 结果。"""
    script_path = L4_KERNEL_DIR / "scripts" / script_name
    if not script_path.exists():
        return None

    cmd = [sys.executable, str(script_path)]
    if args:
        cmd.extend(args)

    try:
        result = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=30,
        )
        if result.returncode == 0:
            return json.loads(result.stdout)
        else:
            print(f"Script {script_name} failed: {result.stderr}")
            return None
    except (subprocess.TimeoutExpired, json.JSONDecodeError, Exception) as e:  # defensive fallback
        print(f"Error running {script_name}: {e}")
        return None


def read_runtime_services() -> list[dict]:
    """Read the runtime service probe without manufacturing a service count."""
    try:
        from cockpit.adapters.runtime import i0_services

        raw = i0_services() if i0_services else []
    except Exception as e:  # defensive fallback
        print(f"Runtime service probe failed: {e}")
        return []

    if isinstance(raw, dict):
        raw = raw.get("items") or raw.get("services") or []
    if not isinstance(raw, list):
        return []
    return [item for item in raw if isinstance(item, dict)]


def is_active_service(service: dict) -> bool:
    if type(service.get("port_listening")) is bool:
        return service["port_listening"]
    return service.get("status") in {"running", "active", "idle"} and service.get("health") not in {
        "unhealthy",
        "error",
        "unreachable",
    }


def read_active_task_count() -> int | None:
    """Count physical active-queue entries in the configured state plane, not checkout code."""
    try:
        root = get_state_root(WORKSPACE_DIR).resolve(strict=True)
        parent = root
        for part in (".omo", "tasks", "active"):
            current = (parent / part).resolve(strict=True)
            if not current.is_dir() or not current.is_relative_to(parent):
                return None
            parent = current
        count = 0
        for entry in parent.iterdir():
            if entry.suffix != ".yaml":
                continue
            resolved = entry.resolve(strict=True)
            if not resolved.is_relative_to(root):
                return None
            if stat.S_ISREG(resolved.stat().st_mode):
                count += 1
        return count
    except (OSError, RuntimeError, ValueError):
        return None


def _count(value: object) -> int | None:
    return value if type(value) is int and value >= 0 else None


def _observation(source: str, value: object) -> dict:
    return {"state": "observed" if value is not None else "unavailable", "source": source, "value": value}


def _l4_freshness(payload: object) -> int | None:
    """A complete observed document-domain denominator, never total system domains."""
    if not isinstance(payload, dict) or payload.get("schema") != "l4-health-observation/v1":
        return None
    coverage = payload.get("coverage")
    if not isinstance(coverage, dict) or coverage.get("complete") is not True or payload.get("data_quality") != "live":
        return None
    observed = _count(coverage.get("observed_document_domains"))
    declared = _count(coverage.get("declared_document_domains"))
    missing = _count(coverage.get("unobserved_document_domains"))
    healthy = _count(payload.get("healthy_count"))
    if not observed or declared != observed or missing != 0 or healthy is None or healthy > observed:
        return None
    return int(healthy / observed * 100)


@router.get("/api/health/summary")
def get_health_summary():
    """Read-only observation; nullable per-metric evidence accompanies legacy numbers."""
    # Synchronous endpoint lets FastAPI offload existing blocking probes rather than block its event loop.
    l4_data = run_l4_script("health_monitor.py", ["--output", "json"])
    signals_data = run_l4_script("signal_analysis.py", ["--hours", "24", "--output", "json"])
    runtime_services = read_runtime_services()
    reasons: list[str] = []

    service_count = None
    if runtime_services:
        service_count = {"active": sum(1 for service in runtime_services if is_active_service(service)),
                         "total": len(runtime_services)}
    else:
        reasons.append("runtime service probe unavailable")

    health_score = _l4_freshness(l4_data)
    health_source = "l4_document_freshness"
    if health_score is None:
        reasons.append("L4 health_monitor.py unavailable" if not l4_data else "L4 document observation incomplete")
        if service_count is not None:
            health_score = round(service_count["active"] / service_count["total"] * 100)
            health_source = "runtime_service_ratio"

    # signal_analysis currently emits signals, not request counts. Do not infer zero traffic.
    today_requests = None
    if isinstance(signals_data, dict):
        today_requests = _count(signals_data.get("today_requests", signals_data.get("request_count")))
    if today_requests is None:
        reasons.append("L4 request count unavailable")

    active_tasks = read_active_task_count()
    if active_tasks is None:
        reasons.append("OMO active queue unavailable")

    observations = {
        "health_score": _observation(health_source, health_score),
        "active_services": _observation("runtime_service_probe", service_count),
        "active_tasks": _observation("omo_active_queue", active_tasks),
        "today_requests": _observation("l4_request_count", today_requests),
        "health_score_change": _observation("unmeasured", None),
        "today_requests_change": _observation("unmeasured", None),
    }
    observed = sum(item["state"] == "observed" for key, item in observations.items() if not key.endswith("_change"))
    quality = "unavailable" if observed == 0 else "partial" if reasons else "complete"
    # Retain numeric legacy fields until all consumers migrate; observations are authoritative.
    return {
        "health_score": health_score if health_score is not None else 0,
        "health_score_change": 0,
        "active_services": service_count["active"] if service_count is not None else 0,
        "total_services": service_count["total"] if service_count is not None else 0,
        "active_tasks": active_tasks if active_tasks is not None else 0,
        "active_tasks_source": "omo" if active_tasks is not None else "unavailable",
        "today_requests": today_requests if today_requests is not None else 0,
        "today_requests_change": 0,
        "data_quality": quality,
        "degraded_reasons": reasons,
        "observations": observations,
        # Independent passive external coverage is not a service health numerator
        # or a dispatch/collection obligation and never affects legacy health score.
        "external_observations": {"work_agent_coverage": read_work_agent_coverage()},
    }
