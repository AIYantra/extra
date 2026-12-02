"""Real MCP protocol, live tool schema, and ASGI Bearer authentication integration tests."""

from __future__ import annotations

import asyncio
import json

from starlette.testclient import TestClient

from extra.mcp.server import (
    _PUBLIC_SSE_PATHS,
    BearerAuthASGIMiddleware,
    create_unified_mcp_app,
    server,
)


def test_live_fastmcp_tools_list_and_schemas() -> None:
    """Every tool exposed by the live FastMCP server must have valid JSON Schema metadata."""
    tools = asyncio.run(server.list_tools())
    tool_names = {t.name for t in tools}

    expected_core = {
        "extra_screenshot",
        "extra_click",
        "extra_type",
        "extra_hotkey",
        "extra_inspect_ui",
        "extra_launch",
        "extra_focus_window",
        "extra_snap_layout",
        "extra_batch_actions",
        "extra_task_complete",
    }
    assert expected_core.issubset(tool_names), f"Missing core MCP tools: {expected_core - tool_names}"

    for tool in tools:
        assert tool.name.startswith("extra_"), f"Unexpected MCP tool prefix: {tool.name}"
        assert tool.description and len(tool.description.strip()) > 10, f"Empty description on {tool.name}"
        schema = getattr(tool, "input_schema", None) or getattr(tool, "inputSchema", None)
        assert isinstance(schema, dict)
        assert schema.get("type") == "object", f"{tool.name} input_schema must be object"
        assert "properties" in schema, f"{tool.name} missing properties"


def test_public_sse_paths_never_expose_mutating_routes() -> None:
    """Mutating control-plane routes must never be exempt from Bearer auth."""
    forbidden = {
        "/api/config/sync",
        "/api/autostart",
        "/api/relay/start",
        "/api/relay/stop",
        "/api/dispatch",
        "/api/reveal",
    }
    assert forbidden.isdisjoint(_PUBLIC_SSE_PATHS)
    assert {"/health", "/plugin.json", "/api/relay/status"}.issubset(_PUBLIC_SSE_PATHS)


def test_unified_mcp_asgi_app_auth_and_discovery() -> None:
    """Real Starlette ASGI app enforces Bearer auth on MCP routes and serves public discovery."""
    token = "test_bearer_token_0123456789abcdef"
    asgi_app = BearerAuthASGIMiddleware(create_unified_mcp_app(), token=token)
    client = TestClient(asgi_app)

    # Public discovery routes work without auth
    health = client.get("/health")
    assert health.status_code == 200
    assert health.json().get("status") in ("ok", "healthy")

    plugin = client.get("/.well-known/ai-plugin.json")
    assert plugin.status_code == 200
    plugin_data = plugin.json()
    assert plugin_data.get("schema_version") == "v1"

    # Protected MCP route rejects unauthenticated and wrong-token calls
    unauth = client.post(
        "/mcp",
        headers={"Content-Type": "application/json"},
        content=json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize"}),
    )
    assert unauth.status_code == 401

    bad_auth = client.post(
        "/mcp",
        headers={"Content-Type": "application/json", "Authorization": "Bearer wrong_token"},
        content=json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize"}),
    )
    assert bad_auth.status_code == 401

    # Protected mutating route passes middleware with valid Bearer token
    ok_auth = client.post(
        "/api/relay/status",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert ok_auth.status_code != 401
