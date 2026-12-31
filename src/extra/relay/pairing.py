"""
Project Extra — RFC 8628-Style Phone-to-Desktop QR Pairing Helper (P1.3).

Shared by both CLI (`extra connect --qr`) and Cockpit Desktop App (`/api/extra/pairing/*`).
"""

from __future__ import annotations

import io
import json
import os
import platform
import socket
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Callable, Dict, Optional, Tuple

from extra.relay.client import get_persistent_device_id, save_extra_config

DEFAULT_PAIRING_API_BASE = "https://extra.yantraos.com"


def get_pairing_api_base(api_base: Optional[str] = None) -> str:
    base = (
        api_base
        or os.environ.get("EXTRA_PAIRING_API_URL")
        or os.environ.get("EXTRA_API_URL")
        or DEFAULT_PAIRING_API_BASE
    )
    return base.rstrip("/")


def _post_json(url: str, payload: Dict[str, Any], timeout: float = 10.0) -> Tuple[int, Dict[str, Any]]:
    body = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=body,
        headers={
            "Content-Type": "application/json",
            "User-Agent": "Extra-Client/0.4.7",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8")
            return resp.status, (json.loads(raw) if raw else {})
    except urllib.error.HTTPError as http_err:
        raw_err = http_err.read().decode("utf-8", errors="replace") if http_err.fp else ""
        try:
            parsed = json.loads(raw_err) if raw_err else {}
        except json.JSONDecodeError:
            parsed = {"success": False, "error": raw_err or str(http_err)}
        return http_err.code, parsed


def request_pairing_code(
    device_name: Optional[str] = None,
    platform_name: Optional[str] = None,
    device_id: Optional[str] = None,
    api_base: Optional[str] = None,
) -> Dict[str, Any]:
    """Requests a short-lived RFC 8628 device/user code pair from Extra Cloud Hub."""
    base = get_pairing_api_base(api_base)
    resolved_name = device_name or socket.gethostname()
    resolved_platform = platform_name or f"{platform.system()} {platform.release()}".strip()
    resolved_device_id = device_id or get_persistent_device_id()

    status_code, data = _post_json(
        f"{base}/api/auth/pairing-code",
        {
            "device_name": resolved_name,
            "platform": resolved_platform,
            "device_id": resolved_device_id,
        },
    )
    if status_code != 200 or not data.get("success"):
        raise RuntimeError(data.get("error") or f"Pairing request failed (HTTP {status_code})")
    return data


def poll_pairing_exchange(
    user_code: str,
    device_code: str,
    api_base: Optional[str] = None,
) -> Tuple[int, Dict[str, Any]]:
    """Polls Cloud Hub once to check approval status or claim the issued relay_token."""
    base = get_pairing_api_base(api_base)
    return _post_json(
        f"{base}/api/auth/pairing-exchange",
        {"user_code": user_code, "device_code": device_code},
    )


def persist_paired_credentials(
    exchange_data: Dict[str, Any],
    cfg_path: Optional[Path] = None,
) -> str:
    """Persists approved relay credentials atomically into ~/.extra/config.json."""
    target = cfg_path or (Path.home() / ".extra" / "config.json")
    cfg: Dict[str, Any] = {}
    if target.exists():
        try:
            loaded = json.loads(target.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                cfg = loaded
        except Exception:
            cfg = {}

    relay_token = str(exchange_data.get("relay_token") or "").strip()
    if not relay_token:
        raise ValueError("Missing relay_token in approved pairing response")

    cfg["relay_token"] = relay_token
    cfg["is_local_mode"] = False
    if exchange_data.get("device_id"):
        cfg["device_id"] = exchange_data["device_id"]
    if exchange_data.get("user_id"):
        cfg["user_id"] = exchange_data["user_id"]
    if exchange_data.get("email"):
        cfg["email"] = exchange_data["email"]
    if exchange_data.get("plan"):
        cfg["plan"] = exchange_data["plan"]

    save_extra_config(target, cfg)
    return relay_token


def render_terminal_qr(url: str) -> str:
    """Renders a compact QR code for terminal display using pure-Python `segno`."""
    import segno

    qr = segno.make_qr(url)
    buf = io.StringIO()
    try:
        qr.terminal(out=buf, compact=True, border=1)
        return buf.getvalue()
    except Exception:
        # Pure ASCII fallback for legacy non-Unicode consoles
        lines = []
        for row in qr.matrix:
            lines.append("".join("##" if cell else "  " for cell in row))
        return "\n".join(lines) + "\n"


def run_cli_qr_pairing(
    device_name: Optional[str] = None,
    api_base: Optional[str] = None,
    sleep_fn: Callable[[float], None] = time.sleep,
    cfg_path: Optional[Path] = None,
) -> Optional[Dict[str, Any]]:
    """
    Runs interactive CLI QR pairing end-to-end:
    1. Requests pairing code & prints terminal QR + visual match digits
    2. Polls /api/auth/pairing-exchange honoring `interval` and `slow_down`
    3. Saves credentials atomically and returns the approved exchange payload
    """
    code_info = request_pairing_code(device_name=device_name, api_base=api_base)
    user_code = str(code_info["user_code"])
    device_code = str(code_info["device_code"])
    confirm_code = str(code_info.get("confirm_code") or "")
    verify_complete = str(code_info.get("verification_uri_complete") or code_info.get("verification_uri"))
    verify_uri = str(code_info.get("verification_uri") or "https://extra.yantraos.com/dashboard")
    expires_in = int(code_info.get("expires_in") or 300)
    interval = max(2, int(code_info.get("interval") or 3))

    print("\n" + "=" * 65, flush=True)
    print(" EXTRA PHONE-TO-DESKTOP QR CONNECT", flush=True)
    print("=" * 65, flush=True)
    print("  1. Scan this QR code with your phone camera (or open link below):\n", flush=True)
    try:
        print(render_terminal_qr(verify_complete), end="", flush=True)
    except ImportError:
        print(
            "  (QR rendering unavailable: run `pip install segno`. Open the link below instead.)", flush=True
        )
    except UnicodeEncodeError:
        import segno

        qr = segno.make_qr(verify_complete)
        for row in qr.matrix:
            print("  " + "".join("##" if cell else "  " for cell in row), flush=True)
    print(f"\n  Pairing URL:   {verify_complete}", flush=True)
    print(f"  Dashboard:     {verify_uri}", flush=True)
    print(f"  Pairing Code:  {user_code}", flush=True)
    if confirm_code:
        print(f"  Match Digits:  {confirm_code}  (verify this matches your browser)", flush=True)
    print(f"\n  Waiting up to {expires_in // 60} min for phone approval (Ctrl+C to cancel)...", flush=True)
    print("=" * 65 + "\n", flush=True)

    deadline = time.monotonic() + expires_in
    while time.monotonic() < deadline:
        sleep_fn(float(interval))
        try:
            status_code, payload = poll_pairing_exchange(
                user_code=user_code,
                device_code=device_code,
                api_base=api_base,
            )
        except (urllib.error.URLError, TimeoutError, OSError):
            continue
        p_status = str(payload.get("status") or "")
        if status_code == 200 and p_status == "approved":
            persist_paired_credentials(payload, cfg_path=cfg_path)
            print(f"[OK] Workstation paired as {payload.get('email') or 'Extra Operator'}!", flush=True)
            return payload
        if status_code == 202 and p_status == "slow_down":
            interval = max(interval + 2, int(payload.get("interval") or (interval + 2)))
            continue
        if status_code == 202 or p_status == "authorization_pending":
            continue
        if status_code == 410 or p_status == "expired_token":
            print("[!] Pairing code expired before approval. Run 'extra connect --qr' again.", flush=True)
            return None
        if status_code in (400, 403, 404, 409):
            print(f"[!] Pairing failed: {payload.get('error') or p_status}", flush=True)
            return None

    print("[!] Pairing timed out waiting for approval.", flush=True)
    return None
