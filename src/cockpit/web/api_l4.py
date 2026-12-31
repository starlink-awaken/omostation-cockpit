"""L4 Domain Health API endpoints.

提供 L4 域健康状态、趋势分析和信号分析的 API 接口。

Routes:
    GET /api/l4/health      → L4 域健康状态
    GET /api/l4/trend       → 历史趋势分析
    GET /api/l4/signals     → 跨域信号分析
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

from fastapi import APIRouter

from cockpit.compat import WORKSPACE_ROOT

router = APIRouter()

# L4-kernel 项目路径由兼容层解析，支持非默认 Workspace 根目录。
WORKSPACE_DIR = WORKSPACE_ROOT
L4_KERNEL_DIR = WORKSPACE_DIR / "projects" / "l4-kernel"
L4_CONFIG_PATH = L4_KERNEL_DIR / "l4_domain_paths.toml"


def _valid_health_report(data: object) -> bool:
    """Reject malformed output while retaining completed non-ready observations."""
    if not isinstance(data, dict):
        return False
    count_keys = ("total_domains", "document_domains", "healthy_count", "unhealthy_count")
    if any(type(data.get(k)) is not int or data[k] < 0 for k in count_keys):
        return False
    if not isinstance(data.get("timestamp"), str) or not isinstance(data.get("health_rate"), str):
        return False
    domains = data.get("domains")
    if not isinstance(domains, list) or not len(domains) <= data["document_domains"] <= data["total_domains"]:
        return False
    seen = set()
    for row in domains:
        if not isinstance(row, dict) or not isinstance(row.get("id"), str) or not row["id"] or row["id"] in seen:
            return False
        if any(type(row.get(key)) is not bool for key in ("fresh", "exists", "has_state", "has_status")):
            return False
        if type(row.get("issue_count")) is not int or row["issue_count"] < 0:
            return False
        if type(row.get("signal_count")) is not int or row["signal_count"] < 0:
            return False
        if not isinstance(row.get("name"), str):
            return False
        if not isinstance(row.get("capabilities"), list) or not all(
            isinstance(capability, str) for capability in row["capabilities"]
        ):
            return False
        if not isinstance(row.get("issues"), list) or not all(
            isinstance(issue, dict) and isinstance(issue.get("level"), str) and isinstance(issue.get("message"), str)
            for issue in row["issues"]
        ):
            return False
        if len(row["issues"]) != row["issue_count"]:
            return False
        seen.add(row["id"])
    if data["healthy_count"] != sum(1 for row in domains if row["fresh"]):
        return False
    if data["healthy_count"] + data["unhealthy_count"] != len(domains):
        return False
    # Legacy reports did not carry quality or coverage. Validate the optional
    # v1 producer envelope rather than accepting a coincidental nonzero exit.
    quality = data.get("data_quality")
    if quality is not None and quality not in ("live", "available", "degraded", "unavailable"):
        return False
    if "schema" not in data:
        return "coverage" not in data and "unobserved_domains" not in data
    if data["schema"] != "l4-health-observation/v1":
        return False
    coverage = data.get("coverage")
    missing = data.get("unobserved_domains")
    if not isinstance(coverage, dict) or not isinstance(missing, list):
        return False
    missing_ids = set()
    for row in missing:
        if not isinstance(row, dict) or not isinstance(row.get("id"), str) or not row["id"]:
            return False
        if (
            row["id"] in seen
            or row["id"] in missing_ids
            or row.get("reason") not in ("path_unavailable", "freshness_unavailable", "observation_failed")
        ):
            return False
        missing_ids.add(row["id"])
    declared = data["document_domains"]
    if len(missing_ids) + len(seen) != declared:
        return False

    def row_ready(row: dict) -> bool:
        return row["exists"] and row["fresh"] and row["issue_count"] == 0 and row["has_state"] and row["has_status"]

    if any(
        type(row.get("observation_ready")) is not bool or row["observation_ready"] != row_ready(row) for row in domains
    ):
        return False
    ready = sum(1 for row in domains if row_ready(row))
    expected = {
        "declared_document_domains": declared,
        "observed_document_domains": len(seen),
        "unobserved_document_domains": len(missing_ids),
        "observed_ready_domains": ready,
        "observed_not_ready_domains": len(seen) - ready,
        "complete": declared > 0 and len(seen) == declared,
    }
    if coverage != expected:
        return False
    if any(type(coverage[k]) is not type(value) for k, value in expected.items()):
        return False
    reasons = data.get("degraded_reasons")
    if not isinstance(reasons, list) or not all(isinstance(reason, str) for reason in reasons):
        return False
    required_state_missing = any(not row["has_state"] or not row["has_status"] for row in domains)
    expected_quality = "unavailable" if not seen else "degraded" if missing_ids or required_state_missing else "live"
    return quality == expected_quality


def run_l4_script(script_name: str, args: list[str] | None = None) -> dict | None:
    """Run a fixed L4 observation producer; exit 1 may be a valid health report."""
    if script_name not in {"health_monitor.py", "health_trend.py", "signal_analysis.py"}:
        return None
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
        # health_monitor's exit 1 is a completed non-ready/incomplete report,
        # not by itself an execution failure. Other scripts retain exit 0 only.
        health = script_name == "health_monitor.py"
        if result.returncode != 0 and not (health and result.returncode == 1):
            print(f"Script {script_name} failed (exit={result.returncode})")
            return None
        data = json.loads(result.stdout)
        if not isinstance(data, dict) or not data:
            return None
        if health:
            if not _valid_health_report(data):
                return None
            if result.returncode == 1 and not (
                data["unhealthy_count"] > 0
                or data.get("data_quality") in ("degraded", "unavailable")
                or data.get("coverage", {}).get("observed_not_ready_domains", 0) > 0
            ):
                # A successful-looking payload paired with exit 1 is ambiguous.
                return None
        return data
    except (subprocess.TimeoutExpired, json.JSONDecodeError, OSError, ValueError, TypeError):
        # Do not copy raw subprocess stderr or local content into API logs.
        print(f"Script {script_name} observation unavailable")
        return None


def _unavailable_payload(script_name: str, shape: dict) -> dict:
    return {
        **shape,
        "data_quality": "unavailable",
        "source": "l4-kernel-script",
        "degraded_reasons": [
            f"L4 {script_name} unavailable",
            f"缺少或未加载 L4 路径配置：{L4_CONFIG_PATH}",
        ],
        "configuration": {
            "path": str(L4_CONFIG_PATH),
            "exists": L4_CONFIG_PATH.exists(),
            "next_action": "按 l4-kernel 的 [domain_paths] 契约补齐本机路径，再重试。",
        },
    }


def _live_payload(data: dict) -> dict:
    return {**data, "data_quality": data.get("data_quality", "live"), "source": "l4-kernel-script"}


# Synchronous FastAPI handlers run the bounded subprocess in the request
# threadpool rather than blocking the ASGI event loop.
@router.get("/api/l4/health")
def get_l4_health():
    """获取 L4 域健康状态。"""
    data = run_l4_script("health_monitor.py", ["--output", "json"])
    if data:
        return _live_payload(data)
    else:
        return _unavailable_payload(
            "health_monitor.py",
            {
                "timestamp": "",
                "total_domains": 0,
                "document_domains": 0,
                "domains": [],
                "healthy_count": 0,
                "unhealthy_count": 0,
                "health_rate": "N/A",
            },
        )


@router.get("/api/l4/trend")
def get_l4_trend():
    """获取 L4 域历史趋势分析。"""
    data = run_l4_script("health_trend.py", ["--days", "7", "--output", "json"])
    if data:
        return _live_payload(data)
    else:
        return _unavailable_payload(
            "health_trend.py",
            {
                "total_records": 0,
                "date_range": {"start": None, "end": None},
                "trends": {},
                "anomalies": [],
            },
        )


@router.get("/api/l4/signals")
def get_l4_signals():
    """获取 L4 域跨域信号分析。"""
    data = run_l4_script("signal_analysis.py", ["--hours", "72", "--output", "json"])
    if data:
        return _live_payload(data)
    else:
        return _unavailable_payload(
            "signal_analysis.py",
            {
                "total_signals": 0,
                "by_domain": {},
                "by_type": {},
                "patterns": [],
                "risks": [],
            },
        )
