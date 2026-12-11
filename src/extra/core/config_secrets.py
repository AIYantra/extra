"""
Shared local config validation, workflow self-healing normalization, and
write-only secret masking helpers used across both `:8000` MCP server and
`:5173` Cockpit control-plane endpoints.
"""

from __future__ import annotations

import base64
import ctypes
import os
import secrets
import sys
from pathlib import Path
from typing import Any, Dict, Optional
from urllib.parse import urlparse

SECRET_CONFIG_KEYS = (
    "auth_token",
    "relay_token",
    "license_key",
    "passkey",
    "api_key",
    "byok_api_key",
    "healing_api_key",
    "ollama_api_key",
)

CONFIG_SYNC_ALLOWLIST = (
    "auth_token",
    "relay_token",
    "user_id",
    "email",
    "plan",
    "is_local_mode",
    "speed_mode",
    "privacy_shield",
    "privacy_blocked_windows",
    "keep_awake",
    "keep_awake_relay",
    "keep_awake_mode",
    "sync_auto_after_evolution",
    "sync_os_filter",
)

VALID_HEALING_PROVIDERS = frozenset(
    {"none", "ollama", "byok", "byok_openai", "byok_anthropic", "byok_gemini"}
)


def _local_config_key_path() -> Path:
    return Path.home() / ".extra" / ".local_config.key"


