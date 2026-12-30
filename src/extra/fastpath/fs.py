"""
Project Extra — High-Speed Filesystem Fast-Path Engine
Executes atomic, zero-overhead batch file organization, creation, renaming, and cleanup.
Bypasses multi-turn shell/PowerShell spawning and respects Windows Defender CFA boundaries.
"""

from __future__ import annotations

import os
import shutil
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Union


def _is_safe_path(target: Union[str, Path]) -> bool:
    """
    Verifies that a target path does not cross into protected OS/system roots,
    bare drive roots, or critical system binaries.
    """
    try:
        resolved = Path(target).resolve()
    except Exception:
        return False

    # Block bare drive roots (e.g. C:\, D:\, /)
    if resolved == resolved.parent:
        return False

    # Check Windows protected system roots
    if os.name == "nt":
        windir = os.environ.get("SystemRoot", r"C:\Windows")
        progfiles = os.environ.get("ProgramFiles", r"C:\Program Files")
        progfiles_x86 = os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")
        for sroot_str in (windir, progfiles, progfiles_x86):
            if not sroot_str:
                continue
            try:
                sroot = Path(sroot_str).resolve()
                if resolved == sroot or sroot in resolved.parents:
                    return False
            except Exception:
                pass
    else:
        # Check POSIX protected system roots
        if resolved == Path("/"):
            return False

        # Safe user/temp locations always allowed even if symlinked under /var (e.g. macOS /var/folders)
        import tempfile

        safe_prefixes = [
            Path.home().resolve(),
            Path("/tmp").resolve(),
            Path(tempfile.gettempdir()).resolve(),
        ]
        if any(resolved == s or s in resolved.parents for s in safe_prefixes):
            return True

        posix_roots = [
            Path("/bin"),
            Path("/sbin"),
            Path("/usr"),
            Path("/etc"),
            Path("/lib"),
            Path("/lib64"),
            Path("/var"),
            Path("/sys"),
            Path("/proc"),
            Path("/dev"),
            Path("/boot"),
        ]
        for proot in posix_roots:
            try:
                r_proot = proot.resolve()
                if resolved == r_proot or r_proot in resolved.parents:
                    return False
            except Exception:
                pass

    return True


def _is_contained_in(target: Union[str, Path], base: Union[str, Path]) -> bool:
    """
    Verifies that target path strictly resolves within base directory
    and is not the base directory itself.
    Protects against path traversal (../), external absolute paths, and root deletion.
    """
    try:
        r_target = Path(target).resolve()
        r_base = Path(base).resolve()
        if r_target == r_base:
            return False
        try:
            return r_target.is_relative_to(r_base)
        except AttributeError:
            # Fallback for Python < 3.9
            return str(r_target).startswith(str(r_base) + os.sep)
    except Exception:
        return False


def _is_safe_workspace_root(p: Path) -> bool:
    """Ensures target directory is not a bare drive root or bare user home root."""
    try:
        r = p.resolve()
        if r == r.parent:
            return False
        # Disallow bare home directory directly (e.g. C:\Users\Username or /home/user)
        home = Path.home().resolve()
        if r == home:
            return False
        return _is_safe_path(r)
    except Exception:
        return False


def _resolve_safe_dir(dir_path: Optional[str]) -> Path:
    """Resolves and validates target directory against protected boundaries."""
    if not dir_path:
        base = Path(os.environ.get("EXTRA_WORKSPACE", Path.home() / ".extra" / "workspace")).resolve()
    else:
        expanded = os.path.expandvars(os.path.expanduser(dir_path))
        base = Path(expanded).resolve()

    if not _is_safe_workspace_root(base):
        raise PermissionError(
            f"Target directory '{base}' cannot be a protected system path, bare drive root, or bare user home directory."
        )

    base.mkdir(parents=True, exist_ok=True)
    return base


