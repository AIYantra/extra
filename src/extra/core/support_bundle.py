"""
Project Extra — Redacted diagnostics bundle for support (`extra doctor --bundle`).

Collects doctor output, versions, elevation, relay status, session state and log
tails into one zip. Every text entry passes through `redact_text()` and every
structured entry through `redact_data()` before it is written. The raw
~/.extra/config.json is never included.
"""

from __future__ import annotations

import collections
import io
import json
import platform
import re
import sys
import time
import zipfile
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional

LOG_TAIL_LINES = 2000
REDACTED = "[REDACTED]"

# Key names whose values are always secret (matched as a substring, case-insensitive).
_SECRET_KEY_RE = re.compile(r"(?i)(token|key|secret|password|passwd|passkey|credential|cookie|session_id)")

_TEXT_RULES: List[tuple] = [
    # Authorization-style headers, in "Header: value" or JSON '"Header": "value"' form.
    (
        re.compile(
            r"(?i)((?:authorization|proxy-authorization|x-extra-passkey|x-api-key|cookie|set-cookie)"
            r"[\"']?\s*[:=]\s*[\"']?)(?:(?:bearer|basic|token)\s+)?[^\s\"',;}]+"
        ),
        r"\1" + REDACTED,
    ),
    (re.compile(r"(?i)\b(bearer)\s+[A-Za-z0-9._~+/=\-]{8,}"), r"\1 " + REDACTED),
    # Extra relay / auth / refresh / user tokens: keep the prefix, drop the secret part.
    (re.compile(r"\b(extra_(?:rel|tok|ref|usr)_)[A-Za-z0-9_\-]+"), r"\1" + REDACTED),
    # License keys (EXTRA-PRO-LIFETIME-..., other EXTRA-PRO-* keys).
    (re.compile(r"\b(EXTRA-PRO-)[A-Za-z0-9\-]+"), r"\1" + REDACTED),
    # JSON Web Tokens.
    (re.compile(r"\beyJ[A-Za-z0-9_\-]+\.[A-Za-z0-9_\-]+\.[A-Za-z0-9_\-]*"), "[REDACTED_JWT]"),
    # Values of secret-looking keys: "relay_token": "...", api_key=..., ?token=...
    (
        re.compile(
            r"(?i)([\"']?[\w.\-]*(?:token|key|secret|password|passwd|passkey)[\w.\-]*[\"']?\s*[:=]\s*)"
            r"(\"[^\"]*\"|'[^']*'|[^\s,;&}\)]+)"
        ),
        r"\1\"" + REDACTED + '"',
    ),
]

_EMAIL_RE = re.compile(r"\b([A-Za-z0-9._%+\-])[A-Za-z0-9._%+\-]*@([A-Za-z0-9.\-]+\.[A-Za-z]{2,})\b")


def redact_text(text: str) -> str:
    """Removes tokens, keys, JWTs, Authorization headers and secret-key values; masks emails."""
    if not text:
        return text
    out = text
    for pattern, repl in _TEXT_RULES:
        out = pattern.sub(repl, out)
    return _EMAIL_RE.sub(lambda m: f"{m.group(1)}***@{m.group(2)}", out)


