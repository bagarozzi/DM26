"""FastMCP server exposing read-only Knowledge, Host, Docker, and Telemetry tools.

Runs live on the Ubuntu homelab server (via ``stdio`` for local Antigravity/Claude or
``streamable-http`` for remote/Colab clients) while enforcing deterministic rules from
``config/policy.yaml`` on every call.
"""

from __future__ import annotations

from pathlib import Path
from typing import Annotated, Any

from fastmcp import FastMCP
from pydantic import Field

from chores.mcp.config import (
    DEFAULT_REPO_ROOT,
    DockerInspectSection,
    PolicyConfig,
    Settings,
    load_policy,
    load_settings,
)
from chores.mcp.policy_gate import PolicyGate, PolicyViolation
from chores.mcp.providers import OpsProvider, ProviderCommandError, create_provider


def _format_docker_ps(rows: list[dict[str, Any]], omitted: int) -> str:
    if not rows:
        return "(no visible Docker containers)"
    lines = ["NAME | STATE | STATUS | IMAGE | PORTS"]
    for row in rows:
        name = str(row.get("Names", "")).lstrip("/")
        state = str(row.get("State", ""))
        status = str(row.get("Status", ""))
        image = str(row.get("Image", ""))
        ports = str(row.get("Ports", ""))
        lines.append(f"{name} | {state} | {status} | {image} | {ports}")
    if omitted > 0:
        lines.append(f"... [{omitted} additional containers omitted]")
    return "\n".join(lines)


def _format_docker_stats(rows: list[dict[str, Any]], omitted: int) -> str:
    if not rows:
        return "(no visible Docker container stats)"
    lines = ["NAME | CPU | MEM | MEM% | NET IO | BLOCK IO | PIDS"]
    for row in rows:
        name = str(row.get("Name", "")).lstrip("/")
        cpu = str(row.get("CPUPerc", ""))
        mem = str(row.get("MemUsage", ""))
        mem_pct = str(row.get("MemPerc", ""))
        net_io = str(row.get("NetIO", ""))
        block_io = str(row.get("BlockIO", ""))
        pids = str(row.get("PIDs", ""))
        lines.append(f"{name} | {cpu} | {mem} | {mem_pct} | {net_io} | {block_io} | {pids}")
    if omitted > 0:
        lines.append(f"... [{omitted} additional containers omitted]")
    return "\n".join(lines)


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

    allowed_pools = list(pol.zfs.allowed_pools)
    default_pool = allowed_pools[0] if allowed_pools else "pool"
    pool_param = Annotated[
        str,
        Field(
            description=f"Allowlisted ZFS pool ({', '.join(allowed_pools)}).",
            json_schema_extra={"enum": allowed_pools},
        ),
    ]

    allowed_sections = [s.value for s in DockerInspectSection]
    inspect_section_param = Annotated[
        str,
        Field(
            description=f"Docker inspect section ({', '.join(allowed_sections)}).",
            json_schema_extra={"enum": allowed_sections},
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
    # Host & Systemd Inspection Tools (Read-Only)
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

    @server.tool
    def check_service_status(service: str) -> str:
        """Return read-only systemd unit status (e.g. 'alloy.service', 'nut-monitor', 'docker')."""
        try:
            unit_name = gate.validate_service(service)
        except PolicyViolation as err:
            return f"PolicyError: {err}"
        return gate.sanitize_and_budget(backend.check_service_status(unit_name))

    # ------------------------------------------------------------------
    # Docker Inspection Tools (Read-Only, Blacklist-Filtered, Env-Stripped)
    # ------------------------------------------------------------------
    @server.tool
    def list_docker_containers(include_stopped: bool = True) -> str:
        """List Docker containers with state, health, image, and ports (blacklisted hidden)."""
        try:
            raw_rows = backend.list_docker_containers(include_stopped=include_stopped)
        except ProviderCommandError as err:
            return f"DockerError: {err}"
        visible, omitted = gate.filter_docker_entries(raw_rows, name_key="Names")
        return gate.sanitize_and_budget(_format_docker_ps(visible, omitted))

    @server.tool
    def get_docker_stats(container: str | None = None) -> str:
        """Get one-shot CPU, RAM, network, and disk I/O stats for one or all Docker containers."""
        safe_container: str | None = None
        if container is not None and container.strip():
            try:
                safe_container = gate.validate_docker_service(container)
            except PolicyViolation as err:
                return f"PolicyError: {err}"
        try:
            raw_rows = backend.get_docker_stats(safe_container)
        except ProviderCommandError as err:
            return f"DockerError: {err}"
        visible, omitted = gate.filter_docker_entries(raw_rows, name_key="Name")
        return gate.sanitize_and_budget(_format_docker_stats(visible, omitted))

    def inspect_docker_container(
        container: str,
        section: str = DockerInspectSection.SUMMARY.value,
    ) -> str:
        """Inspect one non-secret section of a Docker container (Config.Env is never returned)."""
        try:
            safe_container = gate.validate_docker_service(container)
            safe_section = gate.validate_docker_inspect_section(section)
        except PolicyViolation as err:
            return f"PolicyError: {err}"
        return gate.sanitize_and_budget(
            backend.inspect_docker_container(safe_container, safe_section)
        )

    inspect_docker_container.__annotations__["section"] = inspect_section_param
    server.tool(inspect_docker_container)

    # ------------------------------------------------------------------
    # Observability & Storage Tools (Layer 2B)
    # ------------------------------------------------------------------
    @server.tool
    def query_loki_logs(
        service: str,
        logql_filter: str = "",
        minutes: int = 30,
    ) -> str:
        """Fetch recent read-only logs for a service/container from Loki (max 1440 min)."""
        try:
            safe_service = gate.validate_loki_query(service, logql_filter, minutes)
        except PolicyViolation as err:
            return f"PolicyError: {err}"
        raw_logs = backend.query_loki(
            service=safe_service,
            logql_filter=logql_filter,
            minutes=minutes,
            limit=pol.telemetry.max_loki_entries,
        )
        return gate.sanitize_and_budget(raw_logs)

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