def _load_or_create_local_aes_key() -> bytes:
    key_path = _local_config_key_path()
    key_path.parent.mkdir(parents=True, exist_ok=True)
    if key_path.is_file():
        raw_bytes = key_path.read_bytes().strip()
        if len(raw_bytes) == 32:
            return raw_bytes
        try:
            decoded = base64.b64decode(raw_bytes)
            if len(decoded) == 32:
                return decoded
        except Exception:
            pass
    key_bytes = secrets.token_bytes(32)
    b64_bytes = base64.b64encode(key_bytes)
    tmp_path = key_path.with_name(f".local_config.key.{os.getpid()}.{secrets.token_hex(4)}.tmp")
    fd = os.open(str(tmp_path), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(b64_bytes)
        if sys.platform != "win32":
            os.chmod(tmp_path, 0o600)
        os.replace(tmp_path, key_path)
    except Exception:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except Exception:
                pass
        raise
    return key_bytes


def _dpapi_protect(raw_bytes: bytes) -> Optional[bytes]:
    if sys.platform != "win32":
        return None
    try:
        crypt32 = ctypes.windll.crypt32
        kernel32 = ctypes.windll.kernel32
        kernel32.LocalFree.argtypes = [ctypes.c_void_p]
        kernel32.LocalFree.restype = ctypes.c_void_p

        class _DATA_BLOB(ctypes.Structure):
            _fields_ = [("cbData", ctypes.c_uint32), ("pbData", ctypes.POINTER(ctypes.c_ubyte))]

        buf = (
            (ctypes.c_ubyte * len(raw_bytes)).from_buffer_copy(raw_bytes)
            if raw_bytes
            else (ctypes.c_ubyte * 1)()
        )
        in_blob = _DATA_BLOB(len(raw_bytes), buf)
        out_blob = _DATA_BLOB()
        ok = crypt32.CryptProtectData(
            ctypes.byref(in_blob),
            None,
            None,
            None,
            None,
            0x01,
            ctypes.byref(out_blob),
        )
        if not ok:
            return None
        try:
            return bytes(ctypes.string_at(out_blob.pbData, out_blob.cbData))
        finally:
            if out_blob.pbData:
                kernel32.LocalFree(out_blob.pbData)
    except Exception:
        return None


def _dpapi_unprotect(enc_bytes: bytes) -> Optional[bytes]:
    if sys.platform != "win32" or not enc_bytes:
        return None
    try:
        crypt32 = ctypes.windll.crypt32
        kernel32 = ctypes.windll.kernel32
        kernel32.LocalFree.argtypes = [ctypes.c_void_p]
        kernel32.LocalFree.restype = ctypes.c_void_p

        class _DATA_BLOB(ctypes.Structure):
            _fields_ = [("cbData", ctypes.c_uint32), ("pbData", ctypes.POINTER(ctypes.c_ubyte))]

        buf = (ctypes.c_ubyte * len(enc_bytes)).from_buffer_copy(enc_bytes)
        in_blob = _DATA_BLOB(len(enc_bytes), buf)
        out_blob = _DATA_BLOB()
        ok = crypt32.CryptUnprotectData(
            ctypes.byref(in_blob),
            None,
            None,
            None,
            None,
            0x01,
            ctypes.byref(out_blob),
        )
        if not ok:
            return None
        try:
            return bytes(ctypes.string_at(out_blob.pbData, out_blob.cbData))
        finally:
            if out_blob.pbData:
                kernel32.LocalFree(out_blob.pbData)
    except Exception:
        return None


def protect_local_secret(raw_value: str) -> str:
    """Encrypts a local config credential for at-rest storage (`dpapi1:` on Windows, `enc1:` AES-GCM otherwise)."""
    text = str(raw_value or "").strip()
    if not text:
        return ""
    if text.startswith(("dpapi1:", "enc1:")):
        return text
    raw_bytes = text.encode("utf-8")
    dpapi_ct = _dpapi_protect(raw_bytes)
    if dpapi_ct is not None:
        return f"dpapi1:{base64.b64encode(dpapi_ct).decode('ascii')}"
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    key = _load_or_create_local_aes_key()
    nonce = secrets.token_bytes(12)
    ct = AESGCM(key).encrypt(nonce, raw_bytes, b"extra-local-cfg-v1")
    return f"enc1:{base64.b64encode(nonce + ct).decode('ascii')}"


def unprotect_local_secret(stored_value: Any) -> str:
    """Decrypts at-rest `dpapi1:`/`enc1:` values while keeping legacy plaintext test fixtures readable."""
    if not isinstance(stored_value, str):
        return ""
    val = stored_value.strip()
    if not val:
        return ""
    if val.startswith("dpapi1:"):
        try:
            enc = base64.b64decode(val[len("dpapi1:") :])
            plain = _dpapi_unprotect(enc)
            return plain.decode("utf-8") if plain is not None else ""
        except Exception:
            return ""
    if val.startswith("enc1:"):
        try:
            from cryptography.hazmat.primitives.ciphers.aead import AESGCM

            blob = base64.b64decode(val[len("enc1:") :])
            if len(blob) < 13:
                return ""
            nonce, ct = blob[:12], blob[12:]
            key = _load_or_create_local_aes_key()
            return AESGCM(key).decrypt(nonce, ct, b"extra-local-cfg-v1").decode("utf-8")
        except Exception:
            return ""
    return val


def mask_secret_value(raw_val: Any) -> Any:
    """Masks non-empty secret strings to write-only tail (`***xxxx`)."""
    if isinstance(raw_val, str) and raw_val:
        unwrapped = unprotect_local_secret(raw_val) if raw_val.startswith(("dpapi1:", "enc1:")) else raw_val
        clean = unwrapped.strip()
        if not clean:
            return raw_val
        return f"***{clean[-4:]}" if len(clean) > 4 else "***"
    return raw_val


def validate_loopback_ollama_url(raw_url: Any) -> str:
    """Validates optional custom Ollama endpoint strictly against loopback hosts."""
    text = str(raw_url or "").strip()[:240]
    if not text:
        return ""
    parsed = urlparse(text)
    if parsed.scheme not in ("http", "https"):
        raise ValueError("Invalid Ollama endpoint: scheme must be http or https.")
    if parsed.username or parsed.password:
        raise ValueError("Invalid Ollama endpoint: embedded credentials are not allowed.")
    host = (parsed.hostname or "").strip().lower()
    if host not in ("127.0.0.1", "localhost", "::1"):
        raise ValueError("Invalid Ollama endpoint: must target localhost or 127.0.0.1.")
    try:
        port = parsed.port
    except ValueError as exc:
        raise ValueError("Invalid Ollama endpoint port.") from exc
    if port is not None and not (1 <= port <= 65535):
        raise ValueError("Invalid Ollama endpoint port.")
    return text


def merge_workflow_healing_patch(
    incoming_wh: Dict[str, Any],
    prev_wh: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Merges incoming `workflow_healing` config while preserving write-only BYOK keys."""
    prev = prev_wh if isinstance(prev_wh, dict) else {}
    provider = str(incoming_wh.get("provider") or prev.get("provider") or "none").strip().lower() or "none"
    if provider not in VALID_HEALING_PROVIDERS:
        raise ValueError(f"Unsupported workflow healing provider '{provider}'.")

    raw_url = (
        incoming_wh.get("ollama_url")
        if incoming_wh.get("ollama_url") is not None
        else (prev.get("ollama_url") or "")
    )
    validated_url = validate_loopback_ollama_url(raw_url)

    next_wh: Dict[str, Any] = {
        "level1_fuzzy": bool(incoming_wh.get("level1_fuzzy", prev.get("level1_fuzzy", True))),
        "provider": provider,
        "model": str(
            incoming_wh.get("model") if incoming_wh.get("model") is not None else (prev.get("model") or "")
        ).strip()[:120],
        "ollama_url": validated_url,
    }
    if incoming_wh.get("clear_byok_key"):
        next_wh.pop("byok_api_key", None)
    else:
        raw_incoming = incoming_wh.get("byok_api_key")
        if (
            isinstance(raw_incoming, str)
            and raw_incoming.strip()
            and not raw_incoming.strip().startswith("***")
        ):
            next_wh["byok_api_key"] = protect_local_secret(raw_incoming.strip())
        elif isinstance(prev.get("byok_api_key"), str) and prev["byok_api_key"].strip():
            prev_val = prev["byok_api_key"].strip()
            next_wh["byok_api_key"] = (
                prev_val if prev_val.startswith(("dpapi1:", "enc1:")) else protect_local_secret(prev_val)
            )
    return next_wh


def sanitize_config_payload(cfg: Any) -> Dict[str, Any]:
    """Returns a copy of config with all secrets write-only masked."""
    if not isinstance(cfg, dict):
        return {}
    safe_cfg = dict(cfg)
    for secret_k in SECRET_CONFIG_KEYS:
        if secret_k in safe_cfg:
            safe_cfg[secret_k] = mask_secret_value(safe_cfg.get(secret_k))
    wh = safe_cfg.get("workflow_healing")
    if isinstance(wh, dict):
        wh_safe = dict(wh)
        raw_wh_val = wh_safe.pop("byok_api_key", "")
        plain_wh_val = unprotect_local_secret(raw_wh_val)
        has_val = bool(plain_wh_val.strip())
        wh_safe["byok_configured"] = has_val
        if has_val:
            wh_safe["byok_key_mask"] = mask_secret_value(plain_wh_val)
        else:
            wh_safe.pop("byok_key_mask", None)
        safe_cfg["workflow_healing"] = wh_safe
    return safe_cfg
