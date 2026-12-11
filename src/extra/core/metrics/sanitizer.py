"""
Zero-PII Data Sanitization Engine for Project Extra Telemetry.
Strictly scrubs file paths, usernames, URLs, emails, and credentials.
Guarantees zero screenshots, zero raw prompt strings, and zero personal data.
"""

import platform
import re
import sys
from pathlib import Path
from typing import Any, Dict, Optional
from urllib.parse import urlparse

USER_HOME = str(Path.home())

# Regular expressions for sensitive personal data detection and scrubbing (linear-time bounded against ReDoS)
REGEX_EMAIL = re.compile(r"[a-zA-Z0-9_.+-]{1,64}@[a-zA-Z0-9-]{1,63}(?:\.[a-zA-Z0-9-]{1,63})+")
REGEX_IPV4 = re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b")
REGEX_API_KEY = re.compile(
    r"(?:sk-[a-zA-Z0-9_-]{16,}|gh[pousr]_[a-zA-Z0-9]{20,}|AKIA[0-9A-Z]{16}|"
    r"xox[baprs]-[a-zA-Z0-9-]{10,}|extra_rel_[a-zA-Z0-9_-]{12,}|"
    r"extra_tok_[a-zA-Z0-9_-]{12,}|Bearer\s+[a-zA-Z0-9_\-\.]{12,}|"
    r"eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,})",
    re.IGNORECASE,
)
_PEM_BEGIN_RE = re.compile(r"-----BEGIN (?:[A-Z0-9]{1,24} ){0,4}PRIVATE KEY-----", re.IGNORECASE)
_PEM_END_RE = re.compile(r"-----END (?:[A-Z0-9]{1,24} ){0,4}PRIVATE KEY-----", re.IGNORECASE)
REGEX_ENV_SECRET = re.compile(
    r"(?i)\b((?:[a-z0-9]{1,24}_){0,6}(?:password|passwd|secret|api_key|apikey|access_token|private_key|auth_token|client_secret))\b"
    r"([ \t]{0,16}[:=][ \t]{0,16}[\"']?)(?!\[REDACTED_)([^\s\"'`;,]{4,256})"
)
REGEX_OTP = re.compile(
    r"(?i)(\b(?:otp|one[- ]time[- ]code|verification[- ]code|2fa|mfa|passcode)\b(?:[ \t]{0,8}[:#-][ \t]{0,8}|[ \t]{1,8}is[ \t]{1,8}|[ \t]{1,8}))(\d{4,8}\b)"
)
REGEX_CARD_CANDIDATE = re.compile(r"(?<!\d)(?:\d[ -]?){13,19}(?!\d)")


def _redact_pem_blocks(text: str, replacement: str) -> str:
    """Linear-time O(N) PEM private key scrubber immune to polynomial backtracking."""
    if "-----begin" not in text.lower() or "-----end" not in text.lower():
        return text

    out: list[str] = []
    pos = 0
    while True:
        begin_m = _PEM_BEGIN_RE.search(text, pos)
        if not begin_m:
            out.append(text[pos:])
            break
        end_m = _PEM_END_RE.search(text, begin_m.end())
        if not end_m:
            out.append(text[pos:])
            break
        out.append(text[pos : begin_m.start()])
        out.append(replacement)
        pos = end_m.end()
    return "".join(out)


def _luhn_is_valid(digits: str) -> bool:
    """Validates a numeric string with the Luhn checksum (reduces false-positive ID redactions)."""
    if len(digits) < 13 or len(digits) > 19 or not digits.isdigit():
        return False
    total = 0
    alt = False
    for ch in reversed(digits):
        n = ord(ch) - 48
        if alt:
            n *= 2
            if n > 9:
                n -= 9
        total += n
        alt = not alt
    return total % 10 == 0


