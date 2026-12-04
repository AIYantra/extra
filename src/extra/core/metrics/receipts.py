"""
Tamper-evident execution receipt engine for Extra tasks.

Captures lightweight before/after workstation & workspace baselines on
`extra_task_start` and persists append-only SHA-256 hash-chained receipts in
`~/.extra/metrics/execution_receipts.jsonl` on `extra_task_complete`.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from threading import Lock
from typing import Any, Dict, Iterator, List, Optional

from extra.core.metrics.config import get_metrics_dir
from extra.core.metrics.sanitizer import ZeroPiiSanitizer

_BASELINE_LOCK = Lock()
_CHAIN_LOCK = Lock()
_ACTIVE_BASELINE: Optional[Dict[str, Any]] = None

_SKIP_DIR_NAMES = frozenset({".git", "__pycache__", "node_modules", ".venv", "venv"})
RECEIPTS_FILENAME = "execution_receipts.jsonl"


def get_default_workspace_dir() -> Path:
    """Returns the safe workspace directory monitored for file-diff receipts."""
    env_dir = os.environ.get("EXTRA_WORKSPACE_DIR")
    if env_dir:
        return Path(env_dir)
    return Path.home() / ".extra" / "workspace"


def get_receipts_path(receipts_path: Optional[Path] = None) -> Path:
    """Returns the append-only JSONL execution receipts path."""
    if receipts_path is not None:
        path = Path(receipts_path)
        path.parent.mkdir(parents=True, exist_ok=True)
        return path
    return get_metrics_dir() / RECEIPTS_FILENAME


def _sha256_file(file_path: Path, chunk_size: int = 65536) -> str:
    h = hashlib.sha256()
    with file_path.open("rb") as f:
        while True:
            chunk = f.read(chunk_size)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def capture_workspace_inventory(
    workspace_dir: Optional[Path] = None,
    max_files: int = 2000,
    max_hash_bytes: int = 20 * 1024 * 1024,
) -> Dict[str, Dict[str, Any]]:
    """
    Walks `workspace_dir` and returns `{rel_posix_path: {"size": int, "sha256": str}}`.

    Pure stdlib and bounded by `max_files` / `max_hash_bytes` so empty or small
    workspaces complete in a few milliseconds.
    """
    root = Path(workspace_dir) if workspace_dir is not None else get_default_workspace_dir()
    if not root.is_dir():
        return {}

    inventory: Dict[str, Dict[str, Any]] = {}
    count = 0
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        dirnames[:] = sorted(d for d in dirnames if d not in _SKIP_DIR_NAMES)
        for fname in sorted(filenames):
            if count >= max_files:
                return inventory
            fpath = Path(dirpath) / fname
            if fpath.is_symlink():
                continue
            try:
                st = fpath.stat()
                size = int(st.st_size)
                if size <= max_hash_bytes:
                    digest = _sha256_file(fpath)
                else:
                    digest = f"size:{size}:skipped_large"
                rel = fpath.relative_to(root).as_posix()
                inventory[rel] = {"size": size, "sha256": digest}
                count += 1
            except OSError:
                continue
    return inventory


def diff_workspace_inventories(
    before: Dict[str, Dict[str, Any]],
    after: Dict[str, Dict[str, Any]],
) -> Dict[str, Any]:
    """Computes created, modified, and deleted file records from two inventories."""
    before_keys = set(before.keys())
    after_keys = set(after.keys())

    created = [
        {"path": p, "size": after[p]["size"], "sha256": after[p]["sha256"]}
        for p in sorted(after_keys - before_keys)
    ]
    deleted = [
        {"path": p, "size": before[p]["size"], "sha256": before[p]["sha256"]}
        for p in sorted(before_keys - after_keys)
    ]
    modified = []
    for p in sorted(before_keys & after_keys):
        b = before[p]
        a = after[p]
        if b.get("sha256") != a.get("sha256") or b.get("size") != a.get("size"):
            modified.append(
                {
                    "path": p,
                    "before_size": b.get("size", 0),
                    "after_size": a.get("size", 0),
                    "before_sha256": b.get("sha256", ""),
                    "after_sha256": a.get("sha256", ""),
                }
            )

    return {
        "files_created": created,
        "files_modified": modified,
        "files_deleted": deleted,
        "files_changed_count": len(created) + len(modified) + len(deleted),
    }


def _canonical_json(payload: Dict[str, Any]) -> str:
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def _compute_receipt_hash(receipt_body: Dict[str, Any]) -> str:
    return hashlib.sha256(_canonical_json(receipt_body).encode("utf-8")).hexdigest()


@contextlib.contextmanager
def _interprocess_receipt_lock(receipts_file: Path) -> Iterator[None]:
    """Serializes receipt read/append across processes as well as threads."""
    lock_path = receipts_file.with_name(f".{receipts_file.name}.lock")
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with _CHAIN_LOCK:
        with lock_path.open("a+b") as lock_fh:
            if os.name == "nt":
                import msvcrt

                lock_fh.seek(0)
                msvcrt.locking(lock_fh.fileno(), msvcrt.LK_LOCK, 1)
                try:
                    yield
                finally:
                    try:
                        lock_fh.seek(0)
                        msvcrt.locking(lock_fh.fileno(), msvcrt.LK_UNLCK, 1)
                    except OSError:
                        pass
            else:
                import fcntl

                fcntl.flock(lock_fh.fileno(), fcntl.LOCK_EX)
                try:
                    yield
                finally:
                    try:
                        fcntl.flock(lock_fh.fileno(), fcntl.LOCK_UN)
                    except OSError:
                        pass


def _read_last_receipt_hash_locked(path: Path) -> str:
    if not path.is_file():
        return "GENESIS"
    last_hash = "GENESIS"
    with path.open("r", encoding="utf-8") as f:
        for line in f:
            stripped = line.strip()
            if not stripped:
                continue
            item = json.loads(stripped)
            if isinstance(item, dict) and item.get("receipt_hash"):
                last_hash = str(item["receipt_hash"])
    return last_hash


def _scrub_receipt_text(text: Optional[str]) -> str:
    """Scrubs secret tokens/OTPs/cards from receipt strings while keeping titles readable."""
    if not text:
        return ""
    return ZeroPiiSanitizer.sanitize_ui_text(str(text), redact_emails=False)


def start_task_receipt_baseline(
    task_name: str = "",
    task_objective: str = "",
    window_title: str = "",
    process_name: str = "",
    ui_element_count: Optional[int] = None,
    workspace_dir: Optional[Path] = None,
    snapshot_id: Optional[str] = None,
) -> Dict[str, Any]:
    """Captures and stores the active task's baseline snapshot before actions run."""
    resolved_workspace = Path(workspace_dir) if workspace_dir is not None else get_default_workspace_dir()
    inventory = capture_workspace_inventory(resolved_workspace)
    resolved_snapshot_id = snapshot_id or f"snap_{uuid.uuid4().hex[:12]}"
    started_at = datetime.now(timezone.utc).isoformat()

    baseline = {
        "snapshot_id": resolved_snapshot_id,
        "task_name": _scrub_receipt_text(task_name) or "Autonomous Task",
        "task_objective": _scrub_receipt_text(task_objective),
        "started_at": started_at,
        "started_monotonic": time.monotonic(),
        "before_window": _scrub_receipt_text(window_title),
        "before_process": process_name or "",
        "before_ui_element_count": ui_element_count,
        "workspace_dir": str(resolved_workspace),
        "workspace_inventory": inventory,
    }
    with _BASELINE_LOCK:
        global _ACTIVE_BASELINE
        _ACTIVE_BASELINE = baseline

    return {
        "snapshot_id": resolved_snapshot_id,
        "started_at": started_at,
        "before_window": baseline["before_window"],
        "before_process": baseline["before_process"],
        "baseline_files_tracked": len(inventory),
    }


