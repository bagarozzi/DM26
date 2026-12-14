"""Configuration and policy loaders for the Homelab-Chores MCP server.

- ``.env`` / process environment variables (``CHORES_*``) are the single source of truth
  for runtime settings (mode, paths, MCP transport/host/port, telemetry endpoints, tokens).
- ``config/policy.yaml`` holds declarative neuro-symbolic read-only policy rules.
"""

from __future__ import annotations

import os
from enum import StrEnum
from pathlib import Path
from typing import Any, Literal

import yaml
from dotenv import load_dotenv
from pydantic import BaseModel, ConfigDict, Field

DEFAULT_REPO_ROOT = Path(__file__).resolve().parents[3]


class PathsConfig(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    wiki_dir: Path = Path("knowledge/wiki")
    rag_db_path: Path = Path("knowledge/rag_db/homelab_docs.db")
    mock_snapshots_dir: Path = Path("data/mock_snapshots")


class EndpointsConfig(BaseModel):
    """Host-specific telemetry endpoints loaded strictly from ``.env`` / environment."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    loki_url: str = "http://127.0.0.1:3100"
    loki_token: str | None = None
    loki_service_label: str = "service_name"
    prometheus_url: str = "http://127.0.0.1:9090"
    prometheus_token: str | None = None
    http_timeout_sec: float = Field(default=10.0, gt=0.0, le=60.0)


class McpServerConfig(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    transport: Literal["stdio", "streamable-http"] = "stdio"
    host: str = "127.0.0.1"
    port: int = Field(default=8000, ge=1, le=65535)


class Settings(BaseModel):
    """Runtime settings built exclusively from ``.env`` / ``CHORES_*`` environment variables."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    mode: Literal["live", "mock"] = "live"
    paths: PathsConfig = Field(default_factory=PathsConfig)
    endpoints: EndpointsConfig = Field(default_factory=EndpointsConfig)
    mcp: McpServerConfig = Field(default_factory=McpServerConfig)

    def resolve_path(self, path: Path, repo_root: Path = DEFAULT_REPO_ROOT) -> Path:
        """Resolve a relative config path against the repository root."""
        return path if path.is_absolute() else (repo_root / path).resolve()


class SystemdPolicy(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    denied_units: tuple[str, ...] = ()


class DockerInspectSection(StrEnum):
    """Allowed non-secret sections returned by ``inspect_docker_container``."""

    SUMMARY = "summary"
    MOUNTS = "mounts"
    NETWORK = "network"
    RESOURCES = "resources"
    HEALTH = "health"


class DockerPolicy(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    denied_containers: tuple[str, ...] = ()
    max_containers: int = Field(default=50, ge=1, le=500)
    vpn_blocked: tuple[str, ...] = ()


class FilesystemPolicy(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    allowed_roots: tuple[Path, ...]
    denied_globs: tuple[str, ...] = ()
    max_dir_entries: int = Field(default=100, ge=1, le=1000)
    max_file_lines: int = Field(default=150, ge=1, le=1000)


class TelemetryPolicy(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    denied_loki_services: tuple[str, ...] = ()
    max_loki_minutes: int = Field(default=1440, ge=1, le=10080)
    max_loki_entries: int = Field(default=200, ge=1, le=2000)
    max_output_chars: int = Field(default=6000, ge=256, le=50000)
    max_rag_top_k: int = Field(default=6, ge=1, le=20)
    command_timeout_sec: int = Field(default=10, ge=1, le=60)
    forbidden_query_patterns: tuple[str, ...] = ()


class ZfsPolicy(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    allowed_pools: tuple[str, ...] = ("tank",)


class RedactionPolicy(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    patterns: tuple[str, ...] = ()


class PolicyConfig(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    version: int = Field(ge=1)
    mode: Literal["read_only"] = "read_only"
    systemd: SystemdPolicy = Field(default_factory=SystemdPolicy)
    docker: DockerPolicy = Field(default_factory=DockerPolicy)
    filesystem: FilesystemPolicy
    telemetry: TelemetryPolicy = Field(default_factory=TelemetryPolicy)
    zfs: ZfsPolicy = Field(default_factory=ZfsPolicy)
    redaction: RedactionPolicy = Field(default_factory=RedactionPolicy)


def _load_yaml_dict(path: Path) -> dict[str, Any]:
    if not path.exists():
        raise FileNotFoundError(f"Required configuration file not found: {path}")
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise ValueError(f"Expected YAML mapping at top level of {path}")
    return raw


def _env_non_empty(name: str) -> str | None:
    value = os.environ.get(name)
    if value is None:
        return None
    stripped = value.strip()
    return stripped if stripped else None


def load_env(repo_root: Path = DEFAULT_REPO_ROOT, env_file: Path | None = None) -> None:
    """Load variables from ``.env`` without overriding already-set process env vars."""
    target = env_file if env_file is not None else repo_root / ".env"
    if target.exists():
        load_dotenv(dotenv_path=target, override=False)


def load_settings(
    *,
    repo_root: Path = DEFAULT_REPO_ROOT,
    env_file: Path | None = None,
    load_dotenv_file: bool = True,
) -> Settings:
    """Load all runtime settings strictly from ``.env`` / ``CHORES_*`` env variables."""
    if load_dotenv_file:
        load_env(repo_root=repo_root, env_file=env_file)

    paths_data: dict[str, Any] = {}
    if wiki_dir := _env_non_empty("CHORES_WIKI_DIR"):
        paths_data["wiki_dir"] = wiki_dir
    if rag_db := _env_non_empty("CHORES_RAG_DB_PATH"):
        paths_data["rag_db_path"] = rag_db
    if mock_dir := _env_non_empty("CHORES_MOCK_SNAPSHOTS_DIR"):
        paths_data["mock_snapshots_dir"] = mock_dir

    endpoints_data: dict[str, Any] = {}
    if loki_url := _env_non_empty("CHORES_LOKI_URL"):
        endpoints_data["loki_url"] = loki_url
    if loki_token := _env_non_empty("CHORES_LOKI_TOKEN"):
        endpoints_data["loki_token"] = loki_token
    if loki_label := _env_non_empty("CHORES_LOKI_SERVICE_LABEL"):
        endpoints_data["loki_service_label"] = loki_label
    if prom_url := _env_non_empty("CHORES_PROMETHEUS_URL"):
        endpoints_data["prometheus_url"] = prom_url
    if prom_token := _env_non_empty("CHORES_PROMETHEUS_TOKEN"):
        endpoints_data["prometheus_token"] = prom_token
    if timeout := _env_non_empty("CHORES_HTTP_TIMEOUT_SEC"):
        endpoints_data["http_timeout_sec"] = float(timeout)

    mcp_data: dict[str, Any] = {}
    if transport := _env_non_empty("CHORES_MCP_TRANSPORT"):
        mcp_data["transport"] = transport
    if host := _env_non_empty("CHORES_MCP_HOST"):
        mcp_data["host"] = host
    if port := _env_non_empty("CHORES_MCP_PORT"):
        mcp_data["port"] = int(port)

    data: dict[str, Any] = {
        "paths": paths_data,
        "endpoints": endpoints_data,
        "mcp": mcp_data,
    }
    if mode := _env_non_empty("CHORES_MODE"):
        data["mode"] = mode

    return Settings.model_validate(data)


def load_policy(
    policy_path: Path | None = None,
    *,
    repo_root: Path = DEFAULT_REPO_ROOT,
    env_file: Path | None = None,
    load_dotenv_file: bool = True,
) -> PolicyConfig:
    """Load ``config/policy.yaml`` and append any ``CHORES_ALLOWED_ROOTS`` from ``.env``."""
    if load_dotenv_file:
        load_env(repo_root=repo_root, env_file=env_file)

    cfg_path = policy_path or (repo_root / "config" / "policy.yaml")
    data = _load_yaml_dict(cfg_path)

    if extra_roots := _env_non_empty("CHORES_ALLOWED_ROOTS"):
        fs_cfg: dict[str, Any] = dict(data.get("filesystem") or {})
        existing = list(fs_cfg.get("allowed_roots") or [])
        additions = [item.strip() for item in extra_roots.split(",") if item.strip()]
        fs_cfg["allowed_roots"] = existing + additions
        data["filesystem"] = fs_cfg

    return PolicyConfig.model_validate(data)
