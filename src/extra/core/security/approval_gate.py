"""
Project Extra — Split-Wait PendingApprovalGate & Mobile Bridge Client (P3.2).

Coordinates Human-in-the-Loop (HITL) approvals and CAPTCHA/2FA handoffs across:
  - Local Station Cockpit UI / HTTP callers
  - Cloud Messaging Bridge (Telegram / ntfy) via WebSocket push + HTTP fallback

Enforces the R3 split-wait contract:
  - `mode="mcp_inline"`: bounded wait <= 10s returning `pending_approval` cleanly
    before AWS API Gateway's 29s timeout.
  - `mode="blocking"`: worker-thread wait (default 300s) keeping the RelayClient
    asyncio WebSocket heartbeat unblocked, failing closed (`denied`) on timeout
    or emergency abort and releasing WakeGuard task leases cleanly.
"""

from __future__ import annotations

import contextlib
import io
import json
import logging
import os
import secrets
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, Iterator, List, Optional, Sequence

from extra.core.metrics.sanitizer import ZeroPiiSanitizer

logger = logging.getLogger("Extra-ApprovalGate")

DEFAULT_CLOUD_API_BASE = "https://extra.yantraos.com"
MCP_INLINE_WAIT_CEILING_SEC = 10.0
DEFAULT_BLOCKING_WAIT_SEC = 300.0
_VALID_DECISIONS = {"approved", "denied", "solved"}
_TERMINAL_APPROVAL_STATUSES = frozenset({"approved", "denied", "solved", "expired", "aborted"})
_IPC_LOCK_STATE = threading.local()


@contextlib.contextmanager
def _interprocess_gate_lock(state_file: Path) -> Iterator[None]:
    """Serializes read-modify-write access to `pending_approvals.json` across processes."""
    held = getattr(_IPC_LOCK_STATE, "held", None)
    if held is None:
        held = set()
        _IPC_LOCK_STATE.held = held
    lock_path = state_file.with_name(f".{state_file.name}.lock")
    key = str(lock_path.resolve())
    if key in held:
        yield
        return
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    held.add(key)
    try:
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
    finally:
        held.discard(key)


def _normalize_decision(raw: str) -> Optional[str]:
    val = str(raw or "").strip().lower()
    mapping = {
        "a": "approved",
        "allow": "approved",
        "approve": "approved",
        "approved": "approved",
        "d": "denied",
        "deny": "denied",
        "denied": "denied",
        "reject": "denied",
        "s": "solved",
        "solve": "solved",
        "solved": "solved",
        "resume": "solved",
    }
    return mapping.get(val)


def _get_cloud_api_base(explicit_base: Optional[str] = None) -> str:
    raw = str(explicit_base or os.environ.get("EXTRA_CLOUD_API_BASE") or DEFAULT_CLOUD_API_BASE).strip()
    return raw.rstrip("/") or DEFAULT_CLOUD_API_BASE


