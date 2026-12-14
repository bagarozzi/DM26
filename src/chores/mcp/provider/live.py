"""Production ``LiveHomelabProvider`` for Loki, Prometheus, systemd, Docker CLI, and ZFS."""

from __future__ import annotations

import json
import shutil
import subprocess
import time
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
from chores.mcp.provider.base import BaseOpsProvider, ProviderCommandError, RagRetrieverFn
from chores.mcp.providers import (
    extract_safe_docker_inspect,
    format_loki_response,
    format_prometheus_response,
    parse_ndjson_objects,
)


class LiveHomelabProvider(BaseOpsProvider):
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
        return parse_ndjson_objects(stdout, source="docker ps")

    def get_docker_stats(self, container: str | None) -> list[dict[str, Any]]:
        argv = ["docker", "stats", "--no-stream", "--format", "{{json .}}"]
        if container is not None:
            argv.append(container)

        returncode, stdout, stderr = self._exec_readonly_cmd(argv)
        if returncode != 0:
            raise ProviderCommandError(stderr or f"docker stats exited with status {returncode}")
        return parse_ndjson_objects(stdout, source="docker stats")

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
        return extract_safe_docker_inspect(parsed[0], section)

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

        return format_loki_response(payload, service=service, minutes=minutes)

    def query_prometheus(self, promql: str) -> str:
        try:
            payload = self.prometheus_client.get_json(
                "/api/v1/query",
                params={"query": promql},
            )
        except HttpClientError as exc:
            return f"HttpError: {exc}"

        return format_prometheus_response(payload, promql=promql)

    def check_zfs_status(self, pool: str) -> str:
        status_out = self._run_readonly_cmd(["zpool", "status", pool])
        list_out = self._run_readonly_cmd(
            ["zfs", "list", "-r", "-H", "-o", "name,used,avail,refer,mountpoint", pool]
        )
        return f"=== zpool status {pool} ===\n{status_out}\n\n=== zfs list {pool} ===\n{list_out}"
