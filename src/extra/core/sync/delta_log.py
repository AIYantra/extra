"""
Local-First JSONL Delta Log & Deterministic LWW Merge Engine for Extra Cloud Brain Sync.
All deltas are Zero-PII scrubbed before landing in ~/.extra/sync/events/.
"""

from __future__ import annotations

import datetime
import hashlib
import json
import logging
import os
import re
import shutil
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

from extra.core.evolution.os_tags import (
    get_current_os_family,
    normalize_os_family,
    parse_skill_frontmatter_text,
    upsert_skill_frontmatter,
)
from extra.core.memory.sqlite_store import (
    get_default_sqlite_path,
    sqlite_save_quirk,
    sqlite_save_soul_decision,
    sqlite_save_task,
)
from extra.core.metrics.config import get_anonymous_machine_id
from extra.core.metrics.sanitizer import ZeroPiiSanitizer

logger = logging.getLogger("extra.sync.delta_log")

VALID_EVENT_TYPES = frozenset(
    {
        "skill.upsert",
        "skill.delete",
        "quirk.upsert",
        "soul_decision.upsert",
        "task.summary",
    }
)

_SENSITIVE_DROP_KEYS = frozenset(
    {
        "screenshot",
        "screenshot_base64",
        "image_base64",
        "raw_frame",
        "passphrase",
        "auth_token",
        "relay_token",
    }
)

_PATH_LIKE_KEYS = frozenset({"file_path", "exe_path", "profile_path", "path"})
_SAFE_SKILL_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,79}$")
_DELTA_LOCK = threading.Lock()


def get_default_sync_dir() -> Path:
    """Returns ~/.extra/sync and guarantees base subdirectories exist."""
    base = Path.home() / ".extra" / "sync"
    (base / "events").mkdir(parents=True, exist_ok=True)
    return base


def _get_device_id(sync_dir: Optional[Path] = None) -> str:
    """Returns a short, stable, filesystem-safe device identifier."""
    cursor_path = (sync_dir or get_default_sync_dir()) / "cursor.json"
    if cursor_path.exists():
        try:
            data = json.loads(cursor_path.read_text(encoding="utf-8"))
            if data.get("device_id"):
                return str(data["device_id"])[:32]
        except Exception:
            pass
    raw_id = get_anonymous_machine_id()
    clean = re.sub(r"[^a-zA-Z0-9_-]", "", raw_id)[:16] or uuid.uuid4().hex[:16]
    return f"dev_{clean}"


def sanitize_delta_payload(obj: Any, parent_key: str = "") -> Any:
    """
    Recursively scrubs personal paths, emails, IPs, OTPs, PEM blocks, and secrets
    from delta payloads before writing to ~/.extra/sync/.
    """
    if obj is None or isinstance(obj, (bool, int, float)):
        return obj
    if isinstance(obj, str):
        if parent_key in _PATH_LIKE_KEYS:
            val = ZeroPiiSanitizer.sanitize_path(obj)
        else:
            val = ZeroPiiSanitizer.sanitize_ui_text(obj, redact_emails=True)
        return ZeroPiiSanitizer.sanitize_text(val)
    if isinstance(obj, list):
        return [sanitize_delta_payload(item, parent_key=parent_key) for item in obj[:100]]
    if isinstance(obj, dict):
        cleaned: Dict[str, Any] = {}
        for k, v in obj.items():
            key_str = str(k)
            if key_str.lower() in _SENSITIVE_DROP_KEYS:
                continue
            cleaned[key_str] = sanitize_delta_payload(v, parent_key=key_str.lower())
        return cleaned
    return ZeroPiiSanitizer.sanitize_text(str(obj))


