from __future__ import annotations

import asyncio
import sys
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from extra.mcp import server as mcp_server_mod
from extra.mcp.tool_profiles import (
    META_TOOLS,
    TOOL_GROUPS,
    apply_tool_profile,
    get_catalog_names,
    resolve_profile_tools,
)


@pytest.fixture(autouse=True)
def _restore_full_profile():
    """Ensure the shared MCPServer instance is always restored to full catalog after each test."""
    apply_tool_profile(mcp_server_mod.server, "full")
    try:
        yield
    finally:
        apply_tool_profile(mcp_server_mod.server, "full")


def test_all_server_tools_are_cleanly_partitioned() -> None:
    tools = asyncio.run(mcp_server_mod.server.list_tools())
    live_names = {t.name for t in tools}
    catalog_names = set(get_catalog_names())

    assert len(live_names) == 45
    assert live_names == catalog_names

    seen: set[str] = set()
    for group_name, group_tools in TOOL_GROUPS.items():
        for name in group_tools:
            assert name not in seen, f"Duplicate tool '{name}' across profile groups ({group_name})"
            seen.add(name)

    for meta_name in META_TOOLS:
        assert meta_name not in seen
        seen.add(meta_name)

    ungrouped = live_names - seen
    assert not ungrouped, f"Tools missing from TOOL_GROUPS / META_TOOLS: {ungrouped}"


def test_apply_profile_core_browser_and_full() -> None:
    core_summary = apply_tool_profile(mcp_server_mod.server, "core")
    core_tools = {t.name for t in asyncio.run(mcp_server_mod.server.list_tools())}

    assert core_summary["active_count"] == 13
    assert len(core_tools) == 13
    assert set(TOOL_GROUPS["core"]).issubset(core_tools)
    assert set(META_TOOLS).issubset(core_tools)
    assert "extra_stroke" not in core_tools
    assert "extra_browser" not in core_tools
    assert "extra_stats" not in core_tools

    browser_summary = apply_tool_profile(mcp_server_mod.server, "core,browser")
    browser_tools = {t.name for t in asyncio.run(mcp_server_mod.server.list_tools())}
    assert browser_summary["active_count"] == 18
    assert len(browser_tools) == 18
    assert set(TOOL_GROUPS["browser"]).issubset(browser_tools)
    assert "extra_stroke" not in browser_tools

    full_summary = apply_tool_profile(mcp_server_mod.server, "full")
    full_tools = {t.name for t in asyncio.run(mcp_server_mod.server.list_tools())}
    assert full_summary["active_count"] == 45
    assert len(full_tools) == 45
    assert "extra_request_approval" not in core_tools
    assert "extra_request_approval" in full_tools
    assert "extra_workflow_record" not in core_tools
    assert "extra_workflow_run" not in core_tools
    assert "extra_workflow_record" in full_tools
    assert "extra_workflow_run" in full_tools


def test_resolve_profile_rejects_unknown_group() -> None:
    with pytest.raises(ValueError, match="Unknown MCP profile"):
        resolve_profile_tools("nonexistent_profile_group")


def test_extra_tool_search_dynamically_activates_hidden_tool() -> None:
    apply_tool_profile(mcp_server_mod.server, "core")
    before = {t.name for t in asyncio.run(mcp_server_mod.server.list_tools())}
    assert "extra_stroke" not in before

    mock_ctx = MagicMock()
    mock_ctx.notify_tools_changed = AsyncMock()

    res = asyncio.run(mcp_server_mod.extra_tool_search("stroke", activate=True, limit=5, ctx=mock_ctx))
    assert res["success"] is True
    assert "extra_stroke" in res["activated"]
    assert any(m["name"] == "extra_stroke" and m["active"] is True for m in res["matches"])
    mock_ctx.notify_tools_changed.assert_awaited_once()

    after = {t.name for t in asyncio.run(mcp_server_mod.server.list_tools())}
    assert "extra_stroke" in after


def test_extra_tool_search_discover_only_without_activating() -> None:
    apply_tool_profile(mcp_server_mod.server, "core")
    res = asyncio.run(mcp_server_mod.extra_tool_search("blueprint", activate=False, limit=5))
    assert res["success"] is True
    assert res["activated"] == []
    match_names = {m["name"] for m in res["matches"]}
    assert {"extra_blueprint_start", "extra_blueprint_milestone"}.issubset(match_names)

    current = {t.name for t in asyncio.run(mcp_server_mod.server.list_tools())}
    assert "extra_blueprint_start" not in current


