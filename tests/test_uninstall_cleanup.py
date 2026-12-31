"""extra uninstall: preserves user content, never strips shared PATH entries, dry-run never prompts."""

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from extra.core import rule_block as rb
from extra.core import uninstall as un

RULE = "---\nname: extra-automation\ntrigger: always_on\ndescription: d\n---\n## Extra macOS Desktop Automation Protocol\nbody\n"


class FakeHome(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.home = Path(self._tmp.name)
        self._env = patch.dict(os.environ, {"HOME": str(self.home), "USERPROFILE": str(self.home)})
        self._env.start()
        self._sys = patch.object(un.platform, "system", return_value="Darwin")
        self._sys.start()
        self._run = patch.object(un.subprocess, "run", side_effect=FileNotFoundError)
        self._run.start()
        # Never touch the real temp dir or real system launcher links.
        self._tmpdir = tempfile.TemporaryDirectory()
        self._gettemp = patch.object(un.tempfile, "gettempdir", return_value=self._tmpdir.name)
        self._gettemp.start()
        self._links = patch.object(un, "_SYSTEM_BIN_LINKS", (self.home / "sysbin" / "extra",))
        self._links.start()

    def tearDown(self):
        self._links.stop()
        self._gettemp.stop()
        self._tmpdir.cleanup()
        self._run.stop()
        self._sys.stop()
        self._env.stop()
        self._tmp.cleanup()

    def test_dry_run_never_prompts(self):
        with patch.object(un, "prompt_gui_confirmation", side_effect=AssertionError("prompted")):
            self.assertEqual(
                un.perform_uninstall(force=False, dry_run=True, extra_dir=self.home / ".extra"), 0
            )

    def test_gemini_user_content_survives(self):
        gem = self.home / ".gemini" / "GEMINI.md"
        gem.parent.mkdir(parents=True)
        gem.write_text("# Mine\nkeep\n", encoding="utf-8")
        rb.upsert_file(gem, RULE)
        un.cleanup_antigravity()
        self.assertEqual(gem.read_text(encoding="utf-8"), "# Mine\nkeep\n")

    def test_empty_agents_dir_is_removed_but_foreign_files_stay(self):
        rules = self.home / ".agents" / "rules"
        rules.mkdir(parents=True)
        (rules / "extra_automation.md").write_text("x", encoding="utf-8")
        un.cleanup_antigravity()
        self.assertFalse((self.home / ".agents").exists())
        rules.mkdir(parents=True)
        (rules / "extra_automation.md").write_text("x", encoding="utf-8")
        (rules / "mine.md").write_text("keep", encoding="utf-8")
        un.cleanup_antigravity()
        self.assertTrue((rules / "mine.md").exists())

    def test_cli_wrapper_removed_and_local_bin_path_kept(self):
        wrapper = self.home / ".local" / "bin" / "extra"
        wrapper.parent.mkdir(parents=True)
        wrapper.write_text("#!/bin/sh\n", encoding="utf-8")
        zshrc = self.home / ".zshrc"
        zshrc.write_text(
            '# Extra CLI Path\nexport PATH="$HOME/.local/bin:$PATH"\nalias ll=ls\n', encoding="utf-8"
        )
        un.cleanup_cli_wrapper_and_caches()
        un.remove_from_user_path()
        self.assertFalse(wrapper.exists())
        text = zshrc.read_text(encoding="utf-8")
        self.assertIn('export PATH="$HOME/.local/bin:$PATH"', text)
        self.assertIn("alias ll=ls", text)

    def test_ide_configs_cleaned_for_cursor_cline_roo(self):
        cfgs = [
            self.home / ".cursor" / "mcp.json",
            self.home
            / "Library/Application Support/Code/User/globalStorage/saoudrizwan.claude-dev/settings/cline_mcp_settings.json",
        ]
        for c in cfgs:
            c.parent.mkdir(parents=True)
            c.write_text(json.dumps({"mcpServers": {"extra": {}, "other": {}}}), encoding="utf-8")
        un.cleanup_ide_configs()
        for c in cfgs:
            self.assertEqual(list(json.loads(c.read_text(encoding="utf-8"))["mcpServers"]), ["other"])

    def test_legacy_heading_section_keeps_user_sections_and_writes_backup(self):
        gem = self.home / ".gemini" / "GEMINI.md"
        gem.parent.mkdir(parents=True)
        gem.write_text(
            "# Mine\nkeep\n\n## Extra macOS Desktop Automation Protocol\nbody\n\n## My Notes\nstay\n",
            encoding="utf-8",
        )
        self.assertTrue(un._strip_legacy_heading_block(gem))
        text = gem.read_text(encoding="utf-8")
        self.assertIn("## My Notes\nstay", text)
        self.assertNotIn("Extra macOS Desktop", text)
        self.assertTrue(gem.with_name("GEMINI.md.bak").exists())

    def test_windows_ide_paths_use_appdata(self):
        appdata = self.home / "AppData" / "Roaming"
        cfg = (
            appdata
            / "Code"
            / "User"
            / "globalStorage"
            / "saoudrizwan.claude-dev"
            / "settings"
            / "cline_mcp_settings.json"
        )
        cfg.parent.mkdir(parents=True)
        cfg.write_text(json.dumps({"mcpServers": {"extra": {}}}), encoding="utf-8")
        with (
            patch.object(un.platform, "system", return_value="Windows"),
            patch.dict(os.environ, {"APPDATA": str(appdata)}),
        ):
            un.cleanup_ide_configs()
        self.assertEqual(json.loads(cfg.read_text(encoding="utf-8"))["mcpServers"], {})

    def test_disclaimer_has_no_stale_wording(self):
        self.assertNotIn("KùzuDB", un.DISCLAIMER_TEXT)
        self.assertNotIn("%USERPROFILE%", un.DISCLAIMER_TEXT)


if __name__ == "__main__":
    unittest.main()