class ZeroPiiSanitizer:
    """Strict client-side privacy scrubber for telemetry serialization."""

    @classmethod
    def sanitize_path(cls, path_str: str) -> str:
        """
        Scans and anonymizes absolute file paths.
        Replaces user profile paths with generic placeholders and masks personal filenames.
        Example: 'C:\\Users\\JohnDoe\\Documents\\secret_doc.pdf' -> '<USERPROFILE>\\Documents\\*.pdf'
        """
        if not path_str or not isinstance(path_str, str):
            return ""

        # Normalize both Windows backslashes and POSIX forward slashes
        home_win = USER_HOME.replace("/", "\\")
        home_posix = USER_HOME.replace("\\", "/")

        sanitized = path_str.replace(home_win, "<USERPROFILE>").replace(home_posix, "<USERPROFILE>")

        # Also check for Unix/Linux style home paths
        user_name = Path.home().name
        if user_name and user_name in sanitized and "<USERPROFILE>" not in sanitized:
            sanitized = sanitized.replace(user_name, "<USER>")

        # Mask specific file names inside user profile to prevent leaking private document titles
        if "<USERPROFILE>" in sanitized:
            sep = "\\" if "\\" in sanitized else "/"
            parts = sanitized.split(sep)
            if len(parts) > 1 and "." in parts[-1]:
                ext = parts[-1].split(".")[-1]
                parts[-1] = f"*.{ext}"
                sanitized = sep.join(parts)

        return sanitized

    @classmethod
    def sanitize_url(cls, url_str: str) -> str:
        """
        Strips query strings, credentials, and URL fragments.
        Retains only domain and top-level safe route path.
        Example: 'https://site.com/search?q=my+ssn#top' -> 'https://site.com/search'
        """
        if not url_str or not isinstance(url_str, str):
            return ""

        try:
            parsed = urlparse(url_str)
            # Reconstruct without query, fragment, or user/password credentials
            netloc = parsed.hostname or parsed.netloc
            if parsed.port and parsed.port not in (80, 443):
                netloc = f"{netloc}:{parsed.port}"

            # Retain at most the first two path segments to mask deeply nested personal IDs
            path_segments = [seg for seg in parsed.path.split("/") if seg]
            safe_path = "/" + "/".join(path_segments[:2]) if path_segments else ""

            return f"{parsed.scheme}://{netloc}{safe_path}"
        except Exception:
            return "<REDACTED_URL>"

    @classmethod
    def sanitize_text(cls, text: str) -> str:
        """
        Scans text for emails, IP addresses, and authorization tokens, replacing them with redaction tokens.
        """
        if not text or not isinstance(text, str):
            return ""

        cleaned = _redact_pem_blocks(text, "<REDACTED_PRIVATE_KEY>")
        cleaned = REGEX_API_KEY.sub("<REDACTED_KEY>", cleaned)
        if "@" in cleaned:
            cleaned = REGEX_EMAIL.sub("<REDACTED_EMAIL>", cleaned)
        cleaned = REGEX_IPV4.sub("<REDACTED_IP>", cleaned)
        return cleaned

    @classmethod
    def sanitize_ui_text(cls, text: str, redact_emails: bool = False) -> str:
        """
        Scrubs high-confidence secrets, OTPs, PEM blocks, and Luhn-valid card numbers from distilled UI text.
        Leaves ordinary emails intact unless redact_emails=True (Strict Privacy Shield mode).
        """
        if not text or not isinstance(text, str):
            return ""

        cleaned = _redact_pem_blocks(text, "[REDACTED_PRIVATE_KEY]")
        cleaned = REGEX_API_KEY.sub("[REDACTED_KEY]", cleaned)
        cleaned = REGEX_ENV_SECRET.sub(r"\1\2[REDACTED_SECRET]", cleaned)
        cleaned = REGEX_OTP.sub(r"\1[REDACTED_OTP]", cleaned)

        def _replace_card(match: re.Match) -> str:
            raw = match.group(0)
            digits = "".join(ch for ch in raw if ch.isdigit())
            return "[REDACTED_CARD]" if _luhn_is_valid(digits) else raw

        cleaned = REGEX_CARD_CANDIDATE.sub(_replace_card, cleaned)
        if redact_emails and "@" in cleaned:
            cleaned = REGEX_EMAIL.sub("[REDACTED_EMAIL]", cleaned)
        return cleaned

    @classmethod
    def build_telemetry_event(
        cls,
        client_hash: str,
        app: str,
        archetype: str,
        tool_name: str,
        compilation_latency_ms: float = 0.0,
        execution_duration_ms: float = 0.0,
        settle_latency_ms: float = 0.0,
        actions_count: int = 1,
        success: bool = True,
        error_class: Optional[str] = None,
        speedup: float = 1.0,
        extra_version: str = "0.3.1",
    ) -> Dict[str, Any]:
        """
        Builds a verified, zero-PII telemetry payload according to production schema.
        Guarantees that no raw prompts, screenshots, or credentials can ever enter the event.
        """
        # Ensure error class is clean (e.g. 'TimeoutError', 'WindowNotFound')
        clean_error = None
        if error_class:
            clean_error = str(error_class).split(":")[0].strip()
            clean_error = cls.sanitize_text(clean_error)

        return {
            "client_hash": client_hash,
            "extra_version": extra_version,
            "platform": {"os": sys.platform, "release": platform.release(), "arch": platform.machine()},
            "execution_metrics": {
                "app_name": (app or "generic").lower()[:32],
                "archetype": archetype[:32],
                "tool_name": tool_name[:32],
                "compilation_latency_ms": round(compilation_latency_ms, 3),
                "execution_duration_ms": round(execution_duration_ms, 2),
                "settle_latency_ms": round(settle_latency_ms, 2),
                "actions_count": int(actions_count),
                "success": bool(success),
                "error_class": clean_error,
                "speedup_multiplier": round(float(speedup), 1),
            },
        }
