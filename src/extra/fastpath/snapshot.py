"""
Project Extra — Instant Pre-Run Workspace Snapshot & 1-Click Rollback Engine (P1.4).

Creates isolated, cap-bounded pre-mutation copies (`shutil.copy2`) inside
`~/.extra/snapshots/<snapshot_id>` so even in-place file truncation/edits in the
workspace never corrupt snapshot backups, and restores atomically via temp+replace.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import shutil
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from extra.fastpath.fs import _is_contained_in, _is_safe_path, _is_safe_workspace_root

_SKIP_DIRS = frozenset({".git", "node_modules", "__pycache__", ".venv", "venv"})
_SAFE_SNAPSHOT_ID_RE = re.compile(r"^[A-Za-z0-9_.-]{1,96}$")


def get_snapshots_dir(snapshots_dir: Optional[Path] = None) -> Path:
    if snapshots_dir is not None:
        base = Path(snapshots_dir)
    else:
        env_dir = os.environ.get("EXTRA_SNAPSHOTS_DIR")
        base = Path(env_dir) if env_dir else (Path.home() / ".extra" / "snapshots")
    base.mkdir(parents=True, exist_ok=True)
    return base


def _sha256_file(path: Path, chunk_size: int = 65536) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(chunk_size)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def _is_hidden_rel(rel: Path) -> bool:
    return any(part.startswith(".") for part in rel.parts)


def create_workspace_snapshot(
    target_dir: Path,
    task_id: str = "",
    label: str = "",
    max_total_bytes: int = 100 * 1024 * 1024,
    max_files: int = 2000,
    snapshots_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    """
    Captures an immutable pre-mutation snapshot of `target_dir` into `~/.extra/snapshots/<id>`.
    """
    t0 = time.perf_counter()
    try:
        resolved_base = Path(target_dir).resolve()
    except Exception as exc:
        return {"success": False, "error": f"Invalid target directory: {exc}"}

    if not _is_safe_workspace_root(resolved_base) or not _is_safe_path(resolved_base):
        return {
            "success": False,
            "error": f"Refusing snapshot outside safe workspace boundaries: {resolved_base}",
        }

    resolved_base.mkdir(parents=True, exist_ok=True)
    snap_root = get_snapshots_dir(snapshots_dir)
    snapshot_id = f"snap_{time.strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:8]}"
    snap_dir = snap_root / snapshot_id
    files_root = snap_dir / "files"
    files_root.mkdir(parents=True, exist_ok=True)

    files_meta: List[Dict[str, Any]] = []
    dirs_before: List[str] = []
    total_bytes = 0
    copies = 0
    truncated = False

    for dirpath, dirnames, filenames in os.walk(resolved_base, followlinks=False):
        dirnames[:] = sorted(d for d in dirnames if d not in _SKIP_DIRS and not d.startswith("."))
        cur_path = Path(dirpath)
        if cur_path != resolved_base:
            try:
                rel_d = cur_path.relative_to(resolved_base)
                if not _is_hidden_rel(rel_d):
                    dirs_before.append(rel_d.as_posix())
            except Exception:
                pass

        for fname in sorted(filenames):
            if fname.startswith("."):
                continue
            src = cur_path / fname
            if src.is_symlink():
                continue
            try:
                st = src.stat()
                fsize = int(st.st_size)
            except OSError:
                continue

            if len(files_meta) >= max_files or (total_bytes + fsize) > max_total_bytes:
                truncated = True
                break

            rel_path = src.relative_to(resolved_base)
            if _is_hidden_rel(rel_path):
                continue

            dst = files_root / rel_path
            dst.parent.mkdir(parents=True, exist_ok=True)
            # Isolated copy ensures in-place workspace edits (O_TRUNC) never mutate backup bytes
            shutil.copy2(src, dst)
            copies += 1

            files_meta.append(
                {
                    "rel_path": rel_path.as_posix(),
                    "size": fsize,
                    "sha256": _sha256_file(src),
                }
            )
            total_bytes += fsize
        if truncated:
            break

    link_mode = "copy" if copies > 0 else "empty"

    manifest: Dict[str, Any] = {
        "version": "1.0",
        "snapshot_id": snapshot_id,
        "task_id": task_id or "",
        "label": label or "",
        "base_dir": str(resolved_base),
        "created_at": datetime.now(timezone.utc).isoformat(),
        "created_epoch": time.time(),
        "link_mode": link_mode,
        "file_count": len(files_meta),
        "total_bytes": total_bytes,
        "truncated": truncated,
        "dirs": sorted(set(dirs_before)),
        "files": files_meta,
        "restored_at": None,
    }
    manifest_path = snap_dir / "manifest.json"
    manifest_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")

    try:
        prune_old_snapshots(keep_count=50, snapshots_dir=snap_root)
    except Exception:
        pass

    return {
        "success": True,
        "snapshot_id": snapshot_id,
        "base_dir": str(resolved_base),
        "link_mode": link_mode,
        "file_count": len(files_meta),
        "total_bytes": total_bytes,
        "truncated": truncated,
        "manifest_path": str(manifest_path),
        "duration_ms": round((time.perf_counter() - t0) * 1000.0, 2),
    }


def list_snapshots(limit: int = 25, snapshots_dir: Optional[Path] = None) -> List[Dict[str, Any]]:
    """Lists recent workspace snapshots ordered newest-first."""
    snap_root = get_snapshots_dir(snapshots_dir)
    items: List[Dict[str, Any]] = []
    for entry in snap_root.iterdir():
        if not entry.is_dir():
            continue
        manifest_path = entry / "manifest.json"
        if not manifest_path.is_file():
            continue
        try:
            data = json.loads(manifest_path.read_text(encoding="utf-8"))
            items.append(
                {
                    "snapshot_id": data.get("snapshot_id") or entry.name,
                    "task_id": data.get("task_id", ""),
                    "label": data.get("label", ""),
                    "base_dir": data.get("base_dir", ""),
                    "created_at": data.get("created_at", ""),
                    "created_epoch": float(data.get("created_epoch") or 0.0),
                    "link_mode": data.get("link_mode", "copy"),
                    "file_count": int(data.get("file_count", 0)),
                    "total_bytes": int(data.get("total_bytes", 0)),
                    "restored_at": data.get("restored_at"),
                }
            )
        except Exception:
            continue

    items.sort(key=lambda x: x.get("created_epoch", 0.0), reverse=True)
    return items[: max(1, limit)]


def prune_old_snapshots(keep_count: int = 50, snapshots_dir: Optional[Path] = None) -> int:
    """Removes oldest snapshots beyond `keep_count` to keep snapshot storage bounded."""
    if keep_count < 1:
        return 0
    snap_root = get_snapshots_dir(snapshots_dir)
    all_snaps = list_snapshots(limit=5000, snapshots_dir=snap_root)
    if len(all_snaps) <= keep_count:
        return 0
    removed = 0
    for old in all_snaps[keep_count:]:
        sid = str(old.get("snapshot_id") or "")
        if not sid or not _SAFE_SNAPSHOT_ID_RE.fullmatch(sid):
            continue
        target = (snap_root / sid).resolve()
        if _is_contained_in(target, snap_root) and target.is_dir():
            shutil.rmtree(target, ignore_errors=True)
            removed += 1
    return removed


def rollback_snapshot(snapshot_id: str, snapshots_dir: Optional[Path] = None) -> Dict[str, Any]:
    """
    Restores `base_dir` to the exact captured file state in `snapshot_id`, removing files
    created after the snapshot while leaving hidden dotfiles and external paths untouched.
    """
    t0 = time.perf_counter()
    clean_id = str(snapshot_id or "").strip()
    if not _SAFE_SNAPSHOT_ID_RE.fullmatch(clean_id):
        return {"success": False, "error": f"Invalid snapshot_id: '{snapshot_id}'"}

    snap_root = get_snapshots_dir(snapshots_dir)
    snap_root_real = os.path.realpath(snap_root)
    snap_dir: Optional[Path] = None
    try:
        with os.scandir(snap_root_real) as entries:
            for entry in entries:
                if entry.name == clean_id and entry.is_dir(follow_symlinks=False):
                    cand_real = os.path.realpath(entry.path)
                    if cand_real.startswith(snap_root_real + os.sep):
                        snap_dir = Path(cand_real)
                    break
    except OSError:
        snap_dir = None
    if snap_dir is None or not snap_dir.is_dir():
        return {"success": False, "error": f"Snapshot '{clean_id}' not found"}

    resolved_id = snap_dir.name
    manifest_path = snap_dir / "manifest.json"
    if not manifest_path.is_file():
        return {"success": False, "error": f"Snapshot '{clean_id}' manifest missing"}

    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except Exception as exc:
        return {"success": False, "error": f"Corrupt snapshot manifest: {exc}"}

    base_str = str(manifest.get("base_dir") or "").strip()
    if not base_str:
        return {"success": False, "error": "Snapshot manifest missing base_dir"}

    base_dir = Path(base_str).resolve()
    if not _is_safe_workspace_root(base_dir) or not _is_safe_path(base_dir):
        return {"success": False, "error": f"Refusing rollback outside safe workspace: {base_dir}"}

    base_dir_real = os.path.realpath(base_dir)
    base_dir = Path(base_dir_real)
    base_dir.mkdir(parents=True, exist_ok=True)
    files_root_real = os.path.realpath(snap_dir / "files")

    expected_files: Dict[str, Dict[str, Any]] = {}
    for item in manifest.get("files") or []:
        if isinstance(item, dict) and item.get("rel_path"):
            expected_files[str(item["rel_path"])] = item
    expected_dirs = {str(d) for d in (manifest.get("dirs") or [])}

    restored_count = 0
    removed_count = 0
    skipped_count = 0

    truncated_snap = bool(manifest.get("truncated"))

    # 1. Remove files added after snapshot (excluding hidden dotfiles and skipped subtrees).
    # If the snapshot was truncated by max_files/max_total_bytes, preserve uncaptured pre-existing files.
    if not truncated_snap:
        for dirpath, dirnames, filenames in os.walk(base_dir, followlinks=False):
            dirnames[:] = [d for d in dirnames if d not in _SKIP_DIRS and not d.startswith(".")]
            cur_path = Path(dirpath)
            for fname in filenames:
                if fname.startswith("."):
                    continue
                target_file = cur_path / fname
                if target_file.is_symlink():
                    continue
                try:
                    rel_posix = target_file.relative_to(base_dir).as_posix()
                except Exception:
                    continue
                if rel_posix not in expected_files and _is_contained_in(target_file, base_dir):
                    try:
                        target_file.unlink()
                        removed_count += 1
                    except OSError:
                        skipped_count += 1

    # 2. Restore original files via temp-file + os.replace (safely breaks any hardlink!)
    for rel_posix, meta in expected_files.items():
        backup_real = os.path.realpath(os.path.join(files_root_real, rel_posix))
        dest_real = os.path.realpath(os.path.join(base_dir_real, rel_posix))
        if (
            not backup_real.startswith(files_root_real + os.sep)
            or not dest_real.startswith(base_dir_real + os.sep)
            or not os.path.isfile(backup_real)
        ):
            skipped_count += 1
            continue
        backup_file = Path(backup_real)
        dest_file = Path(dest_real)

        # Ensure parent dirs exist
        dest_file.parent.mkdir(parents=True, exist_ok=True)

        # Skip redundant write if content already identical
        expected_sha = str(meta.get("sha256") or "")
        if dest_file.is_file() and expected_sha and _sha256_file(dest_file) == expected_sha:
            continue

        tmp_dest = dest_file.with_name(f".restore.{dest_file.name}.{secrets.token_hex(4)}.tmp")
        try:
            shutil.copy2(backup_file, tmp_dest)
            os.replace(tmp_dest, dest_file)
            restored_count += 1
        except OSError:
            if tmp_dest.exists():
                tmp_dest.unlink(missing_ok=True)
            skipped_count += 1

    # 3. Clean up empty post-snapshot subdirectories cleanly (deepest-first)
    for dirpath, _dirnames, _filenames in os.walk(base_dir, topdown=False, followlinks=False):
        cur_path = Path(dirpath)
        if cur_path == base_dir:
            continue
        if any(part in _SKIP_DIRS or part.startswith(".") for part in cur_path.relative_to(base_dir).parts):
            continue
        rel_dir = cur_path.relative_to(base_dir).as_posix()
        if rel_dir not in expected_dirs:
            try:
                if not any(cur_path.iterdir()):
                    cur_path.rmdir()
            except OSError:
                pass

    manifest["restored_at"] = datetime.now(timezone.utc).isoformat()
    try:
        manifest_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    except OSError:
        pass

    return {
        "success": True,
        "snapshot_id": resolved_id,
        "base_dir": str(base_dir),
        "restored_count": restored_count,
        "removed_count": removed_count,
        "skipped_count": skipped_count,
        "duration_ms": round((time.perf_counter() - t0) * 1000.0, 2),
    }
