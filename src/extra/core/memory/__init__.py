"""
Extra Memory Subsystem — Hybrid SQLite (sqlite-vec + FTS5) & FastEmbed Episodic Knowledge Store.
Provides sub-millisecond zero-lock recall with lossless migration from legacy KùzuDB graphs.

Uses PEP 562 lazy attribute resolution so concurrent HTTP/worker threads importing different
submodules (e.g. `sqlite_store` and `migrate`) never hit Python's package `_ModuleLock` deadlock.
"""

from __future__ import annotations

import importlib
from typing import Any, Dict

_SYMBOL_TO_MODULE: Dict[str, str] = {
    "get_memory_db": "extra.core.memory.db",
    "get_memory_connection": "extra.core.memory.db",
    "close_memory_db": "extra.core.memory.db",
    "has_kuzu": "extra.core.memory.db",
    "get_embedding": "extra.core.memory.embeddings",
    "cosine_similarity": "extra.core.memory.embeddings",
    "get_active_recorder": "extra.core.memory.ingest",
    "TaskMemoryRecorder": "extra.core.memory.ingest",
    "start_memory_recording": "extra.core.memory.ingest",
    "finish_memory_recording": "extra.core.memory.ingest",
    "record_action_step": "extra.core.memory.ingest",
    "record_action_app": "extra.core.memory.ingest",
    "record_action_artifact": "extra.core.memory.ingest",
    "record_action_stall": "extra.core.memory.ingest",
    "record_action_quirk": "extra.core.memory.ingest",
    "record_action_soul_decision": "extra.core.memory.ingest",
    "record_app_session": "extra.core.memory.ingest",
    "inspect_kuzu_migration_status": "extra.core.memory.migrate",
    "migrate_kuzu_to_sqlite": "extra.core.memory.migrate",
    "recall_memory": "extra.core.memory.recall",
    "recall_soul_decision": "extra.core.memory.recall",
    "recall_app_session": "extra.core.memory.recall",
    "clear_app_session_cache": "extra.core.memory.recall",
    "get_sqlite_connection": "extra.core.memory.sqlite_store",
    "get_default_sqlite_path": "extra.core.memory.sqlite_store",
    "close_sqlite_connections": "extra.core.memory.sqlite_store",
    "sqlite_get_memory_stats": "extra.core.memory.sqlite_store",
    "sqlite_get_memory_graph": "extra.core.memory.sqlite_store",
}

_SUBMODULES = {"db", "embeddings", "ingest", "migrate", "recall", "sqlite_store"}

__all__ = list(_SYMBOL_TO_MODULE.keys())


def __getattr__(name: str) -> Any:
    if name in _SUBMODULES:
        mod = importlib.import_module(f"extra.core.memory.{name}")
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
