"""Passive Work-Agent coverage for the operator view; no collection or dispatch."""

from __future__ import annotations

import json
import os
import re
import stat
from contextlib import ExitStack
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path

SCHEMA = "work-agent.coverage-observation/v1"
RELATIVE = (".omo", "state", "runtime", "external-observations", "work-agent-coverage.json")
KEYS = (
    "declared_asset_count",
    "selected_snapshot_asset_count",
    "declared_assets_in_selected_snapshot",
    "current_successful_ssh_observation_count",
    "declared_assets_with_current_successful_ssh_observation",
    "declared_missing_count",
    "unexpected_snapshot_count",
)
STATES = {"CURRENT", "STALE", "FUTURE", "INVALID", "MISSING", "UNKNOWN"}
MAX_BYTES = 16 * 1024
TTL = 86400


def _empty(reason: str, state: str = "NOT_MEASURED") -> dict:
    return {
        "state": state,
        "reason": reason,
        "scope": "PASSIVE_LOCAL_COUNT_ONLY",
        "provenance_matched": False,
        "observed_at": None,
        "expires_at": None,
        "coverage": dict.fromkeys(KEYS),
        "denominator_semantics": "declared_assets_not_required_probe_targets",
        "business_health": "UNKNOWN",
        "execution_authority": False,
    }


def _time(value):
    if not isinstance(value, str) or len(value) > 40 or "T" not in value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return parsed.astimezone(UTC) if parsed.tzinfo is not None else None
    except (OverflowError, ValueError):
        return None


def _sha(value, length):
    return isinstance(value, str) and bool(re.fullmatch(r"[a-f0-9]{" + str(length) + r"}", value))


def _evidence(data, generated, ttl):
    if not isinstance(data, dict) or set(data) != {"state", "observed_at", "ttl_seconds", "expires_at"}:
        raise ValueError("EVIDENCE_SHAPE")
    state = data["state"]
    if not isinstance(state, str) or state not in STATES:
        raise ValueError("EVIDENCE_STATE")
    if data["ttl_seconds"] != ttl or (ttl is not None and type(data["ttl_seconds"]) is not int):
        raise ValueError("EVIDENCE_TTL")
    observed, expiry = _time(data["observed_at"]), _time(data["expires_at"])
    if (data["observed_at"] is not None and observed is None) or (data["expires_at"] is not None and expiry is None):
        raise ValueError("EVIDENCE_TIME")
    expected = observed + timedelta(seconds=ttl) if observed is not None and ttl is not None else None
    if expiry != expected:
        raise ValueError("EVIDENCE_EXPIRY")
    if state in {"CURRENT", "STALE", "FUTURE"}:
        if (
            observed is None
            or (state == "CURRENT" and (observed > generated or (expiry is not None and generated > expiry)))
            or (state == "STALE" and (expiry is None or generated <= expiry))
            or (state == "FUTURE" and observed <= generated)
        ):
            raise ValueError("EVIDENCE_CHRONOLOGY")
    return state, observed, expiry


