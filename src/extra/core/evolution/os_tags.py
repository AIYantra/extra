"""
Shared OS-family tagging and YAML frontmatter helpers for Extra Skills.
"""

from __future__ import annotations

import datetime
import re
import sys
from typing import Any, Dict, Optional

VALID_OS_FAMILIES = ("windows", "macos", "linux", "cross_platform")


def get_current_os_family() -> str:
    """Returns canonical OS family for the current host ('windows', 'macos', or 'linux')."""
    if sys.platform.startswith("win"):
        return "windows"
    if sys.platform == "darwin":
        return "macos"
    return "linux"


def normalize_os_family(os_value: Optional[str], default: Optional[str] = None) -> str:
    """Normalizes OS labels into canonical values ('windows', 'macos', 'linux', 'cross_platform')."""
    raw = (os_value or "").strip().lower().replace("-", "_")
    if raw in ("win", "win32", "windows"):
        return "windows"
    if raw in ("mac", "darwin", "macos", "osx"):
        return "macos"
    if raw in ("linux", "posix", "ubuntu", "arch", "wayland", "x11"):
        return "linux"
    if raw in ("all", "any", "universal", "cross", "cross_platform"):
        return "cross_platform"
    return default or get_current_os_family()


def is_skill_compatible_with_os(
    skill_os: Optional[str],
    target_os: Optional[str] = None,
    strict_os: bool = False,
) -> bool:
    """
    Returns True if a skill tagged with `skill_os` should run on `target_os`
    (default: current host OS). Cross-platform skills are always compatible unless strict_os=True.
    """
    filter_raw = (target_os or "").strip().lower()
    if filter_raw in ("all", "any"):
        return True
    norm_skill = normalize_os_family(skill_os, default="cross_platform")
    norm_target = normalize_os_family(target_os, default=get_current_os_family())
    if norm_target == "cross_platform":
        return True if not strict_os else norm_skill == "cross_platform"
    if norm_skill == "cross_platform":
        return not strict_os
    return norm_skill == norm_target


def parse_skill_frontmatter_text(content: str) -> Dict[str, str]:
    """Parses key/value frontmatter fields from raw SKILL.md text."""
    match = re.search(r"^---\s*\n(.*?)\n---\s*(?:\n|$)", content or "", re.DOTALL)
    if not match:
        return {}
    meta: Dict[str, str] = {}
    for line in match.group(1).splitlines():
        if ":" in line:
            k, v = line.split(":", 1)
            meta[k.strip().lower()] = v.strip().strip("\"'")
    return meta


def _sanitize_fm_key(raw_key: str) -> str:
    return re.sub(r"[^a-z0-9_]", "_", (raw_key or "").strip().lower()).strip("_")


def _sanitize_fm_value(val: Any) -> str:
    """Strips CR/LF and control characters so YAML frontmatter lines cannot be injected."""
    cleaned = re.sub(r"[\r\n\x00-\x1f\x7f]+", " ", str(val)).strip()
    return cleaned[:240]


def upsert_skill_frontmatter(
    content: str,
    updates: Dict[str, Any],
    bump_version: bool = False,
) -> str:
    """
    Idempotently inserts or updates YAML frontmatter metadata keys inside SKILL.md content.
    Preserves existing keys and markdown body untouched while preventing frontmatter injection.
    """
    text = (content or "").replace("\r\n", "\n")
    match = re.match(r"^---\s*\n(.*?)\n---\s*(?:\n|$)", text, re.DOTALL)
    if match:
        fm_block = match.group(1)
        body = text[match.end() :]
        lines = fm_block.splitlines()
    else:
        lines = []
        body = text.lstrip("\n")

    existing_order: list[str] = []
    kv_map: Dict[str, str] = {}
    for line in lines:
        if ":" in line:
            k, v = line.split(":", 1)
            key_low = _sanitize_fm_key(k)
            if not key_low:
                continue
            existing_order.append(key_low)
            kv_map[key_low] = _sanitize_fm_value(v)

    if bump_version:
        try:
            cur_ver = int(str(kv_map.get("skill_version", "0")).strip().strip("\"'"))
        except ValueError:
            cur_ver = 0
        kv_map["skill_version"] = str(cur_ver + 1)
        if "skill_version" not in existing_order:
            existing_order.append("skill_version")

    for k, val in updates.items():
        if val is None:
            continue
        key_low = _sanitize_fm_key(str(k))
        if not key_low:
            continue
        kv_map[key_low] = _sanitize_fm_value(val)
        if key_low not in existing_order:
            existing_order.append(key_low)

    if "updated_at" not in updates:
        kv_map.setdefault(
            "updated_at",
            datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        )
        if "updated_at" not in existing_order:
            existing_order.append("updated_at")

    rendered_fm = "\n".join(f"{k}: {kv_map[k]}" for k in existing_order)
    return f"---\n{rendered_fm}\n---\n{body}"
