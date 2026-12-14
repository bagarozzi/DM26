"""Swappable OpsProvider backends (MockSnapshotProvider vs. LiveHomelabProvider).

Isolates all external I/O (Loki, Prometheus, systemd, ZFS, filesystem, RAG) behind one
interface so the exact same FastMCP server runs offline in Google Colab and live on the
Ubuntu homelab server.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import time
from abc import ABC, abstractmethod
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx

from chores.mcp.config import DEFAULT_REPO_ROOT, PolicyConfig, Settings
from chores.mcp.http_client import HttpClientError, ReadOnlyHttpClient

RagRetrieverFn = Callable[[str, str | None, int], str]

_DEFAULT_MOCK_SERVICES: dict[str, str] = {
    "immich": (
        "immich.service - Immich Photo Stack\n"
        "   Active: active (running) — container immich_machine_learning Restarting "
        "(ExitCode 137 / OOMKilled 5m ago)"
    ),
    "jellyfin": "jellyfin.service - Jellyfin Media Server\n   Active: active (running) 14d",
    "homeassistant": "homeassistant.service - Home Assistant\n   Active: active (running) 14d",
    "esphome": "esphome.service - ESPHome Dashboard\n   Active: active (running) 14d",
    "alloy": "alloy.service - Grafana Alloy Collector\n   Active: active (running) 14d",
    "wg-easy": "wg-easy.service - WireGuard VPN\n   Active: active (running) 14d (1 active peer)",
    "nut": "nut-monitor.service - NUT UPS Monitor\n   Active: active (running) — UPS OL (100%)",
}

_DEFAULT_MOCK_LOKI: dict[str, list[str]] = {
    "immich": [
        (
            "2026-12-12T17:50:01Z level=info service=immich_machine_learning "
            "Loading CLIP ViT-B-32 model"
        ),
        (
            "2026-12-12T17:51:12Z level=warn service=immich_machine_learning "
            "High memory usage: 3.82 GiB / 4.00 GiB"
        ),
        (
            "2026-12-12T17:51:19Z level=error service=immich_machine_learning "
            "OOMKilled (ExitCode 137) under host memory pressure"
        ),
    ],
    "jellyfin": [
        (
            "2026-12-12T17:40:00Z level=info service=jellyfin "
            "QuickSync /dev/dri/renderD128 initialized"
        ),
    ],
    "nut": [
        "2026-12-12T17:00:00Z level=info service=nut ups.status=OL battery.charge=100",
    ],
}

_DEFAULT_MOCK_PROMETHEUS: dict[str, str] = {
    "memory": "node_memory_MemAvailable_bytes{instance=\"homelab\"} = 440401920 (~420 MiB)",
    "arc": "node_zfs_arc_size_bytes{instance=\"homelab\"} = 8375186227 (~7.8 GiB)",
    "nut": "network_ups_tools_battery_charge{ups=\"apc\"} = 100",
}

_DEFAULT_MOCK_ZFS: dict[str, str] = {
    "tank": (
        "  pool: tank\n"
        " state: ONLINE\n"
        "  scan: scrub repaired 0B in 04:12:10 with 0 errors\n"
        "config:\n"
        "  tank         ONLINE  0  0  0\n"
        "    mirror-0   ONLINE  0  0  0\n"
        "      sda      ONLINE  0  0  0\n"
        "      sdb      ONLINE  0  0  0\n\n"
        "NAME                USED   AVAIL  REFER  MOUNTPOINT\n"
        "tank                1.42T  2.10T    96K  /mnt/tank\n"
        "tank/immich          620G  2.10T   620G  /mnt/tank/immich\n"
        "tank/media           800G  2.10T   800G  /mnt/tank/media"
    )
}


class OpsProvider(ABC):
    """Abstract read-only provider interface for knowledge, host, and telemetry calls."""

    @abstractmethod
    def read_wiki(self, safe_path: Path) -> str:
        """Read a validated Markdown page from ``knowledge/wiki/``."""

    @abstractmethod
    def search_rag(self, query: str, tool: str | None, top_k: int) -> str:
        """Search the Vector RAG database for upstream tool docs/changelogs/CVEs."""

    @abstractmethod
    def list_dir(self, safe_path: Path) -> list[Path]:
        """List entries inside a policy-validated directory."""

    @abstractmethod
    def read_file(self, safe_path: Path, max_lines: int) -> str:
        """Read up to ``max_lines`` lines from a policy-validated file."""

    @abstractmethod
    def check_service_status(self, service: str, unit_name: str) -> str:
        """Return read-only status for an allowlisted service."""

    @abstractmethod
    def query_loki(self, service: str, logql_filter: str, minutes: int, limit: int) -> str:
        """Fetch recent logs for ``service`` from Loki."""

    @abstractmethod
    def query_prometheus(self, promql: str) -> str:
        """Execute a read-only instant PromQL query."""

    @abstractmethod
    def check_zfs_status(self, pool: str) -> str:
        """Return read-only ``zpool status`` and ``zfs list`` summary for ``pool``."""


class _BaseOpsProvider(OpsProvider):
    """Shared local filesystem, wiki, and RAG-hook logic for Mock and Live providers."""

    def __init__(
        self,
        settings: Settings,
        policy: PolicyConfig,
        *,
        repo_root: Path = DEFAULT_REPO_ROOT,
        rag_retriever: RagRetrieverFn | None = None,
    ) -> None:
        self.settings = settings
        self.policy = policy
        self.repo_root = repo_root.resolve()
        self._rag_retriever = rag_retriever

    def read_wiki(self, safe_path: Path) -> str:
        if not safe_path.exists():
            return f"NotFound: wiki page '{safe_path.name}' does not exist yet. Try 'index.md'."
        if not safe_path.is_file():
            return f"NotFound: '{safe_path.name}' is not a regular file."
        return safe_path.read_text(encoding="utf-8", errors="replace")

    def search_rag(self, query: str, tool: str | None, top_k: int) -> str:
        if self._rag_retriever is not None:
            return self._rag_retriever(query, tool, top_k)
        rag_db = self.settings.resolve_path(self.settings.paths.rag_db_path, self.repo_root)
        tool_hint = f" (tool={tool!r})" if tool else ""
        return (
            f"RAGNotReady: Vector DB at '{rag_db}' is not indexed/connected yet for "
            f"query={query!r}{tool_hint} (top_k={top_k}). "
            "Populate knowledge/rag_src/ and run 'uv run homelab-index' "
            "once the RAG pipeline is built."
        )

    def list_dir(self, safe_path: Path) -> list[Path]:
        if not safe_path.exists():
            raise FileNotFoundError(f"Directory does not exist: {safe_path}")
        if not safe_path.is_dir():
            raise NotADirectoryError(f"Path is not a directory: {safe_path}")
        return list(safe_path.iterdir())

    def read_file(self, safe_path: Path, max_lines: int) -> str:
        if not safe_path.exists():
            return f"NotFound: file '{safe_path}' does not exist."
        if not safe_path.is_file():
            return f"Error: '{safe_path}' is not a regular file."
        lines: list[str] = []
        truncated = False
        with safe_path.open("r", encoding="utf-8", errors="replace") as handle:
            for idx, line in enumerate(handle):
                if idx >= max_lines:
                    truncated = True
                    break
                lines.append(line.rstrip("\r\n"))
        if truncated:
            lines.append(f"... [file truncated at {max_lines} lines]")
        return "\n".join(lines)


class MockSnapshotProvider(_BaseOpsProvider):
    """Offline provider backed by ``data/mock_snapshots/*.json`` (with built-in defaults)."""

    def __init__(
        self,
        settings: Settings,
        policy: PolicyConfig,
        *,
        repo_root: Path = DEFAULT_REPO_ROOT,
        rag_retriever: RagRetrieverFn | None = None,
    ) -> None:
        super().__init__(settings, policy, repo_root=repo_root, rag_retriever=rag_retriever)
        self.snapshots_dir = settings.resolve_path(
            settings.paths.mock_snapshots_dir, self.repo_root
        )

    def _load_snapshot(self, filename: str) -> dict[str, Any] | None:
        path = self.snapshots_dir / filename
        if not path.exists():
            return None
        loaded: Any = json.loads(path.read_text(encoding="utf-8"))
        return loaded if isinstance(loaded, dict) else None

    def check_service_status(self, service: str, unit_name: str) -> str:
        snapshot = self._load_snapshot("service_status.json") or _DEFAULT_MOCK_SERVICES
        if service in snapshot:
            return str(snapshot[service])
        return f"{unit_name} — Active: active (running) [mock default]"

    def query_loki(self, service: str, logql_filter: str, minutes: int, limit: int) -> str:
        snapshot = self._load_snapshot("loki_logs.json") or _DEFAULT_MOCK_LOKI
        raw_lines = snapshot.get(service, [])
        lines = [str(item) for item in raw_lines] if isinstance(raw_lines, list) else []

        # Support basic LogQL line match filtering (e.g. '|= "OOM"') in mock mode
        match = re.search(r'\|=\s*"([^"]+)"', logql_filter)
        if match:
            needle = match.group(1).lower()
            lines = [line for line in lines if needle in line.lower()]
        elif logql_filter.strip() and not logql_filter.strip().startswith("|"):
            needle = logql_filter.strip().lower()
            lines = [line for line in lines if needle in line.lower()]

        if not lines:
            return f"No mock Loki logs found for service='{service}' in last {minutes}m."
        return "\n".join(lines[:limit])

    def query_prometheus(self, promql: str) -> str:
        snapshot = self._load_snapshot("prometheus_metrics.json") or _DEFAULT_MOCK_PROMETHEUS
        if promql in snapshot:
            return str(snapshot[promql])

        lowered = promql.lower()
        matches = [
            f"{key}: {val}"
            for key, val in snapshot.items()
            if key.lower() in lowered or any(tok in lowered for tok in key.lower().split("_"))
        ]
        if matches:
            return "\n".join(matches)
        return "\n".join(f"{k}: {v}" for k, v in snapshot.items())

    def check_zfs_status(self, pool: str) -> str:
        snapshot = self._load_snapshot("zfs_status.json") or _DEFAULT_MOCK_ZFS
        if pool in snapshot:
            return str(snapshot[pool])
        return f"No mock ZFS snapshot found for pool '{pool}'."


class LiveHomelabProvider(_BaseOpsProvider):
    """Production provider talking to live Loki/Prometheus HTTP APIs and read-only OS binaries."""

    def __init__(
        self,
        settings: Settings,
        policy: PolicyConfig,
        *,
        repo_root: Path = DEFAULT_REPO_ROOT,
        rag_retriever: RagRetrieverFn | None = None,
        loki_transport: httpx.BaseTransport | None = None,
        prometheus_transport: httpx.BaseTransport | None = None,
    ) -> None:
        super().__init__(settings, policy, repo_root=repo_root, rag_retriever=rag_retriever)
        ep = settings.endpoints
        self.loki_client = ReadOnlyHttpClient(
            ep.loki_url,
            service_label="Loki",
            timeout_sec=ep.http_timeout_sec,
            bearer_token=ep.loki_token,
            transport=loki_transport,
        )
        self.prometheus_client = ReadOnlyHttpClient(
            ep.prometheus_url,
            service_label="Prometheus",
            timeout_sec=ep.http_timeout_sec,
            bearer_token=ep.prometheus_token,
            transport=prometheus_transport,
        )

    def _run_readonly_cmd(self, argv: list[str]) -> str:
        binary = shutil.which(argv[0])
        if binary is None:
            return f"Unavailable: binary '{argv[0]}' is not installed on this host."

        resolved_argv = [binary, *argv[1:]]
        timeout = self.policy.telemetry.command_timeout_sec
        try:
            proc = subprocess.run(  # noqa: S603
                resolved_argv,
                shell=False,
                capture_output=True,
                text=True,
                timeout=timeout,
                check=False,
            )
        except subprocess.TimeoutExpired:
            return f"TimeoutError: command '{argv[0]}' exceeded {timeout}s timeout."

        output = (proc.stdout or "").strip()
        stderr = (proc.stderr or "").strip()
        if output and stderr:
            return f"{output}\n[stderr]\n{stderr}"
        return output or stderr or f"Command '{argv[0]}' exited with status {proc.returncode}."

    def check_service_status(self, service: str, unit_name: str) -> str:
        return self._run_readonly_cmd(
            ["systemctl", "status", "--no-pager", "--lines=25", unit_name]
        )

    def query_loki(self, service: str, logql_filter: str, minutes: int, limit: int) -> str:
        label = self.settings.endpoints.loki_service_label
        base_selector = f'{{{label}="{service}"}}'
        expr = f"{base_selector} {logql_filter.strip()}" if logql_filter.strip() else base_selector

        end_ns = time.time_ns()
        start_ns = end_ns - minutes * 60 * 1_000_000_000

        try:
            payload = self.loki_client.get_json(
                "/loki/api/v1/query_range",
                params={
                    "query": expr,
                    "start": start_ns,
                    "end": end_ns,
                    "limit": limit,
                    "direction": "backward",
                },
            )
        except HttpClientError as exc:
            return f"HttpError: {exc}"

        return _format_loki_response(payload, service=service, minutes=minutes)

    def query_prometheus(self, promql: str) -> str:
        try:
            payload = self.prometheus_client.get_json(
                "/api/v1/query",
                params={"query": promql},
            )
        except HttpClientError as exc:
            return f"HttpError: {exc}"

        return _format_prometheus_response(payload, promql=promql)

    def check_zfs_status(self, pool: str) -> str:
        status_out = self._run_readonly_cmd(["zpool", "status", pool])
        list_out = self._run_readonly_cmd(
            ["zfs", "list", "-r", "-H", "-o", "name,used,avail,refer,mountpoint", pool]
        )
        return f"=== zpool status {pool} ===\n{status_out}\n\n=== zfs list {pool} ===\n{list_out}"


def _format_loki_response(payload: dict[str, Any], *, service: str, minutes: int) -> str:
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


def _format_prometheus_response(payload: dict[str, Any], *, promql: str) -> str:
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
    """Instantiate either ``MockSnapshotProvider`` or ``LiveHomelabProvider`` based on settings."""
    if settings.mode == "live":
        return LiveHomelabProvider(
            settings, policy, repo_root=repo_root, rag_retriever=rag_retriever
        )
    return MockSnapshotProvider(
        settings, policy, repo_root=repo_root, rag_retriever=rag_retriever
    )
