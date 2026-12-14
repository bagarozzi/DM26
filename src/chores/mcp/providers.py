"""Swappable OpsProvider backends (LiveHomelabProvider vs. MockSnapshotProvider).

Isolates all external I/O (Loki, Prometheus, systemd, Docker CLI, ZFS, filesystem, RAG)
behind one interface so the exact same FastMCP server runs live on the Ubuntu homelab
server and offline against mock snapshots during tests.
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

from chores.mcp.config import (
    DEFAULT_REPO_ROOT,
    DockerInspectSection,
    PolicyConfig,
    Settings,
)
from chores.mcp.http_client import HttpClientError, ReadOnlyHttpClient

RagRetrieverFn = Callable[[str, str | None, int], str]


class ProviderCommandError(Exception):
    """Raised when an underlying host command fails or returns unparseable output."""


_DEFAULT_MOCK_SERVICES: dict[str, str] = {
    "alloy.service": "alloy.service - Grafana Alloy Collector\n   Active: active (running) 14d",
    "nut-monitor.service": (
        "nut-monitor.service - NUT UPS Monitor\n   Active: active (running) — UPS OL (100%)"
    ),
    "docker.service": "docker.service - Docker Application Container Engine\n   Active: active",
}

_DEFAULT_MOCK_DOCKER_PS: list[dict[str, Any]] = [
    {
        "ID": "a1b2c3d4e5f6",
        "Names": "immich_machine_learning",
        "Image": "ghcr.io/immich-app/immich-machine-learning:release",
        "State": "restarting",
        "Status": "Restarting (137) 5 minutes ago",
        "Ports": "3003/tcp",
    },
    {
        "ID": "b2c3d4e5f6a1",
        "Names": "jellyfin",
        "Image": "jellyfin/jellyfin:latest",
        "State": "running",
        "Status": "Up 14 days (healthy)",
        "Ports": "8096/tcp",
    },
    {
        "ID": "c3d4e5f6a1b2",
        "Names": "wg-easy",
        "Image": "ghcr.io/wg-easy/wg-easy:latest",
        "State": "running",
        "Status": "Up 14 days (healthy)",
        "Ports": "0.0.0.0:51820->51820/udp",
    },
]

_DEFAULT_MOCK_DOCKER_STATS: list[dict[str, Any]] = [
    {
        "Name": "immich_machine_learning",
        "CPUPerc": "142.50%",
        "MemUsage": "3.82GiB / 4GiB",
        "MemPerc": "95.50%",
        "NetIO": "120MB / 18MB",
        "BlockIO": "4.2GB / 0B",
        "PIDs": "24",
    },
    {
        "Name": "jellyfin",
        "CPUPerc": "2.10%",
        "MemUsage": "410MiB / 16GiB",
        "MemPerc": "2.56%",
        "NetIO": "8.4GB / 120GB",
        "BlockIO": "12GB / 10MB",
        "PIDs": "32",
    },
    {
        "Name": "wg-easy",
        "CPUPerc": "0.15%",
        "MemUsage": "38MiB / 16GiB",
        "MemPerc": "0.24%",
        "NetIO": "1.2GB / 1.1GB",
        "BlockIO": "4MB / 2MB",
        "PIDs": "11",
    },
]

_DEFAULT_MOCK_DOCKER_INSPECT: dict[str, dict[str, Any]] = {
    "immich_machine_learning": {
        "Name": "/immich_machine_learning",
        "Created": "2026-11-28T10:00:00Z",
        "RestartCount": 4,
        "Config": {
            "Image": "ghcr.io/immich-app/immich-machine-learning:release",
            "Env": ["DB_PASSWORD=never_expose_me", "MACHINE_LEARNING_MODEL_TTL=300"],
        },
        "State": {
            "Status": "restarting",
            "Running": False,
            "Restarting": True,
            "OOMKilled": True,
            "ExitCode": 137,
            "StartedAt": "2026-12-12T17:45:00Z",
            "Health": {"Status": "unhealthy", "FailingStreak": 3, "Log": []},
        },
        "HostConfig": {
            "Memory": 4294967296,
            "MemoryReservation": 0,
            "NanoCpus": 2000000000,
            "RestartPolicy": {"Name": "unless-stopped"},
            "Devices": [],
        },
        "Mounts": [
            {
                "Type": "bind",
                "Source": "/mnt/pool/immich/model-cache",
                "Destination": "/cache",
                "RW": True,
            }
        ],
        "NetworkSettings": {
            "Networks": {"immich_default": {"IPAddress": "172.20.0.4", "Gateway": "172.20.0.1"}},
            "Ports": {"3003/tcp": None},
        },
    }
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
    "memory": 'node_memory_MemAvailable_bytes{instance="homelab"} = 440401920 (~420 MiB)',
    "arc": 'node_zfs_arc_size_bytes{instance="homelab"} = 8375186227 (~7.8 GiB)',
    "nut": 'network_ups_tools_battery_charge{ups="apc"} = 100',
}

_DEFAULT_MOCK_ZFS: dict[str, str] = {
    "pool": (
        "  pool: pool\n"
        " state: ONLINE\n"
        "  scan: scrub repaired 0B in 04:12:10 with 0 errors\n"
        "config:\n"
        "  pool         ONLINE  0  0  0\n"
        "    mirror-0   ONLINE  0  0  0\n"
        "      sda      ONLINE  0  0  0\n"
        "      sdb      ONLINE  0  0  0\n\n"
        "NAME                USED   AVAIL  REFER  MOUNTPOINT\n"
        "pool                1.42T  2.10T    96K  /mnt/pool\n"
        "pool/immich          620G  2.10T   620G  /mnt/pool/immich\n"
        "pool/media           800G  2.10T   800G  /mnt/pool/media"
    )
}


class OpsProvider(ABC):
    """Abstract read-only provider interface for knowledge, host, Docker, and telemetry calls."""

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
    def check_service_status(self, unit_name: str) -> str:
        """Return read-only systemd status for ``unit_name``."""

    @abstractmethod
    def list_docker_containers(self, *, include_stopped: bool) -> list[dict[str, Any]]:
        """Return parsed Docker container summary dicts (``docker ps``)."""

    @abstractmethod
    def get_docker_stats(self, container: str | None) -> list[dict[str, Any]]:
        """Return parsed Docker CPU/RAM/IO stats dicts (``docker stats --no-stream``)."""

    @abstractmethod
    def inspect_docker_container(self, container: str, section: DockerInspectSection) -> str:
        """Return a safe, env-stripped JSON/text view of a Docker container section."""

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

    def _load_snapshot_json(self, filename: str) -> Any:
        path = self.snapshots_dir / filename
        if not path.exists():
            return None
        return json.loads(path.read_text(encoding="utf-8"))

    def _load_snapshot(self, filename: str) -> dict[str, Any] | None:
        loaded = self._load_snapshot_json(filename)
        return loaded if isinstance(loaded, dict) else None

    def check_service_status(self, unit_name: str) -> str:
        snapshot = self._load_snapshot("service_status.json") or _DEFAULT_MOCK_SERVICES
        base = unit_name.removesuffix(".service")
        for key in (unit_name, base):
            if key in snapshot:
                return str(snapshot[key])
        return f"{unit_name} — Active: active (running) [mock default]"

    def list_docker_containers(self, *, include_stopped: bool) -> list[dict[str, Any]]:
        loaded = self._load_snapshot_json("docker_ps.json")
        rows: list[dict[str, Any]] = (
            loaded if isinstance(loaded, list) else list(_DEFAULT_MOCK_DOCKER_PS)
        )
        if include_stopped:
            return rows
        return [row for row in rows if str(row.get("State", "")).lower() == "running"]

    def get_docker_stats(self, container: str | None) -> list[dict[str, Any]]:
        loaded = self._load_snapshot_json("docker_stats.json")
        rows: list[dict[str, Any]] = (
            loaded if isinstance(loaded, list) else list(_DEFAULT_MOCK_DOCKER_STATS)
        )
        if container is None:
            return rows
        return [row for row in rows if str(row.get("Name", "")).lstrip("/") == container]

    def inspect_docker_container(self, container: str, section: DockerInspectSection) -> str:
        snapshot = self._load_snapshot("docker_inspect.json") or _DEFAULT_MOCK_DOCKER_INSPECT
        obj = snapshot.get(container)
        if not isinstance(obj, dict):
            return f"NotFound: no mock Docker inspect snapshot for container '{container}'."
        return _extract_safe_docker_inspect(obj, section)

    def query_loki(self, service: str, logql_filter: str, minutes: int, limit: int) -> str:
        snapshot = self._load_snapshot("loki_logs.json") or _DEFAULT_MOCK_LOKI
        raw_lines = snapshot.get(service, [])
        lines = [str(item) for item in raw_lines] if isinstance(raw_lines, list) else []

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

    def _exec_readonly_cmd(self, argv: list[str]) -> tuple[int, str, str]:
        binary = shutil.which(argv[0])
        if binary is None:
            raise ProviderCommandError(f"Binary '{argv[0]}' is not installed on this host.")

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
        except subprocess.TimeoutExpired as exc:
            raise ProviderCommandError(
                f"Command '{argv[0]}' exceeded {timeout}s timeout."
            ) from exc

        return proc.returncode, (proc.stdout or "").strip(), (proc.stderr or "").strip()

    def _run_readonly_cmd(self, argv: list[str]) -> str:
        try:
            returncode, output, stderr = self._exec_readonly_cmd(argv)
        except ProviderCommandError as exc:
            return f"CommandError: {exc}"

        if output and stderr:
            return f"{output}\n[stderr]\n{stderr}"
        return output or stderr or f"Command '{argv[0]}' exited with status {returncode}."

    def check_service_status(self, unit_name: str) -> str:
        return self._run_readonly_cmd(
            ["systemctl", "status", "--no-pager", "--lines=25", unit_name]
        )

    def list_docker_containers(self, *, include_stopped: bool) -> list[dict[str, Any]]:
        argv = ["docker", "ps"]
        if include_stopped:
            argv.append("-a")
        argv.extend(["--format", "{{json .}}"])

        returncode, stdout, stderr = self._exec_readonly_cmd(argv)
        if returncode != 0:
            raise ProviderCommandError(stderr or f"docker ps exited with status {returncode}")
        return _parse_ndjson_objects(stdout, source="docker ps")

    def get_docker_stats(self, container: str | None) -> list[dict[str, Any]]:
        argv = ["docker", "stats", "--no-stream", "--format", "{{json .}}"]
        if container is not None:
            argv.append(container)

        returncode, stdout, stderr = self._exec_readonly_cmd(argv)
        if returncode != 0:
            raise ProviderCommandError(stderr or f"docker stats exited with status {returncode}")
        return _parse_ndjson_objects(stdout, source="docker stats")

    def inspect_docker_container(self, container: str, section: DockerInspectSection) -> str:
        try:
            returncode, stdout, stderr = self._exec_readonly_cmd(["docker", "inspect", container])
        except ProviderCommandError as exc:
            return f"DockerError: {exc}"

        if returncode != 0:
            return f"DockerError: {stderr or f'docker inspect exited with status {returncode}'}"

        try:
            parsed: Any = json.loads(stdout)
        except ValueError:
            return f"DockerError: could not parse JSON output from docker inspect '{container}'."

        if not isinstance(parsed, list) or not parsed or not isinstance(parsed[0], dict):
            return f"NotFound: container '{container}' not found."
        return _extract_safe_docker_inspect(parsed[0], section)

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


def _parse_ndjson_objects(raw_output: str, *, source: str) -> list[dict[str, Any]]:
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


def _as_dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _as_list(value: Any) -> list[Any]:
    return value if isinstance(value, list) else []


def _extract_safe_docker_inspect(obj: dict[str, Any], section: DockerInspectSection) -> str:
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
    """Instantiate either ``LiveHomelabProvider`` or ``MockSnapshotProvider`` based on settings."""
    if settings.mode == "live":
        return LiveHomelabProvider(
            settings, policy, repo_root=repo_root, rag_retriever=rag_retriever
        )
    return MockSnapshotProvider(
        settings, policy, repo_root=repo_root, rag_retriever=rag_retriever
    )
