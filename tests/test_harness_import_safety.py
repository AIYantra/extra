"""Importing harness_generator must not create directories in the current working directory."""

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / "src"


class NoImportSideEffects(unittest.TestCase):
    def test_import_creates_nothing_in_cwd(self):
        with tempfile.TemporaryDirectory() as cwd, tempfile.TemporaryDirectory() as home:
            env = dict(os.environ, PYTHONPATH=str(SRC), HOME=home, USERPROFILE=home)
            r = subprocess.run(
                [sys.executable, "-c", "import extra.core.evolution.harness_generator"],
                cwd=cwd,
                env=env,
                capture_output=True,
                text=True,
            )
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertEqual(os.listdir(cwd), [])

    def test_default_work_dir_is_under_home(self):
        from extra.core.evolution.harness_generator import HarnessSynthesizer

        synth = HarnessSynthesizer()
        self.assertTrue(str(synth.work_dir).startswith(str(Path.home())))


if __name__ == "__main__":
    unittest.main()
