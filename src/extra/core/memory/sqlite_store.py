"""
Hybrid SQLite Memory Storage Engine for Extra.
Unifies WAL-mode SQLite persistence, FTS5 BM25 full-text search, and
384-dim dense vector retrieval via sqlite-vec (with pure-Python numpy fallback).
"""

from __future__ import annotations

import datetime
import hashlib
import json
import logging
import math
import sqlite3
import struct
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import numpy as np

from extra.core.memory.embeddings import EMBEDDING_DIM, get_embedding

logger = logging.getLogger("Extra-Memory-SQLite")

_SQLITE_LOCK = threading.Lock()
_CONN_CACHE: Dict[str, sqlite3.Connection] = {}
_VEC_ENABLED: Dict[str, bool] = {}

DEFAULT_EMBEDDING_MODEL = "BAAI/bge-small-en-v1.5"
MAX_VECTOR_SCAN_ROWS = 2000


def get_default_sqlite_path() -> Path:
    """Returns the default SQLite memory database path (~/.extra/memory/memory.sqlite3)."""
    base_dir = Path.home() / ".extra" / "memory"
    base_dir.mkdir(parents=True, exist_ok=True)
    return base_dir / "memory.sqlite3"


def _pack_vector(vec: List[float]) -> bytes:
    """Packs a float32 vector into little-endian raw bytes for SQLite BLOB / vec0."""
    padded = list(vec[:EMBEDDING_DIM])
    if len(padded) < EMBEDDING_DIM:
        padded.extend([0.0] * (EMBEDDING_DIM - len(padded)))
    norm = math.sqrt(sum(float(x) * float(x) for x in padded))
    if norm > 0.0:
        padded = [float(x) / norm for x in padded]
    return struct.pack(f"{EMBEDDING_DIM}f", *padded)


def _normalize_app_match(candidate: str, target: str) -> bool:
    """Case-insensitive containment matching consistent across SQLite and Kùzu queries."""
    c = (candidate or "").strip().lower()
    t = (target or "").strip().lower()
    if not c or not t:
        return False
    return c == t or t in c or c in t


def try_load_sqlite_vec(conn: sqlite3.Connection) -> bool:
    """Attempts to load the sqlite-vec extension safely; falls back silently if unavailable."""
    try:
        import sqlite_vec
    except ImportError:
        return False

    has_ext_api = hasattr(conn, "enable_load_extension")
    try:
        if has_ext_api:
            conn.enable_load_extension(True)
        sqlite_vec.load(conn)
        conn.execute("SELECT vec_version()").fetchone()
        return True
    except Exception as ex:
        logger.debug("sqlite-vec extension unavailable; using numpy cosine fallback: %s", ex)
        return False
    finally:
        if has_ext_api:
            try:
                conn.enable_load_extension(False)
            except Exception:
                pass


def is_sqlite_vec_enabled(conn: sqlite3.Connection, custom_path: Optional[Path] = None) -> bool:
    """Returns whether sqlite-vec vector virtual tables are active on the database."""
    key = str((custom_path or get_default_sqlite_path()).resolve())
    if key in _VEC_ENABLED:
        return _VEC_ENABLED[key]
    try:
        row = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='vec_tasks'"
        ).fetchone()
        enabled = bool(row) and bool(conn.execute("SELECT vec_version()").fetchone())
        _VEC_ENABLED[key] = enabled
        return enabled
    except Exception:
        return False


def get_sqlite_connection(custom_path: Optional[Path] = None) -> sqlite3.Connection:
    """Returns a thread-safe SQLite connection with WAL mode, vec0, and schema initialized."""
    target_path = custom_path or get_default_sqlite_path()
    path_str = str(target_path.resolve())

    with _SQLITE_LOCK:
        if path_str in _CONN_CACHE:
            try:
                _CONN_CACHE[path_str].execute("SELECT 1")
                return _CONN_CACHE[path_str]
            except Exception:
                _CONN_CACHE.pop(path_str, None)
                _VEC_ENABLED.pop(path_str, None)

        target_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(path_str, check_same_thread=False, timeout=5.0)
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA synchronous=NORMAL;")
        conn.execute("PRAGMA busy_timeout=5000;")
        vec_ok = try_load_sqlite_vec(conn)
        _VEC_ENABLED[path_str] = vec_ok
        init_sqlite_schema(conn, vec_enabled=vec_ok)
        _CONN_CACHE[path_str] = conn
        return conn


def close_sqlite_connections(custom_path: Optional[Path] = None) -> None:
    """Closes cached SQLite database connections cleanly."""
    with _SQLITE_LOCK:
        if custom_path:
            path_str = str(custom_path.resolve())
            conn = _CONN_CACHE.pop(path_str, None)
            _VEC_ENABLED.pop(path_str, None)
            if conn is not None:
                try:
                    conn.close()
                except Exception:
                    pass
        else:
            for conn in list(_CONN_CACHE.values()):
                try:
                    conn.close()
                except Exception:
                    pass
            _CONN_CACHE.clear()
            _VEC_ENABLED.clear()


def _ensure_column(conn: sqlite3.Connection, table: str, column: str, definition: str) -> None:
    """Safely adds a missing column to pre-existing SQLite tables."""
    cols = {row[1] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()}
    if column not in cols:
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")


