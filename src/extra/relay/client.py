"""
Project Extra — Cloud Desktop Relay Client
Maintains a secure, outbound WebSocket link to the Extra Cloud Hub (AWS + Cloudflare).
Executes desktop automation commands dispatched by remote AI agents (e.g. ChatGPT)
directly on the physical glass without exposing any local inbound ports.
"""

import asyncio
import inspect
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
import unicodedata
import urllib.parse
from typing import Any, Dict, Optional

logger = logging.getLogger("extra.relay")

DEFAULT_RELAY_URL = "wss://rf4v1b6vul.execute-api.ap-south-1.amazonaws.com/prod"
ACTION_DEDUP_TTL_SEC = 86400.0
WS_KEEPALIVE_INTERVAL_SEC = 45.0
STATUS_HEARTBEAT_INTERVAL_SEC = 180.0
RELAY_SCREENSHOT_MAX_EDGE = 1920
RELAY_SCREENSHOT_JPEG_QUALITY = 70
_SAFE_ACTION_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,128}$")

# Stable reason codes the hub puts at the start of a `$connect` reject body,
# e.g. "[fleet_full] Forbidden: Fleet limit reached (1/1 machines paired)...".
RELAY_REJECT_MESSAGES: Dict[str, str] = {
    "invalid_key": (
        "This relay key isn't recognized. Run `extra key` on this computer, "
        "or sign in again in the Extra app."
    ),
    "fleet_full": (
        "Your plan's device limit is full. Remove an unused computer at "
        "https://extra.yantraos.com/dashboard, then this computer connects automatically."
    ),
    "account_inactive": "This Extra account isn't active. Sign in at https://extra.yantraos.com/dashboard.",
    "auth_required": (
        "No relay key is configured. Sign in in the Extra app or run `extra connect --key <key>`."
    ),
}
_REJECT_CODE_RE = re.compile(r"^\s*\[([a-z_]+)\]\s*")
# A raw reject body is shown in the console, logs, last_error and /api/relay/status.
RELAY_REJECT_TEXT_MAX_CHARS = 300
# Only this much of the body is examined; the shown text is capped at RELAY_REJECT_TEXT_MAX_CHARS.
_REJECT_BODY_SCAN_CHARS = 16384
# Terminal escape sequences: CSI (ESC [ or 0x9B ... final byte), OSC (ESC ] ... BEL/ST), 2-byte ESC codes.
_TERMINAL_ESCAPE_RE = re.compile(
    r"(?:\x1b\[|\x9b)[0-?]*[ -/]*[@-~]|(?:\x1b\]|\x9d)[^\x07\x1b\x9c]*(?:\x07|\x1b\\|\x9c)?|\x1b[@-Z\\-_]"
)


def _sanitize_reject_text(text: str, limit: int = RELAY_REJECT_TEXT_MAX_CHARS) -> str:
    """
    Makes hub-supplied text safe to print and store: removes terminal escape sequences
    and control/format characters, folds whitespace to single spaces and caps the length.
    """
    text = _TERMINAL_ESCAPE_RE.sub("", text[:_REJECT_BODY_SCAN_CHARS])
    kept = []
    for ch in text:
        if ch.isspace():
            kept.append(" ")
        elif not unicodedata.category(ch).startswith("C"):
            kept.append(ch)
    clean = " ".join("".join(kept).split())
    if len(clean) > limit:
        clean = clean[: limit - 3].rstrip() + "..."
    return clean


# Same value as extra.core.platform.base.NO_INTERACTIVE_DESKTOP (not imported to keep this module light).
NO_INTERACTIVE_DESKTOP = "no_interactive_desktop"


