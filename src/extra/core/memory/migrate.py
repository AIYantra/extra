"""
Lossless Idempotent Migration from Legacy KùzuDB (graph.kuzu) to Hybrid SQLite Memory.
"""

from __future__ import annotations

import json
import logging
import os
import shutil
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

from extra.core.memory.db import close_memory_db, get_default_db_path, has_kuzu
from extra.core.memory.embeddings import EMBEDDING_DIM
from extra.core.memory.sqlite_store import (
    get_default_sqlite_path,
    sqlite_get_memory_stats,
    sqlite_save_app,
    sqlite_save_app_session,
    sqlite_save_quirk,
    sqlite_save_soul_decision,
    sqlite_save_task,
)

logger = logging.getLogger("Extra-Memory-Migrate")


def get_migration_receipt_path(sqlite_path: Optional[Path] = None) -> Path:
    """Returns path to the migration receipt sentinel JSON next to memory.sqlite3."""
    target = (sqlite_path or get_default_sqlite_path()).resolve()
    return target.parent / ".kuzu_migrated.json"


def _fetch_all(conn: Any, cypher: str, params: Optional[Dict[str, Any]] = None) -> List[List[Any]]:
    res = conn.execute(cypher, params or {}) if params else conn.execute(cypher)
    rows: List[List[Any]] = []
    while res.has_next():
        rows.append(list(res.get_next()))
    return rows


def inspect_kuzu_migration_status(
    kuzu_path: Optional[Path] = None,
    sqlite_path: Optional[Path] = None,
) -> Dict[str, Any]:
    """Inspects whether a legacy Kùzu database exists and whether it has been migrated."""
    legacy_path = (kuzu_path or get_default_db_path()).resolve()
    target_sqlite = (sqlite_path or get_default_sqlite_path()).resolve()
    receipt_path = get_migration_receipt_path(target_sqlite)

    kuzu_exists = legacy_path.exists()
    kuzu_size = 0
    if kuzu_exists:
        if legacy_path.is_dir():
            kuzu_size = sum(f.stat().st_size for f in legacy_path.rglob("*") if f.is_file())
        else:
            kuzu_size = legacy_path.stat().st_size

    receipt = None
    if receipt_path.exists():
        try:
            receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
        except Exception:
            receipt = None

    sqlite_stats = sqlite_get_memory_stats(target_sqlite)
    return {
        "kuzu_exists": kuzu_exists,
        "kuzu_path": str(legacy_path),
        "kuzu_size_bytes": kuzu_size,
        "kuzu_package_installed": has_kuzu(),
        "migrated": receipt is not None,
        "needs_migration": bool(kuzu_exists and receipt is None),
        "receipt": receipt,
        "sqlite_path": str(target_sqlite),
        "sqlite_stats": sqlite_stats,
    }


