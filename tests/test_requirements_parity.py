"""requirements.txt must list every dependency name declared in pyproject.toml (platform markers included)."""

import re
import sys
import unittest
from pathlib import Path

if sys.version_info >= (3, 11):
    import tomllib
else:  # Python 3.10 (supported by this project) has no tomllib
    try:
        import tomli as tomllib
    except ModuleNotFoundError:
        tomllib = None

ROOT = Path(__file__).resolve().parents[1]


def _name(spec: str) -> str:
    return re.split(r"[<>=!~;\s\[]", spec.strip(), maxsplit=1)[0].lower().replace("_", "-")


@unittest.skipIf(tomllib is None, "needs tomllib (3.11+) or tomli")
class RequirementsParity(unittest.TestCase):
    def test_requirements_cover_pyproject_dependencies(self):
        deps = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]["dependencies"]
        reqs = {
            _name(line)
            for line in (ROOT / "requirements.txt").read_text(encoding="utf-8").splitlines()
            if line.strip() and not line.lstrip().startswith("#")
        }
        missing = sorted({_name(d) for d in deps} - reqs)
        self.assertEqual(missing, [], f"requirements.txt is missing: {missing}")


if __name__ == "__main__":
    unittest.main()