def init_sqlite_schema(conn: sqlite3.Connection, vec_enabled: Optional[bool] = None) -> None:
    """Initializes normalized relational tables, FTS5 indexes, and optional vec0 vector table."""
    if vec_enabled is None:
        vec_enabled = try_load_sqlite_vec(conn)

    with conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS tasks (
                id TEXT PRIMARY KEY,
                goal TEXT NOT NULL,
                summary TEXT,
                timestamp REAL,
                duration_ms REAL,
                total_steps INTEGER,
                success INTEGER,
                apps TEXT,
                artifacts TEXT,
                steps TEXT,
                stalls TEXT,
                created_at DATETIME DEFAULT CURRENT_TIMESTAMP
            );
        """)

        conn.execute("""
            CREATE TABLE IF NOT EXISTS apps (
                name TEXT PRIMARY KEY,
                exe_path TEXT DEFAULT '',
                ui_type TEXT DEFAULT 'standard',
                updated_at REAL DEFAULT 0
            );
        """)

        conn.execute("""
            CREATE TABLE IF NOT EXISTS task_apps (
                task_id TEXT NOT NULL,
                app_name TEXT NOT NULL,
                PRIMARY KEY (task_id, app_name)
            );
        """)

        conn.execute("""
            CREATE TABLE IF NOT EXISTS action_steps (
                id TEXT PRIMARY KEY,
                task_id TEXT NOT NULL,
                step_num INTEGER,
                tool_name TEXT,
                parameters TEXT,
                duration_ms REAL
            );
        """)

        conn.execute("""
            CREATE TABLE IF NOT EXISTS artifacts (
                id TEXT PRIMARY KEY,
                task_id TEXT NOT NULL,
                file_path TEXT,
                mime_type TEXT,
                size_bytes INTEGER
            );
        """)

        conn.execute("""
            CREATE TABLE IF NOT EXISTS stall_events (
                id TEXT PRIMARY KEY,
                task_id TEXT NOT NULL,
                strike_count INTEGER,
                trigger_action TEXT,
                resolution TEXT
            );
        """)

        conn.execute("""
            CREATE TABLE IF NOT EXISTS app_quirks (
                id TEXT PRIMARY KEY,
                app_name TEXT NOT NULL,
                issue TEXT NOT NULL,
                workaround TEXT NOT NULL,
                playbook TEXT,
                created_at REAL DEFAULT 0
            );
        """)
        _ensure_column(conn, "app_quirks", "created_at", "REAL DEFAULT 0")

        conn.execute("""
            CREATE TABLE IF NOT EXISTS soul_decisions (
                id TEXT PRIMARY KEY,
                app_name TEXT,
                condition TEXT NOT NULL,
                decision_type TEXT,
                result TEXT,
                confidence REAL,
                context TEXT,
                timestamp REAL,
                task_id TEXT DEFAULT '',
                latency_ms REAL DEFAULT 0.0
            );
        """)
        _ensure_column(conn, "soul_decisions", "task_id", "TEXT DEFAULT ''")
        _ensure_column(conn, "soul_decisions", "latency_ms", "REAL DEFAULT 0.0")

        conn.execute("""
            CREATE TABLE IF NOT EXISTS app_sessions (
                service_name TEXT PRIMARY KEY,
                browser TEXT,
                profile_name TEXT,
                profile_path TEXT,
                last_verified INTEGER
            );
        """)

        conn.execute("""
            CREATE TABLE IF NOT EXISTS task_embeddings (
                task_id TEXT PRIMARY KEY,
                embedding BLOB NOT NULL,
                dims INTEGER DEFAULT 384,
                model TEXT DEFAULT 'BAAI/bge-small-en-v1.5'
            );
        """)

        conn.execute("""
            CREATE TABLE IF NOT EXISTS workflow_schedules (
                id TEXT PRIMARY KEY,
                slug TEXT NOT NULL,
                cron_expr TEXT NOT NULL,
                enabled INTEGER NOT NULL DEFAULT 1,
                notify_bridge INTEGER NOT NULL DEFAULT 0,
                utc INTEGER NOT NULL DEFAULT 0,
                next_run_ts REAL NOT NULL,
                last_run_ts REAL,
                last_status TEXT DEFAULT 'scheduled',
                running_lease_id TEXT DEFAULT '',
                running_started_ts REAL DEFAULT 0.0,
                created_at REAL NOT NULL,
                updated_at REAL NOT NULL
            );
        """)
        _ensure_column(conn, "workflow_schedules", "notify_bridge", "INTEGER NOT NULL DEFAULT 0")
        _ensure_column(conn, "workflow_schedules", "utc", "INTEGER NOT NULL DEFAULT 0")
        _ensure_column(conn, "workflow_schedules", "last_status", "TEXT DEFAULT 'scheduled'")
        _ensure_column(conn, "workflow_schedules", "running_lease_id", "TEXT DEFAULT ''")
        _ensure_column(conn, "workflow_schedules", "running_started_ts", "REAL DEFAULT 0.0")

        conn.execute("CREATE INDEX IF NOT EXISTS idx_action_steps_task ON action_steps(task_id)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_artifacts_task ON artifacts(task_id)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_stalls_task ON stall_events(task_id)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_quirks_app ON app_quirks(app_name)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_soul_dec_lookup ON soul_decisions(app_name, condition)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_soul_dec_task ON soul_decisions(task_id)")
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_schedules_due ON workflow_schedules(enabled, next_run_ts)"
        )

        try:
            conn.execute("""
                CREATE VIRTUAL TABLE IF NOT EXISTS tasks_fts USING fts5(
                    id UNINDEXED,
                    goal,
                    summary,
                    apps,
                    tokenize='porter unicode61'
                );
            """)
        except sqlite3.OperationalError as ex:
            logger.debug("FTS5 table initialization notice: %s", ex)

        if vec_enabled:
            try:
                conn.execute(f"""
                    CREATE VIRTUAL TABLE IF NOT EXISTS vec_tasks USING vec0(
                        task_id TEXT PRIMARY KEY,
                        embedding FLOAT[{EMBEDDING_DIM}] distance_metric=cosine
                    );
                """)
            except sqlite3.OperationalError as ex:
                logger.debug("vec0 virtual table initialization notice: %s", ex)


def _deterministic_quirk_id(clean_app: str, issue: str) -> str:
    digest = hashlib.sha256(f"{clean_app}:{issue.strip()}".encode("utf-8")).hexdigest()[:12]
    safe_app = "".join(c if c.isalnum() else "_" for c in clean_app)[:24] or "general"
    return f"quirk_{safe_app}_{digest}"


def _deterministic_decision_id(clean_app: str, condition: str, task_id: str = "") -> str:
    seed = f"{task_id}:{clean_app}:{condition.strip().lower()}"
    return f"dec_{hashlib.sha256(seed.encode('utf-8')).hexdigest()[:16]}"


def sqlite_save_app(
    app_name: str,
    exe_path: str = "",
    ui_type: str = "standard",
    custom_path: Optional[Path] = None,
) -> None:
    """Upserts a tracked desktop or web application entity in SQLite."""
    clean_app = app_name.strip().lower()
    if not clean_app:
        return
    conn = get_sqlite_connection(custom_path)
    with _SQLITE_LOCK:
        with conn:
            conn.execute(
                """
                INSERT INTO apps (name, exe_path, ui_type, updated_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(name) DO UPDATE SET
                    exe_path = CASE WHEN excluded.exe_path != '' THEN excluded.exe_path ELSE apps.exe_path END,
                    ui_type = CASE WHEN excluded.ui_type != 'standard' THEN excluded.ui_type ELSE apps.ui_type END,
                    updated_at = excluded.updated_at
                """,
                (clean_app, exe_path or "", ui_type or "standard", time.time()),
            )


def sqlite_save_task(
    task_id: str,
    goal: str,
    summary: str,
    timestamp: float,
    duration_ms: float,
    total_steps: int,
    success: bool,
    apps: List[Dict[str, Any]],
    artifacts: List[Dict[str, Any]],
    steps: List[Dict[str, Any]],
    stalls: List[Dict[str, Any]],
    custom_path: Optional[Path] = None,
    soul_decisions: Optional[List[Dict[str, Any]]] = None,
    embedding: Optional[List[float]] = None,
    preserve_empty_relations: bool = False,
) -> None:
    """Persists a completed task, normalized graph entities, FTS5 index, and vector embedding."""
    conn = get_sqlite_connection(custom_path)
    vec_active = is_sqlite_vec_enabled(conn, custom_path)

    apps_str = json.dumps(apps, ensure_ascii=False)
    apps_text = " ".join(str(a.get("name", "")) for a in apps if a.get("name"))
    vec = (
        embedding if (embedding and len(embedding) == EMBEDDING_DIM) else get_embedding(f"{goal}\n{summary}")
    )
    vec_blob = _pack_vector([float(x) for x in vec])
    primary_app = str(apps[0].get("name", "")).strip().lower() if apps else ""

    with _SQLITE_LOCK:
        if preserve_empty_relations:
            existing_row = conn.execute(
                "SELECT artifacts, steps, stalls FROM tasks WHERE id = ?",
                (task_id,),
            ).fetchone()
            if existing_row:
                if not artifacts and existing_row[0]:
                    artifacts = json.loads(existing_row[0])
                if not steps and existing_row[1]:
                    steps = json.loads(existing_row[1])
                if not stalls and existing_row[2]:
                    stalls = json.loads(existing_row[2])

        arts_str = json.dumps(artifacts, ensure_ascii=False)
        steps_str = json.dumps(steps, ensure_ascii=False)
        stalls_str = json.dumps(stalls, ensure_ascii=False)

        with conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO tasks (
                    id, goal, summary, timestamp, duration_ms, total_steps, success,
                    apps, artifacts, steps, stalls
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    task_id,
                    goal,
                    summary,
                    float(timestamp),
                    float(duration_ms),
                    int(total_steps),
                    1 if success else 0,
                    apps_str,
                    arts_str,
                    steps_str,
                    stalls_str,
                ),
            )

            # Relational App links
            conn.execute("DELETE FROM task_apps WHERE task_id = ?", (task_id,))
            for app_info in apps:
                app_display = str(app_info.get("name") or "").strip()
                clean_app = app_display.lower()
                if not clean_app:
                    continue
                conn.execute(
                    """
                    INSERT INTO apps (name, exe_path, ui_type, updated_at)
                    VALUES (?, ?, ?, ?)
                    ON CONFLICT(name) DO UPDATE SET
                        exe_path = CASE WHEN excluded.exe_path != '' THEN excluded.exe_path ELSE apps.exe_path END,
                        ui_type = CASE WHEN excluded.ui_type != 'standard' THEN excluded.ui_type ELSE apps.ui_type END,
                        updated_at = excluded.updated_at
                    """,
                    (
                        clean_app,
                        str(app_info.get("exe_path") or ""),
                        str(app_info.get("ui_type") or "standard"),
                        time.time(),
                    ),
                )
                conn.execute(
                    "INSERT OR IGNORE INTO task_apps (task_id, app_name) VALUES (?, ?)",
                    (task_id, clean_app),
                )

            # Relational ActionSteps (capped to last 50 steps)
            conn.execute("DELETE FROM action_steps WHERE task_id = ?", (task_id,))
            for step in steps[-50:]:
                step_num = int(step.get("step_num") or 0)
                step_id = str(step.get("id") or f"{task_id}_s{step_num}")
                params = step.get("parameters", "")
                if not isinstance(params, str):
                    params = json.dumps(params, ensure_ascii=False)
                conn.execute(
                    """
                    INSERT OR REPLACE INTO action_steps (
                        id, task_id, step_num, tool_name, parameters, duration_ms
                    ) VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (
                        step_id,
                        task_id,
                        step_num,
                        str(step.get("tool_name") or ""),
                        params,
                        float(step.get("duration_ms") or 0.0),
                    ),
                )

            # Relational Artifacts
            conn.execute("DELETE FROM artifacts WHERE task_id = ?", (task_id,))
            for idx, art in enumerate(artifacts):
                art_id = str(art.get("id") or f"{task_id}_art{idx}")
                conn.execute(
                    """
                    INSERT OR REPLACE INTO artifacts (
                        id, task_id, file_path, mime_type, size_bytes
                    ) VALUES (?, ?, ?, ?, ?)
                    """,
                    (
                        art_id,
                        task_id,
                        str(art.get("file_path") or ""),
                        str(art.get("mime_type") or ""),
                        int(art.get("size_bytes") or 0),
                    ),
                )

            # Relational StallEvents
            conn.execute("DELETE FROM stall_events WHERE task_id = ?", (task_id,))
            for idx, stall in enumerate(stalls):
                stall_id = str(stall.get("id") or f"{task_id}_stall{idx}")
                conn.execute(
                    """
                    INSERT OR REPLACE INTO stall_events (
                        id, task_id, strike_count, trigger_action, resolution
                    ) VALUES (?, ?, ?, ?, ?)
                    """,
                    (
                        stall_id,
                        task_id,
                        int(stall.get("strike_count") or 0),
                        str(stall.get("trigger_action") or ""),
                        str(stall.get("resolution") or ""),
                    ),
                )

            # Linked SoulDecisions (when committed from a TaskMemoryRecorder)
            if soul_decisions:
                for idx, dec in enumerate(soul_decisions[-50:]):
                    clean_cond = str(dec.get("condition") or "").strip()
                    if len(clean_cond) < 3:
                        continue
                    dec_id = str(dec.get("id") or f"{task_id}_dec{idx}")
                    dec_app = str(dec.get("app_name") or primary_app).strip().lower()
                    conn.execute(
                        """
                        INSERT OR REPLACE INTO soul_decisions (
                            id, app_name, condition, decision_type, result, confidence,
                            context, timestamp, task_id, latency_ms
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            dec_id,
                            dec_app,
                            clean_cond,
                            str(dec.get("decision_type") or "boolean"),
                            str(dec.get("result") or ""),
                            float(dec.get("confidence") or 1.0),
                            str(dec.get("context") or ""),
                            float(dec.get("timestamp") or timestamp),
                            task_id,
                            float(dec.get("latency_ms") or 0.0),
                        ),
                    )

            # FTS5 Index
            try:
                conn.execute("DELETE FROM tasks_fts WHERE id = ?", (task_id,))
                conn.execute(
                    "INSERT INTO tasks_fts (id, goal, summary, apps) VALUES (?, ?, ?, ?)",
                    (task_id, goal, summary, apps_text),
                )
            except sqlite3.OperationalError:
                pass

            # Embedding BLOB + sqlite-vec virtual table
            conn.execute(
                """
                INSERT OR REPLACE INTO task_embeddings (task_id, embedding, dims, model)
                VALUES (?, ?, ?, ?)
                """,
                (task_id, vec_blob, EMBEDDING_DIM, DEFAULT_EMBEDDING_MODEL),
            )
            if vec_active:
                try:
                    conn.execute("DELETE FROM vec_tasks WHERE task_id = ?", (task_id,))
                    conn.execute(
                        "INSERT INTO vec_tasks (task_id, embedding) VALUES (?, ?)",
                        (task_id, vec_blob),
                    )
                except sqlite3.OperationalError as vex:
                    logger.debug("vec_tasks upsert skipped: %s", vex)


def sqlite_save_quirk(
    app_name: str,
    issue: str,
    workaround: str,
    playbook: str,
    custom_path: Optional[Path] = None,
    quirk_id: Optional[str] = None,
) -> str:
    """Saves or updates a deterministic application quirk and ensures its App row exists."""
    conn = get_sqlite_connection(custom_path)
    clean_app = (app_name or "general").strip().lower() or "general"
    resolved_id = quirk_id or _deterministic_quirk_id(clean_app, issue)

    with _SQLITE_LOCK:
        with conn:
            conn.execute(
                """
                INSERT OR IGNORE INTO apps (name, exe_path, ui_type, updated_at)
                VALUES (?, '', 'standard', ?)
                """,
                (clean_app, time.time()),
            )
            conn.execute(
                """
                INSERT OR REPLACE INTO app_quirks (
                    id, app_name, issue, workaround, playbook, created_at
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                (resolved_id, clean_app, issue, workaround, playbook, time.time()),
            )
    return resolved_id


def sqlite_save_soul_decision(
    decision_type: str,
    condition: str,
    result: str,
    confidence: float,
    context: str,
    app_name: Optional[str] = None,
    custom_path: Optional[Path] = None,
    decision_id: Optional[str] = None,
    task_id: str = "",
    latency_ms: float = 0.0,
) -> str:
    """Saves a past SOUL decision for sub-millisecond reflexive lookup."""
    conn = get_sqlite_connection(custom_path)
    clean_app = app_name.strip().lower() if app_name else ""
    clean_cond = condition.strip()
    dec_id = decision_id or _deterministic_decision_id(clean_app, clean_cond, task_id=task_id)

    with _SQLITE_LOCK:
        with conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO soul_decisions (
                    id, app_name, condition, decision_type, result, confidence,
                    context, timestamp, task_id, latency_ms
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    dec_id,
                    clean_app,
                    clean_cond,
                    decision_type,
                    result,
                    float(confidence),
                    context,
                    time.time(),
                    task_id,
                    float(latency_ms),
                ),
            )
    return dec_id


