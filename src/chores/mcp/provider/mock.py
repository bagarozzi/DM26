"""Offline ``MockSnapshotProvider`` backed by ``data/mock_snapshots/*.json``."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from chores.mcp.config import (
    DEFAULT_REPO_ROOT,
    DockerInspectSection,
    PolicyConfig,
    Settings,
)
from chores.mcp.provider.base import BaseOpsProvider, RagRetrieverFn
from chores.mcp.providers import extract_safe_docker_inspect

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


class MockSnapshotProvider(BaseOpsProvider):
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
        return extract_safe_docker_inspect(obj, section)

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
