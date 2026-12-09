"""
Unit tests for P2.1 Hybrid SQLite Memory (sqlite-vec + FTS5 + FastEmbed)
and lossless idempotent KùzuDB migration.
"""

from __future__ import annotations

import sqlite3
import tempfile
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from extra.cli import cmd_memory
from extra.core.memory.db import close_memory_db, get_memory_db, has_kuzu
from extra.core.memory.embeddings import get_embedding
from extra.core.memory.ingest import TaskMemoryRecorder, record_app_session
from extra.core.memory.migrate import inspect_kuzu_migration_status, migrate_kuzu_to_sqlite
from extra.core.memory.recall import (
    clear_app_session_cache,
    clear_soul_decision_cache,
    recall_app_session,
    recall_memory,
    recall_soul_decision,
)
from extra.core.memory.sqlite_store import (
    close_sqlite_connections,
    get_sqlite_connection,
    sqlite_get_memory_graph,
    sqlite_get_memory_stats,
    sqlite_recall_memory,
    sqlite_save_task,
)


@pytest.fixture
def temp_sqlite_path():
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "hybrid_memory.sqlite3"
        try:
            yield db_path
        finally:
            close_sqlite_connections(db_path)


def test_hybrid_rrf_semantic_and_bm25_with_sqlite_vec(temp_sqlite_path):
    """Validates hybrid FTS5 + sqlite-vec retrieval across exact and paraphrased queries."""
    sqlite_save_task(
        task_id="task_design_canva",
        goal="Create an Instagram product launch poster in Canva",
        summary="Opened Canva editor, styled brand layout, exported high-res PNG",
        timestamp=time.time(),
        duration_ms=950.0,
        total_steps=4,
        success=True,
        apps=[{"name": "Canva", "exe_path": "canva.exe", "ui_type": "electron"}],
        artifacts=[{"file_path": "poster.png", "mime_type": "png", "size_bytes": 2048}],
        steps=[{"step_num": 1, "tool_name": "extra_launch", "parameters": '{"app": "canva"}'}],
        stalls=[],
        custom_path=temp_sqlite_path,
        soul_decisions=[
            {
                "decision_type": "boolean",
                "condition": "Is canvas export dialog open?",
                "result": "True",
                "confidence": 0.96,
                "latency_ms": 0.4,
                "context": "Export modal detected",
            }
        ],
    )
    sqlite_save_task(
        task_id="task_bake_bread",
        goal="Write sourdough fermentation schedule in Notepad",
        summary="Saved starter feeding hydration ratio notes",
        timestamp=time.time() - 10,
        duration_ms=250.0,
        total_steps=2,
        success=True,
        apps=[{"name": "Notepad", "exe_path": "notepad.exe", "ui_type": "win32"}],
        artifacts=[],
        steps=[],
        stalls=[],
        custom_path=temp_sqlite_path,
    )

    stats = sqlite_get_memory_stats(temp_sqlite_path)
    assert stats["tasks"] == 2
    assert stats["embeddings"] == 2
    assert stats["decisions"] == 1
    assert stats["vector_backend"] in ("sqlite_vec", "numpy_cosine")

    # Semantic paraphrase query (no overlapping rare words when FastEmbed is present, or FTS+vec match)
    res_canva = sqlite_recall_memory(
        "design social media graphic template in Canva",
        top_k=2,
        min_similarity=0.35,
        custom_path=temp_sqlite_path,
    )
    assert res_canva["tasks_found"] >= 1
    assert res_canva["memories"][0]["task_id"] == "task_design_canva"
    assert res_canva["retrieval_mode"] in ("hybrid_rrf", "fts5_bm25")

    # Exact BM25 keyword match
    res_bread = sqlite_recall_memory(
        "sourdough fermentation",
        top_k=1,
        custom_path=temp_sqlite_path,
    )
    assert res_bread["tasks_found"] == 1
    assert res_bread["tasks"][0]["task_id"] == "task_bake_bread"

    # Unmatched punctuation / percent wildcard must NOT match everything via unescaped LIKE
    with patch("extra.core.memory.sqlite_store.get_embedding", return_value=[0.0] * 384):
        res_pct = sqlite_recall_memory("100%", top_k=3, custom_path=temp_sqlite_path)
        assert res_pct["tasks_found"] == 0