def redact_data(value: Any, key: Optional[str] = None) -> Any:
    """Recursively redacts a JSON-like structure (secret keys → REDACTED, strings → redact_text)."""
    if key is not None and _SECRET_KEY_RE.search(str(key)) and value not in (None, "", False, 0):
        return REDACTED
    if isinstance(value, dict):
        return {str(k): redact_data(v, str(k)) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [redact_data(v) for v in value]
    if isinstance(value, str):
        return redact_text(value)
    return value


def tail_lines(path: Path, max_lines: int = LOG_TAIL_LINES) -> str:
    """Returns the last `max_lines` lines of a text file (decoding errors replaced)."""
    with open(path, "r", encoding="utf-8", errors="replace") as fh:
        return "".join(collections.deque(fh, maxlen=max_lines))


def default_bundle_path(now: Optional[float] = None) -> Path:
    """~/Desktop/extra-diagnostics-<timestamp>.zip, or the home directory when there's no Desktop."""
    stamp = time.strftime("%Y%m%d-%H%M%S", time.localtime(now))
    name = f"extra-diagnostics-{stamp}.zip"
    desktop = Path.home() / "Desktop"
    return (desktop if desktop.is_dir() else Path.home()) / name


def _package_version(name: str) -> Optional[str]:
    try:
        from importlib.metadata import version

        return version(name)
    except Exception:
        return None


def collect_versions(extra_version: str) -> Dict[str, Any]:
    return {
        "extra": extra_version,
        "python": sys.version.split()[0],
        "python_bits": 64 if sys.maxsize > 2**32 else 32,
        "os": platform.system(),
        "os_release": platform.release(),
        "os_version": platform.version(),
        "machine": platform.machine(),
        "websockets": _package_version("websockets"),
        "mcp": _package_version("mcp"),
        "mss": _package_version("mss"),
        "pillow": _package_version("pillow"),
    }


def collect_session_state() -> Dict[str, Any]:
    """Interactive-desktop state (Windows; see CP-06). Other platforms report interactive=True."""
    if sys.platform != "win32":
        return {"platform": sys.platform, "interactive": True, "reason": None}
    try:
        from extra.core.platform.windows.geometry import get_interactive_desktop_state

        state = dict(get_interactive_desktop_state())
        state["platform"] = sys.platform
        return state
    except Exception as ex:
        return {"platform": sys.platform, "error": str(ex)}


def collect_process_elevation() -> Optional[bool]:
    if sys.platform != "win32":
        return None
    try:
        from extra.core.platform.windows.uipi import is_current_process_elevated

        return bool(is_current_process_elevated())
    except Exception:
        return None


def summarize_config(cfg_path: Path) -> Dict[str, Any]:
    """Redacted view of ~/.extra/config.json (never the raw file)."""
    if not cfg_path.is_file():
        return {"present": False}
    try:
        data = json.loads(cfg_path.read_text(encoding="utf-8"))
    except Exception as ex:
        return {"present": True, "error": f"unreadable: {type(ex).__name__}"}
    if not isinstance(data, dict):
        return {"present": True, "error": "not a JSON object"}
    return {"present": True, "values": redact_data(data)}


def _iter_log_files(log_dir: Path) -> Iterable[Path]:
    if not log_dir.is_dir():
        return []
    return sorted(p for p in log_dir.iterdir() if p.is_file())


def build_bundle(
    out_path: Path,
    *,
    doctor_output: str,
    extra_version: str,
    relay_status: Optional[Dict[str, Any]],
    relay_status_error: Optional[str],
    engine_elevated: Optional[bool],
    extra_dir: Optional[Path] = None,
    log_tail_lines: int = LOG_TAIL_LINES,
) -> Dict[str, Any]:
    """Writes the redacted diagnostics zip and returns a manifest of its entries."""
    base_dir = extra_dir or (Path.home() / ".extra")
    entries: Dict[str, str] = {}

    def _json(obj: Any) -> str:
        return json.dumps(redact_data(obj), indent=2, sort_keys=True, default=str)

    entries["doctor.txt"] = redact_text(doctor_output)
    entries["versions.json"] = _json(collect_versions(extra_version))
    entries["elevation.json"] = _json(
        {"cli_process_elevated": collect_process_elevation(), "engine_elevated": engine_elevated}
    )
    entries["relay_status.json"] = _json(
        relay_status if relay_status is not None else {"available": False, "reason": relay_status_error}
    )
    entries["session_state.json"] = _json(collect_session_state())
    entries["config_summary.json"] = _json(summarize_config(base_dir / "config.json"))

    log_names: List[str] = []
    for log_file in _iter_log_files(base_dir / "logs"):
        arc = f"logs/{log_file.name}"
        try:
            entries[arc] = redact_text(tail_lines(log_file, log_tail_lines))
        except Exception as ex:
            entries[arc] = f"[could not read: {type(ex).__name__}]\n"
        log_names.append(arc)

    manifest = {
        "created": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "extra_version": extra_version,
        "entries": sorted(entries) + ["manifest.json"],
        "log_tail_lines": log_tail_lines,
        "redaction": "tokens, keys, JWTs, Authorization headers and secret config values removed; emails masked",
    }
    entries["manifest.json"] = json.dumps(manifest, indent=2)

    out_path.parent.mkdir(parents=True, exist_ok=True)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name in sorted(entries):
            zf.writestr(name, entries[name])
    out_path.write_bytes(buf.getvalue())
    return manifest


def capture_output(fn: Callable[[], Any]) -> str:
    """Runs `fn` with stdout/stderr captured; returns the text (exceptions are recorded, not raised)."""
    import contextlib
    import traceback

    out = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
        try:
            rc = fn()
            if rc not in (None, 0):
                print(f"\n[doctor exited with code {rc}]")
        except SystemExit as ex:
            print(f"\n[doctor exited with code {ex.code}]")
        except Exception:
            print("\n[doctor raised an exception]")
            print(traceback.format_exc())
    return out.getvalue()
