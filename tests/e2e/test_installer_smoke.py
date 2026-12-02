"""End-to-end CLI, installer syntax, and isolated profile smoke tests."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]


def test_cli_version_and_key_json_in_isolated_home(tmp_path: Path) -> None:
    """Real subprocess execution of extra CLI inside a clean temporary HOME/USERPROFILE."""
    env = os.environ.copy()
    env["HOME"] = str(tmp_path)
    env["USERPROFILE"] = str(tmp_path)
    env["PYTHONPATH"] = str(REPO_ROOT / "src")

    ver_proc = subprocess.run(
        [sys.executable, "-m", "extra.cli", "--version"],
        capture_output=True,
        text=True,
        env=env,
        timeout=20,
    )
    assert ver_proc.returncode == 0, ver_proc.stderr
    assert "0." in ver_proc.stdout

    key_proc = subprocess.run(
        [sys.executable, "-m", "extra.cli", "key", "--json"],
        capture_output=True,
        text=True,
        env=env,
        timeout=20,
    )
    assert key_proc.returncode == 0, key_proc.stderr
    payload = json.loads(key_proc.stdout)
    assert "relay_key" in payload
    assert "device_id" in payload


@pytest.mark.skipif(sys.platform != "win32", reason="PowerShell AST check runs on Windows")
def test_install_ps1_parses_cleanly() -> None:
    """Validate install.ps1 has zero PowerShell syntax errors via .NET AST parser."""
    ps_bin = shutil.which("pwsh") or shutil.which("powershell")
    if not ps_bin:
        pytest.skip("PowerShell not available")

    script_path = REPO_ROOT / "install.ps1"
    assert script_path.is_file()
    cmd = (
        "$errors = $null; $tokens = $null; "
        f"[System.Management.Automation.Language.Parser]::ParseFile('{script_path}', [ref]$tokens, [ref]$errors) | Out-Null; "
        "if ($errors.Count -gt 0) { $errors | ForEach-Object { Write-Error $_.Message }; exit 1 }"
    )
    proc = subprocess.run([ps_bin, "-NoProfile", "-Command", cmd], capture_output=True, text=True, timeout=20)
    assert proc.returncode == 0, proc.stderr


def test_install_sh_syntax_valid() -> None:
    """Validate install.sh passes `bash -n` syntax check when a real bash binary is available."""
    git_bash = Path(r"C:\Program Files\Git\bin\bash.exe")
    bash_bin = str(git_bash) if (sys.platform == "win32" and git_bash.is_file()) else shutil.which("bash")
    if not bash_bin or (sys.platform == "win32" and "system32" in bash_bin.lower()):
        pytest.skip("Real bash binary not available (WSL shim excluded)")

    script_path = REPO_ROOT / "install.sh"
    assert script_path.is_file()
    proc = subprocess.run([bash_bin, "-n", str(script_path)], capture_output=True, text=True, timeout=15)
    assert proc.returncode == 0, proc.stderr
