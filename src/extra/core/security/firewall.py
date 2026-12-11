"""
Project Extra — Local Action Firewall & Guardrails (P1.4).

Evaluates desktop launches, browser navigations, input dispatches, and bulk
destructive file operations against configurable allow/block policy in <1 ms,
logging sanitized security events to `~/.extra/logs/firewall_audit.jsonl`.
"""

from __future__ import annotations

import json
import os
import secrets
import time
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from threading import Lock
from typing import Any, Dict, List, Optional
from urllib.parse import urlparse

from extra.core.metrics.sanitizer import ZeroPiiSanitizer

VALID_FIREWALL_MODES = ("enforce", "audit", "off")

DEFAULT_BLOCKED_PROCESSES: List[str] = [
    "1password.exe",
    "1password",
    "bitwarden.exe",
    "bitwarden",
    "keepass.exe",
    "keepassxc.exe",
    "lastpass.exe",
    "regedit.exe",
    "cmdkey.exe",
    "control.exe",
]

DEFAULT_BLOCKED_TITLE_PATTERNS: List[str] = [
    "1password",
    "bitwarden",
    "keepass",
    "proton pass",
    "credential manager",
    "windows security",
]

DEFAULT_FIREWALL_CONFIG: Dict[str, Any] = {
    "mode": "enforce",
    "blocked_processes": list(DEFAULT_BLOCKED_PROCESSES),
    "blocked_title_patterns": list(DEFAULT_BLOCKED_TITLE_PATTERNS),
    "blocked_domains": [],
    "confirm_delete_threshold": 5,
}

_AUDIT_LOCK = Lock()


@dataclass(frozen=True)
class FirewallDecision:
    """Result of evaluating an action against the Local Action Firewall."""

    allowed: bool
    mode: str
    reason: str = ""
    matched_rule: str = ""
    action_taken: str = "allow"

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


def get_firewall_path(config_path: Optional[Path] = None) -> Path:
    if config_path is not None:
        return Path(config_path)
    env_path = os.environ.get("EXTRA_FIREWALL_PATH")
    if env_path:
        return Path(env_path)
    return Path.home() / ".extra" / "firewall.json"


def get_firewall_audit_path(audit_path: Optional[Path] = None) -> Path:
    if audit_path is not None:
        path = Path(audit_path)
    else:
        path = Path.home() / ".extra" / "logs" / "firewall_audit.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def _normalize_domain(host_or_url: str) -> str:
    raw = str(host_or_url or "").strip().strip('"').strip("'")
    if not raw:
        return ""
    # Unwrap browser CLI flags such as --app=https://example.com or --url=example.com
    if raw.startswith("-") and "=" in raw:
        raw = raw.split("=", 1)[1].strip().strip('"').strip("'")
    if not raw:
        return ""
    candidate = raw if "://" in raw else f"https://{raw}"
    try:
        parsed = urlparse(candidate)
        host = (parsed.hostname or "").strip().rstrip(".").lower()
    except Exception:
        host = raw.split("/")[0].split(":")[0].strip().rstrip(".").lower()
    if not host:
        return ""
    try:
        return host.encode("idna").decode("ascii").lower()
    except Exception:
        return host


def extract_url_candidates(args: Optional[List[Any]]) -> List[str]:
    """Extracts URL and domain-like arguments from process CLI args, including --flag=URL."""
    urls: List[str] = []
    for item in args or []:
        s = str(item or "").strip().strip('"').strip("'")
        if not s:
            continue
        val = s.split("=", 1)[1].strip().strip('"').strip("'") if (s.startswith("-") and "=" in s) else s
        if not val or val.startswith("-"):
            continue
        # Match explicit schemes or dotted host-like args (skip local file paths with backslashes)
        if "://" in val or (
            "." in val and "\\" not in val and not val.startswith(("/", ".")) and " " not in val
        ):
            urls.append(val)
    return urls


def _normalize_process_tokens(proc_or_path: str) -> set[str]:
    raw = str(proc_or_path or "").strip().strip('"').strip("'")
    if not raw:
        return set()
    base = Path(raw.replace("\\", "/")).name.lower()
    if not base:
        return set()
    tokens = {base}
    if base.endswith(".exe"):
        tokens.add(base[:-4])
    return tokens


