"""FastMCP server exposing read-only Knowledge, Host, and Telemetry tools.

Runs live on the Ubuntu homelab server (via ``stdio`` for local Antigravity/Claude or
``streamable-http`` for remote/Colab clients) while enforcing deterministic rules from
``config/policy.yaml`` on every call.
"""

from __future__ import annotations

from pathlib import Path
from typing import Annotated

from fastmcp import FastMCP
from pydantic import Field

from chores.mcp.config import (
    DEFAULT_REPO_ROOT,
    PolicyConfig,
    Settings,
    load_policy,
    load_settings,
)
from chores.mcp.policy_gate import PolicyGate, PolicyViolation
from chores.mcp.providers import OpsProvider, create_provider


def create_server(
    *,
    settings: Settings | None = None,
    policy: PolicyConfig | None = None,
    provider: OpsProvider | None = None,
    repo_root: Path = DEFAULT_REPO_ROOT,
) -> FastMCP:
    """Create and configure the Homelab-Chores ``FastMCP`` server instance."""
    resolved_root = repo_root.resolve()
    cfg = settings or load_settings(repo_root=resolved_root)
    pol = policy or load_policy(repo_root=resolved_root)
    gate = PolicyGate(pol, repo_root=resolved_root)
    backend = provider or create_provider(cfg, pol, repo_root=resolved_root)
    wiki_root = cfg.resolve_path(cfg.paths.wiki_dir, resolved_root)

    allowed_services = list(pol.services.allowed)
    service_param = Annotated[
        str,
        Field(
            description=f"Allowlisted homelab service ({', '.join(allowed_services)}).",
            json_schema_extra={"enum": allowed_services},
        ),
    ]

    allowed_pools = list(pol.zfs.allowed_pools)
    default_pool = allowed_pools[0] if allowed_pools else "tank"
    pool_param = Annotated[
        str,
        Field(
            description=f"Allowlisted ZFS pool ({', '.join(allowed_pools)}).",
            json_schema_extra={"enum": allowed_pools},
        ),
    ]

    server = FastMCP("homelab-chores")

    # ------------------------------------------------------------------
    # Knowledge Tools (Layer 2A)
    # ------------------------------------------------------------------
    @server.tool
    def read_wiki_page(page_path: str) -> str:
        """Read a Markdown page from the compiled homelab LLM-Wiki (start with 'index.md')."""
        try:
            safe_path = gate.validate_wiki_path(page_path, wiki_root)
        except PolicyViolation as err:
            return f"PolicyError: {err}"
        return gate.sanitize_and_budget(backend.read_wiki(safe_path))

    @server.tool
    def search_tool_docs(
        query: str,
        tool: str | None = None,
        top_k: int = 4,
    ) -> str:
        """Search upstream tool documentation (LogQL, PromQL, ZFS, Immich, Alloy, NUT) in RAG."""
        cleaned_query = query.strip()
        if not cleaned_query:
            return "PolicyError: query must not be empty."
        try:
            capped_k = gate.validate_rag_top_k(top_k)
        except PolicyViolation as err:
            return f"PolicyError: {err}"
        cleaned_tool = tool.strip().lower() if tool and tool.strip() else None
        return gate.sanitize_and_budget(
            backend.search_rag(cleaned_query, cleaned_tool, capped_k)
        )

    # ------------------------------------------------------------------
    # Host & Config Inspection Tools (Read-Only, Path-Jailed)
    # ------------------------------------------------------------------
    @server.tool
    def list_homelab_dir(path: str) -> str:
        """List files and folders inside an allowlisted homelab directory (secrets hidden)."""
        try:
            safe_path = gate.validate_homelab_path(path)
            raw_entries = backend.list_dir(safe_path)
        except PolicyViolation as err:
            return f"PolicyError: {err}"
        except (FileNotFoundError, NotADirectoryError, PermissionError) as err:
            return f"FilesystemError: {err}"

        visible, omitted = gate.filter_dir_entries(raw_entries)
        if not visible:
            return f"(empty directory: {safe_path})"
        body = "\n".join(visible)
        if omitted > 0:
            body += f"\n... [{omitted} additional entries omitted]"
        return gate.sanitize_and_budget(body)

    @server.tool
    def read_homelab_file(path: str, max_lines: int | None = None) -> str:
        """Read up to max_lines from an allowlisted homelab file (read-only, secret-redacted)."""
        effective_lines = pol.filesystem.max_file_lines if max_lines is None else max_lines
        try:
            safe_path = gate.validate_homelab_path(path)
            capped_lines = gate.validate_file_lines(effective_lines)
        except PolicyViolation as err:
            return f"PolicyError: {err}"
        try:
            raw_text = backend.read_file(safe_path, max_lines=capped_lines)
        except PermissionError as err:
            return f"FilesystemError: {err}"
        return gate.sanitize_and_budget(raw_text)

    def check_service_status(service: str) -> str:
        """Return read-only systemd service status for an allowlisted homelab service."""
        try:
            unit_name = gate.validate_service(service)
        except PolicyViolation as err:
            return f"PolicyError: {err}"
        return gate.sanitize_and_budget(backend.check_service_status(service, unit_name))

    check_service_status.__annotations__["service"] = service_param
    server.tool(check_service_status)

    # ------------------------------------------------------------------
    # Observability & Storage Tools (Layer 2B)
    # ------------------------------------------------------------------
    def query_loki_logs(
        service: str,
        logql_filter: str = "",
        minutes: int = 30,
    ) -> str:
        """Fetch recent read-only logs for an allowlisted service from Loki (max 1440 min)."""
        try:
            gate.validate_loki_query(service, logql_filter, minutes)
        except PolicyViolation as err:
            return f"PolicyError: {err}"
        raw_logs = backend.query_loki(
            service=service,
            logql_filter=logql_filter,
            minutes=minutes,
            limit=pol.telemetry.max_loki_entries,
        )
        return gate.sanitize_and_budget(raw_logs)

    query_loki_logs.__annotations__["service"] = service_param
    server.tool(query_loki_logs)

    @server.tool
    def query_prometheus(promql: str) -> str:
        """Run a read-only instant PromQL query against Prometheus (RAM, ZFS ARC, CPU, UPS)."""
        try:
            safe_query = gate.validate_promql(promql)
        except PolicyViolation as err:
            return f"PolicyError: {err}"
        return gate.sanitize_and_budget(backend.query_prometheus(safe_query))

    def check_zfs_status(pool: str = default_pool) -> str:
        """Return read-only zpool status and zfs dataset usage for an allowlisted ZFS pool."""
        try:
            safe_pool = gate.validate_zfs_pool(pool)
        except PolicyViolation as err:
            return f"PolicyError: {err}"
        return gate.sanitize_and_budget(backend.check_zfs_status(safe_pool))

    check_zfs_status.__annotations__["pool"] = pool_param
    server.tool(check_zfs_status)

    return server


mcp = create_server()


def main() -> None:
    """CLI entrypoint (``uv run homelab-mcp``)."""
    settings = load_settings()
    server = create_server(settings=settings)
    if settings.mcp.transport == "streamable-http":
        server.run(
            transport="streamable-http",
            host=settings.mcp.host,
            port=settings.mcp.port,
        )
    else:
        server.run(transport="stdio")


if __name__ == "__main__":
    main()