def describe_relay_rejection(status_code: Optional[int], body: Any) -> tuple[Optional[str], str]:
    """
    Maps a rejected WebSocket handshake to `(reason_code, user_message)`.

    A body starting with a known `[code]` yields that code and its next-step message.
    Anything else yields `(None, <raw body>)`, or the HTTP status when the body is empty.
    The raw body is sanitized and capped at RELAY_REJECT_TEXT_MAX_CHARS characters.
    """
    if isinstance(body, (bytes, bytearray)):
        text = bytes(body[: _REJECT_BODY_SCAN_CHARS * 4]).decode("utf-8", errors="replace")
    else:
        text = str(body or "")
    text = _sanitize_reject_text(text)
    match = _REJECT_CODE_RE.match(text)
    if match and match.group(1) in RELAY_REJECT_MESSAGES:
        code = match.group(1)
        return code, RELAY_REJECT_MESSAGES[code]
    if text:
        return None, text
    return None, f"HTTP {status_code}" if status_code is not None else "Connection rejected"


def _state_callback_takes_code(callback: Any) -> bool:
    """True when `callback` accepts a third positional argument (the hub reject reason code)."""
    try:
        params = inspect.signature(callback).parameters.values()
    except (TypeError, ValueError):
        return False
    positional = 0
    for param in params:
        if param.kind == inspect.Parameter.VAR_POSITIONAL:
            return True
        if param.kind in (inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD):
            positional += 1
    return positional >= 3


def _adapt_state_callback(callback: Optional[Any]) -> Optional[Any]:
    """
    Wraps an `on_state_change` callback so the relay loop can always call it as
    `(state, error, code)`, where `code` is the hub reject reason code or None.

    The code is passed only to callbacks that take a third positional argument;
    `(state, error)` callbacks keep receiving two arguments.
    """
    if callback is None:
        return None
    takes_code = _state_callback_takes_code(callback)

    def _emit(state: str, error: Optional[str] = None, code: Optional[str] = None) -> Any:
        if takes_code:
            return callback(state, error, code)
        return callback(state, error)

    return _emit


def _encode_relay_screenshot_jpeg(
    image_path: str,
    max_edge: int = RELAY_SCREENSHOT_MAX_EDGE,
    quality: int = RELAY_SCREENSHOT_JPEG_QUALITY,
) -> tuple[bytes, int, int]:
    """
    Encodes a local screenshot into an upload-optimized JPEG while returning the
    original physical desktop dimensions `(width, height)` for coordinate mapping.
    """
    import io

    from PIL import Image

    with Image.open(image_path) as im:
        orig_w, orig_h = im.size
        work = im
        if max(orig_w, orig_h) > max_edge:
            scale = max_edge / float(max(orig_w, orig_h))
            new_size = (max(1, int(round(orig_w * scale))), max(1, int(round(orig_h * scale))))
            work = im.resize(new_size, Image.Resampling.LANCZOS)
        if work.mode != "RGB":
            work = work.convert("RGB")
        buf = io.BytesIO()
        work.save(buf, format="JPEG", quality=quality, optimize=True)
        return buf.getvalue(), orig_w, orig_h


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
        "extra_request_approval",
    }
)


_BRIDGE_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")


def handle_bridge_approval_frame(data: Dict[str, Any]) -> Dict[str, Any]:
    """Handles inbound `bridge.approval_decision` / `bridge.approval_resolved` WS frames."""
    from extra.core.security.approval_gate import get_approval_gate

    approval_id = str(data.get("approval_id") or "").strip()
    if not approval_id:
        return {"handled": False, "error": "missing_approval_id"}
    raw_decision = data.get("decision")
    if not raw_decision and "approved" in data:
        raw_decision = "approved" if bool(data.get("approved")) else "denied"
    resolved_via = str(data.get("resolved_via") or "telegram").strip() or "telegram"
    resolved = get_approval_gate().resolve(approval_id, str(raw_decision or ""), resolved_via=resolved_via)
    return {
        "handled": True,
        "approval_id": approval_id,
        "decision": str(raw_decision or ""),
        "resolved_via": resolved_via,
        "resolved": resolved,
    }