def _validate_str_list(val: Any, field_name: str, normalize_domain: bool = False) -> List[str]:
    if not isinstance(val, list):
        raise ValueError(f"'{field_name}' must be a list of strings")
    cleaned: List[str] = []
    seen: set[str] = set()
    for item in val:
        if not isinstance(item, str):
            raise ValueError(f"'{field_name}' elements must be strings")
        text = item.strip()
        if not text:
            continue
        norm = _normalize_domain(text) if normalize_domain else text.lower()
        if norm and norm not in seen:
            seen.add(norm)
            cleaned.append(norm)
    return cleaned


def validate_firewall_config(raw: Any) -> Dict[str, Any]:
    """Validates and normalizes firewall configuration strictly rejecting unknown keys."""
    if not isinstance(raw, dict):
        raise ValueError("Firewall config must be a JSON object")

    allowed_keys = set(DEFAULT_FIREWALL_CONFIG.keys())
    unknown = set(raw.keys()) - allowed_keys
    if unknown:
        raise ValueError(f"Unsupported firewall config keys: {', '.join(sorted(unknown))}")

    mode = str(raw.get("mode", DEFAULT_FIREWALL_CONFIG["mode"])).strip().lower()
    if mode not in VALID_FIREWALL_MODES:
        raise ValueError(f"Firewall mode must be one of {VALID_FIREWALL_MODES}")

    blocked_processes = (
        _validate_str_list(raw["blocked_processes"], "blocked_processes")
        if "blocked_processes" in raw
        else list(DEFAULT_FIREWALL_CONFIG["blocked_processes"])
    )
    blocked_titles = (
        _validate_str_list(raw["blocked_title_patterns"], "blocked_title_patterns")
        if "blocked_title_patterns" in raw
        else list(DEFAULT_FIREWALL_CONFIG["blocked_title_patterns"])
    )
    blocked_domains = (
        _validate_str_list(raw["blocked_domains"], "blocked_domains", normalize_domain=True)
        if "blocked_domains" in raw
        else list(DEFAULT_FIREWALL_CONFIG["blocked_domains"])
    )

    thresh_raw = raw.get("confirm_delete_threshold", DEFAULT_FIREWALL_CONFIG["confirm_delete_threshold"])
    if isinstance(thresh_raw, bool) or not isinstance(thresh_raw, int) or thresh_raw < 1:
        raise ValueError("'confirm_delete_threshold' must be an integer >= 1")

    return {
        "mode": mode,
        "blocked_processes": blocked_processes,
        "blocked_title_patterns": blocked_titles,
        "blocked_domains": blocked_domains,
        "confirm_delete_threshold": thresh_raw,
    }