def count_delete_targets(target_dir: Path, deletes: Optional[List[str]]) -> int:
    """Counts total valid, sandbox-contained filesystem items covered by a delete list."""
    target_resolved = target_dir.resolve()
    delete_item_count = 0
    for d_entry in deletes or []:
        d_path = Path(d_entry) if Path(d_entry).is_absolute() else target_dir / d_entry
        if not _is_safe_path(d_path) or not _is_contained_in(d_path, target_resolved):
            # Protected system roots and outside paths are rejected per-item; never walk them.
            continue
        if d_path.is_dir() and not d_path.is_symlink():
            delete_item_count += 1
            for _, _, sub_files in os.walk(d_path, followlinks=False):
                delete_item_count += len(sub_files)
                if delete_item_count >= 1000:
                    break
        else:
            delete_item_count += 1
    return delete_item_count


def execute_fs_batch(
    operation: str,
    base_dir: Optional[str] = None,
    rules: Optional[Dict[str, List[str]]] = None,
    files: Optional[List[Dict[str, Any]]] = None,
    renames: Optional[List[Dict[str, str]]] = None,
    deletes: Optional[List[str]] = None,
    confirm: bool = False,
) -> Dict[str, Any]:
    """
    Executes atomic batch filesystem operations in a single sub-millisecond step.

    Operations:
      - 'organize': Moves files in base_dir into categorized subfolders based on extension mapping.
      - 'create_tree': Creates a batch of directories and files with optional text content.
      - 'batch_rename': Renames a list of files from old names to new names.
      - 'delete': Deletes a list of target files or empty directories.
    """
    t0 = time.perf_counter()
    op = operation.lower().strip()
    try:
        target_dir = _resolve_safe_dir(base_dir)
    except PermissionError as pe:
        return {
            "success": False,
            "operation": op,
            "error": str(pe),
            "duration_ms": (time.perf_counter() - t0) * 1000.0,
        }

    # Check firewall destructive bulk-delete gate BEFORE mutating or snapshotting
    if op in ("delete", "cleanup", "remove", "batch_delete"):
        try:
            from extra.core.security.firewall import check_destructive_delete_allowed

            delete_item_count = count_delete_targets(target_dir, deletes)

            del_decision = check_destructive_delete_allowed(delete_item_count, confirm=confirm)
            if not del_decision.allowed:
                return {
                    "success": False,
                    "status": "confirmation_required",
                    "operation": "delete",
                    "matched_rule": del_decision.matched_rule,
                    "error": del_decision.reason,
                    "duration_ms": round((time.perf_counter() - t0) * 1000.0, 2),
                }
        except Exception as fw_ex:
            return {
                "success": False,
                "status": "firewall_error",
                "operation": "delete",
                "error": f"Firewall delete check failed (fail-closed): {fw_ex}",
                "duration_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            }

    pre_snapshot_id: Optional[str] = None
    if op in (
        "organize",
        "categorize",
        "sort",
        "create_tree",
        "create_files",
        "write_tree",
        "batch_rename",
        "rename",
        "delete",
        "cleanup",
        "remove",
        "batch_delete",
    ):
        try:
            from extra.fastpath.snapshot import create_workspace_snapshot

            snap_res = create_workspace_snapshot(target_dir, label=f"fs_batch:{op}")
            if snap_res.get("success"):
                pre_snapshot_id = str(snap_res.get("snapshot_id") or "")
        except Exception:
            pre_snapshot_id = None

    if op in ("organize", "categorize", "sort"):
        # Default smart category mapping if none provided
        category_map = rules or {
            "Images": [".png", ".jpg", ".jpeg", ".gif", ".bmp", ".webp", ".svg", ".ico"],
            "PDFs": [".pdf"],
            "Documents": [".docx", ".doc", ".txt", ".rtf", ".odt", ".csv", ".xlsx", ".xls", ".pptx"],
            "Archives": [".zip", ".tar", ".gz", ".rar", ".7z"],
            "Code": [".py", ".js", ".ts", ".html", ".css", ".json", ".xml", ".sh", ".ps1"],
            "Other": ["*"],
        }

        moved: List[Dict[str, str]] = []
        # Pre-create category directories
        category_dirs = {}
        for cat in category_map.keys():
            cdir = target_dir / cat
            cdir.mkdir(parents=True, exist_ok=True)
            category_dirs[cat] = cdir

        # Scan top-level non-hidden files in target_dir
        for entry in list(target_dir.iterdir()):
            if not entry.is_file() or entry.name.startswith("."):
                continue
            ext = entry.suffix.lower()

            dest_cat = None
            for cat, ext_list in category_map.items():
                if cat == "Other":
                    continue
                norm_exts = [e.lower() if e.startswith(".") else f".{e.lower()}" for e in ext_list]
                if ext in norm_exts:
                    dest_cat = cat
                    break

            if not dest_cat and "Other" in category_map:
                dest_cat = "Other"

            if dest_cat and dest_cat in category_dirs:
                dest_dir = category_dirs[dest_cat]
                dest_path = dest_dir / entry.name
                # Avoid collision if destination exists
                if dest_path.exists():
                    stem = entry.stem
                    dest_path = dest_dir / f"{stem}_{int(time.time())}{ext}"
                try:
                    shutil.move(str(entry), str(dest_path))
                    moved.append({"filename": entry.name, "category": dest_cat, "dest": str(dest_path)})
                except Exception as ex:
                    moved.append({"filename": entry.name, "error": str(ex)})

        dur_ms = (time.perf_counter() - t0) * 1000.0
        return {
            "success": True,
            "operation": "organize",
            "base_dir": str(target_dir),
            "snapshot_id": pre_snapshot_id,
            "files_moved_count": len([m for m in moved if "error" not in m]),
            "moved_count": len([m for m in moved if "error" not in m]),
            "moved_files": moved,
            "duration_ms": round(dur_ms, 2),
        }

    elif op in ("create_tree", "create_files", "write_tree"):
        created = []
        target_resolved = target_dir.resolve()
        for item in files or []:
            rel_path = item.get("path") or item.get("name")
            if not rel_path:
                continue
            try:
                full_path = (target_dir / rel_path).resolve()
            except Exception as e:
                created.append({"path": str(rel_path), "success": False, "error": f"Invalid path: {e}"})
                continue

            # Path Traversal and Protected System Root Gating
            if not _is_contained_in(full_path, target_resolved) or not _is_safe_path(full_path):
                created.append(
                    {
                        "path": str(full_path),
                        "success": False,
                        "error": "Path traversal or protected system path blocked",
                    }
                )
                continue

            # Dotfile & Hidden File Protection
            try:
                rel_parts = full_path.relative_to(target_resolved).parts
                if any(part.startswith(".") for part in rel_parts):
                    created.append(
                        {
                            "path": str(rel_path),
                            "success": False,
                            "error": "Hidden files and dotfiles (.ssh, .bashrc, .git, etc.) are strictly forbidden in workspace.",
                        }
                    )
                    continue
            except Exception:
                pass

            is_dir = bool(item.get("is_dir", False))
            if is_dir:
                full_path.mkdir(parents=True, exist_ok=True)
                created.append({"path": str(full_path), "is_dir": True, "success": True})
            else:
                full_path.parent.mkdir(parents=True, exist_ok=True)
                content = item.get("content", "")
                full_path.write_text(content, encoding="utf-8")
                created.append(
                    {
                        "path": str(full_path),
                        "is_dir": False,
                        "size_bytes": len(content.encode("utf-8")),
                        "success": True,
                    }
                )

        dur_ms = (time.perf_counter() - t0) * 1000.0
        return {
            "success": True,
            "operation": "create_tree",
            "base_dir": str(target_dir),
            "snapshot_id": pre_snapshot_id,
            "created_count": len([c for c in created if c.get("success", True)]),
            "items": created,
            "duration_ms": round(dur_ms, 2),
        }

    elif op in ("batch_rename", "rename"):
        renamed = []
        target_resolved = target_dir.resolve()
        for r in renames or []:
            src_str = r.get("from") or r.get("old")
            dst_str = r.get("to") or r.get("new")
            if not src_str or not dst_str:
                continue
            src_path = Path(src_str) if Path(src_str).is_absolute() else target_dir / src_str
            dst_path = Path(dst_str) if Path(dst_str).is_absolute() else target_dir / dst_str

            if not _is_safe_path(src_path) or not _is_safe_path(dst_path):
                renamed.append(
                    {
                        "from": str(src_path),
                        "to": str(dst_path),
                        "success": False,
                        "error": "Protected system path blocked",
                    }
                )
                continue

            if not _is_contained_in(src_path, target_resolved) or not _is_contained_in(
                dst_path, target_resolved
            ):
                renamed.append(
                    {
                        "from": str(src_path),
                        "to": str(dst_path),
                        "success": False,
                        "error": "Path traversal or outside target directory blocked",
                    }
                )
                continue

            # Dotfile & Hidden File Protection
            try:
                dst_rel = dst_path.resolve().relative_to(target_resolved)
                if any(part.startswith(".") for part in dst_rel.parts):
                    renamed.append(
                        {
                            "from": str(src_path),
                            "to": str(dst_path),
                            "success": False,
                            "error": "Renaming to hidden files or dotfiles is strictly forbidden.",
                        }
                    )
                    continue
            except Exception:
                pass

            if src_path.exists():
                dst_path.parent.mkdir(parents=True, exist_ok=True)
                os.replace(str(src_path), str(dst_path))
                renamed.append({"from": str(src_path), "to": str(dst_path), "success": True})
            else:
                renamed.append(
                    {
                        "from": str(src_path),
                        "to": str(dst_path),
                        "success": False,
                        "error": "Source not found",
                    }
                )

        dur_ms = (time.perf_counter() - t0) * 1000.0
        return {
            "success": True,
            "operation": "batch_rename",
            "snapshot_id": pre_snapshot_id,
            "renamed_count": len([r for r in renamed if r.get("success")]),
            "items": renamed,
            "duration_ms": round(dur_ms, 2),
        }

    elif op in ("delete", "cleanup", "remove", "batch_delete"):
        deleted = []
        target_resolved = target_dir.resolve()
        for d in deletes or []:
            p = Path(d) if Path(d).is_absolute() else target_dir / d

            if not _is_safe_path(p):
                deleted.append({"path": str(p), "deleted": False, "error": "Protected system path blocked"})
                continue

            if not _is_contained_in(p, target_resolved):
                deleted.append(
                    {
                        "path": str(p),
                        "deleted": False,
                        "error": "Path traversal or outside target directory blocked",
                    }
                )
                continue

            if p.is_file():
                p.unlink(missing_ok=True)
                deleted.append({"path": str(p), "deleted": True})
            elif p.is_dir():
                shutil.rmtree(str(p), ignore_errors=True)
                if p.exists():
                    deleted.append(
                        {"path": str(p), "deleted": False, "error": "Directory could not be fully removed"}
                    )
                else:
                    deleted.append({"path": str(p), "deleted": True})
            else:
                deleted.append({"path": str(p), "deleted": False, "error": "Not found"})

        dur_ms = (time.perf_counter() - t0) * 1000.0
        failed = [d for d in deleted if not d.get("deleted")]
        out = {
            "success": not failed,
            "operation": "delete",
            "snapshot_id": pre_snapshot_id,
            "deleted_count": len(deleted) - len(failed),
            "items": deleted,
            "duration_ms": round(dur_ms, 2),
        }
        if failed:
            out["failed_count"] = len(failed)
            out["blocked"] = any("blocked" in str(d.get("error", "")) for d in failed)
        return out

    else:
        return {
            "success": False,
            "error": f"Unknown operation: '{operation}'. Supported: 'organize', 'create_tree', 'batch_rename', 'delete'.",
        }