def test_extra_call_tool_invokes_hidden_tool_and_validates_inputs() -> None:
    apply_tool_profile(mcp_server_mod.server, "core")
    active = {t.name for t in asyncio.run(mcp_server_mod.server.list_tools())}
    assert "extra_stats" not in active

    stats_result = asyncio.run(mcp_server_mod.extra_call_tool("extra_stats", {}))
    assert isinstance(stats_result, dict)

    bad_tool = asyncio.run(mcp_server_mod.extra_call_tool("os.system", {}))
    assert bad_tool["success"] is False

    meta_recursion = asyncio.run(mcp_server_mod.extra_call_tool("extra_call_tool", {}))
    assert meta_recursion["success"] is False

    bad_args = asyncio.run(mcp_server_mod.extra_call_tool("extra_stats", {"bogus_kwarg": 123}))
    assert bad_args["success"] is False
    assert "Unexpected arguments" in bad_args["error"]


def test_cloud_relay_still_executes_hidden_tool_under_core_profile(monkeypatch: pytest.MonkeyPatch) -> None:
    from extra.relay.client import execute_local_tool

    apply_tool_profile(mcp_server_mod.server, "core")
    active = {t.name for t in asyncio.run(mcp_server_mod.server.list_tools())}
    assert "extra_indicate_status" not in active

    fake_ctrl = MagicMock()
    monkeypatch.setattr(mcp_server_mod, "get_indicator_controller", lambda: fake_ctrl)

    relay_res = asyncio.run(
        execute_local_tool("extra_indicate_status", {"status": "idle", "message": "probe"})
    )
    assert relay_res.get("success") is True
    fake_ctrl.task_indicate_status.assert_called_once_with(status="idle", message="probe", play_sound=False)


def test_main_defaults_to_core_profile_and_cli_passes_profile(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("EXTRA_MCP_PROFILE", raising=False)
    monkeypatch.setattr(mcp_server_mod.server, "run", lambda **kwargs: None)
    monkeypatch.setattr(mcp_server_mod, "ensure_dpi_aware", lambda: None)
    monkeypatch.setattr(mcp_server_mod, "attach_input_desktop", lambda: None)

    mcp_server_mod.main(transport="stdio")
    tools = {t.name for t in asyncio.run(mcp_server_mod.server.list_tools())}
    assert len(tools) == 13

    from extra import cli

    captured: dict[str, object] = {}

    def _fake_main(**kwargs):
        captured.update(kwargs)

    with patch("extra.mcp.server.main", side_effect=_fake_main):
        monkeypatch.setattr(sys, "argv", ["extra", "run", "--profile", "core,browser"])
        with pytest.raises(SystemExit) as exc:
            cli.main()

    assert exc.value.code == 0
    assert captured["profile"] == "core,browser"


def test_removed_ghost_and_pip_tools_stay_absent() -> None:
    apply_tool_profile(mcp_server_mod.server, "full")
    live_names = {t.name for t in asyncio.run(mcp_server_mod.server.list_tools())}
    catalog_names = set(get_catalog_names())

    assert "extra_pip_control" not in live_names
    assert "extra_pip_control" not in catalog_names
    assert not any("pip_control" in name or "ghost_mode" in name for name in live_names)

    pip_search = asyncio.run(mcp_server_mod.extra_tool_search(query="pip"))
    pip_matches = {item["name"] for item in pip_search.get("matches", [])}
    assert "extra_pip_control" not in pip_matches
    assert not pip_matches


def test_r7_approval_tool_discovered_and_called_via_extra_call_tool() -> None:
    from extra.core.security.approval_gate import get_approval_gate, reset_approval_gate

    reset_approval_gate()
    apply_tool_profile(mcp_server_mod.server, "core")
    try:
        search_res = asyncio.run(mcp_server_mod.extra_tool_search(query="approval", activate=True))
        matches = {item["name"] for item in search_res.get("matches", [])}
        assert "extra_request_approval" in matches

        gate = get_approval_gate()
        res = asyncio.run(
            mcp_server_mod.extra_call_tool(
                "extra_request_approval",
                {"reason": "R7 integration test", "wait_sec": 0},
            )
        )
        assert res["status"] == "pending_approval"
        assert res["approval_id"]
        assert gate.resolve(res["approval_id"], "approved", resolved_via="cockpit") is True

        res2 = asyncio.run(
            mcp_server_mod.extra_call_tool(
                "extra_request_approval",
                {"approval_id": res["approval_id"], "wait_sec": 0},
            )
        )
        assert res2["status"] == "approved"
        assert res2["approved"] is True
    finally:
        reset_approval_gate()
        apply_tool_profile(mcp_server_mod.server, "full")


def test_w4_call_catalog_tool_negative_guards() -> None:
    apply_tool_profile(mcp_server_mod.server, "core")
    try:
        empty_res = asyncio.run(mcp_server_mod.extra_call_tool("", {}))
        assert empty_res["success"] is False

        search_self = asyncio.run(mcp_server_mod.extra_call_tool("extra_tool_search", {"query": "click"}))
        assert search_self["success"] is False

        unknown_res = asyncio.run(mcp_server_mod.extra_call_tool("extra_nonexistent_tool", {}))
        assert unknown_res["success"] is False
    finally:
        apply_tool_profile(mcp_server_mod.server, "full")
