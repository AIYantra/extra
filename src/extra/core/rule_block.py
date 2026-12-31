"""Marker-delimited block management for shared user instruction files (e.g. ~/.gemini/GEMINI.md).

Extra only ever rewrites the text between its own markers, so user content around it
survives `extra setup`, `extra update` and `extra uninstall`.
"""

from __future__ import annotations

import os
import re
import sys
import tempfile
from pathlib import Path
from typing import Optional, Tuple

START = "<!-- EXTRA:START -->"
END = "<!-- EXTRA:END -->"

_BLOCK_RE = re.compile(re.escape(START) + r".*?" + re.escape(END) + r"\n?", re.DOTALL)
_FRONTMATTER_RE = re.compile(r"\A---\s*\n.*?\n---\s*\n?", re.DOTALL)
# Pre-marker installs appended the raw rule file (YAML frontmatter first).
_LEGACY_HEAD_RE = re.compile(
    r"(?:^|\n)(---[ \t]*\n(?:name:[^\n]*\n)?trigger:[ \t]*always_on[ \t]*\n.*?\n---[ \t]*\n)", re.DOTALL
)
_HEADING_RE = re.compile(r"^(#{1,2})\s+(.*)$")


def strip_frontmatter(text: str) -> str:
    return _FRONTMATTER_RE.sub("", text, count=1).lstrip("\n")


def render_block(rule_text: str) -> str:
    return f"{START}\n{strip_frontmatter(rule_text).rstrip()}\n{END}\n"


def _legacy_span(text: str) -> Optional[Tuple[int, int]]:
    """Finds a pre-marker Extra section: its frontmatter, the "## Extra ..." heading and body.

    The span ends at the next top-level or second-level heading that is not Extra's own, so
    user sections placed after Extra's rule are never swallowed.
    """
    head = _LEGACY_HEAD_RE.search(text)
    if not head:
        return None
    start = head.start(1)
    pos = head.end(1)
    for line_match in re.finditer(r"[^\n]*\n?", text[pos:]):
        line = line_match.group(0)
        if not line:
            break
        h = _HEADING_RE.match(line.rstrip("\n"))
        if h and not h.group(2).startswith("Extra"):
            return start, pos + line_match.start()
    return start, len(text)


def upsert_block(existing: str, rule_text: str) -> str:
    """Returns `existing` with Extra's block inserted or replaced; other content is untouched."""
    block = render_block(rule_text)
    if START in existing and END in existing:
        return _BLOCK_RE.sub(lambda _m: block, existing, count=1)
    span = _legacy_span(existing)
    if span:
        head = existing[: span[0]].rstrip("\n")
        tail = existing[span[1] :].lstrip("\n")
        return (head + "\n\n" if head else "") + block + ("\n" + tail if tail else "")
    if not existing.strip():
        return block
    return existing.rstrip("\n") + "\n\n" + block


def _remove(existing: str) -> Tuple[str, bool]:
    """Removes Extra's block (marked or legacy). Returns (text, removed_anything)."""
    if START in existing and END in existing:
        out, count = _BLOCK_RE.subn("", existing, count=1)
        removed = count > 0
    else:
        span = _legacy_span(existing)
        if not span:
            return existing, False
        head = existing[: span[0]].rstrip("\n")
        tail = existing[span[1] :].lstrip("\n")
        out = "\n\n".join(part for part in (head, tail) if part)
        removed = True
    out = out.rstrip("\n") + "\n" if out.strip() else ""
    return out, removed


def remove_block(existing: str) -> str:
    """Removes Extra's block and returns the remaining user content."""
    out, removed = _remove(existing)
    return out if removed else existing


def atomic_write_text(path: Path, text: str) -> None:
    """Writes `text` via a sibling temp file and os.replace, preserving the file mode."""
    path.parent.mkdir(parents=True, exist_ok=True)
    mode = None
    try:
        mode = path.stat().st_mode & 0o777
    except OSError:
        pass
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as fh:
            fh.write(text)
        if mode is not None:
            os.chmod(tmp, mode)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def upsert_file(path: Path, rule_text: str) -> None:
    existing = path.read_text(encoding="utf-8") if path.exists() else ""
    atomic_write_text(path, upsert_block(existing, rule_text))


def remove_from_file(path: Path) -> bool:
    """Strips Extra's block from `path`; deletes the file if nothing else remains. Returns True if changed."""
    if not path.exists():
        return False
    existing = path.read_text(encoding="utf-8")
    cleaned, removed = _remove(existing)
    if not removed:
        return False
    if cleaned.strip():
        atomic_write_text(path, cleaned)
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
