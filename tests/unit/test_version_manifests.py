"""Unit tests for release manifest parity verification script."""

from __future__ import annotations

import importlib.util
from pathlib import Path

_SCRIPT_PATH = Path(__file__).resolve().parents[2] / "scripts" / "verify_manifests.py"


def _load_verifier():
    spec = importlib.util.spec_from_file_location("verify_manifests", _SCRIPT_PATH)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_repo_manifests_match_pyproject_version() -> None:
    """All Extra manifests must stay version-synchronized with pyproject.toml."""
    mod = _load_verifier()
    canonical = mod.get_canonical_version()
    assert mod.verify(canonical, check_web=False) == 0


def test_verifier_fails_on_version_mismatch() -> None:
    """Verifier must exit non-zero when checked against a mismatched release version."""
    mod = _load_verifier()
    assert mod.verify("99.99.99", check_web=False) == 1
