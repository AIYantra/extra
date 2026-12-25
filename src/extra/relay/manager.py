"""
Project Extra — Background Cloud Relay Lifecycle Manager.
Maintains persistent outbound WebSocket connectivity for remote AI agents (ChatGPT, Claude)
without requiring manual terminal executions of `extra connect`.
"""

import asyncio
import json
import logging
import threading
import time
from pathlib import Path
from typing import Any, Dict, Optional

from extra.relay.client import (
    DEFAULT_RELAY_URL,
    RELAY_REJECT_MESSAGES,
    get_default_device_name,
    run_relay_loop,
    save_extra_config,
)

logger = logging.getLogger("extra.relay.manager")

_MANAGER_INSTANCE: Optional["RelayManager"] = None
_MANAGER_LOCK = threading.Lock()


class RelayManager:
    """
    Thread-safe singleton managing the outbound WebSocket relay tunnel.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._thread: Optional[threading.Thread] = None
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._running = False
        self._status = "stopped"  # stopped, stopping, connecting, connected, reconnecting, disabled
        self._token: Optional[str] = None
        self._device_name: str = get_default_device_name()
        self._hub_url: str = DEFAULT_RELAY_URL
        self._last_heartbeat: float = 0.0
        self._last_error: Optional[str] = None
        # Hub reject reason code (invalid_key, fleet_full, ...); None unless the last error carried one.
        self._last_error_code: Optional[str] = None
        self._stop_event: threading.Event = threading.Event()
        self._offline_requested: bool = False
        self._offline_persisted: Optional[bool] = None
        self._join_timeout: float = 2.0
        self._ws_sender: Optional[Any] = None

    @staticmethod
    def _thread_is_alive(thread_obj: Optional[Any]) -> bool:
        """Returns True only when a worker thread genuinely reports is_alive() is True."""
        if thread_obj is None:
            return False
        try:
            return thread_obj.is_alive() is True
        except Exception:
            return False

    @classmethod
    def get_instance(cls) -> "RelayManager":
        global _MANAGER_INSTANCE
        with _MANAGER_LOCK:
            if _MANAGER_INSTANCE is None:
                _MANAGER_INSTANCE = cls()
            return _MANAGER_INSTANCE

    def _set_sender(
        self,
        sender_fn: Optional[Any],
        source_thread: Optional[threading.Thread] = None,
    ) -> None:
        with self._lock:
            if source_thread is not None and self._thread is not None and source_thread is not self._thread:
                return
            self._ws_sender = sender_fn

    def send_json_nonblocking(self, payload: Dict[str, Any]) -> bool:
        """Thread-safely schedules an outbound JSON frame onto the live WebSocket loop."""
        with self._lock:
            sender = self._ws_sender
        if not callable(sender):
            return False
        try:
            return bool(sender(payload))
        except Exception:
            return False

    def _clear_last_error_locked(self) -> None:
        """Drops the last connect error and hub reject code. Caller holds self._lock."""
        self._last_error = None
        self._last_error_code = None

    def _state_callback(
        self,
        state: str,
        error: Optional[str] = None,
        code: Optional[str] = None,
        source_thread: Optional[threading.Thread] = None,
    ) -> None:
        with self._lock:
            # Stale thread guard: ignore callbacks from older, superseded worker threads
            if source_thread is not None and self._thread is not None and source_thread is not self._thread:
                logger.debug("Discarding state callback '%s' from superseded worker thread", state)
                return
            if self._status == "stopping" and state != "stopped":
                logger.debug("Ignoring late state '%s' while relay worker is stopping", state)
                return
            if state == "stopped":
                if source_thread is None or self._thread is None or source_thread is self._thread:
                    self._status = "disabled" if self._offline_requested else "stopped"
                    self._clear_last_error_locked()
                return
            self._status = state
            if state == "connected":
                self._last_heartbeat = time.time()
                self._clear_last_error_locked()
            elif state == "disabled":
                self._clear_last_error_locked()
            elif state == "reconnecting":
                self._last_error = error
                # The relay loop passes the reason code as its own value; it is never parsed from `error`.
                self._last_error_code = code if code in RELAY_REJECT_MESSAGES else None
            # "connecting" keeps the previous error and reason code, so a hub reject stays
            # visible while the loop retries.

    def auto_start_if_configured(self) -> bool:
        """
        Reads local configuration (~/.extra/config.json).
        If user is signed in with a valid relay token and not in local-only mode,
        starts the background relay automatically.
        """
        try:
            cfg_path = Path.home() / ".extra" / "config.json"
            if not cfg_path.exists():
                return False

            with open(cfg_path, "r", encoding="utf-8") as f:
                data = json.load(f)

            if data.get("is_local_mode", False):
                with self._lock:
                    self._status = "disabled"
                    self._clear_last_error_locked()
                logger.info("Local air-gapped mode active; cloud relay not started.")
                return False

            token = data.get("relay_token")
            if token and token != "anonymous" and len(token) > 10:
                logger.info("Auto-starting cloud relay with stored credentials...")
                return self.start(token=token)

            return False
        except Exception as e:
            logger.warning("Error reading config for auto-start: %s", e)
            return False

    def is_running(self) -> bool:
        """Returns True if the background relay worker thread is currently active."""
        with self._lock:
            return self._running

    def _stop_locked(self) -> None:
        if self._thread_is_alive(self._thread):
            self._status = "stopping"
            self._running = True
        else:
            self._status = "disabled" if self._offline_requested else "stopped"
            self._running = False
        # A stop ends the connect attempts, so their last error and reject code no longer apply.
        self._clear_last_error_locked()
        self._stop_event.set()

    def start(
        self, token: Optional[str] = None, device_name: Optional[str] = None, force: bool = False
    ) -> bool:
        """
        Starts the background WebSocket relay tunnel.
        """
        # Explicit empty token check: caller explicitly provided an empty/blank token -> reject and stay stopped
        if token is not None and not str(token).strip():
            with self._lock:
                if not self._thread_is_alive(self._thread):
                    self._status = "stopped"
                    self._running = False
                self._last_error = "No relay passkey configured. Please sign in to connect to Cloud Hub."
                self._last_error_code = None
            return False

        clean_token = token.strip() if (token and isinstance(token, str) and token.strip()) else None
        old_thread: Optional[threading.Thread] = None
        with self._lock:
            self._offline_persisted = None
            if self._status == "stopping" and self._thread_is_alive(self._thread):
                old_thread = self._thread

        if (
            old_thread is not None
            and self._thread_is_alive(old_thread)
            and threading.current_thread() != old_thread
        ):
            try:
                old_thread.join(timeout=self._join_timeout)
            except Exception:
                pass

        old_thread = None
        with self._lock:
            if self._thread_is_alive(self._thread) and self._status == "stopping":
                self._status = "stopping"
                self._running = True
                self._last_error = "Previous relay worker is still stopping; cannot start overlapping worker."
                self._last_error_code = None
                logger.warning("Refusing RelayManager.start(): previous worker thread has not exited yet.")
                return False

            token_changed = clean_token is not None and self._token is not None and clean_token != self._token
            if clean_token:
                self._token = clean_token
            elif not self._token or not self._token.strip():
                # Try reading from config.json
                try:
                    cfg_path = Path.home() / ".extra" / "config.json"
                    if cfg_path.exists():
                        with open(cfg_path, "r", encoding="utf-8") as f:
                            disk_data = json.load(f)
                            if disk_data.get("is_local_mode", False) and not force:
                                logger.info("Local air-gapped mode active; cloud relay start rejected.")
                                self._status = "disabled"
                                self._clear_last_error_locked()
                                return False
                            t_disk = disk_data.get("relay_token")
                            if t_disk and isinstance(t_disk, str) and t_disk.strip():
                                self._token = t_disk.strip()
                except Exception:
                    pass

            if not self._token or self._token == "anonymous":
                self._status = "stopped"
                self._last_error = "No relay passkey configured. Please sign in to connect to Cloud Hub."
                self._last_error_code = None
                return False

            if device_name:
                self._device_name = device_name

            is_active = bool(self._running and self._thread_is_alive(self._thread))

            # Idempotency guard: Reuse healthy active tunnel with unchanged token
            if is_active and not token_changed and not force and self._status in ("connecting", "connected"):
                logger.info(
                    "RelayManager already active and healthy (status=%s). Reusing connection.",
                    self._status,
                )
                return True

            if is_active:
                logger.info(
                    "RelayManager restarting tunnel (token_changed=%s, status=%s)...",
                    token_changed,
                    self._status,
                )
                self._offline_requested = False
                self._stop_locked()
                old_thread = self._thread

        if (
            old_thread is not None
            and self._thread_is_alive(old_thread)
            and threading.current_thread() != old_thread
        ):
            try:
                old_thread.join(timeout=self._join_timeout)
            except Exception:
                pass

        with self._lock:
            if self._thread_is_alive(self._thread):
                self._status = "stopping"
                self._running = True
                self._last_error = "Previous relay worker is still stopping; cannot start overlapping worker."
                self._last_error_code = None
                logger.warning("Refusing RelayManager.start(): previous worker thread has not exited yet.")
                return False

            if not self._token or self._token == "anonymous":
                self._status = "stopped"
                self._last_error = "No relay passkey configured. Please sign in to connect to Cloud Hub."
                self._last_error_code = None
                return False

            self._offline_requested = False
            self._stop_event = threading.Event()
            self._running = True
            self._status = "connecting"
            self._last_error = None
            self._last_error_code = None

            worker_thread = None
            current_stop_event = self._stop_event

            def _worker() -> None:
                nonlocal worker_thread
                worker_thread = threading.current_thread()
                self._loop = asyncio.new_event_loop()
                asyncio.set_event_loop(self._loop)
                try:
                    logger.info("Relay worker loop active for device %s", self._device_name)
                    try:
                        from extra.core.platform.power import get_wake_guard

                        get_wake_guard().acquire("relay_tunnel", is_relay=True)
                    except Exception:
                        pass
                    self._loop.run_until_complete(
                        run_relay_loop(
                            hub_url=self._hub_url,
                            token=self._token,  # type: ignore
                            device_name=self._device_name,
                            on_state_change=lambda st, err, code=None: self._state_callback(
                                st, err, code, source_thread=worker_thread
                            ),
                            stop_event=current_stop_event,
                            on_sender_change=lambda fn: self._set_sender(fn, source_thread=worker_thread),
                        )
                    )
                except Exception as ex:
                    logger.error("Relay worker loop exited with exception: %s", ex)
                    with self._lock:
                        if self._thread is None or self._thread is worker_thread:
                            self._last_error = str(ex)
                            self._last_error_code = None
                finally:
                    try:
                        from extra.core.platform.power import get_wake_guard

                        get_wake_guard().release("relay_tunnel")
                    except Exception:
                        pass
                    with self._lock:
                        # Only clear/transition if this worker has not been superseded
                        if self._thread is None or self._thread is worker_thread:
                            self._running = False
                            self._thread = None
                            self._ws_sender = None
                            self._status = "disabled" if self._offline_requested else "stopped"
                    if self._loop and not self._loop.is_closed():
                        try:
                            self._loop.close()
                        except Exception:
                            pass

            self._thread = threading.Thread(
                target=_worker,
                daemon=True,
                name="Extra-CloudRelay-Daemon",
            )
            worker_thread = self._thread
            self._thread.start()
            return True

    def stop(self, timeout: Optional[float] = None) -> bool:
        """
        Gracefully disconnects and terminates the background relay loop.
        Keeps status='stopping' and returns False if worker remains alive past join timeout.
        """
        wait_timeout = self._join_timeout if timeout is None else float(timeout)
        with self._lock:
            cur_thread = self._thread
            self._stop_locked()

        if cur_thread and self._thread_is_alive(cur_thread) and threading.current_thread() != cur_thread:
            try:
                cur_thread.join(timeout=wait_timeout)
            except Exception:
                pass

        with self._lock:
            if cur_thread and self._thread_is_alive(cur_thread):
                self._status = "stopping"
                self._running = True
                logger.warning(
                    "RelayManager stop timed out after %.2fs; worker still stopping.", wait_timeout
                )
                return False
            if self._thread is cur_thread:
                self._thread = None
            self._running = False
            self._status = "disabled" if self._offline_requested else "stopped"
        logger.info("RelayManager stopped successfully.")
        return True

    def set_offline_mode_detailed(self, timeout: Optional[float] = None) -> Dict[str, Any]:
        """
        Stops active relay session and persists is_local_mode=True.
        Distinguishes current-session shutdown from durable preference persistence.
        """
        with self._lock:
            self._offline_requested = True
            self._token = None
        session_stopped = self.stop(timeout=timeout)
        with self._lock:
            if self._thread_is_alive(self._thread):
                self._status = "stopping"
                self._running = True
            else:
                self._status = "disabled"
                self._running = False

        persisted = False
        persistence_error: Optional[str] = None
        try:
            cfg_path = Path.home() / ".extra" / "config.json"
            cfg_data: Dict[str, Any] = {}
            if cfg_path.exists():
                with open(cfg_path, "r", encoding="utf-8") as f:
                    cfg_data = json.load(f)
            cfg_data["is_local_mode"] = True
            save_extra_config(cfg_path, cfg_data)
            persisted = True
        except Exception as exc:
            persistence_error = str(exc)
            logger.error("Failed to persist offline mode preference: %s", exc)

        with self._lock:
            self._offline_persisted = persisted
            if persistence_error:
                self._last_error = f"Offline preference save failed: {persistence_error}"
                self._last_error_code = None

        return {
            "session_stopped": session_stopped,
            "persisted": persisted,
            "offline_persisted": persisted,
            "error": persistence_error,
            "status": self.get_status(),
        }

    def set_offline_mode(self) -> bool:
        """
        Enforces sovereign air-gapped offline mode, clearing tokens and severing tunnels.
        Returns True only when both current session stopped and preference persisted durably.
        """
        outcome = self.set_offline_mode_detailed()
        return bool(outcome["session_stopped"] and outcome["persisted"])

    def get_status(self) -> Dict[str, Any]:
        """
        Returns full telemetry regarding active relay connectivity.
        """
        with self._lock:
            real_alive = self._thread_is_alive(self._thread)
            is_alive = bool(
                real_alive
                or (
                    self._running
                    and self._thread is not None
                    and not isinstance(self._thread, threading.Thread)
                )
            )
            effective_status = (
                self._status
                if is_alive
                else ("disabled" if self._status == "disabled" or self._offline_requested else "stopped")
            )
            connected = is_alive and effective_status == "connected"
            has_token = bool(self._token and self._token != "anonymous")

            return {
                "running": is_alive,
                "status": effective_status,
                "connected": connected,
                "stopping": effective_status == "stopping",
                "offline_persisted": self._offline_persisted,
                "token_configured": has_token,
                "device_name": self._device_name,
                "hub_url": self._hub_url,
                "cloud_mcp_url": None,
                "cloud_sse_url": "https://extra.yantraos.com/sse",
                "last_heartbeat": self._last_heartbeat,
                "last_error": self._last_error,
                "last_error_code": self._last_error_code,
                "timestamp": time.time(),
            }

    def ping(self) -> Dict[str, Any]:
        """
        Tests round-trip reachability to the AWS cloud hub and reports local tunnel status.
        """
        with self._lock:
            local_connected = bool(self._running and self._status == "connected")

        start = time.perf_counter()
        try:
            import urllib.request

            # Health probe against HTTPS endpoint
            req = urllib.request.Request(
                "https://extra.yantraos.com/health",
                headers={"User-Agent": "Extra-Desktop/0.4.7"},
            )
            with urllib.request.urlopen(req, timeout=4.0) as resp:
                elapsed_ms = round((time.perf_counter() - start) * 1000, 1)
                return {
                    "ok": resp.status in (200, 204),
                    "status_code": resp.status,
                    "latency_ms": elapsed_ms,
                    "cloud_reachable": True,
                    "connected": local_connected,
                }
        except Exception as e:
            elapsed_ms = round((time.perf_counter() - start) * 1000, 1)
            return {
                "ok": False,
                "latency_ms": elapsed_ms,
                "cloud_reachable": False,
                "connected": local_connected,
                "error": str(e),
            }