def project(data, *, expected_head, expected_script, now):
    """Check exact provenance, denominator and original expiry. Never extend a TTL."""
    if not _sha(expected_head, 40) or not _sha(expected_script, 64):
        return _empty("PRODUCER_IDENTITY_NOT_CONFIGURED")
    if not isinstance(data, dict) or set(data) != {
        "schema",
        "generated_at",
        "scope",
        "provenance",
        "registry",
        "snapshot",
        "coverage",
        "denominator_semantics",
        "business_health",
        "execution_authority",
    }:
        return _empty("INVALID_ENVELOPE", "INVALID")
    if (
        data["schema"] != SCHEMA
        or data["scope"] != "PASSIVE_LOCAL_COUNT_ONLY"
        or data["denominator_semantics"] != "declared_assets_not_required_probe_targets"
        or data["business_health"] != "UNKNOWN"
        or data["execution_authority"] is not False
    ):
        return _empty("INVALID_AUTHORITY_OR_SCHEMA", "INVALID")
    if data["provenance"] != {"source_head": expected_head, "script_sha256": expected_script}:
        return _empty("PRODUCER_IDENTITY_MISMATCH")
    if not isinstance(now, datetime) or now.tzinfo is None:
        return _empty("CLOCK_NOT_VERIFIED")
    generated = _time(data["generated_at"])
    if generated is None or generated > now:
        return _empty("INVALID_GENERATED_AT", "INVALID")
    try:
        registry, _, _ = _evidence(data["registry"], generated, None)
        snapshot, observed, expiry = _evidence(data["snapshot"], generated, TTL)
        counts = data["coverage"]
        if (
            not isinstance(counts, dict)
            or set(counts) != set(KEYS)
            or any(v is not None and (type(v) is not int or not 0 <= v <= 1000) for v in counts.values())
        ):
            raise ValueError("COVERAGE_COUNTS")
        declared, selected, common, success, declared_success, missing, unexpected = (counts[k] for k in KEYS)
        if declared is not None and selected is not None:
            if (
                any(v is None for v in (common, missing, unexpected))
                or common + missing != declared
                or common + unexpected != selected
            ):
                raise ValueError("COVERAGE_DENOMINATOR")
        elif any(v is not None for v in (common, missing, unexpected)):
            raise ValueError("COVERAGE_DENOMINATOR")
        if snapshot == "CURRENT":
            if selected is None or success is None or success > selected:
                raise ValueError("COVERAGE_CURRENT_COUNT")
        elif success is not None:
            raise ValueError("COVERAGE_CURRENT_COUNT")
        if registry == "CURRENT" and snapshot == "CURRENT":
            if declared is None or declared_success is None or declared_success > success or declared_success > common:
                raise ValueError("COVERAGE_CURRENT_COUNT")
        elif declared_success is not None:
            raise ValueError("COVERAGE_CURRENT_COUNT")
    except (ValueError, OverflowError, TypeError):
        return _empty("INVALID_EVIDENCE", "INVALID")
    result = _empty("NONCURRENT_OBSERVATION")
    result["provenance_matched"] = True
    result["observed_at"] = observed.isoformat() if observed else None
    result["expires_at"] = expiry.isoformat() if expiry else None
    if snapshot == "CURRENT" and (observed is None or expiry is None or now > expiry):
        result.update(state="STALE", reason="OBSERVATION_EXPIRED")
    elif snapshot == "CURRENT":
        if registry == "CURRENT":
            result.update(state="OBSERVED", reason=None, coverage=dict(counts))
        else:
            partial = dict.fromkeys(KEYS)
            for key in ("selected_snapshot_asset_count", "current_successful_ssh_observation_count"):
                partial[key] = counts[key]
            result.update(state="PARTIAL", reason="REGISTRY_NOT_CURRENT", coverage=partial)
    elif snapshot == "STALE":
        result.update(state="STALE", reason="OBSERVATION_EXPIRED")
    return result


def _unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("DUPLICATE_JSON_KEY")
        result[key] = value
    return result


def _not_finite(_):
    raise ValueError("NON_FINITE_JSON")


def read(env=None, now=None):
    """Explicitly enabled, bounded local read; do not look at checkout state or invoke producers."""
    env = os.environ if env is None else env
    head = env.get("COCKPIT_WORK_AGENT_COVERAGE_SOURCE_HEAD")
    script = env.get("COCKPIT_WORK_AGENT_COVERAGE_SCRIPT_SHA256")
    if not _sha(head, 40) or not _sha(script, 64):
        return _empty("PRODUCER_IDENTITY_NOT_CONFIGURED")
    selected = env.get("OMOSTATION_STATE_ROOT")
    if not selected:
        return _empty("STATE_ROOT_NOT_EXPLICIT")
    root = Path(selected).expanduser()
    try:
        if not root.is_absolute() or root.resolve(strict=True) != root or not root.is_dir():
            return _empty("STATE_ROOT_UNVERIFIED")
        if not hasattr(os, "O_NOFOLLOW") or not hasattr(os, "O_DIRECTORY") or os.open not in os.supports_dir_fd:
            return _empty("SAFE_READ_UNSUPPORTED")
        directory_flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_DIRECTORY
        with ExitStack() as stack:
            parent = os.open(root, directory_flags)
            stack.callback(os.close, parent)
            for component in RELATIVE[:-1]:
                parent = os.open(component, directory_flags, dir_fd=parent)
                stack.callback(os.close, parent)
            fd = os.open(RELATIVE[-1], os.O_RDONLY | os.O_NOFOLLOW | getattr(os, "O_NONBLOCK", 0), dir_fd=parent)
            stack.callback(os.close, fd)
            before = os.fstat(fd)
            if not stat.S_ISREG(before.st_mode) or before.st_size > MAX_BYTES:
                return _empty("INPUT_UNSAFE")
            with os.fdopen(fd, "rb", closefd=False) as stream:
                raw = stream.read(MAX_BYTES + 1)
                after = os.fstat(fd)
                if (
                    len(raw) > MAX_BYTES
                    or len(raw) != before.st_size
                    or (before.st_size, before.st_mtime_ns, before.st_ino)
                    != (after.st_size, after.st_mtime_ns, after.st_ino)
                ):
                    return _empty("INPUT_CHANGED")
        data = json.loads(raw, object_pairs_hook=_unique, parse_constant=_not_finite)
    except FileNotFoundError:
        return _empty("INPUT_MISSING")
    except (OSError, ValueError, TypeError, RecursionError):
        return _empty("INPUT_UNAVAILABLE")
    return project(data, expected_head=head, expected_script=script, now=now or datetime.now(UTC))
