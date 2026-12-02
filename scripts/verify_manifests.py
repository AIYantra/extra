#!/usr/bin/env python3
"""Verify version parity and schema validity across all Extra release manifests."""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Callable, List, Tuple

EXTRA_ROOT = Path(__file__).resolve().parent.parent
WEB_ROOT = EXTRA_ROOT.parent / "extra.yantraos.com"


def get_canonical_version() -> str:
    pyproject = EXTRA_ROOT / "pyproject.toml"
    text = pyproject.read_text(encoding="utf-8")
    match = re.search(r'(?m)^version\s*=\s*"([^"]+)"', text)
    if not match:
        raise RuntimeError("Could not locate project version in pyproject.toml")
    return match.group(1)


def _check_regex(path: Path, pattern: str, label: str) -> Tuple[bool, str]:
    if not path.exists():
        return False, f"Missing file: {path}"
    text = path.read_text(encoding="utf-8")
    if re.search(pattern, text):
        return True, f"OK: {label}"
    return False, f"Version mismatch in {path.relative_to(EXTRA_ROOT.parent)}: expected pattern {pattern!r}"


def _check_json_version(
    path: Path, extractor: Callable[[dict], List[str]], expected: str
) -> Tuple[bool, str]:
    if not path.exists():
        return False, f"Missing JSON file: {path}"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        return False, f"Invalid JSON in {path}: {exc}"
    found = extractor(data)
    if not found or any(v != expected for v in found):
        return False, f"Version mismatch in {path.name}: found {found!r}, expected {expected!r}"
    return True, f"OK: {path.name} ({expected})"


def verify(expected_version: str, check_web: bool = False) -> int:
    ver_re = re.escape(expected_version)
    comma_ver = re.escape(expected_version.replace(".", ", "))

    checks: List[Tuple[bool, str]] = [
        _check_regex(
            EXTRA_ROOT / "src/extra/__init__.py", rf'__version__\s*=\s*"{ver_re}"', "src/extra/__init__.py"
        ),
        _check_regex(EXTRA_ROOT / "src/extra/cli.py", rf'__version__\s*=\s*"{ver_re}"', "src/extra/cli.py"),
        _check_regex(
            EXTRA_ROOT / "src/extra/mcp/server.py",
            rf'_EXTRA_VERSION\s*=\s*"{ver_re}"',
            "src/extra/mcp/server.py",
        ),
        _check_regex(
            EXTRA_ROOT / "src/extra/relay/client.py", rf"Extra-Client/{ver_re}", "src/extra/relay/client.py"
        ),
        _check_regex(
            EXTRA_ROOT / "src/extra/relay/manager.py",
            rf"Extra-Desktop/{ver_re}",
            "src/extra/relay/manager.py",
        ),
        _check_regex(EXTRA_ROOT / "smithery.yaml", rf'(?m)^version:\s*"{ver_re}"', "smithery.yaml"),
        _check_regex(EXTRA_ROOT / "Formula/extra.rb", rf"v{ver_re}\.tar\.gz", "Formula/extra.rb URL"),
        _check_regex(EXTRA_ROOT / "Formula/extra.rb", rf"extra {ver_re}", "Formula/extra.rb test"),
        _check_regex(EXTRA_ROOT / "install.sh", rf'\\"version\\":\\"{ver_re}\\"', "install.sh"),
        _check_regex(EXTRA_ROOT / "install.ps1", rf'"version":"{ver_re}"', "install.ps1"),
        _check_regex(
            EXTRA_ROOT / "app/src/utils/appMeta.ts", rf'DEFAULT_APP_VERSION\s*=\s*"{ver_re}"', "appMeta.ts"
        ),
        _check_regex(
            EXTRA_ROOT / "app/src/components/dashboard/DashboardTopBar.tsx",
            rf'"v{ver_re}"',
            "DashboardTopBar.tsx",
        ),
        _check_regex(
            EXTRA_ROOT / "app/version_info.txt", rf"filevers=\({comma_ver}, 0\)", "version_info.txt filevers"
        ),
        _check_regex(
            EXTRA_ROOT / "app/version_info.txt",
            rf"FileVersion', '{ver_re}\.0'",
            "version_info.txt FileVersion",
        ),
        _check_regex(
            EXTRA_ROOT / "app/src-tauri/Cargo.toml", rf'(?m)^version\s*=\s*"{ver_re}"', "Cargo.toml"
        ),
        _check_json_version(EXTRA_ROOT / "package.json", lambda d: [d.get("version", "")], expected_version),
        _check_json_version(
            EXTRA_ROOT / "server.json",
            lambda d: [d.get("version", "")] + [p.get("version", "") for p in d.get("packages", [])],
            expected_version,
        ),
        _check_json_version(EXTRA_ROOT / "glama.json", lambda d: [d.get("version", "")], expected_version),
        _check_json_version(EXTRA_ROOT / "manifest.json", lambda d: [d.get("version", "")], expected_version),
        _check_json_version(
            EXTRA_ROOT / ".cursor-plugin/plugin.json", lambda d: [d.get("version", "")], expected_version
        ),
        _check_json_version(
            EXTRA_ROOT / "app/package.json", lambda d: [d.get("version", "")], expected_version
        ),
        _check_json_version(
            EXTRA_ROOT / "app/src-tauri/tauri.conf.json", lambda d: [d.get("version", "")], expected_version
        ),
    ]

    # Validate plugin.json JSON syntax (may carry independent OpenAI plugin release versioning)
    plugin_path = EXTRA_ROOT / "plugin.json"
    if plugin_path.exists():
        try:
            json.loads(plugin_path.read_text(encoding="utf-8"))
            checks.append((True, "OK: plugin.json valid JSON"))
        except json.JSONDecodeError as exc:
            checks.append((False, f"Invalid JSON in plugin.json: {exc}"))

    if check_web and WEB_ROOT.exists():
        checks.append(
            _check_json_version(WEB_ROOT / "package.json", lambda d: [d.get("version", "")], expected_version)
        )
        checks.append(
            _check_json_version(
                WEB_ROOT / "public/api/version.json",
                lambda d: [d.get("version", "")],
                expected_version,
            )
        )

    failures = [msg for ok, msg in checks if not ok]
    for ok, msg in checks:
        prefix = "[PASS]" if ok else "[FAIL]"
        print(f"{prefix} {msg}")

    if failures:
        print(f"\nManifest verification failed with {len(failures)} error(s).", file=sys.stderr)
        return 1
    print(f"\nAll {len(checks)} manifest checks passed for v{expected_version}.")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Verify Extra manifest version parity and JSON syntax.")
    parser.add_argument("--tag", help="Optional git tag (e.g. v0.4.2) to validate against pyproject.toml.")
    parser.add_argument(
        "--check-web", action="store_true", help="Also verify sibling extra.yantraos.com manifests."
    )
    args = parser.parse_args()

    canonical = get_canonical_version()
    if args.tag:
        tag_ver = args.tag.lstrip("v")
        if tag_ver != canonical:
            print(
                f"[FAIL] Git tag {args.tag!r} does not match pyproject.toml version {canonical!r}",
                file=sys.stderr,
            )
            return 1
    return verify(canonical, check_web=args.check_web)


if __name__ == "__main__":
    raise SystemExit(main())
