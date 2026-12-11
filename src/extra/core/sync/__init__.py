"""
Extra Sync Subsystem — Local-First Delta Log, LWW Merge & Opt-In E2EE Envelopes.

Uses PEP 562 lazy attribute resolution so concurrent HTTP/worker threads importing different
submodules (`cloud_sync`, `crypto`, `delta_log`) never encounter package `_ModuleLock` deadlocks.
"""

from __future__ import annotations

import importlib
from typing import Any, Dict

_SYMBOL_TO_MODULE: Dict[str, str] = {
    "DEFAULT_HUB_URL": "extra.core.sync.cloud_sync",
    "delete_vault_object": "extra.core.sync.cloud_sync",
    "download_vault_bytes": "extra.core.sync.cloud_sync",
    "fetch_vault_manifest": "extra.core.sync.cloud_sync",
    "get_default_vault_dir": "extra.core.sync.cloud_sync",
    "get_sync_status": "extra.core.sync.cloud_sync",
    "get_vault_file": "extra.core.sync.cloud_sync",
    "normalize_vault_object_key": "extra.core.sync.cloud_sync",
    "put_vault_file": "extra.core.sync.cloud_sync",
    "resolve_sync_auth": "extra.core.sync.cloud_sync",
    "sync_now": "extra.core.sync.cloud_sync",
    "upload_vault_bytes": "extra.core.sync.cloud_sync",
    "E2EE_FORMAT": "extra.core.sync.crypto",
    "PBKDF2_ITERATIONS": "extra.core.sync.crypto",
    "decrypt_vault_bytes": "extra.core.sync.crypto",
    "derive_key": "extra.core.sync.crypto",
    "encrypt_vault_bytes": "extra.core.sync.crypto",
    "get_unlocked_e2ee_passphrase": "extra.core.sync.crypto",
    "has_cryptography": "extra.core.sync.crypto",
    "is_e2ee_envelope": "extra.core.sync.crypto",
    "is_e2ee_unlocked": "extra.core.sync.crypto",
    "lock_e2ee_passphrase": "extra.core.sync.crypto",
    "unlock_e2ee_passphrase": "extra.core.sync.crypto",
    "VALID_EVENT_TYPES": "extra.core.sync.delta_log",
    "append_delta_event": "extra.core.sync.delta_log",
    "apply_remote_deltas": "extra.core.sync.delta_log",
    "get_default_sync_dir": "extra.core.sync.delta_log",
    "get_sync_cursor": "extra.core.sync.delta_log",
    "mark_pushed_seq": "extra.core.sync.delta_log",
    "read_local_deltas": "extra.core.sync.delta_log",
    "sanitize_delta_payload": "extra.core.sync.delta_log",
}

_SUBMODULES = {"cloud_sync", "crypto", "delta_log"}

__all__ = list(_SYMBOL_TO_MODULE.keys())


def __getattr__(name: str) -> Any:
    if name in _SUBMODULES:
        mod = importlib.import_module(f"extra.core.sync.{name}")
        globals()[name] = mod
        return mod
    mod_name = _SYMBOL_TO_MODULE.get(name)
    if mod_name:
        mod = importlib.import_module(mod_name)
        val = getattr(mod, name)
        globals()[name] = val
        return val
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def __dir__() -> list[str]:
    return sorted(set(__all__) | _SUBMODULES | set(globals().keys()))