def clear_task_receipt_baseline() -> None:
    """Clears any active receipt baseline (primarily for test isolation)."""
    with _BASELINE_LOCK:
        global _ACTIVE_BASELINE
        _ACTIVE_BASELINE = None


def finalize_execution_receipt(
    summary: str = "",
    success: bool = True,
    status: str = "completed",
    duration_sec: float = 0.0,
    after_window: str = "",
    after_process: str = "",
    after_ui_element_count: Optional[int] = None,
    actions_count: int = 1,
    tools_used: Optional[List[str]] = None,
    claims_audit: Optional[Dict[str, Any]] = None,
    final_screenshot: Optional[str] = None,
    workspace_dir: Optional[Path] = None,
    receipts_path: Optional[Path] = None,
    consume_baseline: bool = True,
    max_baseline_age_sec: Optional[float] = 3600.0,
) -> Dict[str, Any]:
    """
    Computes the before/after execution diff and appends a hash-chained receipt.
    """
    global _ACTIVE_BASELINE
    with _BASELINE_LOCK:
        baseline = dict(_ACTIVE_BASELINE) if _ACTIVE_BASELINE else None
        if consume_baseline:
            _ACTIVE_BASELINE = None

    if baseline is not None and max_baseline_age_sec is not None and max_baseline_age_sec >= 0:
        started_mono = baseline.get("started_monotonic")
        if (
            isinstance(started_mono, (int, float))
            and (time.monotonic() - started_mono) >= max_baseline_age_sec
        ):
            baseline = None

    clean_summary = _scrub_receipt_text(summary)
    clean_after_window = _scrub_receipt_text(after_window)

    completed_at = datetime.now(timezone.utc).isoformat()
    if baseline is None:
        resolved_workspace = Path(workspace_dir) if workspace_dir is not None else get_default_workspace_dir()
        before_inv = {}
        snapshot_id = f"snap_{uuid.uuid4().hex[:12]}"
        task_name = clean_summary or "Autonomous Task"
        started_at = completed_at
        before_window = clean_after_window
        before_process = after_process or ""
        before_ui_count: Optional[int] = None
    else:
        resolved_workspace = (
            Path(workspace_dir)
            if workspace_dir is not None
            else Path(baseline.get("workspace_dir") or get_default_workspace_dir())
        )
        before_inv = baseline.get("workspace_inventory") or {}
        snapshot_id = str(baseline.get("snapshot_id") or f"snap_{uuid.uuid4().hex[:12]}")
        task_name = str(baseline.get("task_name") or clean_summary or "Autonomous Task")
        started_at = str(baseline.get("started_at") or completed_at)
        before_window = str(baseline.get("before_window") or "")
        before_process = str(baseline.get("before_process") or "")
        before_ui_count = baseline.get("before_ui_element_count")

    after_inv = (
        capture_workspace_inventory(resolved_workspace)
        if baseline is not None or workspace_dir is not None
        else {}
    )
    file_diff = diff_workspace_inventories(before_inv, after_inv)

    ui_delta: Optional[int] = None
    if isinstance(before_ui_count, int) and isinstance(after_ui_element_count, int):
        ui_delta = after_ui_element_count - before_ui_count

    screenshot_sha256: Optional[str] = None
    if final_screenshot:
        try:
            sp = Path(final_screenshot)
            if sp.is_file():
                screenshot_sha256 = _sha256_file(sp)
        except OSError:
            screenshot_sha256 = None

    compact_claims: Optional[Dict[str, Any]] = None
    if isinstance(claims_audit, dict):
        compact_claims = {
            "passed": bool(claims_audit.get("passed", True)),
            "score": claims_audit.get("score"),
            "audit_hash": claims_audit.get("audit_hash"),
            "defects": list(claims_audit.get("defects") or [])[:5],
        }

    out_path = get_receipts_path(receipts_path)
    with _interprocess_receipt_lock(out_path):
        prev_hash = _read_last_receipt_hash_locked(out_path)
        body: Dict[str, Any] = {
            "version": "1.0",
            "snapshot_id": snapshot_id,
            "task_name": task_name,
            "summary": clean_summary,
            "started_at": started_at,
            "completed_at": completed_at,
            "duration_sec": round(max(0.0, float(duration_sec)), 3),
            "status": status,
            "success": bool(success),
            "before_window": before_window,
            "before_process": before_process,
            "after_window": clean_after_window,
            "after_process": after_process or "",
            "actions_count": max(0, int(actions_count)),
            "tools_used": list(tools_used or []),
            "ui_element_delta": ui_delta,
            "files_created": file_diff["files_created"],
            "files_modified": file_diff["files_modified"],
            "files_deleted": file_diff["files_deleted"],
            "files_changed_count": file_diff["files_changed_count"],
            "claims_audit": compact_claims,
            "final_screenshot_sha256": screenshot_sha256,
            "prev_receipt_hash": prev_hash,
        }
        receipt_hash = _compute_receipt_hash(body)
        record = dict(body)
        record["receipt_hash"] = receipt_hash

        with out_path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(record, ensure_ascii=False) + "\n")

    record["receipts_file"] = str(out_path)
    return record


