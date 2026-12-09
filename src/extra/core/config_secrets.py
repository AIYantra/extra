"""
Shared local config validation, workflow self-healing normalization, and
write-only secret masking helpers used across both `:8000` MCP server and
`:5173` Cockpit control-plane endpoints.
"""

from __future__ import annotations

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


def mask_secret_value(raw_val: Any) -> Any:
    """Masks non-empty secret strings to write-only tail (`***xxxx`)."""
    if isinstance(raw_val, str) and raw_val:
        clean = raw_val.strip()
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
        new_key = incoming_wh.get("byok_api_key")
        if isinstance(new_key, str) and new_key.strip() and not new_key.strip().startswith("***"):
            next_wh["byok_api_key"] = new_key.strip()
        elif isinstance(prev.get("byok_api_key"), str) and prev["byok_api_key"].strip():
            next_wh["byok_api_key"] = prev["byok_api_key"]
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
        raw_wh_key = wh_safe.pop("byok_api_key", "")
        has_key = isinstance(raw_wh_key, str) and bool(raw_wh_key.strip())
        wh_safe["byok_configured"] = has_key
        if has_key:
            wh_safe["byok_key_mask"] = mask_secret_value(raw_wh_key)
        else:
            wh_safe.pop("byok_key_mask", None)
        safe_cfg["workflow_healing"] = wh_safe
    return safe_cfg
