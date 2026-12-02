"""Unit tests for cross-platform station launcher candidate ordering (no source-text grepping)."""

from __future__ import annotations

from pathlib import Path

from extra.cli import get_station_candidates


def test_macos_candidates_prevent_fork_bomb() -> None:
    """Extra.app/applet must never appear and run_app.py must precede native .app bundles."""
    home = Path("/Users/tester")
    app_dir = Path("/repo/app")
    candidates = get_station_candidates(
        "darwin",
        home=home,
        app_dir=app_dir,
        env={},
        which_fn=lambda _: None,
    )
    rendered = [c.as_posix() for c in candidates]
    assert all("applet" not in p.lower() for p in rendered), f"Fork-bomb applet path found: {rendered}"

    run_app_idx = next(i for i, p in enumerate(rendered) if p.endswith("run_app.py"))
    native_app_idx = next(i for i, p in enumerate(rendered) if "ExtraApp.app" in p)
    assert run_app_idx < native_app_idx


def test_windows_candidates_prioritize_run_app_over_exe() -> None:
    """run_app.py precedes ExtraApp.exe on Windows to stay Smart App Control compliant."""
    home = Path("C:/Users/tester")
    app_dir = Path("D:/repo/app")
    candidates = get_station_candidates(
        "win32",
        home=home,
        app_dir=app_dir,
        env={"LOCALAPPDATA": "C:/Users/tester/AppData/Local"},
        which_fn=lambda _: "C:/Tools/ExtraApp.exe",
    )
    rendered = [c.as_posix() for c in candidates]
    run_app_idx = next(i for i, p in enumerate(rendered) if p.endswith("run_app.py"))
    exe_idx = next(i for i, p in enumerate(rendered) if p.endswith("ExtraApp.exe"))
    assert run_app_idx < exe_idx


def test_env_override_takes_first_priority() -> None:
    """EXTRA_STATION_BIN takes highest precedence on any OS."""
    override = "/custom/bin/ExtraStation"
    candidates = get_station_candidates(
        "linux",
        home=Path("/home/tester"),
        app_dir=Path("/repo/app"),
        env={"EXTRA_STATION_BIN": override},
        which_fn=lambda _: None,
    )
    assert candidates[0].as_posix() == override