def sqlite_save_app_session(
    service_name: str,
    browser: str,
    profile_name: str,
    profile_path: str,
    custom_path: Optional[Path] = None,
    last_verified: Optional[int] = None,
) -> None:
    """Saves or updates an active authenticated browser session profile."""
    conn = get_sqlite_connection(custom_path)
    clean_svc = service_name.strip().lower()
    verified_ts = int(last_verified) if last_verified is not None else int(time.time())

    with _SQLITE_LOCK:
        with conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO app_sessions (
                    service_name, browser, profile_name, profile_path, last_verified
                ) VALUES (?, ?, ?, ?, ?)
                """,
                (clean_svc, browser, profile_name, profile_path, verified_ts),
            )


def _format_step_preview(steps_raw: Any) -> List[Dict[str, Any]]:
    steps = json.loads(steps_raw) if isinstance(steps_raw, str) else (steps_raw or [])
    previews: List[Dict[str, Any]] = []
    for s in steps[:5]:
        params = s.get("parameters", "")
        if isinstance(params, str):
            try:
                p_obj = json.loads(params)
                params = {
                    k: v
                    for k, v in p_obj.items()
                    if k in ("app_name", "window_title", "text", "keys", "delta", "action", "url")
                }
            except Exception:
                pass
        previews.append(
            {
                "step": s.get("step_num"),
                "tool": s.get("tool_name"),
                "params": params,
            }
        )
    return previews


def _vector_search_sqlite(
    conn: sqlite3.Connection,
    query_blob: bytes,
    limit: int,
    vec_active: bool,
) -> Tuple[List[Tuple[str, float]], str]:
    """Runs vector similarity search using sqlite-vec or pure-Python numpy cosine fallback."""
    backend_label = "sqlite_vec" if vec_active else "numpy_cosine"
    q_arr = np.frombuffer(query_blob, dtype=np.float32)
    q_norm = float(np.linalg.norm(q_arr))
    if q_norm == 0.0 or not math.isfinite(q_norm):
        return [], backend_label

    if vec_active:
        try:
            rows = conn.execute(
                """
                SELECT task_id, distance
                FROM vec_tasks
                WHERE embedding MATCH ? AND k = ?
                ORDER BY distance ASC
                """,
                (query_blob, limit),
            ).fetchall()
            scored = [
                (str(tid), max(0.0, min(1.0, 1.0 - float(dist))))
                for tid, dist in rows
                if dist is not None and math.isfinite(float(dist))
            ]
            return scored, "sqlite_vec"
        except sqlite3.OperationalError as ex:
            logger.debug("vec_tasks query fell back to numpy cosine: %s", ex)

    rows = conn.execute(
        """
        SELECT te.task_id, te.embedding
        FROM task_embeddings te
        JOIN tasks t ON t.id = te.task_id
        ORDER BY t.timestamp DESC
        LIMIT ?
        """,
        (MAX_VECTOR_SCAN_ROWS,),
    ).fetchall()
    if not rows:
        return [], "numpy_cosine"

    q_unit = q_arr / q_norm

    task_ids: List[str] = []
    vectors: List[np.ndarray] = []
    expected_bytes = EMBEDDING_DIM * 4
    for tid, blob in rows:
        if blob and len(blob) == expected_bytes:
            arr = np.frombuffer(blob, dtype=np.float32)
            task_ids.append(str(tid))
            vectors.append(arr)

    if not vectors:
        return [], "numpy_cosine"

    mat = np.vstack(vectors)
    norms = np.linalg.norm(mat, axis=1)
    norms = np.where(norms == 0.0, 1.0, norms)
    sims = (mat @ q_unit) / norms
    order = np.argsort(-sims)[:limit]
    return [(task_ids[int(i)], float(max(0.0, min(1.0, sims[int(i)])))) for i in order], "numpy_cosine"


def sqlite_recall_memory(
    query: str,
    app_name: Optional[str] = None,
    top_k: int = 3,
    min_similarity: float = 0.40,
    custom_path: Optional[Path] = None,
) -> Dict[str, Any]:
    """
    Hybrid Reciprocal Rank Fusion (RRF) recall over FTS5 BM25 + 384-dim cosine vector search.
    Returns fields compatible with both legacy sqlite_recall_memory and recall_memory callers.
    """
    conn = get_sqlite_connection(custom_path)
    vec_active = is_sqlite_vec_enabled(conn, custom_path)

    clean_query = "".join(c if c.isalnum() or c.isspace() else " " for c in (query or "")).strip()
    words = [w for w in clean_query.split() if len(w) > 1]
    query_vec = get_embedding(query or "")
    query_blob = _pack_vector([float(x) for x in query_vec])
    cand_limit = max(top_k * 6, 20)

    fts_scores: Dict[str, float] = {}
    fts_ranks: Dict[str, int] = {}
    vec_scores: Dict[str, float] = {}
    vec_ranks: Dict[str, int] = {}
    vector_backend = "sqlite_vec" if vec_active else "numpy_cosine"

    with _SQLITE_LOCK:
        # 1. Sparse Rank: FTS5 BM25
        if words:
            fts_expression = " OR ".join(f'"{w}"*' for w in words)
            try:
                cur = conn.execute(
                    """
                    SELECT t.id, bm25(tasks_fts) AS rank
                    FROM tasks_fts f
                    JOIN tasks t ON f.id = t.id
                    WHERE tasks_fts MATCH ?
                    ORDER BY rank ASC
                    LIMIT ?
                    """,
                    (fts_expression, cand_limit),
                )
                for idx, (tid, bm25_rank) in enumerate(cur.fetchall(), start=1):
                    fts_ranks[str(tid)] = idx
                    fts_scores[str(tid)] = min(
                        0.99, max(0.45, round(1.0 / (1.0 + abs(float(bm25_rank)) * 0.1), 3))
                    )
            except sqlite3.OperationalError:
                pass

        # Substring rescue when FTS5 returned nothing (punctuation / exact code token queries)
        if not fts_scores and (query or "").strip():
            escaped_q = query.strip().replace("!", "!!").replace("%", "!%").replace("_", "!_")
            like_pat = f"%{escaped_q}%"
            cur = conn.execute(
                """
                SELECT id FROM tasks
                WHERE goal LIKE ? ESCAPE '!' OR summary LIKE ? ESCAPE '!'
                ORDER BY timestamp DESC
                LIMIT ?
                """,
                (like_pat, like_pat, cand_limit),
            )
            for idx, (tid,) in enumerate(cur.fetchall(), start=1):
                fts_ranks[str(tid)] = idx
                fts_scores[str(tid)] = 0.72

        # 2. Dense Rank: sqlite-vec cosine / numpy cosine
        vec_hits, vector_backend = _vector_search_sqlite(
            conn, query_blob, limit=cand_limit, vec_active=vec_active
        )
        for idx, (tid, sim) in enumerate(vec_hits, start=1):
            vec_ranks[tid] = idx
            vec_scores[tid] = round(float(sim), 3)

        candidate_ids = set(fts_ranks.keys()) | set(vec_ranks.keys())
        scored_candidates: List[Tuple[str, float, float]] = []
        for tid in candidate_ids:
            rrf = 0.0
            if tid in fts_ranks:
                rrf += 1.0 / (60.0 + fts_ranks[tid])
            if tid in vec_ranks:
                rrf += 1.0 / (60.0 + vec_ranks[tid])
            sim = max(fts_scores.get(tid, 0.0), vec_scores.get(tid, 0.0))
            if tid in fts_ranks and tid in vec_ranks and vec_scores[tid] >= min_similarity:
                sim = min(0.99, round(sim + 0.03, 3))
            if sim >= min_similarity:
                scored_candidates.append((tid, rrf, sim))

        scored_candidates.sort(key=lambda item: (item[1], item[2]), reverse=True)

        tasks_out: List[Dict[str, Any]] = []
        memories_out: List[Dict[str, Any]] = []

        for tid, _rrf, sim in scored_candidates:
            row = conn.execute(
                """
                SELECT id, goal, summary, timestamp, duration_ms, total_steps, success,
                       apps, artifacts, steps
                FROM tasks WHERE id = ?
                """,
                (tid,),
            ).fetchone()
            if not row:
                continue
            t_id, goal, summary, ts, dur, steps_cnt, succ, apps_json, arts_json, steps_json = row
            apps_list = json.loads(apps_json) if apps_json else []

            if app_name:
                target = app_name.strip().lower()
                linked_apps = [
                    r[0]
                    for r in conn.execute(
                        "SELECT app_name FROM task_apps WHERE task_id = ?", (t_id,)
                    ).fetchall()
                ]
                candidate_names = [a.get("name", "") for a in apps_list] + linked_apps
                if not any(_normalize_app_match(name, target) for name in candidate_names):
                    continue

            arts_list = json.loads(arts_json) if arts_json else []
            steps_list = json.loads(steps_json) if steps_json else []
            dec_rows = conn.execute(
                """
                SELECT decision_type, condition, result, confidence
                FROM soul_decisions WHERE task_id = ? LIMIT 10
                """,
                (t_id,),
            ).fetchall()
            soul_decs = [
                {
                    "decision_type": d[0],
                    "condition": d[1],
                    "result": d[2],
                    "confidence": float(d[3] or 1.0),
                }
                for d in dec_rows
            ]

            try:
                human_time = datetime.datetime.fromtimestamp(float(ts or 0.0)).strftime("%Y-%m-%d %H:%M:%S")
            except Exception:
                human_time = ""

            tasks_out.append(
                {
                    "task_id": t_id,
                    "goal": goal,
                    "summary": summary,
                    "timestamp": ts,
                    "duration_ms": dur,
                    "total_steps": steps_cnt,
                    "success": bool(succ),
                    "similarity": sim,
                    "apps": apps_list,
                    "artifacts": arts_list,
                    "key_steps": steps_list[:5],
                }
            )
            memories_out.append(
                {
                    "task_id": t_id,
                    "goal": goal,
                    "summary": summary,
                    "datetime": human_time,
                    "similarity": sim,
                    "success": bool(succ),
                    "apps": apps_list,
                    "artifacts": arts_list,
                    "key_steps": _format_step_preview(steps_list),
                    "soul_decisions": soul_decs,
                }
            )
            if len(tasks_out) >= top_k:
                break

        # App quirks matching app_name or matched tasks' apps (single table scan)
        app_quirks: List[Dict[str, Any]] = []
        queried_apps = (
            [app_name] if app_name else [a.get("name", "") for t in memories_out for a in t.get("apps", [])]
        )
        non_empty_qapps = [qapp for qapp in queried_apps if qapp]
        seen_quirks = set()
        if non_empty_qapps:
            all_quirks = conn.execute(
                "SELECT app_name, issue, workaround, playbook FROM app_quirks"
            ).fetchall()
            for qapp in non_empty_qapps:
                for row_app, issue, workaround, playbook in all_quirks:
                    if _normalize_app_match(row_app, qapp):
                        sig = (row_app, issue)
                        if sig in seen_quirks:
                            continue
                        seen_quirks.add(sig)
                        app_quirks.append(
                            {
                                "app": row_app,
                                "issue": issue,
                                "workaround": workaround,
                                "playbook": playbook,
                            }
                        )
                        if len(app_quirks) >= 6:
                            break
                if len(app_quirks) >= 6:
                    break

    session_info = sqlite_recall_app_session(app_name, custom_path=custom_path) if app_name else None
    retrieval_mode = "hybrid_rrf" if vec_scores else ("fts5_bm25" if fts_scores else "like_fallback")

    out: Dict[str, Any] = {
        "query": query,
        "app_name": app_name,
        "tasks_found": len(tasks_out),
        "tasks": tasks_out,
        "quirks": app_quirks,
        "total_matches": len(memories_out),
        "memories": memories_out,
        "known_app_quirks": app_quirks,
        "backend": "sqlite_fts5",
        "retrieval_mode": retrieval_mode,
        "vector_backend": vector_backend,
    }
    if session_info:
        out["active_session"] = session_info
    return out


def sqlite_recall_soul_decision(
    condition: str,
    app_name: Optional[str] = None,
    custom_path: Optional[Path] = None,
) -> Optional[Dict[str, Any]]:
    """Recalls past SOUL decisions or app quirks from SQLite cleanly with app scoping."""
    clean_cond = (condition or "").strip().lower()
    if len(clean_cond) < 3:
        return None
    conn = get_sqlite_connection(custom_path)
    clean_app = app_name.strip().lower() if app_name else ""

    with _SQLITE_LOCK:
        if clean_app:
            cur = conn.execute(
                """
                SELECT decision_type, result, confidence, context
                FROM soul_decisions
                WHERE lower(app_name) = ? AND lower(condition) = ?
                ORDER BY timestamp DESC
                LIMIT 1
                """,
                (clean_app, clean_cond),
            )
            row = cur.fetchone()
            if row:
                return {
                    "source": "prior_soul_decision",
                    "decision_type": row[0],
                    "result": row[1],
                    "confidence": float(row[2]),
                    "context": row[3],
                }

            cur = conn.execute(
                """
                SELECT decision_type, result, confidence, context
                FROM soul_decisions
                WHERE lower(condition) = ?
                  AND (lower(context) LIKE '%global%' OR lower(context) LIKE '%generic%')
                ORDER BY timestamp DESC
                LIMIT 1
                """,
                (clean_cond,),
            )
            row = cur.fetchone()
            if row:
                return {
                    "source": "prior_soul_decision",
                    "decision_type": row[0],
                    "result": row[1],
                    "confidence": float(row[2]),
                    "context": row[3],
                }

            q_rows = conn.execute(
                "SELECT app_name, issue, workaround, playbook FROM app_quirks WHERE issue != ''"
            ).fetchall()
            for row_app, issue, workaround, playbook in q_rows:
                if _normalize_app_match(row_app, clean_app) and (
                    clean_cond in (issue or "").lower() or clean_cond in (playbook or "").lower()
                ):
                    return {
                        "source": "app_quirk_memory",
                        "decision_type": "boolean",
                        "result": workaround,
                        "confidence": 0.92,
                        "context": f"Issue: {issue} | Workaround: {workaround}",
                    }
            return None

        cur = conn.execute(
            """
            SELECT decision_type, result, confidence, context
            FROM soul_decisions
            WHERE lower(condition) = ? AND condition != ''
            ORDER BY timestamp DESC
            LIMIT 1
            """,
            (clean_cond,),
        )
        row = cur.fetchone()
        if row:
            return {
                "source": "prior_soul_decision",
                "decision_type": row[0],
                "result": row[1],
                "confidence": float(row[2]),
                "context": row[3],
            }

    return None


def sqlite_recall_app_session(
    service_name: str,
    custom_path: Optional[Path] = None,
) -> Optional[Dict[str, Any]]:
    """Recalls past browser session profile from SQLite."""
    conn = get_sqlite_connection(custom_path)
    clean_svc = service_name.strip().lower()

    with _SQLITE_LOCK:
        row = conn.execute(
            """
            SELECT service_name, browser, profile_name, profile_path, last_verified
            FROM app_sessions
            WHERE service_name = ?
            LIMIT 1
            """,
            (clean_svc,),
        ).fetchone()
        if row:
            return {
                "service_name": row[0],
                "browser": row[1],
                "profile_name": row[2],
                "profile_path": row[3],
                "last_verified": int(row[4]),
            }

    return None


def sqlite_get_memory_stats(custom_path: Optional[Path] = None) -> Dict[str, Any]:
    """Returns counts and active backend metadata for Hybrid SQLite Memory."""
    target = (custom_path or get_default_sqlite_path()).resolve()
    conn = get_sqlite_connection(target)
    vec_active = is_sqlite_vec_enabled(conn, target)

    with _SQLITE_LOCK:
        tasks = conn.execute("SELECT COUNT(*) FROM tasks").fetchone()[0]
        apps = conn.execute("SELECT COUNT(*) FROM apps").fetchone()[0]
        quirks = conn.execute("SELECT COUNT(*) FROM app_quirks").fetchone()[0]
        decisions = conn.execute("SELECT COUNT(*) FROM soul_decisions").fetchone()[0]
        steps = conn.execute("SELECT COUNT(*) FROM action_steps").fetchone()[0]
        artifacts = conn.execute("SELECT COUNT(*) FROM artifacts").fetchone()[0]
        stalls = conn.execute("SELECT COUNT(*) FROM stall_events").fetchone()[0]
        sessions = conn.execute("SELECT COUNT(*) FROM app_sessions").fetchone()[0]
        embeddings = conn.execute("SELECT COUNT(*) FROM task_embeddings").fetchone()[0]

    size_bytes = target.stat().st_size if target.exists() else 0
    return {
        "backend": "sqlite_hybrid",
        "vector_backend": "sqlite_vec" if vec_active else "numpy_cosine",
        "vec_enabled": vec_active,
        "fts5_enabled": True,
        "db_path": str(target),
        "db_size_bytes": size_bytes,
        "tasks": int(tasks),
        "apps": int(apps),
        "quirks": int(quirks),
        "decisions": int(decisions),
        "steps": int(steps),
        "artifacts": int(artifacts),
        "stalls": int(stalls),
        "sessions": int(sessions),
        "embeddings": int(embeddings),
        "facts": int(tasks + apps + quirks + decisions + steps + artifacts + stalls),
    }


def sqlite_get_memory_graph(limit: int = 80, custom_path: Optional[Path] = None) -> Dict[str, Any]:
    """Projects SQLite entities and relations into the node/edge payload expected by Cockpit UI."""
    conn = get_sqlite_connection(custom_path)
    stats = sqlite_get_memory_stats(custom_path)
    nodes: List[Dict[str, Any]] = []
    edges: List[Dict[str, Any]] = []
    node_ids: set[str] = set()
    edge_idx = 1

    with _SQLITE_LOCK:
        # Apps
        for name, exe, ui in conn.execute(
            "SELECT name, exe_path, ui_type FROM apps ORDER BY updated_at DESC LIMIT ?", (limit,)
        ).fetchall():
            if not name:
                continue
            cluster = name.lower().replace(" ", "_")
            nid = f"app_{cluster}"
            if nid not in node_ids:
                node_ids.add(nid)
                nodes.append(
                    {
                        "id": nid,
                        "type": "App",
                        "label": name,
                        "cluster": cluster,
                        "properties": {"name": name, "exe_path": exe or "", "ui_type": ui or "standard"},
                        "radius": 24,
                    }
                )

        # AppQuirks
        for qid, qapp, issue, workaround, playbook in conn.execute(
            "SELECT id, app_name, issue, workaround, playbook FROM app_quirks ORDER BY created_at DESC LIMIT ?",
            (limit,),
        ).fetchall():
            if qid not in node_ids:
                node_ids.add(qid)
                nodes.append(
                    {
                        "id": qid,
                        "type": "AppQuirk",
                        "label": f"Quirk: {issue[:25]}..." if issue else qid,
                        "cluster": (qapp or "general").lower().replace(" ", "_"),
                        "properties": {
                            "id": qid,
                            "app": qapp or "general",
                            "issue": issue or "",
                            "workaround": workaround or "",
                            "playbook": playbook or "",
                        },
                        "radius": 18,
                    }
                )
            app_nid = f"app_{(qapp or 'general').lower().replace(' ', '_')}"
            if app_nid in node_ids:
                edges.append(
                    {
                        "id": f"e_{edge_idx}",
                        "source": app_nid,
                        "target": qid,
                        "type": "EXHIBITS",
                    }
                )
                edge_idx += 1

        # Tasks
        task_limit = min(limit, 30)
        for tid, goal, summary, ts, dur, succ in conn.execute(
            "SELECT id, goal, summary, timestamp, duration_ms, success FROM tasks ORDER BY timestamp DESC LIMIT ?",
            (task_limit,),
        ).fetchall():
            if tid not in node_ids:
                node_ids.add(tid)
                nodes.append(
                    {
                        "id": tid,
                        "type": "Task",
                        "label": (goal or summary or tid)[:28],
                        "cluster": "task",
                        "properties": {
                            "id": tid,
                            "goal": goal or "",
                            "summary": summary or "",
                            "timestamp": ts,
                            "duration_ms": dur,
                            "success": bool(succ),
                        },
                        "radius": 20,
                    }
                )

        # Task -> App edges
        for tid, app_name in conn.execute("SELECT task_id, app_name FROM task_apps").fetchall():
            app_nid = f"app_{app_name.lower().replace(' ', '_')}"
            if tid in node_ids and app_nid in node_ids:
                edges.append({"id": f"e_{edge_idx}", "source": tid, "target": app_nid, "type": "TARGETED"})
                edge_idx += 1

        # Artifacts
        for aid, tid, fpath, mime, sz in conn.execute(
            "SELECT id, task_id, file_path, mime_type, size_bytes FROM artifacts LIMIT ?", (task_limit,)
        ).fetchall():
            if aid not in node_ids:
                node_ids.add(aid)
                nodes.append(
                    {
                        "id": aid,
                        "type": "Artifact",
                        "label": Path(fpath).name if fpath else aid,
                        "cluster": "artifact",
                        "properties": {
                            "id": aid,
                            "file_path": fpath or "",
                            "mime_type": mime or "",
                            "size_bytes": sz or 0,
                        },
                        "radius": 15,
                    }
                )
            if tid in node_ids:
                edges.append({"id": f"e_{edge_idx}", "source": tid, "target": aid, "type": "PRODUCED"})
                edge_idx += 1

        # SoulDecisions
        for did, dtype, cond, res, conf, lat, tid in conn.execute(
            "SELECT id, decision_type, condition, result, confidence, latency_ms, task_id FROM soul_decisions ORDER BY timestamp DESC LIMIT ?",
            (task_limit,),
        ).fetchall():
            if did not in node_ids:
                node_ids.add(did)
                nodes.append(
                    {
                        "id": did,
                        "type": "SoulDecision",
                        "label": f"Decision: {dtype or did}",
                        "cluster": "decision",
                        "properties": {
                            "id": did,
                            "decision_type": dtype or "",
                            "condition": cond or "",
                            "result": res or "",
                            "confidence": conf,
                            "latency_ms": lat,
                        },
                        "radius": 16,
                    }
                )
            if tid and tid in node_ids:
                edges.append({"id": f"e_{edge_idx}", "source": tid, "target": did, "type": "DECIDED"})
                edge_idx += 1

    return {
        "nodes": nodes,
        "edges": edges,
        "counts": {
            "nodes": len(nodes),
            "edges": len(edges),
            "tasks": stats["tasks"],
            "apps": stats["apps"],
            "quirks": stats["quirks"],
            "decisions": stats["decisions"],
        },
        "backend": stats["backend"],
        "vector_backend": stats["vector_backend"],
    }


def _row_to_workflow_schedule(row: tuple) -> Dict[str, Any]:
    return {
        "id": str(row[0]),
        "slug": str(row[1]),
        "cron_expr": str(row[2]),
        "enabled": bool(row[3]),
        "notify_bridge": bool(row[4]),
        "utc": bool(row[5]),
        "next_run_ts": float(row[6]),
        "last_run_ts": float(row[7]) if row[7] is not None else None,
        "last_status": str(row[8] or "scheduled"),
        "running_lease_id": str(row[9] or ""),
        "running_started_ts": float(row[10] or 0.0),
        "created_at": float(row[11]),
        "updated_at": float(row[12]),
    }


_WORKFLOW_SCHEDULE_COLS = (
    "id, slug, cron_expr, enabled, notify_bridge, utc, next_run_ts, "
    "last_run_ts, last_status, running_lease_id, running_started_ts, created_at, updated_at"
)


def sqlite_upsert_workflow_schedule(
    schedule_id: str,
    slug: str,
    cron_expr: str,
    next_run_ts: float,
    enabled: bool = True,
    notify_bridge: bool = False,
    last_status: str = "scheduled",
    utc: bool = False,
    custom_path: Optional[Path] = None,
) -> Dict[str, Any]:
    """Creates or updates a persistent workflow cron schedule in WAL SQLite."""
    now = time.time()
    conn = get_sqlite_connection(custom_path)
    with _SQLITE_LOCK:
        with conn:
            conn.execute(
                """
                INSERT INTO workflow_schedules (
                    id, slug, cron_expr, enabled, notify_bridge, utc, next_run_ts,
                    last_run_ts, last_status, running_lease_id, running_started_ts,
                    created_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, NULL, ?, '', 0.0, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    slug = excluded.slug,
                    cron_expr = excluded.cron_expr,
                    enabled = excluded.enabled,
                    notify_bridge = excluded.notify_bridge,
                    utc = excluded.utc,
                    next_run_ts = excluded.next_run_ts,
                    last_status = CASE
                        WHEN workflow_schedules.last_status = 'running' THEN workflow_schedules.last_status
                        ELSE excluded.last_status
                    END,
                    updated_at = excluded.updated_at
                """,
                (
                    str(schedule_id),
                    str(slug),
                    str(cron_expr),
                    1 if enabled else 0,
                    1 if notify_bridge else 0,
                    1 if utc else 0,
                    float(next_run_ts),
                    str(last_status or "scheduled"),
                    now,
                    now,
                ),
            )
        row = conn.execute(
            f"SELECT {_WORKFLOW_SCHEDULE_COLS} FROM workflow_schedules WHERE id = ?",
            (str(schedule_id),),
        ).fetchone()
    return _row_to_workflow_schedule(row) if row else {}


def sqlite_get_workflow_schedule(
    schedule_id: str,
    custom_path: Optional[Path] = None,
) -> Optional[Dict[str, Any]]:
    """Fetches a single workflow schedule record by ID."""
    conn = get_sqlite_connection(custom_path)
    with _SQLITE_LOCK:
        row = conn.execute(
            f"SELECT {_WORKFLOW_SCHEDULE_COLS} FROM workflow_schedules WHERE id = ?",
            (str(schedule_id),),
        ).fetchone()
    return _row_to_workflow_schedule(row) if row else None


def sqlite_list_workflow_schedules(
    enabled_only: bool = False,
    slug: Optional[str] = None,
    custom_path: Optional[Path] = None,
) -> List[Dict[str, Any]]:
    """Lists workflow schedules ordered by earliest next_run_ts."""
    conn = get_sqlite_connection(custom_path)
    clauses: List[str] = []
    params: List[Any] = []
    if enabled_only:
        clauses.append("enabled = 1")
    if slug:
        clauses.append("slug = ?")
        params.append(str(slug))
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    with _SQLITE_LOCK:
        rows = conn.execute(
            f"SELECT {_WORKFLOW_SCHEDULE_COLS} FROM workflow_schedules {where} ORDER BY next_run_ts ASC",
            tuple(params),
        ).fetchall()
    return [_row_to_workflow_schedule(r) for r in rows]


def sqlite_delete_workflow_schedule(
    schedule_id: str,
    custom_path: Optional[Path] = None,
) -> bool:
    """Removes a workflow schedule by ID. Returns True if a row was deleted."""
    conn = get_sqlite_connection(custom_path)
    with _SQLITE_LOCK:
        with conn:
            cur = conn.execute("DELETE FROM workflow_schedules WHERE id = ?", (str(schedule_id),))
            return cur.rowcount > 0


def sqlite_recover_interrupted_workflow_schedules(custom_path: Optional[Path] = None) -> int:
    """Marks any schedules left in 'running' state after a process crash as 'interrupted'."""
    now = time.time()
    conn = get_sqlite_connection(custom_path)
    with _SQLITE_LOCK:
        with conn:
            cur = conn.execute(
                """
                UPDATE workflow_schedules
                SET last_status = 'interrupted',
                    running_lease_id = '',
                    running_started_ts = 0.0,
                    updated_at = ?
                WHERE last_status = 'running'
                """,
                (now,),
            )
            return int(cur.rowcount or 0)


def sqlite_claim_due_workflow_schedules(
    now_ts: float,
    lease_id: str,
    limit: int = 16,
    stale_lease_sec: float = 900.0,
    custom_path: Optional[Path] = None,
) -> List[Dict[str, Any]]:
    """
    Atomically claims due enabled schedules using explicit `BEGIN IMMEDIATE`
    and reclaims stale crashed `'running'` leases older than `stale_lease_sec`.
    """
    now = float(now_ts)
    clean_lease = str(lease_id).strip()
    if not clean_lease:
        raise ValueError("lease_id must be non-empty")
    conn = get_sqlite_connection(custom_path)
    claimed: List[Dict[str, Any]] = []
    with _SQLITE_LOCK:
        if conn.in_transaction:
            conn.commit()
        conn.execute("BEGIN IMMEDIATE")
        try:
            if stale_lease_sec > 0:
                stale_before = now - float(stale_lease_sec)
                conn.execute(
                    """
                    UPDATE workflow_schedules
                    SET last_status = 'interrupted',
                        running_lease_id = '',
                        running_started_ts = 0.0,
                        updated_at = ?
                    WHERE last_status = 'running'
                      AND running_started_ts > 0.0
                      AND running_started_ts <= ?
                    """,
                    (now, stale_before),
                )
            due_rows = conn.execute(
                f"""
                SELECT {_WORKFLOW_SCHEDULE_COLS}
                FROM workflow_schedules
                WHERE enabled = 1
                  AND next_run_ts <= ?
                  AND COALESCE(last_status, '') != 'running'
                ORDER BY next_run_ts ASC
                LIMIT ?
                """,
                (now, max(1, int(limit))),
            ).fetchall()
            for row in due_rows:
                sid = str(row[0])
                cur = conn.execute(
                    """
                    UPDATE workflow_schedules
                    SET last_status = 'running',
                        running_lease_id = ?,
                        running_started_ts = ?,
                        updated_at = ?
                    WHERE id = ?
                      AND enabled = 1
                      AND COALESCE(last_status, '') != 'running'
                    """,
                    (clean_lease, now, time.time(), sid),
                )
                if cur.rowcount == 1:
                    updated = conn.execute(
                        f"SELECT {_WORKFLOW_SCHEDULE_COLS} FROM workflow_schedules WHERE id = ?",
                        (sid,),
                    ).fetchone()
                    if updated:
                        claimed.append(_row_to_workflow_schedule(updated))
            conn.commit()
        except Exception:
            if conn.in_transaction:
                conn.rollback()
            raise
    return claimed


def sqlite_finish_workflow_schedule(
    schedule_id: str,
    lease_id: str,
    status: str,
    next_run_ts: float,
    last_run_ts: float,
    custom_path: Optional[Path] = None,
) -> bool:
    """Releases a running schedule lease and records execution status and next due timestamp."""
    conn = get_sqlite_connection(custom_path)
    now = time.time()
    with _SQLITE_LOCK:
        with conn:
            cur = conn.execute(
                """
                UPDATE workflow_schedules
                SET last_status = ?,
                    last_run_ts = ?,
                    next_run_ts = ?,
                    running_lease_id = '',
                    running_started_ts = 0.0,
                    updated_at = ?
                WHERE id = ?
                  AND running_lease_id = ?
                """,
                (
                    str(status or "completed"),
                    float(last_run_ts),
                    float(next_run_ts),
                    now,
                    str(schedule_id),
                    str(lease_id),
                ),
            )
            return cur.rowcount > 0


def sqlite_get_cockpit_memory_snapshot(
    quirk_limit: int = 30,
    decision_limit: int = 25,
    custom_path: Optional[Path] = None,
) -> Dict[str, List[Dict[str, Any]]]:
    """Thread-safe Cockpit read snapshot of recent app quirks and SOUL decisions."""
    conn = get_sqlite_connection(custom_path)
    q_lim = max(1, min(200, int(quirk_limit)))
    d_lim = max(1, min(200, int(decision_limit)))
    quirks: List[Dict[str, Any]] = []
    decisions: List[Dict[str, Any]] = []
    with _SQLITE_LOCK:
        for qid, qapp, issue, workaround in conn.execute(
            "SELECT id, app_name, issue, workaround FROM app_quirks ORDER BY created_at DESC LIMIT ?",
            (q_lim,),
        ).fetchall():
            quirks.append({"id": qid, "app": qapp or "General", "issue": issue, "workaround": workaround})
        for did, dtype, cond, res, conf, lat in conn.execute(
            "SELECT id, decision_type, condition, result, confidence, latency_ms "
            "FROM soul_decisions ORDER BY timestamp DESC LIMIT ?",
            (d_lim,),
        ).fetchall():
            decisions.append(
                {
                    "id": did,
                    "decision_type": dtype,
                    "condition": cond,
                    "result": res,
                    "confidence": float(conf) if conf is not None else 0.95,
                    "latency_ms": float(lat) if lat is not None else 1.2,
                }
            )
    return {"quirks": quirks, "decisions": decisions}


def sqlite_run_cockpit_cypher_query(
    query_str: str,
    limit: int = 25,
    custom_path: Optional[Path] = None,
) -> Tuple[List[str], List[List[Any]]]:
    """Thread-safe Cockpit read query over SQLite memory tables under _SQLITE_LOCK."""
    conn = get_sqlite_connection(custom_path)
    lim = max(1, min(100, int(limit)))
    q_lower = str(query_str or "").lower()
    with _SQLITE_LOCK:
        if "appquirk" in q_lower or "quirk" in q_lower:
            rows = [
                [r[0], r[1], r[2]]
                for r in conn.execute(
                    "SELECT app_name, issue, workaround FROM app_quirks ORDER BY created_at DESC LIMIT ?",
                    (lim,),
                ).fetchall()
            ]
            return (["app", "issue", "workaround"], rows)
        if "task" in q_lower:
            rows = [
                [r[0], r[1], "success" if r[2] else "failed"]
                for r in conn.execute(
                    "SELECT id, goal, success FROM tasks ORDER BY timestamp DESC LIMIT ?",
                    (lim,),
                ).fetchall()
            ]
            return (["id", "goal", "status"], rows)
        if "souldecision" in q_lower or "decision" in q_lower:
            rows = [
                [r[0], r[1], r[2], str(r[3])]
                for r in conn.execute(
                    "SELECT decision_type, condition, result, confidence "
                    "FROM soul_decisions ORDER BY timestamp DESC LIMIT ?",
                    (lim,),
                ).fetchall()
            ]
            return (["type", "condition", "result", "confidence"], rows)
        rows = [
            [r[0], r[1]]
            for r in conn.execute(
                "SELECT name, ui_type FROM apps ORDER BY updated_at DESC LIMIT ?",
                (lim,),
            ).fetchall()
        ]
        return (["a.name", "a.ui_type"], rows)


def sqlite_list_quirks_for_recall(
    custom_path: Optional[Path] = None,
) -> List[Tuple[str, str, str]]:
    """Thread-safe listing of (id, issue, workaround) tuples for keyword recall matching."""
    conn = get_sqlite_connection(custom_path)
    with _SQLITE_LOCK:
        return [
            (str(r[0]), str(r[1] or ""), str(r[2] or ""))
            for r in conn.execute("SELECT id, issue, workaround FROM app_quirks").fetchall()
        ]