def test_numpy_cosine_fallback_when_extension_unavailable(temp_sqlite_path):
    """Verifies identical API behavior when sqlite-vec extension loading is disabled."""
    with patch("extra.core.memory.sqlite_store.try_load_sqlite_vec", return_value=False):
        close_sqlite_connections(temp_sqlite_path)
        rec = TaskMemoryRecorder(
            task_name="Excel Revenue Model",
            goal="Calculate quarterly revenue totals in Excel",
        )
        rec.record_app("Excel", exe_path="excel.exe", ui_type="win32")
        rec.record_step("extra_type", {"text": "=SUM(B2:B10)"}, duration_ms=12.0)
        rec.record_quirk(
            app_name="Excel",
            issue="Formula bar loses focus",
            workaround="Click cell coordinate directly before typing",
            playbook="extra_click -> extra_type",
        )
        ok = rec.commit_to_db(
            summary="Computed quarterly sums cleanly",
            success=True,
            custom_db_path=temp_sqlite_path,
        )
        assert ok is True

        stats = sqlite_get_memory_stats(temp_sqlite_path)
        assert stats["vec_enabled"] is False
        assert stats["vector_backend"] == "numpy_cosine"

        res = recall_memory(
            "quarterly Excel sum formulas",
            app_name="Excel",
            top_k=2,
            custom_db_path=temp_sqlite_path,
        )
        assert res["vector_backend"] == "numpy_cosine"
        assert res["total_matches"] >= 1
        assert len(res["known_app_quirks"]) >= 1
        assert "Click cell" in res["known_app_quirks"][0]["workaround"]


def test_legacy_sqlite_schema_column_migration(temp_sqlite_path):
    """Ensures pre-existing v0.4.x memory.sqlite3 files upgrade smoothly without errors."""
    conn = sqlite3.connect(str(temp_sqlite_path))
    with conn:
        conn.execute("""
            CREATE TABLE app_quirks (
                id TEXT PRIMARY KEY,
                app_name TEXT NOT NULL,
                issue TEXT NOT NULL,
                workaround TEXT NOT NULL,
                playbook TEXT
            );
        """)
        conn.execute("""
            CREATE TABLE soul_decisions (
                id TEXT PRIMARY KEY,
                app_name TEXT,
                condition TEXT NOT NULL,
                decision_type TEXT,
                result TEXT,
                confidence REAL,
                context TEXT,
                timestamp REAL
            );
        """)
    conn.close()

    upgraded = get_sqlite_connection(temp_sqlite_path)
    dec_cols = {row[1] for row in upgraded.execute("PRAGMA table_info(soul_decisions)").fetchall()}
    quirk_cols = {row[1] for row in upgraded.execute("PRAGMA table_info(app_quirks)").fetchall()}
    assert "task_id" in dec_cols
    assert "latency_ms" in dec_cols
    assert "created_at" in quirk_cols


def test_wal_thread_concurrency_and_graph_projection(temp_sqlite_path):
    """Confirms concurrent reads/writes succeed without database lock failures."""
    errors = []

    def worker(idx: int) -> None:
        try:
            sqlite_save_task(
                task_id=f"task_concurrent_{idx}",
                goal=f"Concurrent LibreOffice sheet task {idx}",
                summary=f"Saved sheet {idx}",
                timestamp=time.time(),
                duration_ms=50.0,
                total_steps=1,
                success=True,
                apps=[{"name": "LibreOffice", "exe_path": "soffice.exe", "ui_type": "qt"}],
                artifacts=[{"file_path": f"sheet_{idx}.xlsx", "mime_type": "xlsx", "size_bytes": 512}],
                steps=[{"step_num": 1, "tool_name": "extra_type", "parameters": "{}"}],
                stalls=[],
                custom_path=temp_sqlite_path,
                embedding=get_embedding(f"LibreOffice sheet task {idx}"),
            )
        except Exception as ex:
            errors.append(ex)

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert not errors
    graph = sqlite_get_memory_graph(limit=50, custom_path=temp_sqlite_path)
    node_types = {n["type"] for n in graph["nodes"]}
    edge_types = {e["type"] for e in graph["edges"]}
    assert {"App", "Task", "Artifact"}.issubset(node_types)
    assert {"TARGETED", "PRODUCED"}.issubset(edge_types)
    assert graph["counts"]["tasks"] == 6


