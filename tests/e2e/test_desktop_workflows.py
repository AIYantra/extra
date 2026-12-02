"""Deterministic OSWorld-style live desktop workflow E2E tests."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest


@pytest.mark.windows
def test_windows_notepad_launch_and_distill_roundtrip(tmp_path: Path) -> None:
    """Launch Notepad with a deterministic file, distill its real UIA tree, and clean up."""
    if sys.platform != "win32":
        pytest.skip("Windows-only live GUI E2E")
    if os.environ.get("EXTRA_SKIP_GUI_E2E") == "1":
        pytest.skip("GUI E2E explicitly disabled via EXTRA_SKIP_GUI_E2E=1")

    notepad_bin = shutil.which("notepad.exe")
    if not notepad_bin:
        pytest.skip("notepad.exe not found")

    from extra.core.distiller import UIDistiller
    from extra.core.focus import find_window_by_title
    from extra.core.platform.windows.geometry import is_current_session_active_console

    if not is_current_session_active_console():
        pytest.skip("No interactive Windows console session active")

    note_name = "extra_e2e_smoke_note.txt"
    note_file = tmp_path / note_name
    note_file.write_text("Extra E2E Deterministic Verification", encoding="utf-8")

    proc = subprocess.Popen([notepad_bin, str(note_file)])
    try:
        win = None
        deadline = time.monotonic() + 8.0
        while time.monotonic() < deadline:
            win = find_window_by_title("extra_e2e_smoke_note")
            if win:
                break
            time.sleep(0.2)

        if win is None:
            pytest.skip("Notepad window did not surface in headless/CI session")

        result = UIDistiller().distill_window(hwnd=win.hwnd, format="compact", max_elements=40)
        assert result.hwnd == win.hwnd
        assert result.element_count > 0
        assert "extra_e2e_smoke_note" in result.window_title.lower()
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=3)
        except Exception:
            proc.kill()