_MAX_BRIDGE_WS_FRAME_BYTES = 30000


def _build_bridge_workflow_result_frame(outcome: Dict[str, Any], device_id: str) -> str:
    """Serializes bridge.workflow_result strictly within API Gateway's 32KB WebSocket limit."""
    ts_ms = int(time.time() * 1000)
    payload: Dict[str, Any] = {
        "action": "bridge.workflow_result",
        "trigger_id": outcome.get("trigger_id"),
        "slug": outcome.get("slug"),
        "device_id": device_id,
        "result": outcome,
        "timestamp": ts_ms,
    }
    raw = json.dumps(payload, default=str)
    if len(raw.encode("utf-8")) <= _MAX_BRIDGE_WS_FRAME_BYTES:
        return raw

    compact_receipt = outcome.get("execution_receipt")
    if isinstance(compact_receipt, dict):
        compact_receipt = {
            "receipt_hash": compact_receipt.get("receipt_hash"),
            "status": compact_receipt.get("status"),
            "actions_count": compact_receipt.get("actions_count"),
        }
    compact_result: Dict[str, Any] = {
        "success": bool(outcome.get("success", False)),
        "trigger_id": outcome.get("trigger_id"),
        "slug": outcome.get("slug"),
        "status": str(outcome.get("status") or ""),
        "llm_tokens_used": int(outcome.get("llm_tokens_used", 0) or 0),
        "truncated": True,
    }
    if outcome.get("error"):
        compact_result["error"] = str(outcome["error"])[:500]
    if compact_receipt:
        compact_result["execution_receipt"] = compact_receipt

    compact_payload = {
        "action": "bridge.workflow_result",
        "trigger_id": outcome.get("trigger_id"),
        "slug": outcome.get("slug"),
        "device_id": device_id,
        "result": compact_result,
        "timestamp": ts_ms,
    }
    return json.dumps(compact_payload, default=str)


_BRIDGE_TRIGGER_LOCK = threading.Lock()