def verify_receipt_chain(receipts_path: Optional[Path] = None) -> Dict[str, Any]:
    """Verifies every entry's SHA-256 hash and `prev_receipt_hash` linkage."""
    path = get_receipts_path(receipts_path)
    if not path.is_file():
        return {"valid": True, "count": 0, "head_hash": "GENESIS", "broken_index": None, "reason": None}

    expected_prev = "GENESIS"
    count = 0
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError as exc:
        return {"valid": False, "count": 0, "head_hash": "GENESIS", "broken_index": 0, "reason": str(exc)}

    for raw in lines:
        stripped = raw.strip()
        if not stripped:
            continue
        try:
            entry = json.loads(stripped)
        except json.JSONDecodeError:
            return {
                "valid": False,
                "count": count,
                "head_hash": expected_prev,
                "broken_index": count,
                "reason": "corrupt_json",
            }
        if not isinstance(entry, dict):
            return {
                "valid": False,
                "count": count,
                "head_hash": expected_prev,
                "broken_index": count,
                "reason": "invalid_entry_type",
            }

        if entry.get("prev_receipt_hash") != expected_prev:
            return {
                "valid": False,
                "count": count,
                "head_hash": expected_prev,
                "broken_index": count,
                "reason": "prev_hash_mismatch",
            }

        recorded_hash = entry.get("receipt_hash")
        body = {k: v for k, v in entry.items() if k not in ("receipt_hash", "receipts_file")}
        computed = _compute_receipt_hash(body)
        if recorded_hash != computed:
            return {
                "valid": False,
                "count": count,
                "head_hash": expected_prev,
                "broken_index": count,
                "reason": "content_hash_mismatch",
            }

        expected_prev = str(recorded_hash)
        count += 1

    return {
        "valid": True,
        "count": count,
        "head_hash": expected_prev,
        "broken_index": None,
        "reason": None,
    }


def list_execution_receipts(limit: int = 50, receipts_path: Optional[Path] = None) -> List[Dict[str, Any]]:
    """Returns up to `limit` most recent execution receipts, newest first."""
    path = get_receipts_path(receipts_path)
    if not path.is_file():
        return []
    entries: List[Dict[str, Any]] = []
    try:
        for line in path.read_text(encoding="utf-8").splitlines():
            stripped = line.strip()
            if not stripped:
                continue
            try:
                obj = json.loads(stripped)
                if isinstance(obj, dict):
                    entries.append(obj)
            except json.JSONDecodeError:
                continue
    except OSError:
        return []
    entries.reverse()
    return entries[: max(1, limit)]
