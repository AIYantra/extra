"""
Project Extra — Unattended Wake Guard (P1.2).

Keeps host systems awake during active desktop automation tasks or opt-in
Cloud Relay sessions using pure-Python `wakepy` (`keep.running` / `keep.presenting`).

Windows `SetThreadExecutionState` has strict per-thread affinity, so all
`wakepy` context entry/exit operations execute inside a single dedicated
background thread (`ExtraWakeGuardWorker`).
"""

from __future__ import annotations

import atexit
import json
import logging
import os
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Optional

logger = logging.getLogger("Extra-WakeGuard")

VALID_WAKE_MODES = ("running", "presenting")


@dataclass(frozen=True)
class WakeGuardConfig:
    """Resolved power-management configuration."""

    enabled: bool = True
    relay_keep_awake: bool = False
    mode: str = "running"


def _parse_bool(raw: Any, default: bool) -> bool:
    if raw is None:
        return default
    if isinstance(raw, bool):
        return raw
    val = str(raw).strip().lower()
    if val in ("1", "true", "yes", "on", "enabled"):
        return True
    if val in ("0", "false", "no", "off", "disabled"):
        return False
    return default


def _normalize_wake_mode(raw: Any) -> str:
    val = str(raw or "").strip().lower()
    if val in ("presenting", "display", "screen"):
        return "presenting"
    return "running"


def get_keep_awake_config(config_path: Optional[Path] = None) -> WakeGuardConfig:
    """Loads Wake Guard configuration from env vars and ~/.extra/config.json."""
    cfg_data: Dict[str, Any] = {}
    target_path = config_path or (Path.home() / ".extra" / "config.json")
    if target_path.exists():
        try:
            with open(target_path, "r", encoding="utf-8") as fh:
                loaded = json.load(fh)
            if isinstance(loaded, dict):
                cfg_data = loaded
        except Exception:
            cfg_data = {}

    env_enabled = os.environ.get("EXTRA_KEEP_AWAKE")
    if env_enabled is not None and env_enabled.strip() != "":
        enabled = _parse_bool(env_enabled, default=True)
        relay_keep_awake = enabled
    else:
        enabled = _parse_bool(cfg_data.get("keep_awake"), default=True)
        relay_keep_awake = _parse_bool(cfg_data.get("keep_awake_relay"), default=False)

    env_mode = os.environ.get("EXTRA_KEEP_AWAKE_MODE")
    if env_mode is not None and env_mode.strip() != "":
        mode = _normalize_wake_mode(env_mode)
    else:
        mode = _normalize_wake_mode(cfg_data.get("keep_awake_mode"))

    return WakeGuardConfig(enabled=enabled, relay_keep_awake=relay_keep_awake, mode=mode)