def get_firewall_config(config_path: Optional[Path] = None) -> Dict[str, Any]:
    """Loads validated firewall policy from disk with optional EXTRA_FIREWALL_MODE override."""
    cfg = {
        "mode": DEFAULT_FIREWALL_CONFIG["mode"],
        "blocked_processes": list(DEFAULT_FIREWALL_CONFIG["blocked_processes"]),
        "blocked_title_patterns": list(DEFAULT_FIREWALL_CONFIG["blocked_title_patterns"]),
        "blocked_domains": list(DEFAULT_FIREWALL_CONFIG["blocked_domains"]),
        "confirm_delete_threshold": DEFAULT_FIREWALL_CONFIG["confirm_delete_threshold"],
    }
    target = get_firewall_path(config_path)
    if target.is_file():
        try:
            loaded = json.loads(target.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                filtered = {k: v for k, v in loaded.items() if k in DEFAULT_FIREWALL_CONFIG}
                cfg = validate_firewall_config({**cfg, **filtered})
        except Exception:
            pass

    env_mode = os.environ.get("EXTRA_FIREWALL_MODE", "").strip().lower()
    if env_mode in VALID_FIREWALL_MODES:
        cfg["mode"] = env_mode
    return cfg


def save_firewall_config(cfg: Dict[str, Any], config_path: Optional[Path] = None) -> Dict[str, Any]:
    """Validates and atomically persists `~/.extra/firewall.json`."""
    current = get_firewall_config(config_path=config_path)
    merged = {**current, **cfg} if isinstance(cfg, dict) else cfg
    validated = validate_firewall_config(merged)
    target = get_firewall_path(config_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = target.with_name(f".{target.name}.{os.getpid()}.{secrets.token_hex(4)}.tmp")
    tmp_path.write_text(json.dumps(validated, indent=2), encoding="utf-8")
    os.replace(tmp_path, target)
    return validated


def _record_firewall_audit(
    tool_name: str,
    decision: FirewallDecision,
    audit_path: Optional[Path] = None,
) -> None:
    try:
        out = get_firewall_audit_path(audit_path)
        entry = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "tool_name": str(tool_name),
            "mode": decision.mode,
            "action_taken": decision.action_taken,
            "matched_rule": ZeroPiiSanitizer.sanitize_ui_text(decision.matched_rule, redact_emails=True),
            "reason": ZeroPiiSanitizer.sanitize_ui_text(decision.reason, redact_emails=True),
        }
        with _AUDIT_LOCK:
            with out.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
    except Exception:
        pass


def check_action_allowed(
    tool_name: str,
    target_app: str = "",
    target_url: str = "",
    fg_window: Any = None,
    config_path: Optional[Path] = None,
    audit_path: Optional[Path] = None,
) -> FirewallDecision:
    """
    Evaluates a launch, browser URL, or desktop input action in <1 ms.
    """
    cfg = get_firewall_config(config_path=config_path)
    mode = cfg["mode"]
    if mode == "off":
        return FirewallDecision(allowed=True, mode="off")

    blocked_procs = {p.lower() for p in cfg["blocked_processes"]}
    for p in list(blocked_procs):
        if p.endswith(".exe"):
            blocked_procs.add(p[:-4])

    blocked_titles = [t.lower() for t in cfg["blocked_title_patterns"] if t]
    blocked_domains = [_normalize_domain(d) for d in cfg["blocked_domains"] if d]

    matched_rule = ""
    reason = ""

    # 1. Explicit target application check (e.g. extra_launch)
    if target_app:
        tokens = _normalize_process_tokens(target_app)
        hit = tokens & blocked_procs
        if hit:
            rule = sorted(hit)[0]
            matched_rule = f"blocked_process:{rule}"
            reason = f"Action blocked by Local Firewall: process '{rule}' is restricted."
        else:
            app_lower = target_app.lower()
            for pat in blocked_titles:
                if pat in app_lower:
                    matched_rule = f"blocked_title:{pat}"
                    reason = f"Action blocked by Local Firewall: target matches restricted pattern '{pat}'."
                    break

    # 2. Target URL / IDN punycode domain check (e.g. extra_browser, extra_launch URL args)
    if not matched_rule and target_url and blocked_domains:
        norm_host = _normalize_domain(target_url)
        if norm_host:
            for dom in blocked_domains:
                if norm_host == dom or norm_host.endswith("." + dom):
                    matched_rule = f"blocked_domain:{dom}"
                    reason = f"Action blocked by Local Firewall: domain '{norm_host}' is restricted."
                    break

    # 3. Foreground window check (for desktop input actions)
    if not matched_rule and fg_window is not None:
        fg_proc = str(getattr(fg_window, "process_name", "") or "")
        fg_title = str(getattr(fg_window, "title", "") or "")
        fg_tokens = _normalize_process_tokens(fg_proc)
        hit = fg_tokens & blocked_procs
        if hit:
            rule = sorted(hit)[0]
            matched_rule = f"foreground_process:{rule}"
            reason = f"Input blocked by Local Firewall: foreground process '{rule}' is protected."
        else:
            title_lower = fg_title.lower()
            for pat in blocked_titles:
                if pat in title_lower:
                    matched_rule = f"foreground_title:{pat}"
                    reason = (
                        f"Input blocked by Local Firewall: foreground window matches protected rule '{pat}'."
                    )
                    break

    if not matched_rule:
        return FirewallDecision(allowed=True, mode=mode)

    if mode == "audit":
        decision = FirewallDecision(
            allowed=True,
            mode="audit",
            reason=reason,
            matched_rule=matched_rule,
            action_taken="audit_allow",
        )
        _record_firewall_audit(tool_name, decision, audit_path=audit_path)
        return decision

    decision = FirewallDecision(
        allowed=False,
        mode="enforce",
        reason=reason,
        matched_rule=matched_rule,
        action_taken="block",
    )
    _record_firewall_audit(tool_name, decision, audit_path=audit_path)
    return decision


def check_destructive_delete_allowed(
    delete_count: int,
    confirm: bool = False,
    config_path: Optional[Path] = None,
    audit_path: Optional[Path] = None,
) -> FirewallDecision:
    """Enforces confirmation threshold on bulk filesystem deletions."""
    cfg = get_firewall_config(config_path=config_path)
    mode = cfg["mode"]
    threshold = int(cfg["confirm_delete_threshold"])
    if mode == "off" or confirm or delete_count < threshold:
        return FirewallDecision(allowed=True, mode=mode)

    reason = (
        f"Bulk delete of {delete_count} items exceeds threshold ({threshold}). "
        "Pass confirm=True to authorize destructive batch deletion."
    )
    rule = f"confirm_delete_threshold:{threshold}"
    if mode == "audit":
        decision = FirewallDecision(
            allowed=True,
            mode="audit",
            reason=reason,
            matched_rule=rule,
            action_taken="audit_allow",
        )
        _record_firewall_audit("extra_fs_batch", decision, audit_path=audit_path)
        return decision

    decision = FirewallDecision(
        allowed=False,
        mode="enforce",
        reason=reason,
        matched_rule=rule,
        action_taken="confirmation_required",
    )
    _record_firewall_audit("extra_fs_batch", decision, audit_path=audit_path)
    return decision


def evaluate_or_request_approval(
    tool_name: str,
    target_app: str = "",
    target_url: str = "",
    fg_window: Any = None,
    delete_count: int = 0,
    confirm: bool = False,
    requires_approval: bool = False,
    approval_reason: str = "",
    risk_level: str = "medium",
    kind: str = "approval",
    include_preview: bool = False,
    caller_context: str = "local",
    unattended: bool = False,
    has_secret_placeholder: bool = False,
    wait_sec: float = 300.0,
    cloud_dispatch: bool = True,
    abort_check: Any = None,
    config_path: Optional[Path] = None,
    audit_path: Optional[Path] = None,
    metadata: Optional[Dict[str, Any]] = None,
) -> FirewallDecision:
    """
    Unified shared chokepoint (R6) across MCP tools, StallBreaker handoffs,
    WorkflowRunner, and WorkflowScheduler.

    1. Evaluates hard static firewall blocks (`check_action_allowed`).
    2. Fails closed (`secret_input_required`) on unattended secret placeholders.
    3. Escalates bulk deletions or `requires_approval=True` into `PendingApprovalGate`.
    """
    base_decision = check_action_allowed(
        tool_name=tool_name,
        target_app=target_app,
        target_url=target_url,
        fg_window=fg_window,
        config_path=config_path,
        audit_path=audit_path,
    )
    if not base_decision.allowed:
        return base_decision

    cfg = get_firewall_config(config_path=config_path)
    mode = cfg["mode"]

    if unattended and has_secret_placeholder:
        secret_decision = FirewallDecision(
            allowed=False,
            mode=mode,
            reason="Unattended workflow halted: interactive secret input required.",
            matched_rule="secret_input_required",
            action_taken="secret_input_required",
        )
        _record_firewall_audit(tool_name, secret_decision, audit_path=audit_path)
        return secret_decision

    if delete_count > 0:
        del_decision = check_destructive_delete_allowed(
            delete_count=delete_count,
            confirm=confirm,
            config_path=config_path,
            audit_path=audit_path,
        )
        if not del_decision.allowed:
            requires_approval = True
            if not approval_reason:
                approval_reason = del_decision.reason
            risk_level = "high"

    if not requires_approval:
        return base_decision

    from extra.core.security.approval_gate import get_approval_gate

    gate = get_approval_gate()
    rec = gate.create_request(
        reason=approval_reason or f"Confirmation required for {tool_name}.",
        risk_level=risk_level,
        tool_name=tool_name,
        kind=kind,
        include_preview=include_preview,
        cloud_dispatch=cloud_dispatch,
        metadata=metadata,
    )
    wait_mode = "mcp_inline" if str(caller_context or "").strip().lower() == "mcp" else "blocking"
    outcome = gate.wait_for_decision(
        rec.approval_id,
        timeout_sec=wait_sec,
        mode=wait_mode,
        abort_check=abort_check,
    )
    if outcome.approved:
        with gate._lock:
            rec.consumed = True
            rec.consumed_at = time.time()
            gate._write_disk_locked()
        approved_dec = FirewallDecision(
            allowed=True,
            mode=mode,
            reason=f"Authorized via {outcome.resolved_via or 'hitl'}",
            matched_rule=f"approval:{outcome.approval_id}",
            action_taken="hitl_approved",
        )
        _record_firewall_audit(tool_name, approved_dec, audit_path=audit_path)
        return approved_dec

    denied_dec = FirewallDecision(
        allowed=False,
        mode=mode,
        reason=outcome.error or outcome.resume_poll_hint or outcome.reason or "Action requires approval.",
        matched_rule=f"approval:{outcome.approval_id}",
        action_taken=outcome.status,
    )
    _record_firewall_audit(tool_name, denied_dec, audit_path=audit_path)
    return denied_dec