def _load_cursor(sync_dir: Path) -> Dict[str, Any]:
    cursor_path = sync_dir / "cursor.json"
    if cursor_path.exists():
        try:
            data = json.loads(cursor_path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                data.setdefault("device_id", _get_device_id(sync_dir))
                data.setdefault("next_seq", 1)
                data.setdefault("last_hlc_ms", 0)
                data.setdefault("last_pushed_seq", 0)
                data.setdefault("remote_watermarks", {})
                data.setdefault("applied_lww", {})
                data.setdefault("seen_event_ids", [])
                return data
        except Exception:
            pass
    return {
        "device_id": _get_device_id(sync_dir),
        "next_seq": 1,
        "last_hlc_ms": 0,
        "last_pushed_seq": 0,
        "remote_watermarks": {},
        "applied_lww": {},
        "seen_event_ids": [],
    }


def _save_cursor(sync_dir: Path, cursor: Dict[str, Any]) -> None:
    sync_dir.mkdir(parents=True, exist_ok=True)
    # Keep seen_event_ids bounded to prevent unbounded cursor file growth
    if len(cursor.get("seen_event_ids", [])) > 5000:
        cursor["seen_event_ids"] = cursor["seen_event_ids"][-4000:]
    cursor_path = sync_dir / "cursor.json"
    tmp_path = sync_dir / "cursor.json.tmp"
    tmp_path.write_text(json.dumps(cursor, indent=2), encoding="utf-8")
    os.replace(tmp_path, cursor_path)


def _lww_entity_key(event_type: str, entity_key: str) -> str:
    """Canonical LWW timeline key shared by local emitters and remote delta replay."""
    if event_type in ("skill.upsert", "skill.delete"):
        return f"skill:{entity_key}"
    return f"{event_type}:{entity_key}"


def _canonical_sha256(payload: Dict[str, Any]) -> str:
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def append_delta_event(
    event_type: str,
    entity_key: str,
    payload: Dict[str, Any],
    os_family: Optional[str] = None,
    sync_dir: Optional[Path] = None,
    device_id: Optional[str] = None,
    hlc_ms: Optional[int] = None,
) -> Dict[str, Any]:
    """
    Sanitizes and appends one delta record into ~/.extra/sync/events/<device_id>/<YYYYMMDD>.jsonl.
    Returns the persisted event record.
    """
    if event_type not in VALID_EVENT_TYPES:
        raise ValueError(f"Unsupported sync delta event_type: {event_type}")
    clean_entity = str(entity_key or "").strip()
    if not clean_entity:
        raise ValueError("entity_key must be non-empty")

    base_dir = (sync_dir or get_default_sync_dir()).resolve()
    sanitized_payload = sanitize_delta_payload(payload)
    norm_os = normalize_os_family(os_family, default=get_current_os_family())

    with _DELTA_LOCK:
        cursor_existed = (base_dir / "cursor.json").exists()
        cursor = _load_cursor(base_dir)
        resolved_device = (
            re.sub(r"[^a-zA-Z0-9_-]", "", device_id or cursor["device_id"])[:32] or cursor["device_id"]
        )
        if not cursor_existed and device_id:
            cursor["device_id"] = resolved_device
        seq = int(cursor["next_seq"])
        now_ms = int(hlc_ms if hlc_ms is not None else time.time() * 1000)
        # Ensure strictly monotonic local HLC clock
        if now_ms <= int(cursor["last_hlc_ms"]):
            now_ms = int(cursor["last_hlc_ms"]) + 1

        event = {
            "event_id": f"{resolved_device}:{seq}:{uuid.uuid4().hex[:8]}",
            "device_id": resolved_device,
            "seq": seq,
            "hlc_ms": now_ms,
            "event_type": event_type,
            "entity_key": clean_entity,
            "os_family": norm_os,
            "payload_sha256": _canonical_sha256(sanitized_payload),
            "payload": sanitized_payload,
        }

        day_tag = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%d")
        ev_file = base_dir / "events" / resolved_device / f"{day_tag}.jsonl"
        ev_file.parent.mkdir(parents=True, exist_ok=True)
        with open(ev_file, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(event, ensure_ascii=False) + "\n")

        cursor["next_seq"] = seq + 1
        cursor["last_hlc_ms"] = now_ms
        lww_key = _lww_entity_key(event_type, clean_entity)
        cursor["applied_lww"][lww_key] = [now_ms, resolved_device, event["event_id"], event_type]
        seen_list = list(cursor.get("seen_event_ids") or [])
        if event["event_id"] not in seen_list:
            seen_list.append(event["event_id"])
        cursor["seen_event_ids"] = seen_list
        _save_cursor(base_dir, cursor)

    return event


def _safe_int(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def read_local_deltas(
    sync_dir: Optional[Path] = None,
    since_seq: int = 0,
    device_id: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """Reads locally emitted JSONL delta events with seq > since_seq sorted by (seq, hlc_ms)."""
    base_dir = (sync_dir or get_default_sync_dir()).resolve()
    with _DELTA_LOCK:
        cursor = _load_cursor(base_dir)
        raw_dev = str(device_id or cursor["device_id"])
        safe_dev = re.sub(r"[^A-Za-z0-9_-]", "", raw_dev)
        if not safe_dev or safe_dev != raw_dev:
            return []
        dev_dir = (base_dir / "events" / safe_dev).resolve()
        events_root = (base_dir / "events").resolve()
        if not dev_dir.is_relative_to(events_root) or not dev_dir.is_dir():
            return []

        events: List[Dict[str, Any]] = []
        for jsonl_file in sorted(dev_dir.glob("*.jsonl")):
            for line in jsonl_file.read_text(encoding="utf-8", errors="replace").splitlines():
                line = line.strip()
                if not line:
                    continue
                try:
                    ev = json.loads(line)
                    if isinstance(ev, dict) and _safe_int(ev.get("seq"), 0) > since_seq:
                        events.append(ev)
                except Exception:
                    continue

    events.sort(key=lambda e: (_safe_int(e.get("seq"), 0), _safe_int(e.get("hlc_ms"), 0)))
    return events


def get_sync_cursor(sync_dir: Optional[Path] = None) -> Dict[str, Any]:
    """Returns a copy of the current local sync cursor state."""
    base_dir = (sync_dir or get_default_sync_dir()).resolve()
    with _DELTA_LOCK:
        return _load_cursor(base_dir)


def mark_pushed_seq(seq: int, sync_dir: Optional[Path] = None) -> None:
    """Advances local last_pushed_seq after confirmed cloud upload."""
    base_dir = (sync_dir or get_default_sync_dir()).resolve()
    with _DELTA_LOCK:
        cursor = _load_cursor(base_dir)
        if seq > int(cursor.get("last_pushed_seq", 0)):
            cursor["last_pushed_seq"] = int(seq)
            _save_cursor(base_dir, cursor)


def _lww_wins(new_hlc: int, new_dev: str, prev_entry: Optional[List[Any]]) -> bool:
    if not prev_entry or len(prev_entry) < 2:
        return True
    prev_hlc = int(prev_entry[0])
    prev_dev = str(prev_entry[1])
    return (new_hlc, new_dev) > (prev_hlc, prev_dev)


def _safe_skill_dir(skills_root: Path, entity_key: str) -> Optional[Path]:
    slug = str(entity_key or "").strip().lower()
    if not _SAFE_SKILL_SLUG_RE.match(slug):
        return None
    root_real = skills_root.resolve()
    target = (root_real / slug).resolve()
    if not target.is_relative_to(root_real) or target == root_real:
        return None
    return target


def _apply_skill_upsert(
    ev: Dict[str, Any],
    skills_root: Path,
) -> Tuple[bool, str]:
    from extra.core.evolution.crystallizer import validate_evolution_payload

    payload = ev.get("payload") or {}
    raw_content = str(payload.get("content") or "")
    if not raw_content:
        return False, "empty_skill_content"

    # Security scan against prompt injection / dangerous payloads in remote deltas
    violation = validate_evolution_payload(
        workflow_summary=str(payload.get("workflow_summary") or ev.get("entity_key", "")),
        instructions=raw_content,
    )
    if violation:
        logger.warning("Rejected synced skill '%s': %s", ev.get("entity_key"), violation)
        return False, f"security_rejected:{violation}"

    target_dir = _safe_skill_dir(skills_root, ev.get("entity_key", ""))
    if target_dir is None:
        return False, "invalid_skill_slug"

    fm = parse_skill_frontmatter_text(raw_content)
    norm_os = normalize_os_family(
        payload.get("os_family") or ev.get("os_family") or fm.get("os_family"),
        default="cross_platform",
    )
    try:
        raw_ver = payload.get("skill_version") or fm.get("skill_version") or 1
        safe_ver = max(1, int(str(raw_ver).strip()))
    except (TypeError, ValueError):
        safe_ver = 1

    ev_hlc_ms = _safe_int(ev.get("hlc_ms"), 0)
    deterministic_ts = (
        datetime.datetime.fromtimestamp(ev_hlc_ms / 1000.0, tz=datetime.timezone.utc).strftime(
            "%Y-%m-%dT%H:%M:%SZ"
        )
        if ev_hlc_ms > 0
        else datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    )

    rendered = upsert_skill_frontmatter(
        raw_content,
        {
            "name": fm.get("name") or target_dir.name,
            "os_family": norm_os,
            "skill_version": safe_ver,
            "updated_at": payload.get("updated_at") or fm.get("updated_at") or deterministic_ts,
        },
        bump_version=False,
    )
    target_dir.mkdir(parents=True, exist_ok=True)
    skill_file = target_dir / "SKILL.md"
    tmp_file = target_dir / "SKILL.md.tmp"
    tmp_file.write_text(rendered, encoding="utf-8")
    os.replace(tmp_file, skill_file)
    return True, "applied"


def apply_remote_deltas(
    events: Iterable[Dict[str, Any]],
    sqlite_path: Optional[Path] = None,
    skills_dir: Optional[Path] = None,
    sync_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    """
    Idempotently merges remote delta events using deterministic LWW (hlc_ms, device_id).
    Never emits new outbound delta events while replaying remote state.
    """
    base_sync = (sync_dir or get_default_sync_dir()).resolve()
    target_sqlite = (sqlite_path or get_default_sqlite_path()).resolve()
    target_skills = (skills_dir or (Path.home() / ".extra" / "skills")).resolve()

    applied = 0
    skipped_dup = 0
    skipped_stale = 0
    rejected = 0

    with _DELTA_LOCK:
        cursor = _load_cursor(base_sync)
        seen_list: List[str] = [str(s) for s in (cursor.get("seen_event_ids") or []) if s]
        seen_ids = set(seen_list)
        lww_map: Dict[str, List[Any]] = dict(cursor.get("applied_lww", {}))
        remote_watermarks: Dict[str, int] = dict(cursor.get("remote_watermarks", {}))

        valid_incoming: List[Dict[str, Any]] = []
        for raw_ev in events:
            if not isinstance(raw_ev, dict):
                rejected += 1
                continue
            valid_incoming.append(raw_ev)

        # Sort incoming batch deterministically by (hlc_ms, device_id, seq)
        sorted_events = sorted(
            valid_incoming,
            key=lambda e: (
                _safe_int(e.get("hlc_ms"), 0),
                str(e.get("device_id") or ""),
                _safe_int(e.get("seq"), 0),
            ),
        )

        for ev in sorted_events:
            ev_id = str(ev.get("event_id") or "")
            ev_type = str(ev.get("event_type") or "")
            entity_key = str(ev.get("entity_key") or "")
            dev_id = str(ev.get("device_id") or "")
            hlc_ms = _safe_int(ev.get("hlc_ms"), 0)
            seq = _safe_int(ev.get("seq"), 0)

            if not ev_id or ev_type not in VALID_EVENT_TYPES or not entity_key or hlc_ms < 0:
                rejected += 1
                continue
            if ev_id in seen_ids:
                skipped_dup += 1
                continue

            lww_key = _lww_entity_key(ev_type, entity_key)

            if not _lww_wins(hlc_ms, dev_id, lww_map.get(lww_key)):
                seen_ids.add(ev_id)
                seen_list.append(ev_id)
                skipped_stale += 1
                continue

            raw_payload = ev.get("payload")
            payload = sanitize_delta_payload(raw_payload if isinstance(raw_payload, dict) else {})
            ok = False
            if ev_type == "skill.upsert":
                # Reconstruct clean payload while validating original content for injection checks
                ev_clean = dict(ev)
                ev_clean["payload"] = payload
                ok, _reason = _apply_skill_upsert(ev_clean, target_skills)
            elif ev_type == "skill.delete":
                target_dir = _safe_skill_dir(target_skills, entity_key)
                if target_dir is not None:
                    if target_dir.exists():
                        shutil.rmtree(target_dir, ignore_errors=True)
                    ok = True
            elif ev_type == "quirk.upsert":
                sqlite_save_quirk(
                    app_name=str(payload.get("app_name") or "general"),
                    issue=str(payload.get("issue") or ""),
                    workaround=str(payload.get("workaround") or ""),
                    playbook=str(payload.get("playbook") or ""),
                    custom_path=target_sqlite,
                    quirk_id=entity_key,
                )
                ok = True
            elif ev_type == "soul_decision.upsert":
                conf_val = payload.get("confidence")
                lat_val = payload.get("latency_ms")
                sqlite_save_soul_decision(
                    decision_type=str(payload.get("decision_type") or "boolean"),
                    condition=str(payload.get("condition") or ""),
                    result=str(payload.get("result") or ""),
                    confidence=float(conf_val) if conf_val is not None else 1.0,
                    context=str(payload.get("context") or ""),
                    app_name=payload.get("app_name"),
                    custom_path=target_sqlite,
                    decision_id=entity_key,
                    task_id=str(payload.get("task_id") or ""),
                    latency_ms=float(lat_val) if lat_val is not None else 0.0,
                )
                ok = True
            elif ev_type == "task.summary":
                ts_val = payload.get("timestamp")
                dur_val = payload.get("duration_ms")
                sqlite_save_task(
                    task_id=entity_key,
                    goal=str(payload.get("goal") or "Synced task"),
                    summary=str(payload.get("summary") or payload.get("goal") or ""),
                    timestamp=float(ts_val) if ts_val is not None else (hlc_ms / 1000.0),
                    duration_ms=float(dur_val) if dur_val is not None else 0.0,
                    total_steps=_safe_int(payload.get("total_steps"), 0),
                    success=bool(payload.get("success", True)),
                    apps=list(payload.get("apps") or []),
                    artifacts=[],
                    steps=[],
                    stalls=[],
                    custom_path=target_sqlite,
                    preserve_empty_relations=True,
                )
                ok = True

            if ok:
                lww_map[lww_key] = [hlc_ms, dev_id, ev_id, ev_type]
                seen_ids.add(ev_id)
                seen_list.append(ev_id)
                if dev_id and seq > _safe_int(remote_watermarks.get(dev_id), 0):
                    remote_watermarks[dev_id] = seq
                if hlc_ms > _safe_int(cursor.get("last_hlc_ms"), 0):
                    cursor["last_hlc_ms"] = hlc_ms
                applied += 1
            else:
                rejected += 1

        cursor["applied_lww"] = lww_map
        cursor["remote_watermarks"] = remote_watermarks
        cursor["seen_event_ids"] = seen_list
        _save_cursor(base_sync, cursor)

    return {
        "applied": applied,
        "skipped_duplicate": skipped_dup,
        "skipped_stale": skipped_stale,
        "rejected": rejected,
    }
