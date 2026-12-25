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
# Lines are cut to this length before redaction, so a huge single-line log stays cheap to scan.
MAX_LINE_CHARS = 4096
# Exact secret values (loopback token, secret config values) shorter than this aren't scrubbed
# everywhere, so a short common string can't blank unrelated text.
_MIN_KNOWN_SECRET_CHARS = 8

# Config summary markers: whether a key has a value, without showing it.
SET_MARKER = "<set>"
UNSET_MARKER = "<unset>"
_PRESENCE_MARKERS = frozenset({SET_MARKER, UNSET_MARKER})

# Secret words found anywhere in a key name (case-insensitive, after camelCase is split).
_SECRET_KEY_SUBSTRING_RE = re.compile(
    r"token|key|secret|password|passwd|passphrase|passcode|passkey|credential|cookie|session_id"
    r"|authorization|license|licence|signature|bearer|jwt"
    r"|pwd|cred|dsn|connection_?string|conn_?str"
)
# Short secret words count only as a whole word, so "ping", "author" or "footprint" don't match.
_SECRET_KEY_WORD_RE = re.compile(r"(?:^|[^a-z0-9])(?:auth|otp|totp|hotp|pin|pass|sid)s?(?:$|[^a-z0-9])")
# Keys whose numeric values are themselves secret (PINs, one-time codes).
_NUMERIC_SECRET_KEY_RE = re.compile(r"passcode|(?:^|[^a-z0-9])(?:otp|totp|hotp|pin)s?(?:$|[^a-z0-9])")
_CAMEL_BOUNDARY_RE = re.compile(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])")

