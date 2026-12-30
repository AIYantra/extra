"""Marker-delimited block management for shared user instruction files (e.g. ~/.gemini/GEMINI.md).

Extra only ever rewrites the text between its own markers, so user content around it
survives `extra setup`, `extra update` and `extra uninstall`.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

START = "<!-- EXTRA:START -->"
END = "<!-- EXTRA:END -->"

_BLOCK_RE = re.compile(re.escape(START) + r".*?" + re.escape(END) + r"\n?", re.DOTALL)
_FRONTMATTER_RE = re.compile(r"\A---\s*\n.*?\n---\s*\n?", re.DOTALL)
# Pre-marker installs appended the raw rule file (YAML frontmatter first) to the end of the file.
_LEGACY_TAIL_RE = re.compile(
    r"(?:^|\n)---[ \t]*\n(?:name:[^\n]*\n)?trigger:[ \t]*always_on[ \t]*\n.*\Z", re.DOTALL
)


def strip_frontmatter(text: str) -> str:
    return _FRONTMATTER_RE.sub("", text, count=1).lstrip("\n")


def render_block(rule_text: str) -> str:
    return f"{START}\n{strip_frontmatter(rule_text).rstrip()}\n{END}\n"


def upsert_block(existing: str, rule_text: str) -> str:
    """Returns `existing` with Extra's block inserted or replaced; other content is untouched."""
    block = render_block(rule_text)
    if START in existing and END in existing:
        return _BLOCK_RE.sub(lambda _m: block, existing, count=1)
    legacy = _LEGACY_TAIL_RE.search(existing)
    if legacy:
        head = existing[: legacy.start()].rstrip("\n")
        return (head + "\n\n" if head else "") + block
    if not existing.strip():
        return block
    return existing.rstrip("\n") + "\n\n" + block


def remove_block(existing: str) -> str:
    """Removes Extra's block (marked or legacy) and returns the remaining user content."""
    if START in existing and END in existing:
        out = _BLOCK_RE.sub("", existing, count=1)
    else:
        legacy = _LEGACY_TAIL_RE.search(existing)
        out = existing[: legacy.start()] if legacy else existing
    return out.rstrip("\n") + "\n" if out.strip() else ""


def upsert_file(path: Path, rule_text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    existing = path.read_text(encoding="utf-8") if path.exists() else ""
    path.write_text(upsert_block(existing, rule_text), encoding="utf-8")


def remove_from_file(path: Path) -> bool:
    """Strips Extra's block from `path`; deletes the file if nothing else remains. Returns True if changed."""
    if not path.exists():
        return False
    existing = path.read_text(encoding="utf-8")
    cleaned = remove_block(existing)
    if cleaned == existing:
        return False
    if cleaned.strip():
        path.write_text(cleaned, encoding="utf-8")
    else:
        path.unlink()
    return True


def main(argv: list[str]) -> int:
    """CLI used by install.sh: `python -m extra.core.rule_block upsert <target> <rule_file>`."""
    if len(argv) == 3 and argv[0] == "upsert":
        upsert_file(Path(argv[1]).expanduser(), Path(argv[2]).read_text(encoding="utf-8"))
        return 0
    if len(argv) == 2 and argv[0] == "remove":
        remove_from_file(Path(argv[1]).expanduser())
        return 0
    print("usage: rule_block (upsert <target> <rule_file> | remove <target>)", file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
