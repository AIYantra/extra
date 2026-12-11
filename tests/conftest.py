"""
Project Extra — Test Harness Configuration & Partitioning Fixtures
Enforces strict directory-based test tiers (unit / integration / platform / e2e),
platform gating, state isolation, and network-isolation guards in unit tests.
"""

from __future__ import annotations

import socket
import sys
from pathlib import Path

import pytest


def pytest_configure(config: pytest.Config) -> None:
    """Register custom markers dynamically if not present in pyproject.toml."""
    markers = [
        ("unit", "Fast isolated unit tests with zero disk/network/GUI dependencies"),
        ("integration", "Subsystem integration tests using real collaborating modules"),
        ("windows", "Tests requiring Windows Win32 / UIA subsystems"),
        ("linux", "Tests requiring Linux X11 / Wayland / AT-SPI2 subsystems"),
        ("macos", "Tests requiring macOS Quartz / Accessibility subsystems"),
        ("benchmark", "Performance profiling and stress benchmark suites"),
        ("security", "Security audit and vulnerability verification tests"),
        ("e2e", "End-to-end live desktop and installer verification tests"),
    ]
    for name, desc in markers:
        config.addinivalue_line("markers", f"{name}: {desc}")


def _skip_unless_platform(item: pytest.Item, expected_platform: str, label: str) -> None:
    if sys.platform != expected_platform:
        item.add_marker(pytest.mark.skip(reason=f"Requires {label} host (current: {sys.platform})"))


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    """Categorize collected tests by directory tier and apply platform skips."""
    current_platform = sys.platform

    for item in items:
        path_parts = {p.lower() for p in Path(item.fspath).parts}
        file_name = item.path.name.lower()

        if "benchmark" in file_name or "acceleration" in file_name:
            item.add_marker(pytest.mark.benchmark)

        if "security" in file_name:
            item.add_marker(pytest.mark.security)

        # Tiered directory classification (preferred)
        if "unit" in path_parts:
            item.add_marker(pytest.mark.unit)
            continue
        if "e2e" in path_parts:
            item.add_marker(pytest.mark.e2e)
            continue
        if "platform" in path_parts:
            if "macos" in file_name:
                item.add_marker(pytest.mark.macos)
                _skip_unless_platform(item, "darwin", "macOS")
            elif "linux" in file_name:
                item.add_marker(pytest.mark.linux)
                _skip_unless_platform(item, "linux", "Linux")
            elif "windows" in file_name:
                item.add_marker(pytest.mark.windows)
                _skip_unless_platform(item, "win32", "Windows")
            continue
        if "integration" in path_parts:
            item.add_marker(pytest.mark.integration)
            continue

        # Legacy flat-file platform gating (does NOT falsely mark uncategorized tests as unit)
        if file_name.startswith("test_macos_") or "pillar3_tcc" in file_name:
            item.add_marker(pytest.mark.macos)
            if current_platform != "darwin":
                _skip_unless_platform(item, "darwin", "macOS")
        elif file_name.startswith("test_linux_"):
            item.add_marker(pytest.mark.linux)
            if current_platform != "linux":
                _skip_unless_platform(item, "linux", "Linux")
        elif file_name.startswith("test_windows_") or file_name == "test_child_session.py":
            item.add_marker(pytest.mark.windows)
            if current_platform != "win32":
                _skip_unless_platform(item, "win32", "Windows")
        else:
            item.add_marker(pytest.mark.integration)


@pytest.fixture(autouse=True)
def block_network_in_unit_tests(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    """Prevent unit tests in tests/unit/ from making real network calls."""
    if "unit" not in Path(request.node.fspath).parts:
        return

    orig_connect = socket.socket.connect

    def _forbid_external_connect(self, address, *args, **kwargs):  # type: ignore[no-untyped-def]
        host = address[0] if isinstance(address, tuple) and address else address
        if host in ("127.0.0.1", "::1", "localhost"):
            return orig_connect(self, address, *args, **kwargs)
        raise RuntimeError(
            f"External network socket connect({address!r}) is forbidden inside tests/unit/. "
            "Move network tests to tests/integration/ or tests/e2e/."
        )

    monkeypatch.setattr(socket.socket, "connect", _forbid_external_connect)


@pytest.fixture(autouse=True)
def isolate_extra_global_state():
    """Guarantee memory recorder and speed mode state do not leak across tests."""
    yield
    try:
        from extra.core.memory.ingest import reset_active_recorder

        reset_active_recorder()
    except Exception:
        pass
    try:
        from extra.core.mode import ExecutionMode, set_execution_mode

        set_execution_mode(ExecutionMode.BALANCED)
    except Exception:
        pass
    # ISSUE-005: create_unified_mcp_app() narrows the global FastMCP singleton to "core" (13 tools).
    # Restore "full" only if already imported so no test leaks a truncated profile into later suites.
    mcp_mod = sys.modules.get("extra.mcp.server")
    if mcp_mod is not None:
        if hasattr(mcp_mod, "_stall_breaker"):
            mcp_mod._stall_breaker.is_paused = False
        if hasattr(mcp_mod, "_is_engine_paused"):
            mcp_mod._is_engine_paused = False
        if hasattr(mcp_mod, "server"):
            try:
                from extra.mcp.tool_profiles import apply_tool_profile

                apply_tool_profile(mcp_mod.server, "full")
            except Exception:
                pass
