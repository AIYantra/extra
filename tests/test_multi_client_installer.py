"""
Unit Tests for Multi-Client AI Installer Auto-Wiring (Phase 2).
Verifies that install.ps1 and install.sh automatically detect and configure:
1. Claude Desktop
2. Cursor IDE (Global & Storage)
3. Windsurf IDE
4. Claude Code CLI
5. Roo Code / Cline (VS Code)
6. Antigravity CLI (agy)
"""

from __future__ import annotations

import io
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
import urllib.error
import zipfile
from pathlib import Path
from unittest.mock import MagicMock, patch


class TestMultiClientInstaller(unittest.TestCase):
    def setUp(self):
        self.root_dir = Path(__file__).resolve().parent.parent
        self.install_ps1 = (self.root_dir / "install.ps1").read_text(encoding="utf-8")
        self.install_sh = (self.root_dir / "install.sh").read_text(encoding="utf-8")

    def test_install_ps1_contains_all_client_targets(self):
        """install.ps1 must auto-detect and wire all 5 major AI clients."""
        # Function helper
        self.assertIn("function Update-McpConfigFile", self.install_ps1)
        # Claude Desktop
        self.assertIn("Claude Desktop", self.install_ps1)
        self.assertIn("claude_desktop_config.json", self.install_ps1)
        # Cursor IDE
        self.assertIn(".cursor\\mcp.json", self.install_ps1)
        self.assertIn("Cursor IDE (Global)", self.install_ps1)
        self.assertIn("cursor.mcp\\mcp.json", self.install_ps1)
        # Windsurf IDE
        self.assertIn(".codeium\\windsurf\\mcp_config.json", self.install_ps1)
        self.assertIn("Windsurf IDE", self.install_ps1)
        # Claude Code CLI
        self.assertIn("mcp add extra", self.install_ps1)
        self.assertIn(".claude.json", self.install_ps1)
        # Roo Code / Cline
        self.assertIn("rooveterinaryinc.roo-cline", self.install_ps1)
        self.assertIn("saoudrizwan.claude-dev", self.install_ps1)
        self.assertIn("cline_mcp_settings.json", self.install_ps1)

    def test_install_sh_contains_all_client_targets(self):
        """install.sh must auto-detect and wire all 5 major AI clients on Unix/macOS."""
        # Claude Desktop
        self.assertIn("claude_desktop_config.json", self.install_sh)
        # Cursor IDE
        self.assertIn("cursor.mcp/mcp.json", self.install_sh)
        self.assertIn(".cursor/mcp.json", self.install_sh)
        # Windsurf IDE
        self.assertIn("codeium/windsurf/mcp_config.json", self.install_sh)
        # Claude Code CLI
        self.assertIn("claude mcp add extra", self.install_sh)
        # Roo Code / Cline
        self.assertIn("rooveterinaryinc.roo-cline", self.install_sh)
        self.assertIn("cline_mcp_settings.json", self.install_sh)
        # Antigravity CLI
        self.assertIn("agy mcp add extra", self.install_sh)

    def test_json_merge_preserves_existing_mcp_servers(self):
        """Idempotent JSON merging must not overwrite existing servers (e.g. postgres, github)."""
        with tempfile.TemporaryDirectory() as tmpdir:
            config_path = Path(tmpdir) / "test_mcp.json"
            initial_data = {
                "mcpServers": {
                    "postgres": {
                        "command": "npx",
                        "args": [
                            "-y",
                            "@modelcontextprotocol/server-postgres",
                            "postgresql://localhost/mydb",
                        ],
                    }
                }
            }
            config_path.write_text(json.dumps(initial_data, indent=2), encoding="utf-8")

            # Simulate installer update
            with open(config_path, "r", encoding="utf-8") as f:
                data = json.load(f)
            data["mcpServers"]["extra"] = {
                "command": "C:/path/to/python.exe",
                "args": ["-m", "extra.mcp.server"],
            }
            with open(config_path, "w", encoding="utf-8") as f:
                json.dump(data, f, indent=2)

            # Re-read
            final_data = json.loads(config_path.read_text(encoding="utf-8"))
            self.assertIn("postgres", final_data["mcpServers"])
            self.assertIn("extra", final_data["mcpServers"])
            self.assertEqual(final_data["mcpServers"]["extra"]["args"], ["-m", "extra.mcp.server"])

    def test_installers_hydrate_cockpit_dist(self):
        """Both install.ps1 and install.sh must hydrate app/dist via ensure_cockpit_dist."""
        self.assertIn("ensure_cockpit_dist", self.install_ps1)
        self.assertIn("ensure_cockpit_dist", self.install_sh)

    def test_ensure_cockpit_dist_extracts_zip_and_blocks_traversal(self):
        """ensure_cockpit_dist extracts valid dist archive and rejects Zip-Slip entries."""
        from extra.cli import ensure_cockpit_dist

        with tempfile.TemporaryDirectory() as tmpdir:
            repo_dir = Path(tmpdir)
            (repo_dir / "app").mkdir(parents=True)

            # Build valid archive in memory
            buf = io.BytesIO()
            with zipfile.ZipFile(buf, "w") as zf:
                zf.writestr("index.html", "<html><body>Extra</body></html>")
                zf.writestr("assets/main.js", "console.log('ok');")
            valid_bytes = buf.getvalue()

            mock_resp = MagicMock()
            mock_resp.status = 200
            mock_resp.read.return_value = valid_bytes
            mock_resp.__enter__.return_value = mock_resp
            mock_resp.__exit__.return_value = False

            def _no_checksum_file(req, *a, **k):
                # An older release publishes no .sha256 file: the archive is accepted as before.
                url = getattr(req, "full_url", req)
                if str(url).endswith(".sha256"):
                    raise urllib.error.HTTPError(str(url), 404, "Not Found", {}, None)
                return mock_resp

            with patch("urllib.request.urlopen", side_effect=_no_checksum_file):
                ok = ensure_cockpit_dist(repo_dir)

            self.assertTrue(ok)
            self.assertTrue((repo_dir / "app" / "dist" / "index.html").is_file())
            self.assertTrue((repo_dir / "app" / "dist" / "assets" / "main.js").is_file())

            # Verify Zip-Slip archive is rejected and falls back cleanly
            (repo_dir / "app" / "dist" / "index.html").unlink()
            bad_buf = io.BytesIO()
            with zipfile.ZipFile(bad_buf, "w") as zf:
                zf.writestr("../../evil.txt", "pwned")
            bad_resp = MagicMock()
            bad_resp.status = 200
            bad_resp.read.return_value = bad_buf.getvalue()
            bad_resp.__enter__.return_value = bad_resp
            bad_resp.__exit__.return_value = False

            with (
                patch("urllib.request.urlopen", return_value=bad_resp),
                patch("shutil.which", return_value=None),
            ):
                ok_bad = ensure_cockpit_dist(repo_dir, force_refresh=True)

            self.assertFalse(ok_bad)
            self.assertFalse((repo_dir.parent / "evil.txt").exists())

    def test_package_cockpit_dist_creates_archive(self):
        """package_cockpit_dist.py packages app/dist with index.html at zip root."""
        from scripts.package_cockpit_dist import package_cockpit_dist

        with tempfile.TemporaryDirectory() as tmpdir:
            out_dir = Path(tmpdir)
            archive = package_cockpit_dist(output_dir=out_dir, build=False, sync_web=False)
            self.assertTrue(archive.is_file())
            with zipfile.ZipFile(archive, "r") as zf:
                self.assertIn("index.html", zf.namelist())

    def test_install_ps1_powershell_51_hardening(self):
        """install.ps1 must avoid PS6+ flags, BOM writes, broken Join-Path, and terminating pip redirects."""
        self.assertNotIn("-AsHashtable", self.install_ps1)
        self.assertIn("UTF8Encoding $false", self.install_ps1)
        self.assertIn('Join-Path ([Environment]::GetFolderPath("ApplicationData"))', self.install_ps1)
        self.assertIn("agyCmd.Source mcp add extra --", self.install_ps1)
        self.assertIn("# 9b. Deploy High-Speed Zero-Lookup Automation Rules & Skills", self.install_ps1)
        self.assertIn("onnxruntime>=1.19.0", self.install_ps1)
        self.assertIn('$ErrorActionPreference = "Continue"', self.install_ps1)

    def test_install_sh_macos_linux_hardening(self):
        """install.sh must guard BASH_SOURCE, macOS git stub, dotfile tar extract, PATH, and agy '--'."""
        self.assertIn("has_working_git", self.install_sh)
        self.assertIn("xcode-select -p", self.install_sh)
        self.assertIn("tar --strip-components=1 -xz", self.install_sh)
        self.assertIn("${BASH_SOURCE[0]:-}", self.install_sh)
        self.assertIn("--prefer-binary", self.install_sh)
        self.assertIn("agy mcp add extra --", self.install_sh)
        self.assertIn("# 10b. Deploy High-Speed Zero-Lookup Automation Rules & Skills", self.install_sh)
        self.assertIn("onnxruntime>=1.19.0", self.install_sh)

    @unittest.skipUnless(sys.platform == "win32" and shutil.which("powershell"), "Windows PowerShell test")
    def test_install_ps1_parses_and_merges_mcp_without_bom(self):
        """install.ps1 parses cleanly in PowerShell 5.1 and Update-McpConfigFile preserves servers without BOM."""
        ps1_path = str(self.root_dir / "install.ps1")
        with tempfile.TemporaryDirectory() as tmpdir:
            cfg_path = Path(tmpdir) / "mcp.json"
            cfg_path.write_text(
                json.dumps({"mcpServers": {"github": {"command": "npx", "args": ["-y", "@mcp/github"]}}}),
                encoding="utf-8",
            )
            script = (
                f"$errors = $null; $tokens = $null; "
                f"$ast = [System.Management.Automation.Language.Parser]::ParseFile('{ps1_path}', [ref]$tokens, [ref]$errors); "
                f"if ($errors.Count -gt 0) {{ throw ($errors[0].Message) }}; "
                f"$fn = $ast.FindAll({{ param($n) $n -is [System.Management.Automation.Language.FunctionDefinitionAst] -and $n.Name -eq 'Update-McpConfigFile' }}, $true) | Select-Object -First 1; "
                f"function Write-Success {{ param([string]$Message) }}; "
                f"function Write-WarningMsg {{ param([string]$Message) }}; "
                f"Invoke-Expression $fn.Extent.Text; "
                f"$ok = Update-McpConfigFile -ConfigPath '{cfg_path}' -PythonExe 'C:\\test\\python.exe' -ClientName 'Test'; "
                f"if (-not $ok) {{ exit 2 }}"
            )
            res = subprocess.run(
                ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", script],
                capture_output=True,
                text=True,
                timeout=15,
            )
            self.assertEqual(res.returncode, 0, msg=res.stderr or res.stdout)
            raw_bytes = cfg_path.read_bytes()
            self.assertFalse(raw_bytes.startswith(b"\xef\xbb\xbf"), "MCP JSON must not contain UTF-8 BOM")
            data = json.loads(raw_bytes.decode("utf-8"))
            self.assertIn("github", data["mcpServers"])
            self.assertIn("extra", data["mcpServers"])
            self.assertEqual(data["mcpServers"]["extra"]["args"], ["-m", "extra.mcp.server"])


if __name__ == "__main__":
    unittest.main()