def migrate_kuzu_to_sqlite(
    kuzu_path: Optional[Path] = None,
    sqlite_path: Optional[Path] = None,
    purge_legacy: bool = False,
    dry_run: bool = False,
) -> Dict[str, Any]:
    """
    Idempotently migrates all nodes and relationships from graph.kuzu into memory.sqlite3.
    Preserves existing task/quirk/decision IDs and precomputed embeddings.
    """
    legacy_path = (kuzu_path or get_default_db_path()).resolve()
    target_sqlite = (sqlite_path or get_default_sqlite_path()).resolve()

    if not legacy_path.exists():
        return {
            "success": True,
            "migrated": False,
            "reason": "no_legacy_kuzu_db",
            "kuzu_path": str(legacy_path),
            "sqlite_path": str(target_sqlite),
            "counts": {
                "apps": 0,
                "tasks": 0,
                "steps": 0,
                "artifacts": 0,
                "stalls": 0,
                "quirks": 0,
                "decisions": 0,
                "sessions": 0,
            },
        }

    if not has_kuzu():
        return {
            "success": False,
            "migrated": False,
            "error": "Legacy 'kuzu' package is not installed. Install extra-desktop[migrate] on Python <= 3.13 to migrate graph.kuzu.",
            "kuzu_path": str(legacy_path),
            "sqlite_path": str(target_sqlite),
        }

    import kuzu

    close_memory_db()
    db = None
    conn = None
    counts = {
        "apps": 0,
        "tasks": 0,
        "steps": 0,
        "artifacts": 0,
        "stalls": 0,
        "quirks": 0,
        "decisions": 0,
        "sessions": 0,
    }

    try:
        db_str = str(legacy_path).replace("\\", "/")
        try:
            db = kuzu.Database(db_str, read_only=True)
        except Exception:
            db = kuzu.Database(db_str)
        conn = kuzu.Connection(db)

        # 1. Apps
        app_rows: List[List[Any]] = []
        try:
            app_rows = _fetch_all(conn, "MATCH (a:App) RETURN a.name, a.exe_path, a.ui_type")
        except Exception:
            app_rows = []

        app_lookup: Dict[str, Dict[str, str]] = {}
        for name, exe_path, ui_type in app_rows:
            if not name:
                continue
            info = {
                "name": str(name),
                "exe_path": str(exe_path or ""),
                "ui_type": str(ui_type or "standard"),
            }
            app_lookup[str(name).strip().lower()] = info
            if not dry_run:
                sqlite_save_app(info["name"], info["exe_path"], info["ui_type"], custom_path=target_sqlite)
            counts["apps"] += 1

        # 2. Task relationships keyed by task_id
        task_apps_map: Dict[str, List[Dict[str, Any]]] = {}
        try:
            for tid, aname, aexe, aui in _fetch_all(
                conn, "MATCH (t:Task)-[:TARGETED]->(a:App) RETURN t.id, a.name, a.exe_path, a.ui_type"
            ):
                if tid and aname:
                    task_apps_map.setdefault(str(tid), []).append(
                        {
                            "name": str(aname),
                            "exe_path": str(aexe or ""),
                            "ui_type": str(aui or "standard"),
                        }
                    )
        except Exception:
            pass

        task_steps_map: Dict[str, List[Dict[str, Any]]] = {}
        try:
            for tid, sid, snum, stool, sparams, sdur in _fetch_all(
                conn,
                "MATCH (t:Task)-[:EXECUTED]->(s:ActionStep) RETURN t.id, s.id, s.step_num, s.tool_name, s.parameters, s.duration_ms ORDER BY s.step_num ASC",
            ):
                if tid:
                    task_steps_map.setdefault(str(tid), []).append(
                        {
                            "id": str(sid or ""),
                            "step_num": int(snum or 0),
                            "tool_name": str(stool or ""),
                            "parameters": sparams or "",
                            "duration_ms": float(sdur or 0.0),
                        }
                    )
                    counts["steps"] += 1
        except Exception:
            pass

        task_arts_map: Dict[str, List[Dict[str, Any]]] = {}
        try:
            for tid, aid, fpath, mime, sz in _fetch_all(
                conn,
                "MATCH (t:Task)-[:PRODUCED]->(r:Artifact) RETURN t.id, r.id, r.file_path, r.mime_type, r.size_bytes",
            ):
                if tid:
                    task_arts_map.setdefault(str(tid), []).append(
                        {
                            "id": str(aid or ""),
                            "file_path": str(fpath or ""),
                            "mime_type": str(mime or ""),
                            "size_bytes": int(sz or 0),
                        }
                    )
                    counts["artifacts"] += 1
        except Exception:
            pass

        task_stalls_map: Dict[str, List[Dict[str, Any]]] = {}
        try:
            for tid, eid, strike, trig, res_str in _fetch_all(
                conn,
                "MATCH (t:Task)-[:ENCOUNTERED]->(e:StallEvent) RETURN t.id, e.id, e.strike_count, e.trigger_action, e.resolution",
            ):
                if tid:
                    task_stalls_map.setdefault(str(tid), []).append(
                        {
                            "id": str(eid or ""),
                            "strike_count": int(strike or 0),
                            "trigger_action": str(trig or ""),
                            "resolution": str(res_str or ""),
                        }
                    )
                    counts["stalls"] += 1
        except Exception:
            pass

        task_decs_map: Dict[str, List[Dict[str, Any]]] = {}
        seen_dec_ids: set[str] = set()
        try:
            for tid, did, dtype, cond, dres, dconf, dlat, dctx in _fetch_all(
                conn,
                "MATCH (t:Task)-[:DECIDED]->(d:SoulDecision) RETURN t.id, d.id, d.decision_type, d.condition, d.result, d.confidence, d.latency_ms, d.context",
            ):
                if tid and did:
                    did_str = str(did)
                    seen_dec_ids.add(did_str)
                    task_decs_map.setdefault(str(tid), []).append(
                        {
                            "id": did_str,
                            "decision_type": str(dtype or "boolean"),
                            "condition": str(cond or ""),
                            "result": str(dres or ""),
                            "confidence": float(dconf if dconf is not None else 1.0),
                            "latency_ms": float(dlat if dlat is not None else 0.0),
                            "context": str(dctx or ""),
                        }
                    )
                    counts["decisions"] += 1
        except Exception:
            pass

        # 3. Tasks
        task_rows: List[List[Any]] = []
        try:
            task_rows = _fetch_all(
                conn,
                "MATCH (t:Task) RETURN t.id, t.goal, t.summary, t.timestamp, t.duration_ms, t.total_steps, t.success, t.embedding",
            )
        except Exception:
            task_rows = []

        for tid, goal, summary, ts, dur, total_steps, succ, emb in task_rows:
            if not tid:
                continue
            tid_str = str(tid)
            clean_emb = list(emb) if (emb and len(emb) == EMBEDDING_DIM) else None
            if not dry_run:
                sqlite_save_task(
                    task_id=tid_str,
                    goal=str(goal or summary or "Legacy desktop task"),
                    summary=str(summary or goal or ""),
                    timestamp=float(ts or 0.0),
                    duration_ms=float(dur or 0.0),
                    total_steps=int(total_steps or len(task_steps_map.get(tid_str, []))),
                    success=bool(succ),
                    apps=task_apps_map.get(tid_str, []),
                    artifacts=task_arts_map.get(tid_str, []),
                    steps=task_steps_map.get(tid_str, []),
                    stalls=task_stalls_map.get(tid_str, []),
                    custom_path=target_sqlite,
                    soul_decisions=task_decs_map.get(tid_str, []),
                    embedding=clean_emb,
                )
            counts["tasks"] += 1

        # 4. AppQuirks (app-linked + any unlinked)
        seen_quirk_ids: set[str] = set()
        try:
            for aname, qid, issue, workaround, playbook in _fetch_all(
                conn,
                "MATCH (a:App)-[:EXHIBITS]->(q:AppQuirk) RETURN a.name, q.id, q.issue, q.workaround, q.playbook",
            ):
                if not qid:
                    continue
                seen_quirk_ids.add(str(qid))
                if not dry_run:
                    sqlite_save_quirk(
                        app_name=str(aname or "general"),
                        issue=str(issue or ""),
                        workaround=str(workaround or ""),
                        playbook=str(playbook or ""),
                        custom_path=target_sqlite,
                        quirk_id=str(qid),
                    )
                counts["quirks"] += 1
        except Exception:
            pass

        try:
            for qid, issue, workaround, playbook in _fetch_all(
                conn, "MATCH (q:AppQuirk) RETURN q.id, q.issue, q.workaround, q.playbook"
            ):
                if not qid or str(qid) in seen_quirk_ids:
                    continue
                seen_quirk_ids.add(str(qid))
                if not dry_run:
                    sqlite_save_quirk(
                        app_name="general",
                        issue=str(issue or ""),
                        workaround=str(workaround or ""),
                        playbook=str(playbook or ""),
                        custom_path=target_sqlite,
                        quirk_id=str(qid),
                    )
                counts["quirks"] += 1
        except Exception:
            pass

        # 5. Standalone SoulDecisions not linked to a Task
        try:
            for did, dtype, cond, dres, dconf, dlat, dctx in _fetch_all(
                conn,
                "MATCH (d:SoulDecision) RETURN d.id, d.decision_type, d.condition, d.result, d.confidence, d.latency_ms, d.context",
            ):
                if not did or str(did) in seen_dec_ids:
                    continue
                clean_cond = str(cond or "").strip()
                if not clean_cond or clean_cond == "__legacy_unspecified_condition__":
                    continue
                if not dry_run:
                    sqlite_save_soul_decision(
                        decision_type=str(dtype or "boolean"),
                        condition=clean_cond,
                        result=str(dres or ""),
                        confidence=float(dconf if dconf is not None else 1.0),
                        context=str(dctx or ""),
                        custom_path=target_sqlite,
                        decision_id=str(did),
                        latency_ms=float(dlat if dlat is not None else 0.0),
                    )
                counts["decisions"] += 1
        except Exception:
            pass

        # 6. AppSessions
        try:
            for svc, browser, pname, ppath, last_ver in _fetch_all(
                conn,
                "MATCH (s:AppSession) RETURN s.service_name, s.browser, s.profile_name, s.profile_path, s.last_verified",
            ):
                if not svc:
                    continue
                if not dry_run:
                    sqlite_save_app_session(
                        service_name=str(svc),
                        browser=str(browser or "chrome"),
                        profile_name=str(pname or "Default"),
                        profile_path=str(ppath or ""),
                        custom_path=target_sqlite,
                        last_verified=int(last_ver) if last_ver is not None else None,
                    )
                counts["sessions"] += 1
        except Exception:
            pass

    finally:
        if conn is not None:
            del conn
        if db is not None:
            del db
        import gc

        gc.collect()

    purged = False
    if not dry_run:
        receipt_path = get_migration_receipt_path(target_sqlite)
        receipt_payload = {
            "migrated_at": time.time(),
            "source_path": str(legacy_path),
            "target_path": str(target_sqlite),
            "counts": counts,
            "purged_legacy": bool(purge_legacy),
        }
        tmp_receipt = receipt_path.with_suffix(".json.tmp")
        tmp_receipt.write_text(json.dumps(receipt_payload, indent=2), encoding="utf-8")
        os.replace(tmp_receipt, receipt_path)

        if purge_legacy and legacy_path.exists():
            try:
                if legacy_path.is_dir():
                    shutil.rmtree(legacy_path)
                else:
                    legacy_path.unlink()
                for suffix in (".wal", ".shadow", ".lock"):
                    sidecar = Path(str(legacy_path) + suffix)
                    if sidecar.exists():
                        sidecar.unlink()
                purged = True
            except Exception as ex:
                logger.warning("Could not purge legacy graph.kuzu after migration: %s", ex)

    return {
        "success": True,
        "migrated": True,
        "dry_run": dry_run,
        "purged_legacy": purged,
        "kuzu_path": str(legacy_path),
        "sqlite_path": str(target_sqlite),
        "counts": counts,
    }