def _get_configured_relay_token() -> Optional[str]:
    env_tok = os.environ.get("EXTRA_RELAY_TOKEN", "").strip()
    if env_tok and env_tok != "anonymous":
        return env_tok
    cfg_path = Path.home() / ".extra" / "config.json"
    if cfg_path.is_file():
        try:
            data = json.loads(cfg_path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                if data.get("is_local_mode"):
                    return None
                tok = str(data.get("relay_token") or "").strip()
                if tok and tok != "anonymous" and len(tok) > 8:
                    return tok
        except Exception:
            pass
    return None


def _get_configured_device_id() -> str:
    try:
        from extra.relay.pairing import get_persistent_device_id

        return get_persistent_device_id()
    except Exception:
        return ""


def _release_active_task_wake_lease() -> None:
    try:
        from extra.core.platform.power import get_wake_guard

        get_wake_guard().release("active_task")
    except Exception:
        pass


@dataclass
class PendingApprovalRecord:
    """Thread-safe state record for an active HITL approval or handoff checkpoint."""

    approval_id: str
    reason: str
    risk_level: str = "medium"
    tool_name: str = ""
    kind: str = "approval"
    status: str = "pending"
    resolved_via: str = ""
    screenshot_key: str = ""
    dispatched_channel: str = "cockpit"
    created_at: float = field(default_factory=time.time)
    expires_at: float = field(default_factory=lambda: time.time() + 600.0)
    metadata: Dict[str, Any] = field(default_factory=dict)
    consumed: bool = False
    consumed_at: float = 0.0
    event: threading.Event = field(default_factory=threading.Event, repr=False)

    def to_public_dict(self) -> Dict[str, Any]:
        return {
            "approval_id": self.approval_id,
            "reason": self.reason,
            "risk_level": self.risk_level,
            "tool_name": self.tool_name,
            "kind": self.kind,
            "status": self.status,
            "approved": self.status in ("approved", "solved"),
            "resolved_via": self.resolved_via,
            "dispatched_channel": self.dispatched_channel,
            "created_at": int(self.created_at),
            "expires_at": int(self.expires_at),
        }


@dataclass(frozen=True)
class ApprovalResult:
    """Outcome returned from waiting on or polling a PendingApprovalGate request."""

    approval_id: str
    status: str
    approved: bool
    resolved_via: str = ""
    reason: str = ""
    dispatched_channel: str = "cockpit"
    resume_poll_hint: str = ""
    error: str = ""

    def to_dict(self) -> Dict[str, Any]:
        is_pending = self.status == "pending_approval"
        payload: Dict[str, Any] = {
            "success": self.approved or is_pending,
            "approval_id": self.approval_id,
            "status": self.status,
            "approved": self.approved,
            "pending_approval": is_pending,
            "resolved_via": self.resolved_via,
            "dispatched_channel": self.dispatched_channel,
            "reason": self.reason,
        }
        if self.resume_poll_hint:
            payload["resume_poll_hint"] = self.resume_poll_hint
        if self.error:
            payload["error"] = self.error
        return payload


class PendingApprovalGate:
    """
    Atomic dual-race HITL gate: Cockpit local resolution and Cloud Messaging Bridge
    WS push / polling race cleanly on a single-winner lock per `approval_id`.
    Also maintains an atomic disk-backed IPC store for multi-process handoffs.
    """

    def __init__(
        self,
        cloud_base_url: Optional[str] = None,
        token_provider: Optional[Callable[[], Optional[str]]] = None,
        http_requester: Optional[Callable[[str, str, bytes, Dict[str, str], float], Dict[str, Any]]] = None,
        capture_fn: Optional[Callable[[], Any]] = None,
        state_path: Optional[Path] = None,
    ) -> None:
        self._lock = threading.Lock()
        self._records: Dict[str, PendingApprovalRecord] = {}
        self._cloud_base_url = cloud_base_url
        self._token_provider = token_provider
        self._http_requester = http_requester
        self._capture_fn = capture_fn
        self._explicit_state_path = Path(state_path) if state_path is not None else None

    def _state_file(self) -> Path:
        if self._explicit_state_path is not None:
            return self._explicit_state_path
        return Path.home() / ".extra" / "pending_approvals.json"

    def _read_disk_unlocked(self) -> Dict[str, Dict[str, Any]]:
        path = self._state_file()
        try:
            if not path.is_file():
                return {}
            raw = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                return {str(k): v for k, v in raw.items() if isinstance(v, dict)}
        except Exception:
            pass
        return {}

    def _write_disk_locked(self, extra_updates: Optional[Dict[str, Dict[str, Any]]] = None) -> None:
        path = self._state_file()
        try:
            with _interprocess_gate_lock(path):
                now = time.time()
                store = self._read_disk_unlocked()
                store = {k: v for k, v in store.items() if float(v.get("expires_at") or 0) >= now - 3600.0}
                for aid, rec in self._records.items():
                    if rec.expires_at >= now - 3600.0:
                        existing = store.get(aid)
                        existing_status = (
                            str(existing.get("status") or "pending")
                            if isinstance(existing, dict)
                            else "pending"
                        )
                        if (
                            isinstance(existing, dict)
                            and bool(existing.get("consumed", False))
                            and not rec.consumed
                        ):
                            rec.consumed = True
                            rec.consumed_at = float(existing.get("consumed_at") or rec.consumed_at or 0.0)
                        if (
                            isinstance(existing, dict)
                            and not rec.metadata
                            and isinstance(existing.get("metadata"), dict)
                        ):
                            rec.metadata = dict(existing["metadata"])
                        # Never revert a terminal status written by another process back to 'pending'
                        if existing_status in _TERMINAL_APPROVAL_STATUSES and rec.status == "pending":
                            rec.status = existing_status
                            rec.resolved_via = str(existing.get("resolved_via") or rec.resolved_via)
                            rec.event.set()
                            continue
                        store[aid] = {
                            "approval_id": rec.approval_id,
                            "reason": rec.reason,
                            "risk_level": rec.risk_level,
                            "tool_name": rec.tool_name,
                            "kind": rec.kind,
                            "status": rec.status,
                            "resolved_via": rec.resolved_via,
                            "screenshot_key": rec.screenshot_key,
                            "dispatched_channel": rec.dispatched_channel,
                            "created_at": rec.created_at,
                            "expires_at": rec.expires_at,
                            "metadata": dict(rec.metadata or {}),
                            "consumed": bool(rec.consumed),
                            "consumed_at": float(rec.consumed_at or 0.0),
                        }
                if extra_updates:
                    for k, v in extra_updates.items():
                        store[k] = v
                path.parent.mkdir(parents=True, exist_ok=True)
                fd, tmp_name = tempfile.mkstemp(prefix=".pending_appr_", suffix=".tmp", dir=str(path.parent))
                try:
                    with os.fdopen(fd, "w", encoding="utf-8") as fh:
                        json.dump(store, fh)
                    os.replace(tmp_name, str(path))
                except Exception:
                    try:
                        os.unlink(tmp_name)
                    except OSError:
                        pass
        except Exception as exc:
            logger.debug("Skipping pending approval disk sync: %s", exc)

    def _sync_record_from_disk_locked(self, approval_id: str) -> Optional[PendingApprovalRecord]:
        aid = str(approval_id or "").strip()
        if not aid:
            return None
        disk_entry = self._read_disk_unlocked().get(aid)
        if not isinstance(disk_entry, dict):
            return self._records.get(aid)
        rec = self._records.get(aid)
        disk_status = str(disk_entry.get("status") or "pending")
        disk_via = str(disk_entry.get("resolved_via") or "")
        disk_meta = (
            dict(disk_entry.get("metadata") or {}) if isinstance(disk_entry.get("metadata"), dict) else {}
        )
        disk_consumed = bool(disk_entry.get("consumed", False))
        disk_consumed_at = float(disk_entry.get("consumed_at") or 0.0)
        if rec is None:
            rec = PendingApprovalRecord(
                approval_id=aid,
                reason=str(disk_entry.get("reason") or "Operator approval requested."),
                risk_level=str(disk_entry.get("risk_level") or "medium"),
                tool_name=str(disk_entry.get("tool_name") or ""),
                kind=str(disk_entry.get("kind") or "approval"),
                status=disk_status,
                resolved_via=disk_via,
                screenshot_key=str(disk_entry.get("screenshot_key") or ""),
                dispatched_channel=str(disk_entry.get("dispatched_channel") or "cockpit"),
                created_at=float(disk_entry.get("created_at") or time.time()),
                expires_at=float(disk_entry.get("expires_at") or (time.time() + 600.0)),
                metadata=disk_meta,
                consumed=disk_consumed,
                consumed_at=disk_consumed_at,
            )
            if rec.status != "pending":
                rec.event.set()
            self._records[aid] = rec
            return rec
        if not rec.metadata and disk_meta:
            rec.metadata = disk_meta
        if disk_consumed and not rec.consumed:
            rec.consumed = True
            rec.consumed_at = disk_consumed_at
        if rec.status == "pending" and disk_status != "pending":
            rec.status = disk_status
            rec.resolved_via = disk_via or rec.resolved_via
            rec.event.set()
        return rec

    def _cloud_base(self) -> str:
        return _get_cloud_api_base(self._cloud_base_url)

    def _auth_token(self) -> Optional[str]:
        if self._token_provider is not None:
            return self._token_provider()
        return _get_configured_relay_token()

    def _do_http(
        self,
        method: str,
        url: str,
        body: bytes = b"",
        headers: Optional[Dict[str, str]] = None,
        timeout_sec: float = 6.0,
    ) -> Dict[str, Any]:
        req_headers = dict(headers or {})
        if self._http_requester is not None:
            return self._http_requester(method, url, body, req_headers, timeout_sec)
        req = urllib.request.Request(
            url,
            data=body if method in ("POST", "PUT", "PATCH") else None,
            headers=req_headers,
            method=method,
        )
        with urllib.request.urlopen(req, timeout=timeout_sec) as resp:
            raw = resp.read().decode("utf-8")
            return json.loads(raw) if raw else {}

    def _capture_and_upload_shielded_preview(
        self,
        relay_token: str,
        action_hint: str,
    ) -> str:
        """
        Applies Layer 1 + Layer 2 Privacy Shield before uploading an ephemeral preview
        for mobile CAPTCHA/2FA handoffs. Returns the verified `s3_key` or "".
        """
        try:
            from extra.core.focus import get_foreground_window
            from extra.core.security.screen_shield import get_privacy_shield_config, redact_screenshot_image

            if self._capture_fn is not None:
                cap = self._capture_fn()
            else:
                from extra.core.capture import capture_screen

                cap = capture_screen(monitor_index=0)

            img = getattr(cap, "image", cap)
            if img is None or not hasattr(img, "save"):
                return ""

            fg = get_foreground_window()
            fg_title = str(getattr(fg, "title", "") or "") if fg else ""
            fg_proc = str(getattr(fg, "process_name", "") or "") if fg else ""

            elements: List[Any] = []
            try:
                from extra.core.platform import get_accessibility_plane

                elements = get_accessibility_plane().inspect_window(interactive_only=False, max_elements=80)
            except Exception:
                elements = []

            origin_xy = (0, 0)
            cap_mon = getattr(cap, "monitor", None)
            if cap_mon is not None:
                origin_xy = (int(getattr(cap_mon, "left", 0) or 0), int(getattr(cap_mon, "top", 0) or 0))
            elif hasattr(cap, "left") and hasattr(cap, "top"):
                origin_xy = (int(getattr(cap, "left", 0) or 0), int(getattr(cap, "top", 0) or 0))

            shield_cfg = get_privacy_shield_config()
            shielded_img, stats = redact_screenshot_image(
                img,
                elements=elements,
                window_title=fg_title,
                process_name=fg_proc,
                origin=origin_xy,
                config=shield_cfg,
            )
            # Never upload a frame whose foreground window was wholly blocked by Privacy Shield
            if stats.get("window_blocked"):
                logger.info("Skipping handoff preview upload: active window blocked by Privacy Shield.")
                return ""

            buf = io.BytesIO()
            shielded_img.convert("RGB").save(buf, format="JPEG", quality=80, optimize=True)
            jpeg_bytes = buf.getvalue()

            safe_aid = urllib.parse.quote(action_hint, safe="")
            up_url = f"{self._cloud_base()}/api/action/upload?action_id={safe_aid}"
            resp = self._do_http(
                "POST",
                up_url,
                body=jpeg_bytes,
                headers={
                    "Authorization": f"Bearer {relay_token}",
                    "X-Extra-Passkey": relay_token,
                    "Content-Type": "image/jpeg",
                },
                timeout_sec=6.0,
            )
            if isinstance(resp, dict) and resp.get("success") and resp.get("s3_key"):
                return str(resp["s3_key"]).strip()
        except Exception as exc:
            logger.debug("Shielded handoff preview upload skipped: %s", exc)
        return ""

    def create_request(
        self,
        reason: str,
        risk_level: str = "medium",
        tool_name: str = "",
        kind: str = "approval",
        include_preview: bool = False,
        cloud_dispatch: bool = True,
        ttl_sec: int = 600,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> PendingApprovalRecord:
        clean_reason = ZeroPiiSanitizer.sanitize_ui_text(
            str(reason or "Action confirmation required."), redact_emails=True
        )
        clean_tool = ZeroPiiSanitizer.sanitize_ui_text(str(tool_name or ""), redact_emails=True)
        norm_risk = str(risk_level or "medium").strip().lower()
        if norm_risk not in ("low", "medium", "high", "critical"):
            norm_risk = "medium"
        norm_kind = str(kind or "approval").strip().lower()
        if norm_kind not in ("approval", "captcha_handoff", "2fa_handoff", "handoff"):
            norm_kind = "approval"
        clamped_ttl = max(60, min(600, int(ttl_sec or 600)))

        approval_id = secrets.token_hex(6)
        dispatched_channel = "cockpit"
        screenshot_key = ""

        token = self._auth_token() if cloud_dispatch else None
        if token:
            if include_preview:
                screenshot_key = self._capture_and_upload_shielded_preview(token, f"hitl_{approval_id}")
            try:
                payload: Dict[str, Any] = {
                    "reason": clean_reason[:500],
                    "risk_level": norm_risk,
                    "tool_name": clean_tool[:128],
                    "kind": norm_kind,
                    "device_id": _get_configured_device_id(),
                    "ttl_sec": clamped_ttl,
                }
                if screenshot_key:
                    payload["screenshot_key"] = screenshot_key
                resp = self._do_http(
                    "POST",
                    f"{self._cloud_base()}/api/bridge/request-approval",
                    body=json.dumps(payload).encode("utf-8"),
                    headers={
                        "Authorization": f"Bearer {token}",
                        "X-Extra-Passkey": token,
                        "Content-Type": "application/json",
                    },
                    timeout_sec=5.0,
                )
                if isinstance(resp, dict) and resp.get("success") and resp.get("approval_id"):
                    approval_id = str(resp["approval_id"]).strip()
                    dispatched_channel = str(resp.get("dispatched_channel") or "cockpit")
            except Exception as exc:
                logger.debug("Cloud bridge approval dispatch fell back to local Cockpit gate: %s", exc)

        now = time.time()
        record = PendingApprovalRecord(
            approval_id=approval_id,
            reason=clean_reason,
            risk_level=norm_risk,
            tool_name=clean_tool,
            kind=norm_kind,
            status="pending",
            screenshot_key=screenshot_key,
            dispatched_channel=dispatched_channel,
            created_at=now,
            expires_at=now + clamped_ttl,
            metadata=dict(metadata or {}),
        )
        with self._lock:
            self._records[approval_id] = record
            self._write_disk_locked()
        return record

    def resolve(
        self,
        approval_id: str,
        decision: str,
        resolved_via: str = "cockpit",
    ) -> bool:
        norm = _normalize_decision(decision)
        if not norm:
            return False
        aid = str(approval_id or "").strip()
        if not aid:
            return False
        via_clean = str(resolved_via or "cockpit").strip() or "cockpit"
        now = time.time()
        with self._lock:
            with _interprocess_gate_lock(self._state_file()):
                rec = self._records.get(aid)
                if rec is None:
                    rec = self._sync_record_from_disk_locked(aid)
                else:
                    self._sync_record_from_disk_locked(aid)
                if rec is None:
                    return False
                if rec.status != "pending":
                    return False
                if rec.expires_at < now:
                    rec.status = "expired"
                    rec.resolved_via = "expired"
                    rec.event.set()
                    self._write_disk_locked()
                    return False
                rec.status = norm
                rec.resolved_via = via_clean
                rec.event.set()
                self._write_disk_locked()
                return True

    def get_record(self, approval_id: str) -> Optional[PendingApprovalRecord]:
        aid = str(approval_id or "").strip()
        with self._lock:
            with _interprocess_gate_lock(self._state_file()):
                rec = self._records.get(aid)
                if rec is None:
                    rec = self._sync_record_from_disk_locked(aid)
                else:
                    self._sync_record_from_disk_locked(aid)
                return rec

    def list_pending(self) -> List[Dict[str, Any]]:
        now = time.time()
        with self._lock:
            with _interprocess_gate_lock(self._state_file()):
                disk = self._read_disk_unlocked()
                out: Dict[str, Dict[str, Any]] = {}
                for aid, item in disk.items():
                    if (
                        str(item.get("status") or "") == "pending"
                        and float(item.get("expires_at") or 0) >= now
                    ):
                        out[aid] = {
                            "approval_id": aid,
                            "reason": str(item.get("reason") or ""),
                            "risk_level": str(item.get("risk_level") or "medium"),
                            "tool_name": str(item.get("tool_name") or ""),
                            "kind": str(item.get("kind") or "approval"),
                            "status": "pending",
                            "approved": False,
                            "resolved_via": str(item.get("resolved_via") or ""),
                            "dispatched_channel": str(item.get("dispatched_channel") or "cockpit"),
                            "created_at": int(item.get("created_at") or 0),
                            "expires_at": int(item.get("expires_at") or 0),
                        }
                for rec in self._records.values():
                    disk_entry = disk.get(rec.approval_id)
                    if (
                        isinstance(disk_entry, dict)
                        and str(disk_entry.get("status") or "") in _TERMINAL_APPROVAL_STATUSES
                    ):
                        rec.status = str(disk_entry["status"])
                        rec.resolved_via = str(disk_entry.get("resolved_via") or rec.resolved_via)
                        rec.event.set()
                        out.pop(rec.approval_id, None)
                    elif rec.status == "pending" and rec.expires_at >= now:
                        out[rec.approval_id] = rec.to_public_dict()
                    elif rec.approval_id in out:
                        out.pop(rec.approval_id, None)
                return list(out.values())

    def abort_all(self, reason: str = "Emergency abort triggered.") -> int:
        aborted = 0
        clean_abort = ZeroPiiSanitizer.sanitize_ui_text(reason, redact_emails=True)
        with self._lock:
            with _interprocess_gate_lock(self._state_file()):
                for rec in self._records.values():
                    if rec.status == "pending":
                        rec.status = "aborted"
                        rec.resolved_via = "emergency_abort"
                        rec.reason = clean_abort
                        rec.event.set()
                        aborted += 1
                disk = self._read_disk_unlocked()
                disk_updates: Dict[str, Dict[str, Any]] = {}
                for aid, entry in disk.items():
                    if str(entry.get("status") or "") == "pending" and aid not in self._records:
                        updated_entry = dict(entry)
                        updated_entry["status"] = "aborted"
                        updated_entry["resolved_via"] = "emergency_abort"
                        updated_entry["reason"] = clean_abort
                        disk_updates[aid] = updated_entry
                        aborted += 1
                if aborted:
                    self._write_disk_locked(extra_updates=disk_updates or None)
        if aborted:
            _release_active_task_wake_lease()
        return aborted

    def _poll_cloud_status_once(self, approval_id: str, timeout_sec: float = 3.0) -> Dict[str, Any]:
        token = self._auth_token()
        if not token:
            return {"state": "no_auth"}
        req_timeout = min(3.0, max(0.2, float(timeout_sec)))
        try:
            resp = self._do_http(
                "GET",
                f"{self._cloud_base()}/api/bridge/approval/{urllib.parse.quote(approval_id, safe='')}",
                headers={"Authorization": f"Bearer {token}", "X-Extra-Passkey": token},
                timeout_sec=req_timeout,
            )
            if isinstance(resp, dict) and resp.get("success"):
                st = str(resp.get("status") or "").strip().lower()
                via = str(resp.get("resolved_via") or "cloud_poll").strip() or "cloud_poll"
                reason_txt = str(resp.get("reason") or "").strip()
                chan = str(resp.get("dispatched_channel") or "cockpit").strip() or "cockpit"
                if st in _VALID_DECISIONS:
                    self.resolve(approval_id, st, resolved_via=via)
                    return {
                        "state": st,
                        "resolved_via": via,
                        "reason": reason_txt,
                        "dispatched_channel": chan,
                    }
                if st == "expired":
                    with self._lock:
                        rec = self._records.get(approval_id)
                        if rec is not None and rec.status == "pending":
                            rec.status = "expired"
                            rec.resolved_via = "cloud_expired"
                            rec.event.set()
                            self._write_disk_locked()
                    return {
                        "state": "expired",
                        "resolved_via": "cloud_expired",
                        "reason": reason_txt,
                        "dispatched_channel": chan,
                    }
                return {
                    "state": st or "pending",
                    "resolved_via": via,
                    "reason": reason_txt,
                    "dispatched_channel": chan,
                }
        except urllib.error.HTTPError as http_err:
            if http_err.code == 404:
                return {"state": "not_found", "error": "approval_not_found"}
            if http_err.code == 403:
                return {"state": "forbidden", "error": "forbidden_approval_owner"}
            if http_err.code == 410:
                return {"state": "expired", "resolved_via": "cloud_expired"}
            return {"state": "error", "error": f"HTTP {http_err.code}"}
        except Exception as exc:
            return {"state": "error", "error": str(exc)}
        return {"state": "error"}

    def wait_for_decision(
        self,
        approval_id: str,
        timeout_sec: float = DEFAULT_BLOCKING_WAIT_SEC,
        mode: str = "blocking",
        abort_check: Optional[Callable[[], bool]] = None,
        poll_cloud: bool = True,
        poll_interval_sec: float = 2.0,
    ) -> ApprovalResult:
        """
        Waits for HITL decision according to R3 split-wait semantics:
          - `mode="mcp_inline"`: capped <= 10.0s, returns `pending_approval` without denying.
          - `mode="blocking"`: waits up to `timeout_sec`, failing closed (`denied`) on timeout/abort.
        """
        norm_mode = "mcp_inline" if str(mode or "").strip().lower() == "mcp_inline" else "blocking"
        effective_timeout = max(0.0, float(timeout_sec))
        if norm_mode == "mcp_inline":
            effective_timeout = min(effective_timeout, MCP_INLINE_WAIT_CEILING_SEC)
        deadline = time.monotonic() + effective_timeout

        rec = self.get_record(approval_id)
        if rec is None:
            if poll_cloud:
                while True:
                    remaining = max(0.0, deadline - time.monotonic())
                    polled = self._poll_cloud_status_once(
                        approval_id, timeout_sec=min(3.0, max(0.2, remaining or 0.2))
                    )
                    p_state = polled.get("state")
                    if p_state in _VALID_DECISIONS:
                        approved = p_state in ("approved", "solved")
                        if not approved:
                            _release_active_task_wake_lease()
                        return ApprovalResult(
                            approval_id=approval_id,
                            status=str(p_state),
                            approved=approved,
                            resolved_via=str(polled.get("resolved_via") or "cloud_poll"),
                            reason=str(polled.get("reason") or "Resolved via Cloud Bridge."),
                            dispatched_channel=str(polled.get("dispatched_channel") or "cockpit"),
                        )
                    if p_state == "expired":
                        _release_active_task_wake_lease()
                        return ApprovalResult(
                            approval_id=approval_id,
                            status="expired",
                            approved=False,
                            resolved_via="cloud_expired",
                            reason=str(polled.get("reason") or "Approval request expired."),
                            error="HITL approval expired (fail-closed).",
                        )
                    if p_state in ("not_found", "forbidden"):
                        if norm_mode == "blocking":
                            _release_active_task_wake_lease()
                        return ApprovalResult(
                            approval_id=approval_id,
                            status=str(
                                polled.get("error")
                                or ("approval_not_found" if p_state == "not_found" else "forbidden")
                            ),
                            approved=False,
                            resolved_via=str(p_state),
                            reason="Approval request not found or inaccessible on Cloud Bridge.",
                            error=str(polled.get("error") or p_state),
                        )
                    if p_state == "no_auth":
                        break
                    disk_rec = self.get_record(approval_id)
                    if disk_rec is not None:
                        rec = disk_rec
                        break
                    remaining = deadline - time.monotonic()
                    if remaining <= 0 or (abort_check is not None and abort_check()):
                        break
                    time.sleep(min(max(0.15, float(poll_interval_sec)), remaining))

            if rec is None:
                return ApprovalResult(
                    approval_id=approval_id,
                    status="pending_approval" if norm_mode == "mcp_inline" else "denied",
                    approved=False,
                    resolved_via="unknown" if norm_mode == "mcp_inline" else "missing_record",
                    reason="Approval request is pending or not found locally.",
                    resume_poll_hint=(
                        f"Call extra_request_approval(approval_id='{approval_id}') after approving via Telegram or Cockpit."
                        if norm_mode == "mcp_inline"
                        else ""
                    ),
                )

        last_cloud_poll = 0.0

        while True:
            with self._lock:
                self._sync_record_from_disk_locked(approval_id)
                if (
                    not rec.consumed
                    and rec.status in ("pending", "approved", "solved")
                    and rec.expires_at < time.time()
                ):
                    rec.status = "expired"
                    rec.resolved_via = "expired"
                    rec.event.set()
                    self._write_disk_locked()
                st = rec.status
                via = rec.resolved_via
                chan = rec.dispatched_channel
                reason_txt = rec.reason
            if st in _VALID_DECISIONS:
                approved = st in ("approved", "solved")
                if not approved:
                    _release_active_task_wake_lease()
                return ApprovalResult(
                    approval_id=approval_id,
                    status=st,
                    approved=approved,
                    resolved_via=via,
                    reason=reason_txt,
                    dispatched_channel=chan,
                )
            if st == "expired":
                _release_active_task_wake_lease()
                return ApprovalResult(
                    approval_id=approval_id,
                    status="expired",
                    approved=False,
                    resolved_via=via or "expired",
                    reason=reason_txt,
                    dispatched_channel=chan,
                    error="HITL approval expired (fail-closed).",
                )
            if st == "aborted":
                _release_active_task_wake_lease()
                return ApprovalResult(
                    approval_id=approval_id,
                    status="aborted",
                    approved=False,
                    resolved_via=via or "emergency_abort",
                    reason=reason_txt,
                    dispatched_channel=chan,
                    error="Approval canceled by emergency abort.",
                )

            if abort_check is not None:
                try:
                    if abort_check():
                        with self._lock:
                            if rec.status == "pending":
                                rec.status = "aborted"
                                rec.resolved_via = "emergency_abort"
                                rec.event.set()
                                self._write_disk_locked()
                        _release_active_task_wake_lease()
                        return ApprovalResult(
                            approval_id=approval_id,
                            status="aborted",
                            approved=False,
                            resolved_via="emergency_abort",
                            reason=rec.reason,
                            dispatched_channel=rec.dispatched_channel,
                            error="Approval canceled by emergency abort.",
                        )
                except Exception:
                    pass

            now_mono = time.monotonic()
            remaining = deadline - now_mono
            if remaining <= 0:
                with self._lock:
                    self._sync_record_from_disk_locked(approval_id)
                    if (
                        not rec.consumed
                        and rec.status in ("pending", "approved", "solved")
                        and rec.expires_at < time.time()
                    ):
                        rec.status = "expired"
                        rec.resolved_via = "expired"
                        rec.event.set()
                        self._write_disk_locked()
                    if rec.status in _VALID_DECISIONS or rec.status in ("aborted", "expired"):
                        continue
                if poll_cloud and (norm_mode == "blocking" or last_cloud_poll == 0.0):
                    last_cloud_poll = now_mono
                    final_poll = self._poll_cloud_status_once(approval_id, timeout_sec=0.5)
                    if final_poll.get("state") in _VALID_DECISIONS or final_poll.get("state") == "expired":
                        continue
                break

            if poll_cloud and (now_mono - last_cloud_poll) >= max(0.2, poll_interval_sec):
                last_cloud_poll = now_mono
                polled = self._poll_cloud_status_once(approval_id, timeout_sec=min(3.0, remaining))
                if polled.get("state") in _VALID_DECISIONS or polled.get("state") == "expired":
                    continue

            rec.event.wait(timeout=min(0.2, remaining))

        # Timed out without resolution
        if norm_mode == "mcp_inline":
            return ApprovalResult(
                approval_id=approval_id,
                status="pending_approval",
                approved=False,
                resolved_via="pending",
                reason=rec.reason,
                dispatched_channel=rec.dispatched_channel,
                resume_poll_hint=(
                    f"Approval pending via {rec.dispatched_channel}. "
                    f"Poll extra_request_approval(approval_id='{approval_id}') once tapped."
                ),
            )

        # Blocking mode fails closed on timeout -> denied + release WakeGuard task lease
        with self._lock:
            if rec.status == "pending":
                rec.status = "denied"
                rec.resolved_via = "timeout"
                rec.event.set()
                self._write_disk_locked()
        _release_active_task_wake_lease()
        return ApprovalResult(
            approval_id=approval_id,
            status="timeout",
            approved=False,
            resolved_via="timeout",
            reason=rec.reason,
            dispatched_channel=rec.dispatched_channel,
            error="HITL approval timed out (fail-closed).",
        )

    def consume_approval(
        self,
        approval_id: str,
        *,
        expected_tools: Optional[Sequence[str]] = None,
        expected_tool_prefixes: Optional[Sequence[str]] = None,
        expected_scope: Optional[str] = None,
        expected_workflow_slug: Optional[str] = None,
        allowed_statuses: Sequence[str] = ("approved",),
        timeout_sec: float = 0.0,
        mode: str = "mcp_inline",
        poll_cloud: bool = True,
    ) -> ApprovalResult:
        """
        Atomically verifies expiry, tool/scope binding, allowed status, and single-use consumption.
        Does NOT burn an approval record on scope/tool mismatch.
        """
        aid = str(approval_id or "").strip()
        if not aid:
            return ApprovalResult(
                approval_id="",
                status="invalid_approval_id",
                approved=False,
                error="Missing approval_id.",
            )

        rec = self.get_record(aid)
        if rec is None:
            return ApprovalResult(
                approval_id=aid,
                status="approval_not_found",
                approved=False,
                resolved_via="missing_record",
                error="Approval record not found on this workstation.",
            )

        if rec.status == "pending":
            wait_res = self.wait_for_decision(
                aid,
                timeout_sec=max(0.0, float(timeout_sec)),
                mode=mode,
                poll_cloud=poll_cloud,
            )
            if not wait_res.approved:
                return wait_res

        allowed_set = set(allowed_statuses or ("approved",))
        tool_set = set(expected_tools or ())
        prefixes = tuple(expected_tool_prefixes or ())
        now = time.time()

        with self._lock:
            with _interprocess_gate_lock(self._state_file()):
                synced = self._sync_record_from_disk_locked(aid)
                if synced is not None:
                    rec = synced

                if not rec.consumed and rec.expires_at < now:
                    rec.status = "expired"
                    rec.resolved_via = rec.resolved_via or "expired"
                    rec.event.set()
                    self._write_disk_locked()
                    _release_active_task_wake_lease()
                    return ApprovalResult(
                        approval_id=aid,
                        status="expired",
                        approved=False,
                        resolved_via=rec.resolved_via,
                        reason=rec.reason,
                        dispatched_channel=rec.dispatched_channel,
                        error="HITL approval expired (fail-closed).",
                    )

                if rec.consumed:
                    return ApprovalResult(
                        approval_id=aid,
                        status="approval_consumed",
                        approved=False,
                        resolved_via=rec.resolved_via,
                        reason=rec.reason,
                        dispatched_channel=rec.dispatched_channel,
                        error="Approval token has already been consumed.",
                    )

                if rec.status not in allowed_set:
                    err_msg = (
                        f"Approval status '{rec.status}' cannot authorize this action."
                        if rec.status in ("approved", "solved")
                        else f"Approval request is in status '{rec.status}'."
                    )
                    return ApprovalResult(
                        approval_id=aid,
                        status="approval_scope_mismatch"
                        if rec.status in ("approved", "solved")
                        else rec.status,
                        approved=False,
                        resolved_via=rec.resolved_via,
                        reason=rec.reason,
                        dispatched_channel=rec.dispatched_channel,
                        error=err_msg,
                    )

                if tool_set or prefixes:
                    tool_ok = (rec.tool_name in tool_set) or any(
                        rec.tool_name.startswith(pref) for pref in prefixes
                    )
                    if not tool_ok:
                        return ApprovalResult(
                            approval_id=aid,
                            status="approval_scope_mismatch",
                            approved=False,
                            resolved_via=rec.resolved_via,
                            reason=rec.reason,
                            dispatched_channel=rec.dispatched_channel,
                            error=f"Approval token is bound to '{rec.tool_name}', not this operation.",
                        )

                rec_meta = rec.metadata if isinstance(rec.metadata, dict) else {}
                if expected_scope is not None:
                    bound_scope = str(rec_meta.get("scope_key") or "").strip()
                    if not bound_scope or bound_scope != str(expected_scope).strip():
                        return ApprovalResult(
                            approval_id=aid,
                            status="approval_scope_mismatch",
                            approved=False,
                            resolved_via=rec.resolved_via,
                            reason=rec.reason,
                            dispatched_channel=rec.dispatched_channel,
                            error="Approval token scope does not match requested target.",
                        )

                if expected_workflow_slug is not None:
                    bound_slug = str(rec_meta.get("workflow_slug") or "").strip()
                    if not bound_slug or bound_slug != str(expected_workflow_slug).strip():
                        return ApprovalResult(
                            approval_id=aid,
                            status="approval_scope_mismatch",
                            approved=False,
                            resolved_via=rec.resolved_via,
                            reason=rec.reason,
                            dispatched_channel=rec.dispatched_channel,
                            error="Approval token does not match requested workflow slug.",
                        )

                rec.consumed = True
                rec.consumed_at = now
                self._write_disk_locked()
                return ApprovalResult(
                    approval_id=aid,
                    status=rec.status,
                    approved=True,
                    resolved_via=rec.resolved_via,
                    reason=rec.reason,
                    dispatched_channel=rec.dispatched_channel,
                )


_APPROVAL_GATE: Optional[PendingApprovalGate] = None
_APPROVAL_GATE_LOCK = threading.Lock()


def get_approval_gate() -> PendingApprovalGate:
    """Returns the process-wide PendingApprovalGate singleton."""
    global _APPROVAL_GATE
    with _APPROVAL_GATE_LOCK:
        if _APPROVAL_GATE is None:
            _APPROVAL_GATE = PendingApprovalGate()
        return _APPROVAL_GATE


def reset_approval_gate() -> None:
    """Resets the global PendingApprovalGate singleton (used in tests)."""
    global _APPROVAL_GATE
    with _APPROVAL_GATE_LOCK:
        _APPROVAL_GATE = None