def execute_bridge_workflow_trigger_sync(
    data: Dict[str, Any],
    workflow_runner: Optional[Any] = None,
) -> Dict[str, Any]:
    """
    Executes a deterministic $0 workflow trigger from Cloud Messaging Bridge on a worker thread
    and emits a single P1.1 Chained Execution Receipt.
    """
    from pathlib import Path

    from extra.core.metrics.receipts import finalize_execution_receipt, start_task_receipt_baseline

    trigger_id = str(data.get("trigger_id") or f"trg_{secrets.token_hex(6)}")
    slug = str(data.get("slug") or "").strip().lower()
    is_byok_prompt = bool(data.get("byok_mode")) and bool(str(data.get("prompt") or "").strip()) and not slug
    if is_byok_prompt:
        if workflow_runner is None:
            return {
                "success": False,
                "trigger_id": trigger_id,
                "slug": "",
                "status": "byok_runner_unavailable",
                "error": "BYOK prompt runner is not configured on this workstation.",
                "llm_tokens_used": 0,
            }
    elif not slug or not _BRIDGE_SLUG_RE.fullmatch(slug):
        return {
            "success": False,
            "trigger_id": trigger_id,
            "status": "invalid_workflow_slug",
            "error": "Workflow trigger requires a valid deterministic workflow slug.",
            "llm_tokens_used": 0,
        }

    start_ts = time.monotonic()

    def _emit_fallback_receipt(
        summary: str, success: bool, status_code: str, actions_count: int
    ) -> Dict[str, Any]:
        start_task_receipt_baseline(
            task_name=f"Workflow: {slug}",
            task_objective=f"Deterministic bridge trigger ({slug})",
        )
        return finalize_execution_receipt(
            summary=summary,
            success=success,
            status=status_code,
            duration_sec=round(time.monotonic() - start_ts, 3),
            actions_count=actions_count,
            tools_used=["bridge.trigger_workflow"],
        )

    with _BRIDGE_TRIGGER_LOCK:
        try:
            runner_obj = workflow_runner
            if runner_obj is None:
                try:
                    from extra.core.workflows.runner import WorkflowRunner  # type: ignore[import-not-found]

                    runner_obj = WorkflowRunner()
                except ImportError:
                    runner_obj = None

            if runner_obj is None:
                flow_path = Path.home() / ".extra" / "skills" / slug / "flow.json"
                status_code = "workflow_not_found" if not flow_path.is_file() else "workflows_unavailable"
                err_msg = (
                    f"Workflow '{slug}' not found at {flow_path}."
                    if not flow_path.is_file()
                    else "Deterministic WorkflowRunner module is not available."
                )
                receipt = _emit_fallback_receipt(
                    f"Workflow '{slug}' did not execute ({status_code})",
                    False,
                    status_code,
                    0,
                )
                return {
                    "success": False,
                    "trigger_id": trigger_id,
                    "slug": slug,
                    "status": status_code,
                    "error": err_msg,
                    "llm_tokens_used": 0,
                    "execution_receipt": receipt,
                }

            if callable(runner_obj):
                run_out = runner_obj(
                    slug=slug, trigger_id=trigger_id, source=str(data.get("source") or "bridge")
                )
            else:
                run_out = runner_obj.run_slug(slug, trigger_id=trigger_id)

            ok = bool(run_out.get("success", True)) if isinstance(run_out, dict) else bool(run_out)
            status_label = (
                str(run_out.get("status") or ("completed" if ok else "failed"))
                if isinstance(run_out, dict)
                else ("completed" if ok else "failed")
            )
            out: Dict[str, Any] = dict(run_out) if isinstance(run_out, dict) else {"success": ok}
            receipt = out.get("execution_receipt")
            if not isinstance(receipt, dict):
                if out.get("receipt_hash"):
                    receipt = {
                        "receipt_hash": str(out.get("receipt_hash") or ""),
                        "status": status_label,
                        "actions_count": int(out.get("steps_executed", 1) or 0),
                    }
                else:
                    receipt = _emit_fallback_receipt(
                        f"Deterministic workflow '{slug}' ({status_label})",
                        ok,
                        status_label,
                        int(run_out.get("steps_executed", 1)) if isinstance(run_out, dict) else 1,
                    )
            out.setdefault("success", ok)
            out["trigger_id"] = trigger_id
            out["slug"] = slug
            out["status"] = status_label
            out["llm_tokens_used"] = 0
            out["execution_receipt"] = receipt
            if not out.get("receipt_hash") and isinstance(receipt, dict) and receipt.get("receipt_hash"):
                out["receipt_hash"] = receipt["receipt_hash"]
            return out
        except Exception as exc:
            receipt = _emit_fallback_receipt(f"Workflow '{slug}' failed: {exc}", False, "failed", 0)
            return {
                "success": False,
                "trigger_id": trigger_id,
                "slug": slug,
                "status": "failed",
                "error": str(exc),
                "llm_tokens_used": 0,
                "execution_receipt": receipt,
            }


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
        fd = os.open(str(tmp_path), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(payload)
        if is_posix:
            os.chmod(tmp_path, 0o600)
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

        # Structured session-state failure from either path (registered executor or local
        # engine): report it as the action's outcome instead of wrapping it as a success.
        if isinstance(res, dict) and res.get("error_code") == NO_INTERACTIVE_DESKTOP:
            return dict(res)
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
                    import urllib.request

                    img_data, w, h = _encode_relay_screenshot_jpeg(fp)
                    inner_res["width"] = w
                    inner_res["height"] = h
                    inner_res["desktop_resolution"] = f"{w}x{h}"

                    safe_q_id = urllib.parse.quote(act_id, safe="")
                    up_url = f"https://extra.yantraos.com/api/action/upload?action_id={safe_q_id}"
                    up_headers = {
                        "Content-Type": "image/jpeg",
                        "User-Agent": "Extra-Client/0.4.6",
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
        if getattr(e, "code", None) == NO_INTERACTIVE_DESKTOP and callable(getattr(e, "to_dict", None)):
            # extra.core.platform.base.NoInteractiveDesktopError (matched by code to keep this module light)
            logger.warning("Local tool %s: no interactive desktop (%s)", tool_name, getattr(e, "reason", ""))
            return e.to_dict()
        logger.error("Error executing local tool %s: %s", tool_name, e)
        return {"success": False, "error": str(e)}


async def _run_relay_loop_inner(
    hub_url: str = DEFAULT_RELAY_URL,
    token: Optional[str] = None,
    device_id: Optional[str] = None,
    device_name: Optional[str] = None,
    reconnect_delay: float = 3.0,
    on_state_change: Optional[Any] = None,
    stop_event: Optional[Any] = None,
    dedup_cache_path: Optional[Any] = None,
    dedup_ttl_sec: float = ACTION_DEDUP_TTL_SEC,
    on_sender_change: Optional[Any] = None,
) -> None:
    """
    Main background event loop maintaining the outbound WebSocket relay.
    Supports graceful termination, persistent action deduplication across reconnect/restart,
    and honest pre-execution vs in-flight cancellation semantics.
    """
    import websockets

    # websockets>=14 exports InvalidStatus (handshake rejected; carries status + body).
    # Resolve it from the module object so a stand-in module without it never matches.
    invalid_status_cls = getattr(websockets, "InvalidStatus", None) or type(
        "_NoInvalidStatus", (Exception,), {}
    )
    # Always callable as (state, error, code); 2-argument callbacks still get (state, error).
    on_state_change = _adapt_state_callback(on_state_change)

    if not device_id:
        device_id = get_persistent_device_id()

    if not device_name:
        device_name = get_default_device_name()

    from pathlib import Path

    dedup_store = PersistentActionDedupStore(cache_path=dedup_cache_path, ttl_sec=dedup_ttl_sec)
    in_flight_tasks: Dict[str, asyncio.Task] = {}
    bridge_trigger_tasks: Dict[str, asyncio.Task] = {}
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
                ws_loop = asyncio.get_running_loop()

                def _threadsafe_send_json(frame_payload: Dict[str, Any], loop_ref: Any = ws_loop) -> bool:
                    target = active_ws.get("ws")
                    if target is None or loop_ref.is_closed():
                        return False
                    try:
                        frame_str = json.dumps(frame_payload, default=str)
                        asyncio.run_coroutine_threadsafe(_send_safe(target, frame_str), loop_ref)
                        return True
                    except Exception:
                        return False

                if on_sender_change:
                    try:
                        on_sender_change(_threadsafe_send_json)
                    except Exception:
                        pass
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
                last_status_ping_time = last_ping_time
                while not (stop_event and stop_event.is_set()):
                    now = time.time()
                    if now - last_ping_time >= WS_KEEPALIVE_INTERVAL_SEC:
                        try:
                            pong_waiter = await ws.ping()
                            await asyncio.wait_for(pong_waiter, timeout=8.0)
                            last_ping_time = now
                        except Exception:
                            logger.warning("Heartbeat ping timed out, reconnecting...")
                            break
                    if now - last_status_ping_time >= STATUS_HEARTBEAT_INTERVAL_SEC:
                        try:
                            await ws.send(json.dumps({"action": "ping", "device_id": device_id}))
                            last_status_ping_time = now
                        except Exception:
                            logger.warning("Status heartbeat send failed, reconnecting...")
                            break

                    try:
                        # Short timeout to allow timely checking of stop_event and concurrent cancel frames
                        message_raw = await asyncio.wait_for(ws.recv(), timeout=0.5)
                        try:
                            data = json.loads(message_raw)
                        except (json.JSONDecodeError, ValueError, TypeError) as parse_err:
                            logger.warning("Ignoring malformed WebSocket frame: %s", parse_err)
                            continue
                        if not isinstance(data, dict):
                            continue

                        action = data.get("action")
                        if action in ("bridge.approval_decision", "bridge.approval_resolved"):
                            handle_bridge_approval_frame(data)
                            continue

                        if action in ("bridge.trigger_workflow", "workflow.trigger"):
                            trig_id = str(data.get("trigger_id") or f"trg_{secrets.token_hex(6)}").strip()
                            data = dict(data)
                            data["trigger_id"] = trig_id
                            cached_trg = dedup_store.get(account_scope, device_id, f"trg:{trig_id}")
                            if cached_trg and isinstance(cached_trg.get("result"), dict):
                                await _send_safe(
                                    ws, _build_bridge_workflow_result_frame(cached_trg["result"], device_id)
                                )
                                continue
                            existing_t = bridge_trigger_tasks.get(trig_id)
                            if existing_t is not None and not existing_t.done():
                                continue

                            async def _run_bridge_trigger(
                                ws_ref: Any,
                                frame_data: Dict[str, Any],
                                t_id: str,
                                acct_sc: str,
                            ) -> None:
                                try:
                                    outcome = await asyncio.to_thread(
                                        execute_bridge_workflow_trigger_sync, frame_data
                                    )
                                    dedup_store.record(
                                        acct_sc,
                                        device_id,
                                        f"trg:{t_id}",
                                        status=str(outcome.get("status") or "completed"),
                                        result=outcome,
                                        executed=bool(outcome.get("success", False)),
                                        canceled=False,
                                    )
                                    reply_frame = _build_bridge_workflow_result_frame(outcome, device_id)
                                    await _send_safe(ws_ref, reply_frame)
                                finally:
                                    bridge_trigger_tasks.pop(t_id, None)

                            bridge_trigger_tasks[trig_id] = asyncio.create_task(
                                _run_bridge_trigger(ws, data, trig_id, account_scope)
                            )
                            continue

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
                        continue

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
            reject_code: Optional[str] = None
            if isinstance(e, invalid_status_cls):
                response = getattr(e, "response", None)
                status_code = getattr(response, "status_code", None)
                reject_code, reject_msg = describe_relay_rejection(
                    status_code, getattr(response, "body", b"")
                )
                err_str = f"{reject_code}: {reject_msg}" if reject_code else reject_msg
                logger.warning(
                    "Relay connection rejected (HTTP %s, code=%s): %s",
                    status_code,
                    reject_code or "none",
                    reject_msg,
                )
                print(
                    f"[!] Relay connection rejected (HTTP {status_code}): {reject_msg} "
                    f"Rechecking local config in {reconnect_delay}s...",
                    flush=True,
                )
            else:
                logger.error("Unexpected error in relay loop: %s", e)
                print(f"[!] Relay error: {e}. Reconnecting in {reconnect_delay}s...", flush=True)
            if on_state_change:
                try:
                    # The reason code travels as its own value; err_str is display text only.
                    on_state_change("reconnecting", err_str, reject_code)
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
        finally:
            active_ws["ws"] = None
            if on_sender_change:
                try:
                    on_sender_change(None)
                except Exception:
                    pass

    # Cancel any background workflow trigger tasks before shutdown
    for _bt_task in list(bridge_trigger_tasks.values()):
        if not _bt_task.done():
            _bt_task.cancel()
    bridge_trigger_tasks.clear()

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
    token: Optional[str] = None,
    device_id: Optional[str] = None,
    device_name: Optional[str] = None,
    reconnect_delay: float = 3.0,
    on_state_change: Optional[Any] = None,
    stop_event: Optional[Any] = None,
    dedup_cache_path: Optional[Any] = None,
    dedup_ttl_sec: float = ACTION_DEDUP_TTL_SEC,
    on_sender_change: Optional[Any] = None,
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
            on_sender_change=on_sender_change,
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
