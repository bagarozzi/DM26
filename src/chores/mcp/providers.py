"""Shared provider formatting/parsing helpers and ``create_provider`` factory.

Concrete provider classes live in ``chores.mcp.provider``:
- ``chores.mcp.provider.base`` (``OpsProvider``, ``BaseOpsProvider``)
- ``chores.mcp.provider.live`` (``LiveHomelabProvider``)
- ``chores.mcp.provider.mock`` (``MockSnapshotProvider``)
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from chores.mcp.config import (
    DEFAULT_REPO_ROOT,
    DockerInspectSection,
    PolicyConfig,
    Settings,
)
from chores.mcp.provider.base import (
    BaseOpsProvider,
    OpsProvider,
    ProviderCommandError,
    RagRetrieverFn,
)

__all__ = [
    "BaseOpsProvider",
    "OpsProvider",
    "ProviderCommandError",
    "RagRetrieverFn",
    "create_provider",
    "extract_safe_docker_inspect",
    "format_loki_response",
    "format_prometheus_response",
    "parse_ndjson_objects",
]


def _as_dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _as_list(value: Any) -> list[Any]:
    return value if isinstance(value, list) else []


def parse_ndjson_objects(raw_output: str, *, source: str) -> list[dict[str, Any]]:
    """Parse newline-delimited JSON objects (e.g. from ``docker ps --format '{{json .}}'``)."""
    rows: list[dict[str, Any]] = []
    for line in raw_output.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        try:
            obj: Any = json.loads(stripped)
        except ValueError as exc:
            raise ProviderCommandError(f"Failed to parse JSON line from {source}.") from exc
        if isinstance(obj, dict):
            rows.append(obj)
    return rows


def extract_safe_docker_inspect(obj: dict[str, Any], section: DockerInspectSection) -> str:
    """Extract only allowlisted non-secret fields from ``docker inspect`` (never ``Config.Env``)."""
    name = str(obj.get("Name", "")).lstrip("/")
    config = _as_dict(obj.get("Config"))
    state = _as_dict(obj.get("State"))
    host_cfg = _as_dict(obj.get("HostConfig"))

    match section:
        case DockerInspectSection.SUMMARY:
            health = _as_dict(state.get("Health"))
            restart_policy = _as_dict(host_cfg.get("RestartPolicy"))
            safe: dict[str, Any] = {
                "name": name,
                "image": config.get("Image"),
                "created": obj.get("Created"),
                "status": state.get("Status"),
                "running": state.get("Running"),
                "restarting": state.get("Restarting"),
                "oom_killed": state.get("OOMKilled"),
                "exit_code": state.get("ExitCode"),
                "started_at": state.get("StartedAt"),
                "restart_count": obj.get("RestartCount"),
                "restart_policy": restart_policy.get("Name"),
                "health_status": health.get("Status"),
            }
        case DockerInspectSection.MOUNTS:
            raw_mounts = _as_list(obj.get("Mounts"))
            safe = {
                "name": name,
                "mounts": [
                    {
                        "type": m.get("Type"),
                        "source": m.get("Source"),
                        "destination": m.get("Destination"),
                        "rw": m.get("RW"),
                    }
                    for m in raw_mounts
                    if isinstance(m, dict)
                ],
            }
        case DockerInspectSection.NETWORK:
            net_settings = _as_dict(obj.get("NetworkSettings"))
            raw_nets = _as_dict(net_settings.get("Networks"))
            safe = {
                "name": name,
                "network_mode": host_cfg.get("NetworkMode"),
                "ports": net_settings.get("Ports"),
                "networks": {
                    net_name: {
                        "ip_address": net_info.get("IPAddress"),
                        "gateway": net_info.get("Gateway"),
                        "aliases": net_info.get("Aliases"),
                    }
                    for net_name, net_info in raw_nets.items()
                    if isinstance(net_info, dict)
                },
            }
        case DockerInspectSection.RESOURCES:
            safe = {
                "name": name,
                "memory_limit_bytes": host_cfg.get("Memory"),
                "memory_reservation_bytes": host_cfg.get("MemoryReservation"),
                "nano_cpus": host_cfg.get("NanoCpus"),
                "cpu_shares": host_cfg.get("CpuShares"),
                "pids_limit": host_cfg.get("PidsLimit"),
                "devices": host_cfg.get("Devices"),
                "oom_killed": state.get("OOMKilled"),
                "exit_code": state.get("ExitCode"),
                "restart_count": obj.get("RestartCount"),
            }
        case DockerInspectSection.HEALTH:
            health = _as_dict(state.get("Health"))
            raw_log = _as_list(health.get("Log"))
            safe = {
                "name": name,
                "healthcheck": config.get("Healthcheck"),
                "status": health.get("Status"),
                "failing_streak": health.get("FailingStreak"),
                "recent_checks": raw_log[-5:],
            }

    return json.dumps(safe, indent=2)


def format_loki_response(payload: dict[str, Any], *, service: str, minutes: int) -> str:
    """Format Loki ``query_range`` JSON streams into chronological UTC timestamped lines."""
    data = payload.get("data")
    if not isinstance(data, dict):
        return f"Unexpected Loki response format for service='{service}'."

    streams = data.get("result")
    if not isinstance(streams, list) or not streams:
        return f"No Loki logs returned for service='{service}' in the last {minutes} minutes."

    entries: list[tuple[int, str]] = []
    for stream in streams:
        if not isinstance(stream, dict):
            continue
        values = stream.get("values")
        if not isinstance(values, list):
            continue
        for item in values:
            if isinstance(item, list) and len(item) >= 2:
                ts_ns = int(item[0])
                dt = datetime.fromtimestamp(ts_ns / 1_000_000_000, tz=UTC).strftime(
                    "%Y-%m-%dT%H:%M:%SZ"
                )
                entries.append((ts_ns, f"{dt} {item[1]}"))

    if not entries:
        return f"No Loki log lines matched for service='{service}' in the last {minutes} minutes."

    entries.sort(key=lambda pair: pair[0])
    return "\n".join(line for _, line in entries)


def format_prometheus_response(payload: dict[str, Any], *, promql: str) -> str:
    """Format Prometheus instant ``/api/v1/query`` JSON results into compact lines."""
    if payload.get("status") != "success":
        error_msg = payload.get("error", "unknown Prometheus error")
        return f"PrometheusError: {error_msg}"

    data = payload.get("data")
    if not isinstance(data, dict):
        return f"Unexpected Prometheus response for query '{promql}'."

    result_type = data.get("resultType", "")
    results = data.get("result")
    if not results:
        return f"No Prometheus samples returned for query '{promql}'."

    if result_type == "scalar" and isinstance(results, list) and len(results) >= 2:
        return f"{promql} = {results[1]}"

    if not isinstance(results, list):
        return str(results)

    lines: list[str] = []
    for sample in results:
        if not isinstance(sample, dict):
            continue
        metric = sample.get("metric", {})
        if isinstance(metric, dict):
            name = metric.get("__name__", "")
            labels = ", ".join(f'{k}="{v}"' for k, v in sorted(metric.items()) if k != "__name__")
            label_str = f"{name}{{{labels}}}" if labels else (name or promql)
        else:
            label_str = promql

        value = sample.get("value")
        if isinstance(value, list) and len(value) >= 2:
            lines.append(f"{label_str} = {value[1]}")
    return "\n".join(lines) if lines else f"No Prometheus values parsed for '{promql}'."


def create_provider(
    settings: Settings,
    policy: PolicyConfig,
    *,
    repo_root: Path = DEFAULT_REPO_ROOT,
    rag_retriever: RagRetrieverFn | None = None,
) -> OpsProvider:
    """Instantiate either ``LiveHomelabProvider`` or ``MockSnapshotProvider`` based on settings."""
    if settings.mode == "live":
        from chores.mcp.provider.live import LiveHomelabProvider

        return LiveHomelabProvider(
            settings, policy, repo_root=repo_root, rag_retriever=rag_retriever
        )

    from chores.mcp.provider.mock import MockSnapshotProvider

    return MockSnapshotProvider(
        settings, policy, repo_root=repo_root, rag_retriever=rag_retriever
    )