# Token formats removed wherever they appear (applied before the key/value pass).
_TOKEN_RULES: List[tuple] = [
    # Credentials inside any scheme://user:pass@host URL (host may have no dot). The whole password
    # span is replaced here, before email masking could keep its first character.
    (re.compile(r"(\b[A-Za-z][A-Za-z0-9+.\-]*://[^\s/@:]*:)[^\s/]+(?=@)"), r"\1" + REDACTED),
    # Command-line flags: --password VALUE, --token=VALUE, -p style long flags for common secret names.
    (
        re.compile(
            r"(?i)(?<![\w])(--?(?:password|passwd|pass|pwd|passphrase|token|auth-?token|access-?token"
            r"|api-?key|secret|client-?secret|credentials?|creds)(?:=|[ \t]+))"
            r"(?![ \t]*-)(\"[^\"]*\"|'[^']*'|[^\s\"']+)"
        ),
        r"\1" + REDACTED,
    ),
    # AWS access key ids (long-term AKIA and temporary ASIA).
    (re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"), REDACTED),
    (re.compile(r"(?i)\b(bearer)\s+[A-Za-z0-9._~+/=\-]{8,}"), r"\1 " + REDACTED),
    # Extra relay / auth / refresh / user tokens and engine API keys: keep the prefix only.
    (re.compile(r"\b(extra_(?:rel|tok|ref|usr)_)[A-Za-z0-9_\-]+"), r"\1" + REDACTED),
    (re.compile(r"\b(ext_(?:live|local)_)[A-Za-z0-9_\-]+"), r"\1" + REDACTED),
    # License keys (EXTRA-PRO-LIFETIME-..., other EXTRA-PRO-* keys).
    (re.compile(r"\b(EXTRA-PRO-)[A-Za-z0-9\-]+"), r"\1" + REDACTED),
    # JSON Web Tokens.
    (re.compile(r"\beyJ[A-Za-z0-9_\-]+\.[A-Za-z0-9_\-]+\.[A-Za-z0-9_\-]*"), "[REDACTED_JWT]"),
]

# `key: value` / `key=value` / `"key": value`. The lookbehind starts a match only at the start of
# an identifier and the key is one character class, so scanning a line is linear. Whether the
# key is secret is decided in Python (`_is_secret_key`), not by regex backtracking.
_ASSIGNMENT_RE = re.compile(r"(?<![\w.\-])([\"']?)(\w[\w.\-]*)\1([ \t]*[:=][ \t]*)")
_QUOTED_VALUE_RE = re.compile(r"\"(?:[^\"\\]|\\.)*\"|'(?:[^'\\]|\\.)*'")
_JSON_SCALAR_END_RE = re.compile(r"[,}\]\s]")
_URL_QUERY_VALUE_END_RE = re.compile(r"[&#\s]")
# JSON and Python-repr literals: never secret material, kept for context.
_SCALAR_LITERALS = frozenset({"true", "false", "null", "True", "False", "None"})
_LEADING_LITERAL_RE = re.compile(r"(?:true|false|null|True|False|None)(?=[\s,;)\]}]|$)")
# Characters str.splitlines() treats as line boundaries.
_LINE_BREAK_CHARS = "\r\n\v\f\x1c\x1d\x1e\x85\u2028\u2029"

# Long random-looking runs (hex, base64, base64url) of 32+ characters that contain a digit.
_LONG_TOKEN_RE = re.compile(r"(?<![A-Za-z0-9+/_\-])[A-Za-z0-9+/_\-]{32,}={0,2}")

_EMAIL_RE = re.compile(r"\b([A-Za-z0-9._%+\-])[A-Za-z0-9._%+\-]*@([A-Za-z0-9.\-]+\.[A-Za-z]{2,})\b")


def _normalized_key(key: Any) -> str:
    return _CAMEL_BOUNDARY_RE.sub("_", str(key)).lower()


def _is_secret_key(key: Any) -> bool:
    """True when a key name looks like it holds a secret (token, password, auth, pin, ...)."""
    name = _normalized_key(key)
    return bool(_SECRET_KEY_SUBSTRING_RE.search(name) or _SECRET_KEY_WORD_RE.search(name))


def _redact_assignments(line: str) -> str:
    """Redacts the values of secret keys in one line (quoted value, JSON scalar, URL query or rest of line)."""
    out: List[str] = []
    pos = 0
    for match in _ASSIGNMENT_RE.finditer(line):
        if match.start() < pos or not _is_secret_key(match.group(2)):
            continue
        value_start = match.end()
        if not line[value_start:].strip():
            continue
        out.append(line[pos:value_start])
        quoted = _QUOTED_VALUE_RE.match(line, value_start)
        if quoted:
            quote = quoted.group(0)[0]
            out.append(quote + REDACTED + quote)
            pos = quoted.end()
            continue
        if match.group(1) and line[value_start] not in "{[":
            # JSON-style "key": value. The value is one scalar; true/false/null aren't secrets.
            end_match = _JSON_SCALAR_END_RE.search(line, value_start)
            end = end_match.start() if end_match else len(line)
            scalar = line[value_start:end]
            out.append(scalar if scalar in _SCALAR_LITERALS else REDACTED)
            pos = end
            continue
        if match.group(3).strip() == "=" and match.start() > 0 and line[match.start() - 1] in "?&":
            # URL query parameter: the value ends at the next parameter.
            end_match = _URL_QUERY_VALUE_END_RE.search(line, value_start)
            end = end_match.start() if end_match else len(line)
            out.append(REDACTED)
            pos = end
            continue
        literal = _LEADING_LITERAL_RE.match(line, value_start)
        if literal:
            # Status text such as "token_configured=True connected=True": a boolean is not a secret,
            # so keep it and carry on scanning the rest of the line.
            out.append(literal.group(0))
            pos = literal.end()
            continue
        # Free text such as "password: my secret phrase" or "Cookie: a=1; b=2": redact to the end of line.
        out.append(REDACTED)
        pos = len(line)
        break
    out.append(line[pos:])
    return "".join(out)


def _redact_long_tokens(line: str) -> str:
    return _LONG_TOKEN_RE.sub(
        lambda m: REDACTED if any(ch.isdigit() for ch in m.group(0)) else m.group(0), line
    )


def _redact_line(line: str, known_secrets: List[str]) -> str:
    body = line.rstrip(_LINE_BREAK_CHARS)
    ending = line[len(body) :]
    original_chars = len(body)
    # Exact known secrets go first, on the whole line (a plain substring replace), so one that
    # straddles the truncation point can't leave a fragment behind.
    for secret in known_secrets:
        if secret in body:
            body = body.replace(secret, REDACTED)
    note = ""
    if len(body) > MAX_LINE_CHARS:
        note = f" [line truncated: {original_chars} chars]"
        body = body[:MAX_LINE_CHARS]
    for pattern, repl in _TOKEN_RULES:
        body = pattern.sub(repl, body)
    body = _redact_assignments(body)
    body = _redact_long_tokens(body)
    body = _EMAIL_RE.sub(lambda m: f"{m.group(1)}***@{m.group(2)}", body)
    return body + note + ending


def _known_secret_list(known_secrets: Iterable[str]) -> List[str]:
    """Longest first, so a secret that contains another is replaced whole."""
    values = {str(s).strip() for s in known_secrets if s}
    return sorted((v for v in values if len(v) >= _MIN_KNOWN_SECRET_CHARS), key=len, reverse=True)


def redact_text(text: str, known_secrets: Iterable[str] = ()) -> str:
    """
    Removes secrets from text, line by line: exact `known_secrets`, Extra token and license
    formats, JWTs, Bearer values, values of secret keys (Authorization and Cookie headers,
    password: ..., token=...), and long hex/base64 runs. Masks emails. Lines longer than
    MAX_LINE_CHARS are truncated (with a note) before the pattern rules run.
    """
    if not text:
        return text
    secrets_list = _known_secret_list(known_secrets)
    return "".join(_redact_line(line, secrets_list) for line in text.splitlines(keepends=True))


def redact_data(value: Any, key: Optional[str] = None, known_secrets: Iterable[str] = ()) -> Any:
    """
    Recursively redacts a JSON-like structure. Non-empty strings, bytes, lists and dicts under a
    secret-looking key become REDACTED; booleans, None and numbers stay (for example
    `token_configured: true`), except numbers under PIN / one-time-code keys. Other strings
    go through redact_text.
    """
    if isinstance(value, str) and value in _PRESENCE_MARKERS:
        return value
    known_secrets = list(known_secrets)
    if key is not None and _is_secret_key(key):
        if value is None or isinstance(value, bool):
            return value
        if isinstance(value, (int, float)):
            return REDACTED if _NUMERIC_SECRET_KEY_RE.search(_normalized_key(key)) else value
        if isinstance(value, (str, bytes, bytearray, list, tuple, dict)):
            return REDACTED if len(value) else value
        return REDACTED
    if isinstance(value, dict):
        return {str(k): redact_data(v, str(k), known_secrets) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [redact_data(v, None, known_secrets) for v in value]
    if isinstance(value, str):
        return redact_text(value, known_secrets)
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


# ~/.extra/config.json keys known to hold non-secret values that help support: identity of the
# device (not the account), plan and license metadata, mode and power flags, versions and times.
# Every other key, including tokens, keys, passwords, healing-provider settings and anything
# unknown, is shown only as <set> or <unset>.
CONFIG_SUMMARY_ALLOWLIST = frozenset(
    {
        "device_id",
        "device_name",
        "is_local_mode",
        "plan",
        "tier",
        "fleet_limit",
        "unmetered",
        "features",
        "server_verified",
        "verified_at",
        "speed_mode",
        "privacy_shield",
        "keep_awake",
        "keep_awake_relay",
        "keep_awake_mode",
        "sync_auto_after_evolution",
        "sync_os_filter",
        "telemetry_enabled",
        "telemetry_prompted",
        "first_run_recorded",
        "version",
        "created_at",
        "updated_at",
        "email",  # shown masked (s***@example.com)
        "hub_url",  # shown without user info, query or fragment
    }
)
_URL_CONFIG_KEYS = frozenset({"hub_url"})


def _has_value(value: Any) -> bool:
    if value is None:
        return False
    if isinstance(value, (str, bytes, bytearray, list, tuple, dict)):
        return len(value) > 0
    return True


def _presence(value: Any) -> str:
    return SET_MARKER if _has_value(value) else UNSET_MARKER


def _url_without_credentials(raw: str) -> Optional[str]:
    from urllib.parse import urlsplit, urlunsplit

    try:
        parts = urlsplit(raw.strip())
        host = parts.hostname or ""
        if ":" in host:
            host = f"[{host}]"  # IPv6 literal
        if parts.port:
            host = f"{host}:{parts.port}"
    except ValueError:
        return None
    if not parts.scheme or not host:
        return None
    return urlunsplit((parts.scheme, host, parts.path, "", ""))


def _summarize_config_value(key: str, value: Any) -> Any:
    if key not in CONFIG_SUMMARY_ALLOWLIST:
        return _presence(value)
    if key in _URL_CONFIG_KEYS and isinstance(value, str):
        value = _url_without_credentials(value) or _presence(value)
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, str):
        return value if value in _PRESENCE_MARKERS else redact_text(value)
    if isinstance(value, list) and all(v is None or isinstance(v, (str, bool, int, float)) for v in value):
        return [redact_text(v) if isinstance(v, str) else v for v in value]
    return _presence(value)


def summarize_config(cfg_path: Path) -> Dict[str, Any]:
    """
    Allow-list view of ~/.extra/config.json (never the raw file): keys in
    CONFIG_SUMMARY_ALLOWLIST show their (redacted) values, every other key only
    <set> or <unset>.
    """
    if not cfg_path.is_file():
        return {"present": False}
    try:
        data = json.loads(cfg_path.read_text(encoding="utf-8"))
    except Exception as ex:
        return {"present": True, "error": f"unreadable: {type(ex).__name__}"}
    if not isinstance(data, dict):
        return {"present": True, "error": "not a JSON object"}
    return {"present": True, "values": {str(k): _summarize_config_value(str(k), v) for k, v in data.items()}}


def collect_known_secrets(extra_dir: Path) -> List[str]:
    """
    Exact secret values to scrub wherever they appear in the bundle: the engine loopback token
    (~/.extra/.loopback_token) and string values under secret-looking keys in config.json.
    """
    found: List[str] = []
    try:
        token_file = extra_dir / ".loopback_token"
        if token_file.is_file():
            found.append(token_file.read_text(encoding="utf-8").strip())
    except OSError:
        pass

    def _walk(value: Any, key: Optional[str]) -> None:
        if isinstance(value, dict):
            for k, v in value.items():
                _walk(v, str(k))
        elif isinstance(value, (list, tuple)):
            for v in value:
                _walk(v, key)
        elif isinstance(value, str) and key is not None and _is_secret_key(key):
            found.append(value.strip())

    try:
        _walk(json.loads((extra_dir / "config.json").read_text(encoding="utf-8")), None)
    except Exception:
        pass
    return _known_secret_list(found)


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
    known_secrets = collect_known_secrets(base_dir)

    def _json(obj: Any) -> str:
        return json.dumps(redact_data(obj, None, known_secrets), indent=2, sort_keys=True, default=str)

    entries["doctor.txt"] = redact_text(doctor_output, known_secrets)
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
            entries[arc] = redact_text(tail_lines(log_file, log_tail_lines), known_secrets)
        except Exception as ex:
            entries[arc] = f"[could not read: {type(ex).__name__}]\n"
        log_names.append(arc)

    manifest = {
        "created": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "extra_version": extra_version,
        "entries": sorted(entries) + ["manifest.json"],
        "log_tail_lines": log_tail_lines,
        "redaction": (
            "tokens, keys, JWTs, Authorization and Cookie headers, secret key values and long "
            "hex/base64 runs removed; config shown as an allow-list; emails masked; lines over "
            f"{MAX_LINE_CHARS} characters truncated"
        ),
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
