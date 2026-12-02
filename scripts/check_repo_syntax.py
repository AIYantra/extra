#!/usr/bin/env python3
"""Lightweight syntax and conflict-marker check for staged files."""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

import yaml

CONFLICT_RE = re.compile(
    rb"^(?:" + b"<" * 7 + rb" |" + b"=" * 7 + rb"\r?$|" + b">" * 7 + rb" )",
    re.MULTILINE,
)


def check_file(path: Path) -> str | None:
    if not path.is_file():
        return None
    raw = path.read_bytes()
    if CONFLICT_RE.search(raw):
        return f"Merge conflict marker detected in {path}"

    suffix = path.suffix.lower()
    if suffix == ".json":
        try:
            json.loads(raw.decode("utf-8"))
        except Exception as exc:
            return f"Invalid JSON in {path}: {exc}"
    elif suffix in {".yml", ".yaml"}:
        try:
            yaml.safe_load(raw.decode("utf-8"))
        except Exception as exc:
            return f"Invalid YAML in {path}: {exc}"
    return None


def main(argv: list[str]) -> int:
    errors: list[str] = []
    for arg in argv:
        err = check_file(Path(arg))
        if err:
            errors.append(err)
    if errors:
        for err in errors:
            print(err, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