def test_migrate_kuzu_to_sqlite_idempotent_and_cli(temp_sqlite_path):
    """Migrates a real Kùzu graph fixture into Hybrid SQLite cleanly (dry-run, apply, idempotent)."""
    if not has_kuzu():
        pytest.skip("kuzu package not installed in this Python environment")

    with tempfile.TemporaryDirectory() as tmpdir:
        kuzu_path = Path(tmpdir) / "graph.kuzu"
        target_sqlite = Path(tmpdir) / "memory.sqlite3"
        try:
            close_memory_db()
            get_memory_db(kuzu_path)

            rec = TaskMemoryRecorder(
                task_name="Legacy Canva Task",
                goal="Automate poster export from Canva",
            )
            rec.record_app("Canva", exe_path="canva.exe", ui_type="electron")
            rec.record_step("extra_launch", {"app_name": "canva"}, duration_ms=42.0)
            rec.record_artifact("poster_legacy.png", mime_type="png")
            rec.record_stall(strike_count=1, trigger_action="click(100,100)", resolution="focused canvas")
            rec.record_quirk("Canva", "Popup blocks shortcut", "Press Esc first", "extra_hotkey(['esc'])")
            rec.record_soul_decision(
                decision_type="boolean",
                condition="Is brand kit drawer open?",
                result=True,
                confidence=0.94,
                latency_ms=0.5,
                context_summary="Brand kit visible",
            )
            assert rec.commit_to_db("Exported legacy poster", success=True, custom_db_path=kuzu_path) is True
            clear_app_session_cache()
            assert (
                record_app_session(
                    service_name="canva_web",
                    browser="chrome",
                    profile_name="Profile 2",
                    profile_path="/tmp/p2",
                    last_verified=1700000000000,
                    custom_db_path=kuzu_path,
                )
                is True
            )
            close_memory_db()

            # 1. Dry-run leaves SQLite empty and receipt absent
            dry = migrate_kuzu_to_sqlite(kuzu_path=kuzu_path, sqlite_path=target_sqlite, dry_run=True)
            assert dry["success"] is True and dry["dry_run"] is True
            assert dry["counts"]["tasks"] == 1
            assert not (Path(tmpdir) / ".kuzu_migrated.json").exists()

            # 2. Real migration
            mig = migrate_kuzu_to_sqlite(kuzu_path=kuzu_path, sqlite_path=target_sqlite, purge_legacy=False)
            assert mig["success"] is True and mig["migrated"] is True
            assert mig["counts"]["tasks"] == 1
            assert mig["counts"]["quirks"] >= 1
            assert mig["counts"]["decisions"] >= 1
            assert mig["counts"]["sessions"] == 1
            assert kuzu_path.exists()

            # 3. Idempotent rerun produces same stats without duplicating tasks
            mig2 = migrate_kuzu_to_sqlite(kuzu_path=kuzu_path, sqlite_path=target_sqlite)
            assert mig2["success"] is True
            stats = sqlite_get_memory_stats(target_sqlite)
            assert stats["tasks"] == 1
            assert stats["sessions"] == 1

            # 4. Recall migrated data via Hybrid SQLite
            clear_soul_decision_cache()
            dec = recall_soul_decision(
                "Is brand kit drawer open?", app_name="Canva", custom_db_path=target_sqlite
            )
            assert dec is not None and dec["result"] == "True"
            sess = recall_app_session("canva_web", custom_db_path=target_sqlite)
            assert sess is not None and sess["profile_name"] == "Profile 2"
            status = inspect_kuzu_migration_status(kuzu_path=kuzu_path, sqlite_path=target_sqlite)
            assert status["migrated"] is True and status["needs_migration"] is False

            # 5. CLI memory status helper check
            with (
                patch("extra.core.memory.migrate.get_default_db_path", return_value=kuzu_path),
                patch("extra.core.memory.migrate.get_default_sqlite_path", return_value=target_sqlite),
                patch("extra.core.memory.sqlite_store.get_default_sqlite_path", return_value=target_sqlite),
            ):
                rc = cmd_memory(SimpleNamespace(action="status", json=True))
                assert rc == 0
        finally:
            close_memory_db()
            close_sqlite_connections(target_sqlite)


def test_concurrent_memory_and_sync_imports_no_deadlock():
    """Concurrent threads importing different memory/sync submodules must not hit _ModuleLock deadlocks."""
    import os
    import subprocess
    import sys

    script = (
        "import concurrent.futures\n"
        "def a():\n"
        "    from extra.core.memory.sqlite_store import sqlite_get_memory_graph\n"
        "    from extra.core.sync.cloud_sync import get_sync_status\n"
        "    return True\n"
        "def b():\n"
        "    from extra.core.memory.migrate import inspect_kuzu_migration_status\n"
        "    from extra.core.sync.crypto import is_e2ee_unlocked\n"
        "    return True\n"
        "with concurrent.futures.ThreadPoolExecutor(max_workers=4) as ex:\n"
        "    assert ex.submit(a).result() and ex.submit(b).result()\n"
    )
    extra_src = str(Path(__file__).resolve().parents[2] / "src")
    env = {**os.environ, "PYTHONPATH": extra_src}
    cp = subprocess.run([sys.executable, "-c", script], env=env, capture_output=True, text=True, timeout=30)
    assert cp.returncode == 0, f"Concurrent import deadlock detected:\n{cp.stderr}"
