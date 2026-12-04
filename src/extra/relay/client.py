"""
Project Extra — Cloud Desktop Relay Client
Maintains a secure, outbound WebSocket link to the Extra Cloud Hub (AWS + Cloudflare).
Executes desktop automation commands dispatched by remote AI agents (e.g. ChatGPT)
directly on the physical glass without exposing any local inbound ports.
"""

import asyncio
import json
import logging
import os
import platform
import re
import secrets
import socket
import sys
import threading
import time
import urllib.parse
from typing import Any, Dict, Optional

logger = logging.getLogger("extra.relay")

DEFAULT_RELAY_URL = "wss://rf4v1b6vul.execute-api.ap-south-1.amazonaws.com/prod"
ACTION_DEDUP_TTL_SEC = 86400.0
_SAFE_ACTION_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,128}$")


def _account_scope_for_token(token: Optional[str]) -> str:
    """Derives a non-secret account scope identifier for persistent action deduplication."""
    import hashlib

    raw = (token or "anonymous").strip()
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


class PersistentActionDedupStore:
    """
    Disk-backed deduplication & cancellation store keyed by (account_scope, device_id, action_id).
    Survives WebSocket reconnects and full desktop client restarts for `ttl_sec` seconds.
    """

    def __init__(self, cache_path: Optional[Any] = None, ttl_sec: float = ACTION_DEDUP_TTL_SEC) -> None:
        from pathlib import Path

        self.cache_path = (
            Path(cache_path)
            if cache_path is not None
            else (Path.home() / ".extra" / "relay_action_cache.json")
        )
        self.ttl_sec = float(ttl_sec)
        self._lock = threading.Lock()
        self._entries: Dict[str, Dict[str, Any]] = {}
        self._load()

    @staticmethod
    def _make_key(account_scope: str, device_id: str, action_id: str) -> str:
        return f"{account_scope}:{device_id}:{action_id}"

    def _prune_expired_locked(self, now: Optional[float] = None) -> None:
        ts = time.time() if now is None else now
        expired = [k for k, v in self._entries.items() if float(v.get("expires_at", 0)) <= ts]
        for k in expired:
            self._entries.pop(k, None)

    def _load(self) -> None:
        try:
            if self.cache_path.exists():
                raw = json.loads(self.cache_path.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    self._entries = {str(k): v for k, v in raw.items() if isinstance(v, dict)}
                    self._prune_expired_locked()
        except Exception as exc:
            logger.debug("Ignoring unreadable relay action dedup cache: %s", exc)
            self._entries = {}

    def _flush_locked(self) -> None:
        self._prune_expired_locked()
        save_extra_config(self.cache_path, self._entries)

    def get(self, account_scope: str, device_id: str, action_id: str) -> Optional[Dict[str, Any]]:
        key = self._make_key(account_scope, device_id, action_id)
        with self._lock:
            self._prune_expired_locked()
            entry = self._entries.get(key)
            return dict(entry) if isinstance(entry, dict) else None

    def record(
        self,
        account_scope: str,
        device_id: str,
        action_id: str,
        *,
        status: str,
        result: Optional[Dict[str, Any]] = None,
        executed: bool = True,
        canceled: bool = False,
    ) -> None:
        key = self._make_key(account_scope, device_id, action_id)
        now = time.time()
        with self._lock:
            self._entries[key] = {
                "account_scope": account_scope,
                "device_id": device_id,
                "action_id": action_id,
                "status": status,
                "executed": executed,
                "canceled": canceled,
                "result": result,
                "updated_at": now,
                "expires_at": now + self.ttl_sec,
            }
            self._flush_locked()


DEFAULT_ALLOWED_RELAY_TOOLS = frozenset(
    {
        "extra_screenshot",
        "extra_click",
        "extra_click_element",
        "extra_mouse_move",
        "extra_type",
        "extra_hotkey",
        "extra_focus_window",
        "extra_snap_layout",
        "extra_scroll",
        "extra_drag",
        "extra_stroke",
        "extra_inspect_ui",
        "extra_batch_actions",
        "extra_subtask_run",
        "extra_soul_wait",
        "extra_indicate_status",
        "extra_task_start",
        "extra_task_complete",
        "extra_launch",
        "extra_confirm_modal",
        "extra_verify_state",
    }
)

DANGEROUS_REMOTE_TOOLS = frozenset(
    {
        "extra_execute_bridge",
        "extra_harness_run",
    }
)


def get_allowed_relay_tools() -> frozenset:
    """Returns the set of tools permitted for remote relay execution."""
    custom_env = os.environ.get("EXTRA_RELAY_ALLOWED_TOOLS")
    if custom_env:
        tools = {t.strip() for t in custom_env.split(",") if t.strip()}
    else:
        tools = set(DEFAULT_ALLOWED_RELAY_TOOLS)

    # Dangerous remote execution tools are permanently disabled over Cloud Relay
    for dangerous in DANGEROUS_REMOTE_TOOLS:
        tools.discard(dangerous)

    return frozenset(tools)


def get_default_device_name() -> str:
    """Returns a readable name for this workstation."""
    hostname = socket.gethostname()
    os_name = platform.system()
    return f"{hostname} ({os_name})"


def save_extra_config(cfg_path, cfg_data: Dict[str, Any]) -> None:
    """Persists client configuration atomically with owner-only permissions on POSIX."""
    from pathlib import Path

    target = Path(cfg_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    is_posix = sys.platform != "win32"
    if is_posix:
        try:
            os.chmod(target.parent, 0o700)
        except Exception:
            pass
    payload = json.dumps(cfg_data, indent=2)
    tmp_path = target.with_name(f".{target.name}.{os.getpid()}.{secrets.token_hex(6)}.tmp")
    try:
        if is_posix:
            fd = os.open(str(tmp_path), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(payload)
            os.chmod(tmp_path, 0o600)
        else:
            with open(tmp_path, "w", encoding="utf-8") as f:
                f.write(payload)
        os.replace(tmp_path, target)
    except Exception:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except Exception:
                pass
        raise


def get_persistent_device_id() -> str:
    """Returns a stable deterministic device_id persisted in ~/.extra/config.json."""
    import hashlib
    import uuid
    from pathlib import Path

    cfg_dir = Path.home() / ".extra"
    cfg_path = cfg_dir / "config.json"
    cfg = {}
    if cfg_path.exists():
        try:
            with open(cfg_path, "r", encoding="utf-8") as f:
                cfg = json.load(f)
            if isinstance(cfg, dict) and cfg.get("device_id"):
                return str(cfg["device_id"])
        except Exception:
            pass

    raw_hw = f"{uuid.getnode()}:{socket.gethostname()}:{platform.system()}"
    dev_id = "dev_" + hashlib.sha256(raw_hw.encode("utf-8")).hexdigest()[:12]
    try:
        if isinstance(cfg, dict):
            cfg["device_id"] = dev_id
            save_extra_config(cfg_path, cfg)
    except Exception:
        pass
    return dev_id


_CUSTOM_TOOL_EXECUTOR = None


_UPLOAD_SESSION = None


def get_upload_session():
    global _UPLOAD_SESSION
    if _UPLOAD_SESSION is None:
        try:
            import requests

            _UPLOAD_SESSION = requests.Session()
        except Exception:
            _UPLOAD_SESSION = None
    return _UPLOAD_SESSION


def register_tool_executor(executor_fn) -> None:
    """Registers an external tool executor callback (e.g. from MCP server or test harness)."""
    global _CUSTOM_TOOL_EXECUTOR
    _CUSTOM_TOOL_EXECUTOR = executor_fn


def generate_relay_safe_b64(file_path: str, max_b64_len: int = 18000) -> Optional[str]:
    """Generates an optimized, low-latency base64 thumbnail (< 18KB) compliant with AWS API Gateway 32KB frame limits."""
    if not file_path or not os.path.exists(file_path):
        return None
    try:
        import base64
        import io

        from PIL import Image

        im = Image.open(file_path)
        w, h = im.size
        for target_w, quality in [(640, 45), (512, 35), (400, 30), (320, 25)]:
            target_h = max(1, int(h * (target_w / w)))
            thumb = im.resize((target_w, target_h), Image.Resampling.BILINEAR)
            buf = io.BytesIO()
            thumb.save(buf, format="JPEG", quality=quality, optimize=True)
            b64 = base64.b64encode(buf.getvalue()).decode("utf-8")
            if len(b64) <= max_b64_len:
                return b64
        return b64
    except Exception:
        return None


async def execute_local_tool(
    tool_name: str,
    arguments: Optional[Dict[str, Any]] = None,
    action_id: Optional[str] = None,
    relay_token: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Executes an Extra tool locally on the glass and returns the outcome.
    Enforces a strict tool allowlist to prevent unauthorized remote code execution.
    """
    if not tool_name or not isinstance(tool_name, str):
        return {"success": False, "error": "Invalid or missing tool name."}

    # Block dunder methods, private functions, and reflection attempts
    if tool_name.startswith("_"):
        return {"success": False, "error": f"Tool '{tool_name}' is not permitted."}

    # Dangerous remote tools (bridge code execution, arbitrary CLI harnesses) are permanently forbidden
    if tool_name in DANGEROUS_REMOTE_TOOLS:
        logger.warning(
            "Remote tool execution rejected: '%s' is permanently disabled over Cloud Relay", tool_name
        )
        return {
            "success": False,
            "error": f"Security Policy Violation: Tool '{tool_name}' is permanently restricted from remote cloud execution.",
        }

    # Enforce strict remote execution allowlist
    allowed_tools = get_allowed_relay_tools()
    if tool_name not in allowed_tools:
        logger.warning("Remote tool execution rejected: '%s' is not in ALLOWED_RELAY_TOOLS", tool_name)
        return {
            "success": False,
            "error": f"Security Policy Violation: Tool '{tool_name}' is restricted from remote cloud execution.",
        }

    try:
        safe_args = dict(arguments) if isinstance(arguments, dict) else {}

        # 0. Clean routing and auth metadata keys defensively
        for meta_k in (
            "relay_key",
            "relay_token",
            "key",
            "token",
            "sandbox",
            "device_id",
            "user_id",
            "auth",
            "authorization",
        ):
            safe_args.pop(meta_k, None)

        # 1. Pluggable tool executor callback (decoupled from mcp.server)
        if _CUSTOM_TOOL_EXECUTOR is not None:
            if asyncio.iscoroutinefunction(_CUSTOM_TOOL_EXECUTOR):
                res = await _CUSTOM_TOOL_EXECUTOR(tool_name, safe_args)
            else:
                res = await asyncio.to_thread(_CUSTOM_TOOL_EXECUTOR, tool_name, safe_args)
            outcome = {"success": True, "result": res}
        else:
            # 2. Lazy fallback to extra.mcp.server
            from extra.mcp import server as mcp_server

            # Map tool names to native implementations
            tool_func = getattr(mcp_server, tool_name, None)
            if not tool_func or not callable(tool_func):
                return {"success": False, "error": f"Tool '{tool_name}' not found on local Extra engine."}

            # Filter arguments to match the tool function signature
            import inspect

            sig = inspect.signature(tool_func)
            has_varkw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values())
            if not has_varkw:
                valid_params = set(sig.parameters.keys())
                safe_args = {k: v for k, v in safe_args.items() if k in valid_params}

            # Handle async vs sync tool calls without blocking the relay event loop
            if asyncio.iscoroutinefunction(tool_func):
                res = await tool_func(**safe_args)
            else:
                res = await asyncio.to_thread(tool_func, **safe_args)

            outcome = {"success": True, "result": res}

        # Cloud Relay Invariant: Remote cloud agents (e.g. ChatGPT on chatgpt.com) run on external
        # servers and have zero access to the local workstation filesystem (C:\Users\...).
        # Upload full native-resolution screenshot (1366x768 / 1920x1080) to S3 via Cloud Hub HTTP API,
        # keeping the WebSocket frame lightweight (~1.5KB) to strictly comply with AWS 32KB frame limits.
        if tool_name == "extra_screenshot" and isinstance(outcome.get("result"), dict):
            inner_res = outcome["result"]
            fp = inner_res.get("file_path")
            raw_act_id = str(action_id or "")
            act_id = (
                raw_act_id if _SAFE_ACTION_ID_RE.fullmatch(raw_act_id) else f"act_{secrets.token_hex(16)}"
            )

            def _upload_screenshot_sync() -> bool:
                if not fp or not os.path.exists(fp):
                    return False
                try:
                    import io
                    import urllib.request

                    from PIL import Image

                    im = Image.open(fp)
                    w, h = im.size
                    inner_res["width"] = w
                    inner_res["height"] = h
                    inner_res["desktop_resolution"] = f"{w}x{h}"

                    buf = io.BytesIO()
                    im.save(buf, format="JPEG", quality=82, optimize=True)
                    img_data = buf.getvalue()

                    safe_q_id = urllib.parse.quote(act_id, safe="")
                    up_url = f"https://extra.yantraos.com/api/action/upload?action_id={safe_q_id}"
                    up_headers = {
                        "Content-Type": "image/jpeg",
                        "User-Agent": "Extra-Client/0.4.4",
                    }
                    if relay_token and relay_token != "anonymous":
                        up_headers["Authorization"] = f"Bearer {relay_token}"
                        up_headers["X-Extra-Passkey"] = relay_token

                    def _apply_upload_payload(raw_json: Any, via: str) -> bool:
                        if not isinstance(raw_json, dict) or not raw_json.get("success", True):
                            return False
                        s3_key = str(raw_json.get("s3_key") or "").strip()
                        if s3_key:
                            inner_res["s3_image_key"] = s3_key
                        img_url = str(raw_json.get("image_url") or "").strip()
                        if img_url:
                            inner_res["image_url"] = img_url
                        if not s3_key and not img_url:
                            return False
                        logger.info(
                            "Uploaded full-resolution screenshot (%sx%s, %s bytes) via %s.",
                            w,
                            h,
                            len(img_data),
                            via,
                        )
                        return True

                    session = get_upload_session()
                    if session is not None:
                        up_resp = session.post(up_url, data=img_data, headers=up_headers, timeout=6)
                        if up_resp.status_code == 200:
                            try:
                                resp_json = up_resp.json()
                            except Exception:
                                resp_json = {}
                            return _apply_upload_payload(resp_json, "persistent session")
                    else:
                        up_req = urllib.request.Request(
                            up_url, data=img_data, headers=up_headers, method="POST"
                        )
                        with urllib.request.urlopen(up_req, timeout=6) as up_resp:
                            if up_resp.status == 200:
                                try:
                                    resp_json = json.loads(up_resp.read().decode("utf-8"))
                                except Exception:
                                    resp_json = {}
                                return _apply_upload_payload(resp_json, "urllib")
                except Exception as ex:
                    logger.debug("Full-res screenshot upload failed, falling back to safe thumbnail: %s", ex)
                return False

            uploaded = await asyncio.to_thread(_upload_screenshot_sync)

            # Fallback only if S3 upload failed
            if not uploaded and not inner_res.get("screenshot_base64") and fp:
                safe_b64 = await asyncio.to_thread(generate_relay_safe_b64, fp, 18000)
                if safe_b64:
                    inner_res["screenshot_base64"] = safe_b64
                    inner_res["is_compressed_relay_thumbnail"] = True

        return outcome
    except Exception as e:
        logger.error("Error executing local tool %s: %s", tool_name, e)
        return {"success": False, "error": str(e)}


async def _run_relay_loop_inner(
    hub_url: str = DEFAULT_RELAY_URL,
    token: str = "anonymous",
    device_id: Optional[str] = None,
    device_name: Optional[str] = None,
    reconnect_delay: float = 3.0,
    on_state_change: Optional[Any] = None,
    stop_event: Optional[Any] = None,
    dedup_cache_path: Optional[Any] = None,
    dedup_ttl_sec: float = ACTION_DEDUP_TTL_SEC,
) -> None:
    """
    Main background event loop maintaining the outbound WebSocket relay.
    Supports graceful termination, persistent action deduplication across reconnect/restart,
    and honest pre-execution vs in-flight cancellation semantics.
    """
    import websockets

    if not device_id:
        device_id = get_persistent_device_id()

    if not device_name:
        device_name = get_default_device_name()

    from pathlib import Path

    dedup_store = PersistentActionDedupStore(cache_path=dedup_cache_path, ttl_sec=dedup_ttl_sec)
    in_flight_tasks: Dict[str, asyncio.Task] = {}
    executing_started: set[str] = set()
    canceled_before_start: set[str] = set()
    active_ws: Dict[str, Any] = {"ws": None}
    halted_disabled = False

    def _build_result_frame(act_id: str, outcome: Dict[str, Any], deduplicated: bool = False) -> str:
        resp: Dict[str, Any] = {
            "action": "result",
            "action_id": act_id,
            "device_id": device_id,
            "result": outcome,
            "deduplicated": deduplicated,
            "timestamp": int(time.time() * 1000),
        }
        raw_payload = json.dumps(resp)
        # Hard Guard: AWS API Gateway drops connections if frame > 32,768 bytes (Error 1009)
        if len(raw_payload.encode("utf-8")) > 30000:
            inner = resp.get("result", {}).get("result", {})
            if isinstance(inner, dict) and "screenshot_base64" in inner:
                inner["screenshot_base64"] = (
                    "[Image omitted: exceeded 30KB frame limit. Use extra_inspect_ui]"
                )
            raw_payload = json.dumps(resp)
        return raw_payload

    async def _send_safe(ws_conn: Any, payload_str: str) -> None:
        target_ws = active_ws.get("ws") or ws_conn
        if target_ws is None:
            return
        try:
            await target_ws.send(payload_str)
        except Exception as send_err:
            logger.warning(
                "Failed sending relay frame (will rely on persistent dedup cache on retry): %s", send_err
            )

    async def _execute_once_and_persist(
        ws_conn: Any,
        act_id: str,
        t_name: str,
        t_args: Dict[str, Any],
        acct_scope: str,
        tok_snapshot: Optional[str],
    ) -> None:
        try:
            if act_id in canceled_before_start:
                canceled_res = {
                    "success": False,
                    "status": "canceled",
                    "canceled": True,
                    "executed": False,
                    "error": "Action was canceled before execution.",
                }
                dedup_store.record(
                    acct_scope,
                    device_id,
                    act_id,
                    status="canceled",
                    result=canceled_res,
                    executed=False,
                    canceled=True,
                )
                await _send_safe(ws_conn, _build_result_frame(act_id, canceled_res))
                return

            executing_started.add(act_id)
            try:
                outcome = await execute_local_tool(
                    t_name,
                    t_args,
                    action_id=act_id,
                    relay_token=tok_snapshot,
                )
            except Exception as exec_err:
                logger.exception("Unhandled error in relay tool execution for %s (%s)", t_name, act_id)
                outcome = {"success": False, "error": str(exec_err)}

            # Persist BEFORE sending so delayed ack or transport drop never loses outcome
            dedup_store.record(
                acct_scope,
                device_id,
                act_id,
                status="completed",
                result=outcome,
                executed=True,
                canceled=False,
            )
            await _send_safe(ws_conn, _build_result_frame(act_id, outcome))
            logger.info("Completed action %s: success=%s", act_id, outcome.get("success"))
            print(f"[ACTION] Completed: {t_name} (success={outcome.get('success')})", flush=True)
        finally:
            in_flight_tasks.pop(act_id, None)
            executing_started.discard(act_id)

    current_token: Optional[str] = token
    while not (stop_event and stop_event.is_set()):
        try:
            # Dynamically check if ~/.extra/config.json has an updated passkey or offline mode
            try:
                cfg_path = Path.home() / ".extra" / "config.json"
                if cfg_path.exists():
                    with open(cfg_path, "r", encoding="utf-8") as f:
                        disk_cfg = json.load(f)
                    if disk_cfg.get("is_local_mode", False):
                        logger.info("Local air-gapped mode active; halting relay loop.")
                        halted_disabled = True
                        if on_state_change:
                            try:
                                on_state_change("disabled", None)
                            except Exception:
                                pass
                        break
                    disk_token = disk_cfg.get("relay_token")
                    if disk_token and disk_token != "anonymous" and len(disk_token) > 10:
                        current_token = disk_token
            except Exception:
                pass

            if stop_event and stop_event.is_set():
                break

            account_scope = _account_scope_for_token(current_token)
            params = {
                "token": current_token,
                "device_id": device_id,
                "device_name": device_name,
            }
            encoded_url = f"{hub_url}?{urllib.parse.urlencode(params)}"
            logger.info("Connecting to Extra Cloud Hub: %s...", hub_url)
            print(f"[*] Connecting to Extra Cloud Hub ({device_name})...", flush=True)
            if on_state_change:
                try:
                    on_state_change("connecting", None)
                except Exception:
                    pass

            async with websockets.connect(encoded_url) as ws:
                active_ws["ws"] = ws
                banner = f"""
==================================================================
  [EXTRA] Desktop Relay Active - Connected to Cloud Hub
==================================================================
  [*] Hub:            {hub_url}
  [*] Device:         {device_name}
  [*] Status:         Online & Listening for ChatGPT actions
------------------------------------------------------------------
  >> ChatGPT can now automate this desktop in real time.
  Press Ctrl+C to disconnect.
==================================================================
"""
                print(banner, flush=True)
                logger.info("Connected to relay hub successfully as %s", device_name)
                if on_state_change:
                    try:
                        on_state_change("connected", None)
                    except Exception:
                        pass

                last_ping_time = time.time()
                while not (stop_event and stop_event.is_set()):
                    try:
                        # Short timeout to allow timely checking of stop_event and concurrent cancel frames
                        message_raw = await asyncio.wait_for(ws.recv(), timeout=0.5)
                        data = json.loads(message_raw)

                        action = data.get("action")
                        if action == "cancel":
                            target_id = str(data.get("action_id") or "").strip()
                            if not target_id:
                                continue
                            cached = dedup_store.get(account_scope, device_id, target_id)
                            if cached and cached.get("status") == "completed":
                                ack = {
                                    "action": "cancel_ack",
                                    "action_id": target_id,
                                    "device_id": device_id,
                                    "status": "already_completed",
                                    "canceled": False,
                                    "effect_known": True,
                                    "executed": True,
                                }
                            elif target_id in in_flight_tasks or target_id in executing_started:
                                ack = {
                                    "action": "cancel_ack",
                                    "action_id": target_id,
                                    "device_id": device_id,
                                    "status": "completion_unknown",
                                    "canceled": False,
                                    "effect_known": False,
                                    "executed": False,
                                    "error": "Action is already executing; side effect cannot be safely rolled back.",
                                }
                            else:
                                canceled_before_start.add(target_id)
                                canceled_res = {
                                    "success": False,
                                    "status": "canceled",
                                    "canceled": True,
                                    "executed": False,
                                    "error": "Action canceled before execution.",
                                }
                                dedup_store.record(
                                    account_scope,
                                    device_id,
                                    target_id,
                                    status="canceled",
                                    result=canceled_res,
                                    executed=False,
                                    canceled=True,
                                )
                                ack = {
                                    "action": "cancel_ack",
                                    "action_id": target_id,
                                    "device_id": device_id,
                                    "status": "canceled",
                                    "canceled": True,
                                    "effect_known": True,
                                    "executed": False,
                                }
                            await _send_safe(ws, json.dumps(ack))
                            continue

                        if action == "execute":
                            action_id = str(data.get("action_id") or f"act_{secrets.token_hex(12)}")
                            tool_name = str(data.get("tool") or "")
                            tool_args = data.get("arguments", {})

                            # 1. Persistent deduplication across reconnect & restart
                            cached = dedup_store.get(account_scope, device_id, action_id)
                            if cached and isinstance(cached.get("result"), dict):
                                logger.info(
                                    "Deduplicating replay for action_id=%s (status=%s)",
                                    action_id,
                                    cached.get("status"),
                                )
                                await _send_safe(
                                    ws, _build_result_frame(action_id, cached["result"], deduplicated=True)
                                )
                                continue

                            # 2. Canceled before dispatch started
                            if action_id in canceled_before_start:
                                canceled_res = {
                                    "success": False,
                                    "status": "canceled",
                                    "canceled": True,
                                    "executed": False,
                                    "error": "Action was canceled before execution.",
                                }
                                await _send_safe(
                                    ws, _build_result_frame(action_id, canceled_res, deduplicated=True)
                                )
                                continue

                            # 3. Currently in-flight: never spawn a second concurrent execution
                            if action_id in in_flight_tasks and not in_flight_tasks[action_id].done():
                                logger.info(
                                    "Suppressing duplicate execute frame for in-flight action_id=%s",
                                    action_id,
                                )
                                continue

                            logger.info("Executing remote tool: %s (%s)", tool_name, action_id)
                            print(f"[ACTION] Received: {tool_name} -> executing on glass...", flush=True)
                            task = asyncio.create_task(
                                _execute_once_and_persist(
                                    ws,
                                    action_id,
                                    tool_name,
                                    tool_args,
                                    account_scope,
                                    current_token,
                                )
                            )
                            in_flight_tasks[action_id] = task

                    except asyncio.TimeoutError:
                        if stop_event and stop_event.is_set():
                            break
                        now = time.time()
                        if now - last_ping_time > 20.0:
                            try:
                                pong_waiter = await ws.ping()
                                await asyncio.wait_for(pong_waiter, timeout=8.0)
                                await ws.send(json.dumps({"action": "ping", "device_id": device_id}))
                                last_ping_time = now
                            except Exception:
                                logger.warning("Heartbeat ping timed out, reconnecting...")
                                break

        except (websockets.ConnectionClosed, ConnectionResetError, OSError) as e:
            if stop_event and stop_event.is_set():
                logger.info("Relay loop interrupted by stop_event during connection.")
                break
            logger.warning("Relay connection lost: %s. Reconnecting in %ss...", e, reconnect_delay)
            print(f"[!] Connection dropped. Reconnecting in {reconnect_delay}s...", flush=True)
            if on_state_change:
                try:
                    on_state_change("reconnecting", str(e))
                except Exception:
                    pass
            # Interruptible delay
            delay_end = time.time() + reconnect_delay
            while time.time() < delay_end:
                if stop_event and stop_event.is_set():
                    break
                await asyncio.sleep(0.2)
        except asyncio.CancelledError:
            logger.info("Relay loop cancelled, shutting down.")
            break
        except Exception as e:
            if stop_event and stop_event.is_set():
                break
            # Guard against running after event loop closed
            try:
                loop = asyncio.get_running_loop()
                if loop.is_closed():
                    break
            except RuntimeError:
                break

            err_str = str(e)
            if "403" in err_str:
                logger.warning(
                    "Relay connection rejected (HTTP 403 Forbidden). Token may be invalid, rotated, or fleet machine limit reached."
                )
                print(
                    f"[!] Relay connection rejected (HTTP 403 Forbidden: invalid key or fleet limit reached). Rechecking local config in {reconnect_delay}s...",
                    flush=True,
                )
            else:
                logger.error("Unexpected error in relay loop: %s", e)
                print(f"[!] Relay error: {e}. Reconnecting in {reconnect_delay}s...", flush=True)
            if on_state_change:
                try:
                    on_state_change("reconnecting", err_str)
                except Exception:
                    pass
            # Interruptible delay
            delay_end = time.time() + reconnect_delay
            while time.time() < delay_end:
                if stop_event and stop_event.is_set():
                    break
                try:
                    await asyncio.sleep(0.2)
                except Exception:
                    break

    # Sovereign air-gap termination: wipe sensitive token reference and emit stopped/disabled state
    current_token = None
    active_ws["ws"] = None
    if on_state_change:
        try:
            on_state_change("disabled" if halted_disabled else "stopped", None)
        except Exception:
            pass


async def run_relay_loop(
    hub_url: str = DEFAULT_RELAY_URL,
    token: str = "anonymous",
    device_id: Optional[str] = None,
    device_name: Optional[str] = None,
    reconnect_delay: float = 3.0,
    on_state_change: Optional[Any] = None,
    stop_event: Optional[Any] = None,
    dedup_cache_path: Optional[Any] = None,
    dedup_ttl_sec: float = ACTION_DEDUP_TTL_SEC,
) -> None:
    """Runs the outbound WebSocket relay while managing an opt-in relay Wake Guard lease."""
    try:
        from extra.core.platform.power import get_wake_guard

        get_wake_guard().acquire("relay_tunnel", is_relay=True)
    except Exception:
        pass
    try:
        await _run_relay_loop_inner(
            hub_url=hub_url,
            token=token,
            device_id=device_id,
            device_name=device_name,
            reconnect_delay=reconnect_delay,
            on_state_change=on_state_change,
            stop_event=stop_event,
            dedup_cache_path=dedup_cache_path,
            dedup_ttl_sec=dedup_ttl_sec,
        )
    finally:
        try:
            from extra.core.platform.power import get_wake_guard

            get_wake_guard().release("relay_tunnel")
        except Exception:
            pass


def start_relay(
    hub_url: str = DEFAULT_RELAY_URL,
    token: str = "anonymous",
    device_id: Optional[str] = None,
    device_name: Optional[str] = None,
) -> None:
    """Synchronous entry point to start the relay event loop."""
    try:
        asyncio.run(
            run_relay_loop(
                hub_url=hub_url,
                token=token,
                device_id=device_id,
                device_name=device_name,
            )
        )
    except KeyboardInterrupt:
        print("\n[*] Disconnected from Extra Cloud Hub. Goodbye!", flush=True)