class WakeGuardController:
    """
    Reference-counted Wake Guard controller holding OS sleep inhibition inside a
    single dedicated daemon thread to guarantee thread affinity across calls.
    """

    def __init__(self) -> None:
        self._cond = threading.Condition()
        self._leases: Dict[str, str] = {}
        self._seq: int = 0
        self._applied_seq: int = 0
        self._thread: Optional[threading.Thread] = None
        self._worker_tid: Optional[int] = None
        self._active = False
        self._active_mode: Optional[str] = None
        self._last_error: Optional[str] = None

    def _desired_mode_locked(self) -> Optional[str]:
        if not self._leases:
            return None
        if any(m == "presenting" for m in self._leases.values()):
            return "presenting"
        return "running"

    def _ensure_worker_locked(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._thread = threading.Thread(
            target=self._worker_loop,
            daemon=True,
            name="ExtraWakeGuardWorker",
        )
        self._thread.start()

    @staticmethod
    def _open_wakepy_mode(mode_name: str) -> Any:
        from wakepy import keep

        if mode_name == "presenting":
            return keep.presenting(on_fail="pass")
        return keep.running(on_fail="pass")

    def _worker_loop(self) -> None:
        with self._cond:
            self._worker_tid = threading.get_ident()
        ctx: Any = None
        ctx_mode: Optional[str] = None

        try:
            while True:
                with self._cond:
                    while self._seq == self._applied_seq:
                        if not self._leases and ctx is None:
                            self._active = False
                            self._active_mode = None
                            self._thread = None
                            self._cond.notify_all()
                            return
                        self._cond.wait(timeout=1.0)
                    target_seq = self._seq
                    desired = self._desired_mode_locked()

                if desired != ctx_mode:
                    if ctx is not None:
                        try:
                            ctx.__exit__(None, None, None)
                        except Exception as ex:
                            logger.debug("Wake Guard exit warning: %s", ex)
                        ctx = None
                        ctx_mode = None

                    if desired is not None:
                        try:
                            candidate = self._open_wakepy_mode(desired)
                            candidate.__enter__()
                            ctx = candidate
                            ctx_mode = desired
                            with self._cond:
                                self._active = bool(getattr(candidate, "active", True))
                                self._active_mode = desired
                                self._last_error = None
                        except Exception as ex:
                            logger.debug("Wake Guard activation skipped: %s", ex)
                            with self._cond:
                                self._active = False
                                self._active_mode = None
                                self._last_error = str(ex)
                            ctx = None
                            ctx_mode = desired
                    else:
                        with self._cond:
                            self._active = False
                            self._active_mode = None

                with self._cond:
                    self._applied_seq = max(self._applied_seq, target_seq)
                    self._cond.notify_all()
                    if not self._leases and ctx is None and self._seq == self._applied_seq:
                        self._active = False
                        self._active_mode = None
                        self._thread = None
                        self._cond.notify_all()
                        return
        finally:
            if ctx is not None:
                try:
                    ctx.__exit__(None, None, None)
                except Exception:
                    pass
            with self._cond:
                self._active = False
                self._active_mode = None
                self._applied_seq = self._seq
                self._thread = None
                self._cond.notify_all()

    def acquire(
        self,
        lease_id: str,
        mode: Optional[str] = None,
        config_path: Optional[Path] = None,
        is_relay: bool = False,
    ) -> bool:
        """
        Acquires (or updates) a named wake-guard lease.
        Returns True if the lease was recorded under active configuration.
        """
        cfg = get_keep_awake_config(config_path=config_path)
        if not cfg.enabled:
            return False
        if is_relay and not cfg.relay_keep_awake:
            return False

        resolved_mode = _normalize_wake_mode(mode or cfg.mode)
        with self._cond:
            self._leases[lease_id] = resolved_mode
            self._seq += 1
            target_seq = self._seq
            self._ensure_worker_locked()
            self._cond.notify_all()
            self._cond.wait_for(lambda: self._applied_seq >= target_seq, timeout=2.0)
        return True

    def release(self, lease_id: str) -> bool:
        """Releases a named wake-guard lease if held."""
        with self._cond:
            if lease_id not in self._leases:
                return False
            self._leases.pop(lease_id, None)
            self._seq += 1
            target_seq = self._seq
            worker = self._thread
            self._cond.notify_all()
            self._cond.wait_for(lambda: self._applied_seq >= target_seq, timeout=2.0)
            should_join = not self._leases and worker is not None

        if should_join and worker is not None and worker.is_alive():
            worker.join(timeout=0.5)
        return True

    def release_all(self) -> int:
        """Immediately clears all wake-guard leases (e.g. panic killswitch or shutdown)."""
        with self._cond:
            count = len(self._leases)
            if count == 0 and not self._active and self._thread is None:
                return 0
            self._leases.clear()
            self._seq += 1
            target_seq = self._seq
            worker = self._thread
            self._cond.notify_all()
            if worker is not None:
                self._cond.wait_for(lambda: self._applied_seq >= target_seq, timeout=2.0)

        if worker is not None and worker.is_alive():
            worker.join(timeout=0.5)
        return count

    def sync_from_config(
        self,
        config_path: Optional[Path] = None,
        relay_running: Optional[bool] = None,
    ) -> Dict[str, Any]:
        """
        Reconciles active Wake Guard leases and power mode live against updated config.
        Handles enabling/disabling keep_awake_relay while connected as well as live mode switches.
        """
        cfg = get_keep_awake_config(config_path=config_path)
        if not cfg.enabled:
            self.release_all()
            return self.get_status()

        worker_to_join: Optional[threading.Thread] = None
        with self._cond:
            changed = False
            if "active_task" in self._leases and self._leases["active_task"] != cfg.mode:
                self._leases["active_task"] = cfg.mode
                changed = True

            if relay_running is True:
                if cfg.relay_keep_awake:
                    if self._leases.get("relay_tunnel") != cfg.mode:
                        self._leases["relay_tunnel"] = cfg.mode
                        changed = True
                elif "relay_tunnel" in self._leases:
                    self._leases.pop("relay_tunnel", None)
                    changed = True
            elif relay_running is False or not cfg.relay_keep_awake:
                if "relay_tunnel" in self._leases:
                    self._leases.pop("relay_tunnel", None)
                    changed = True
            elif "relay_tunnel" in self._leases and self._leases["relay_tunnel"] != cfg.mode:
                self._leases["relay_tunnel"] = cfg.mode
                changed = True

            if changed:
                self._seq += 1
                target_seq = self._seq
                if self._leases:
                    self._ensure_worker_locked()
                else:
                    worker_to_join = self._thread
                self._cond.notify_all()
                self._cond.wait_for(lambda: self._applied_seq >= target_seq, timeout=2.0)

        if worker_to_join is not None and worker_to_join.is_alive():
            worker_to_join.join(timeout=0.5)
        return self.get_status()

    def get_status(self) -> Dict[str, Any]:
        with self._cond:
            return {
                "active": self._active,
                "mode": self._active_mode,
                "leases": sorted(self._leases.keys()),
                "worker_thread_id": self._worker_tid,
                "last_error": self._last_error,
            }


_WAKE_GUARD: Optional[WakeGuardController] = None
_WAKE_GUARD_LOCK = threading.Lock()


def get_wake_guard() -> WakeGuardController:
    """Returns the process-wide WakeGuardController singleton."""
    global _WAKE_GUARD
    with _WAKE_GUARD_LOCK:
        if _WAKE_GUARD is None:
            _WAKE_GUARD = WakeGuardController()
        return _WAKE_GUARD


atexit.register(lambda: get_wake_guard().release_all())
