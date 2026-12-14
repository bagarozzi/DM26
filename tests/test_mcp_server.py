"""Unit tests for config loading, PolicyGate, ReadOnlyHttpClient, and the 8 FastMCP tools."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import httpx
import pytest
from fastmcp import Client
from pydantic import ValidationError

from chores.mcp.config import (
    EndpointsConfig,
    FilesystemPolicy,
    PathsConfig,
    PolicyConfig,
    RedactionPolicy,
    ServicesPolicy,
    Settings,
    TelemetryPolicy,
    ZfsPolicy,
    load_policy,
    load_settings,
)
from chores.mcp.http_client import HttpClientError, ReadOnlyHttpClient
from chores.mcp.policy_gate import PolicyGate, PolicyViolation
from chores.mcp.providers import LiveHomelabProvider
from chores.mcp.server import create_server


def _build_test_policy(allowed_root: Path) -> PolicyConfig:
    return PolicyConfig(
        version=1,
        mode="read_only",
        services=ServicesPolicy(
            allowed=("immich", "jellyfin", "alloy", "wg-easy", "nut"),
            systemd_units={"alloy": "alloy.service", "nut": "nut-monitor.service"},
            vpn_blocked=("wg-easy",),
        ),
        filesystem=FilesystemPolicy(
            allowed_roots=(allowed_root,),
            denied_globs=("**/.env*", "**/*.key", "**/*secret*"),
            max_dir_entries=20,
            max_file_lines=50,
        ),
        telemetry=TelemetryPolicy(
            max_loki_minutes=1440,
            max_loki_entries=50,
            max_output_chars=500,
            max_rag_top_k=6,
            command_timeout_sec=5,
            forbidden_query_patterns=(";", "`", "$(", "&&", "||"),
        ),
        zfs=ZfsPolicy(allowed_pools=("tank",)),
        redaction=RedactionPolicy(
            patterns=(
                r"(?i)(api[_-]?key|token|password|secret)\s*[:=]\s*\S+",
                r"(?i)authorization\s*:\s*bearer\s+\S+",
            )
        ),
    )


@pytest.mark.unit
def test_default_repo_configs_load_in_live_mode() -> None:
    settings = load_settings(load_dotenv_file=False)
    policy = load_policy(load_dotenv_file=False)
    assert settings.mode == "live"
    assert "immich" in policy.services.allowed
    assert policy.telemetry.max_loki_minutes == 1440


@pytest.mark.unit
def test_env_loads_settings_and_extra_allowed_roots(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg_dir = tmp_path / "config"
    cfg_dir.mkdir()
    (cfg_dir / "policy.yaml").write_text(
        "version: 1\n"
        "services:\n  allowed: [immich]\n"
        "filesystem:\n  allowed_roots: [/opt/homelab]\n",
        encoding="utf-8",
    )

    monkeypatch.setenv("CHORES_MODE", "live")
    monkeypatch.setenv("CHORES_WIKI_DIR", "custom/wiki")
    monkeypatch.setenv("CHORES_LOKI_URL", "http://192.168.1.50:3100")
    monkeypatch.setenv("CHORES_LOKI_TOKEN", "loki-secret-tok")
    monkeypatch.setenv("CHORES_PROMETHEUS_URL", "http://192.168.1.50:9090")
    monkeypatch.setenv("CHORES_HTTP_TIMEOUT_SEC", "15.5")
    monkeypatch.setenv("CHORES_MCP_TRANSPORT", "streamable-http")
    monkeypatch.setenv("CHORES_MCP_HOST", "192.168.1.50")
    monkeypatch.setenv("CHORES_MCP_PORT", "8765")
    monkeypatch.setenv("CHORES_ALLOWED_ROOTS", "/etc/nut, /srv/configs")

    settings = load_settings(repo_root=tmp_path, load_dotenv_file=False)
    policy = load_policy(repo_root=tmp_path, load_dotenv_file=False)

    assert settings.mode == "live"
    assert settings.paths.wiki_dir == Path("custom/wiki")
    assert settings.endpoints.loki_url == "http://192.168.1.50:3100"
    assert settings.endpoints.loki_token == "loki-secret-tok"
    assert settings.endpoints.prometheus_url == "http://192.168.1.50:9090"
    assert settings.endpoints.http_timeout_sec == 15.5
    assert settings.mcp.transport == "streamable-http"
    assert settings.mcp.host == "192.168.1.50"
    assert settings.mcp.port == 8765
    assert Path("/etc/nut") in policy.filesystem.allowed_roots
    assert Path("/srv/configs") in policy.filesystem.allowed_roots


@pytest.mark.unit
def test_dotenv_file_is_loaded_when_env_unset(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for var in ("CHORES_LOKI_URL", "CHORES_MCP_PORT"):
        monkeypatch.delenv(var, raising=False)

    env_path = tmp_path / ".env"
    env_path.write_text(
        "CHORES_LOKI_URL=http://10.0.0.10:3100\nCHORES_MCP_PORT=9123\n",
        encoding="utf-8",
    )
    settings = load_settings(repo_root=tmp_path, env_file=env_path, load_dotenv_file=True)
    assert settings.endpoints.loki_url == "http://10.0.0.10:3100"
    assert settings.mcp.port == 9123
    # Clean up process env injected by load_dotenv
    monkeypatch.delenv("CHORES_LOKI_URL", raising=False)
    monkeypatch.delenv("CHORES_MCP_PORT", raising=False)


@pytest.mark.unit
def test_policy_yaml_fails_closed_on_unknown_key(tmp_path: Path) -> None:
    bad_policy = tmp_path / "policy.yaml"
    bad_policy.write_text(
        "version: 1\n"
        "services:\n  allowed: [immich]\n"
        "filesystem:\n  allowed_roots: [/opt/homelab]\n"
        "telemetry:\n  max_loki_mins: 60\n",  # typo should fail!
        encoding="utf-8",
    )
    with pytest.raises(ValidationError):
        load_policy(policy_path=bad_policy, load_dotenv_file=False)


@pytest.mark.unit
def test_policy_gate_blocks_traversal_symlinks_and_secrets(tmp_path: Path) -> None:
    allowed = tmp_path / "allowed"
    outside = tmp_path / "outside"
    allowed.mkdir()
    outside.mkdir()

    safe_file = allowed / "docker-compose.yml"
    safe_file.write_text("services:\n  immich:\n    image: immich\n", encoding="utf-8")
    secret_env = allowed / ".env.prod"
    secret_env.write_text("DB_PASSWORD=supersecret\n", encoding="utf-8")
    outside_file = outside / "passwd"
    outside_file.write_text("root:x:0:0\n", encoding="utf-8")

    escape_link = allowed / "escape.yml"
    escape_link.symlink_to(outside_file)

    gate = PolicyGate(_build_test_policy(allowed), repo_root=tmp_path)

    assert gate.validate_homelab_path(str(safe_file)) == safe_file.resolve()

    with pytest.raises(PolicyViolation, match="outside allowed_roots"):
        gate.validate_homelab_path(str(allowed / ".." / "outside" / "passwd"))

    with pytest.raises(PolicyViolation, match="outside allowed_roots"):
        gate.validate_homelab_path(str(escape_link))

    with pytest.raises(PolicyViolation, match="blocked secret pattern"):
        gate.validate_homelab_path(str(secret_env))

    visible, omitted = gate.filter_dir_entries([safe_file, secret_env])
    assert visible == ["docker-compose.yml"]
    assert omitted == 0


@pytest.mark.unit
def test_policy_gate_query_limits_and_budgeting(tmp_path: Path) -> None:
    gate = PolicyGate(_build_test_policy(tmp_path), repo_root=tmp_path)

    with pytest.raises(PolicyViolation, match="1440"):
        gate.validate_loki_query("immich", "", minutes=5000)

    with pytest.raises(PolicyViolation, match="Forbidden token"):
        gate.validate_loki_query("immich", '|= "err"; rm -rf /', minutes=30)

    with pytest.raises(PolicyViolation, match="not allowlisted"):
        gate.validate_zfs_pool("rpool")

    raw = (
        "Authorization: Bearer abc123xyz\n"
        "password=my-secret-pass\n"
        + ("repeated OOM error line\n" * 6)
        + ("x" * 700)
    )
    cleaned = gate.sanitize_and_budget(raw)
    assert "abc123xyz" not in cleaned
    assert "my-secret-pass" not in cleaned
    assert "<REDACTED>" in cleaned
    assert "repeated 5 more times" in cleaned
    assert len(cleaned) <= 500


@pytest.mark.unit
def test_readonly_http_client_reused_by_loki_and_prometheus(tmp_path: Path) -> None:
    captured_headers: list[str | None] = []

    def loki_handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "GET"
        assert request.url.path == "/loki/api/v1/query_range"
        captured_headers.append(request.headers.get("authorization"))
        return httpx.Response(
            200,
            json={
                "status": "success",
                "data": {
                    "result": [
                        {
                            "stream": {"service_name": "immich"},
                            "values": [["1765560000000000000", "OOMKilled container"]],
                        }
                    ]
                },
            },
        )

    def prom_handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "GET"
        assert request.url.path == "/api/v1/query"
        return httpx.Response(
            200,
            json={
                "status": "success",
                "data": {
                    "resultType": "vector",
                    "result": [
                        {
                            "metric": {"__name__": "node_zfs_arc_size_bytes", "instance": "lab"},
                            "value": [1765560000, "8375186227"],
                        }
                    ],
                },
            },
        )

    settings = Settings(
        mode="live",
        endpoints=EndpointsConfig(
            loki_url="http://loki.local:3100",
            loki_token="tok-123",
            prometheus_url="http://prom.local:9090",
        ),
    )
    policy = _build_test_policy(tmp_path)
    provider = LiveHomelabProvider(
        settings,
        policy,
        repo_root=tmp_path,
        loki_transport=httpx.MockTransport(loki_handler),
        prometheus_transport=httpx.MockTransport(prom_handler),
    )

    loki_out = provider.query_loki("immich", '|= "OOM"', minutes=30, limit=50)
    prom_out = provider.query_prometheus("node_zfs_arc_size_bytes")

    assert captured_headers == ["Bearer tok-123"]
    assert "OOMKilled container" in loki_out
    assert 'node_zfs_arc_size_bytes{instance="lab"} = 8375186227' in prom_out


@pytest.mark.unit
def test_readonly_http_client_handles_errors_cleanly() -> None:
    def failing_handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(503, text="service unavailable")

    client = ReadOnlyHttpClient(
        "http://loki.local:3100",
        service_label="Loki",
        bearer_token="top-secret-token",
        transport=httpx.MockTransport(failing_handler),
    )
    with pytest.raises(HttpClientError) as exc_info:
        client.get_json("/loki/api/v1/query_range")
    assert "HTTP 503" in str(exc_info.value)
    assert "top-secret-token" not in str(exc_info.value)


@pytest.mark.unit
async def test_fastmcp_server_exposes_and_guards_all_8_tools(tmp_path: Path) -> None:
    wiki_dir = tmp_path / "knowledge" / "wiki"
    raw_dir = tmp_path / "knowledge" / "raw"
    wiki_dir.mkdir(parents=True)
    raw_dir.mkdir(parents=True)

    (wiki_dir / "index.md").write_text(
        "# Homelab Wiki Index\n- services/immich.md\n", encoding="utf-8"
    )
    (raw_dir / "compose.yml").write_text(
        "services:\n  immich:\n    password: leaked\n", encoding="utf-8"
    )
    (raw_dir / ".env").write_text("SECRET=123\n", encoding="utf-8")

    def loki_handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "status": "success",
                "data": {
                    "result": [{"values": [["1765560000000000000", "immich started"]]}]
                },
            },
        )

    def prom_handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "status": "success",
                "data": {"resultType": "scalar", "result": [1765560000, "42"]},
            },
        )

    settings = Settings(
        mode="live",
        paths=PathsConfig(wiki_dir=Path("knowledge/wiki")),
    )
    policy = _build_test_policy(raw_dir)
    provider = LiveHomelabProvider(
        settings,
        policy,
        repo_root=tmp_path,
        loki_transport=httpx.MockTransport(loki_handler),
        prometheus_transport=httpx.MockTransport(prom_handler),
    )
    server = create_server(
        settings=settings, policy=policy, provider=provider, repo_root=tmp_path
    )

    async with Client(server) as mcp_client:
        tools = await mcp_client.list_tools()
        tools_by_name = {t.name: t for t in tools}
        assert set(tools_by_name) == {
            "read_wiki_page",
            "search_tool_docs",
            "list_homelab_dir",
            "read_homelab_file",
            "check_service_status",
            "query_loki_logs",
            "query_prometheus",
            "check_zfs_status",
        }

        # Verify dynamic JSON Schema enums match policy.yaml (no static Literal drift)
        expected_services = ["immich", "jellyfin", "alloy", "wg-easy", "nut"]
        assert (
            tools_by_name["check_service_status"].input_schema["properties"]["service"]["enum"]
            == expected_services
        )
        assert (
            tools_by_name["query_loki_logs"].input_schema["properties"]["service"]["enum"]
            == expected_services
        )
        assert tools_by_name["check_zfs_status"].input_schema["properties"]["pool"]["enum"] == [
            "tank"
        ]

        def _text(result: Any) -> str:
            return str(result.content[0].text)

        assert "PolicyError:" in _text(
            await mcp_client.call_tool("check_service_status", {"service": "postgres"})
        )

        assert "Homelab Wiki Index" in _text(
            await mcp_client.call_tool("read_wiki_page", {"page_path": "index.md"})
        )
        assert "PolicyError:" in _text(
            await mcp_client.call_tool("read_wiki_page", {"page_path": "../raw/compose.yml"})
        )
        assert "RAGNotReady" in _text(
            await mcp_client.call_tool(
                "search_tool_docs", {"query": "LogQL syntax", "tool": "loki"}
            )
        )

        listing = _text(await mcp_client.call_tool("list_homelab_dir", {"path": str(raw_dir)}))
        assert "compose.yml" in listing
        assert ".env" not in listing

        file_out = _text(
            await mcp_client.call_tool("read_homelab_file", {"path": str(raw_dir / "compose.yml")})
        )
        assert "<REDACTED>" in file_out
        assert "leaked" not in file_out

        assert "PolicyError:" in _text(
            await mcp_client.call_tool("read_homelab_file", {"path": str(raw_dir / ".env")})
        )
        assert "PolicyError:" in _text(
            await mcp_client.call_tool(
                "read_homelab_file", {"path": str(raw_dir / "compose.yml"), "max_lines": 999}
            )
        )

        loki_res = _text(
            await mcp_client.call_tool("query_loki_logs", {"service": "immich", "minutes": 15})
        )
        assert "immich started" in loki_res

        assert "PolicyError:" in _text(
            await mcp_client.call_tool("query_loki_logs", {"service": "immich", "minutes": 9999})
        )

        prom_res = _text(await mcp_client.call_tool("query_prometheus", {"promql": "up"}))
        assert "up = 42" in prom_res

        assert "PolicyError:" in _text(
            await mcp_client.call_tool("check_zfs_status", {"pool": "unauthorized_pool"})
        )
