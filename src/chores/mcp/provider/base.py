"""Abstract ``OpsProvider`` interface and shared local filesystem/wiki/RAG base class."""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Callable
from pathlib import Path
from typing import Any

from chores.mcp.config import (
    DEFAULT_REPO_ROOT,
    DockerInspectSection,
    PolicyConfig,
    Settings,
)

RagRetrieverFn = Callable[[str, str | None, int], str]


class ProviderCommandError(Exception):
    """Raised when an underlying host command fails or returns unparseable output."""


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


class BaseOpsProvider(OpsProvider):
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
