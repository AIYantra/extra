"""
Deterministic Workflow Compiler & Self-Healing $0 Replay Runner (`P3.3`, `T5`, `R6`).

Compiles privacy-filtered interaction traces into canonical
`~/.extra/skills/<slug>/flow.json` + companion `SKILL.md` artifacts (emitting
`P2.2` `skill.upsert` delta events) and replays steps deterministically through
the shared `firewall.evaluate_or_request_approval(...)` chokepoint with Pre-Run
Snapshots (`P1.4`) and Chained Execution Receipts (`P1.1`).
"""

from __future__ import annotations

import json
import logging
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from extra.core.config_secrets import validate_loopback_ollama_url
from extra.core.evolution.crystallizer import sanitize_evolution_text, validate_evolution_payload
from extra.core.evolution.os_tags import (
    get_current_os_family,
    normalize_os_family,
    upsert_skill_frontmatter,
)
from extra.core.metrics.receipts import (
    finalize_execution_receipt,
    get_default_workspace_dir,
    start_task_receipt_baseline,
)
from extra.core.metrics.sanitizer import ZeroPiiSanitizer
from extra.core.platform.base import UIElement
from extra.core.security.firewall import check_action_allowed, evaluate_or_request_approval
from extra.core.security.screen_shield import is_sensitive_window
from extra.core.workflows.models import (
    WorkflowAnchor,
    WorkflowDefinition,
    WorkflowStep,
    get_workflow_skill_path,
    load_workflow_definition,
    save_workflow_definition,
    slugify_workflow_name,
    validate_workflow_slug,
)
from extra.core.workflows.recorder import ResolvedTraceEvent, collapse_trace_events
from extra.fastpath.snapshot import create_workspace_snapshot, rollback_snapshot

logger = logging.getLogger("extra.workflows.runner")

_FUZZY_MATCH_THRESHOLD = 0.72
_LOCAL_OLLAMA_URL = "http://127.0.0.1:11434/api/generate"


def _render_workflow_skill_md(workflow: WorkflowDefinition) -> str:
    """Renders companion `SKILL.md` documenting a compiled deterministic workflow."""
    clean_title = sanitize_evolution_text(workflow.name) or workflow.slug
    clean_desc = sanitize_evolution_text(
        workflow.description
        or f"Deterministic $0 replay workflow compiled from recorded trace ({workflow.slug})."
    )
    lines: List[str] = [
        f"# {clean_title}",
        "",
        f"Deterministic replay bundle stored at `flow.json` (slug: `{workflow.slug}`).",
        "",
        "## Replay Steps",
    ]
    for step in workflow.steps:
        if step.is_secret_placeholder or step.action == "secret_input":
            lines.append(
                f"{step.order}. **Secret Input Placeholder** (`{step.target_window or step.target_app or 'protected field'}`) "
                "- fails closed under unattended execution (`secret_input_required`)."
            )
            continue
        target_label = ""
        if step.anchor and (step.anchor.name or step.anchor.automation_id):
            target_label = step.anchor.name or step.anchor.automation_id
        elif step.target_window:
            target_label = step.target_window
        target_label = sanitize_evolution_text(target_label) or "active target"
        if step.action == "type":
            lines.append(f"{step.order}. `{step.action}` into `{target_label}`")
        elif step.action == "hotkey":
            lines.append(f"{step.order}. `{step.action}` `{'+'.join(step.keys)}`")
        else:
            lines.append(f"{step.order}. `{step.action}` on `{target_label}`")

    lines.extend(
        [
            "",
            "## Healing & Safety",
            "- Tier-1 Replay Cost: `$0.00` (deterministic UIA/AX/AT-SPI anchor lookup).",
            f"- Level-1 Local Fuzzy Anchor Healing: `{'enabled' if workflow.healing.get('level1_fuzzy', True) else 'disabled'}`.",
            f"- Level-2 Provider: `{workflow.healing.get('provider', 'none')}` (`none` fails closed offline).",
        ]
    )

    raw_doc = "\n".join(lines).strip() + "\n"
    return upsert_skill_frontmatter(
        raw_doc,
        {
            "name": workflow.slug,
            "description": clean_desc,
            "os_family": workflow.os_family,
            "workflow_slug": workflow.slug,
            "deterministic_replay": "true",
        },
        bump_version=True,
    )


def compile_trace_to_workflow(
    slug: str,
    events: Optional[List[ResolvedTraceEvent]] = None,
    steps: Optional[List[WorkflowStep]] = None,
    name: str = "",
    description: str = "",
    os_family: Optional[str] = None,
    healing_provider: str = "none",
    healing_model: str = "",
    skills_dir: Optional[Path] = None,
    sync_dir: Optional[Path] = None,
    emit_sync_delta: bool = True,
) -> Dict[str, Any]:
    """
    Compiles a captured interaction trace (or explicit steps) into
    `<skills_dir>/<slug>/flow.json` and companion `SKILL.md`, then appends a
    `P2.2` `skill.upsert` delta event.
    """
    normalized_slug = validate_workflow_slug(
        slugify_workflow_name(slug) if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,63}", slug or "") else slug
    )
    compiled_steps = list(steps) if steps is not None else collapse_trace_events(list(events or ()))

    # Enforce privacy invariants unconditionally before persisting anything
    scrubbed_steps: List[WorkflowStep] = []
    text_fragments: List[str] = [name or normalized_slug, description or ""]
    placeholder_flag = False
    for idx, step in enumerate(compiled_steps, start=1):
        cloned_anchor = WorkflowAnchor.from_dict(step.anchor.to_dict()) if step.anchor is not None else None
        is_sensitive_win = bool(
            cloned_anchor and is_sensitive_window(cloned_anchor.window_title, cloned_anchor.process_name)
        )
        raw_text = "" if step.is_secret_placeholder else str(step.text or "")
        sanitized_text = (
            "" if not raw_text else ZeroPiiSanitizer.sanitize_ui_text(raw_text, redact_emails=False)
        )
        sanitized_changed = bool(raw_text and sanitized_text != raw_text)
        has_redacted_marker = any(
            tag in sanitized_text
            for tag in (
                "[REDACTED_KEY]",
                "[REDACTED_SECRET]",
                "[REDACTED_OTP]",
                "[REDACTED_CARD]",
                "[REDACTED_PRIVATE_KEY]",
            )
        )
        is_secret = (
            bool(step.is_secret_placeholder)
            or step.action == "secret_input"
            or is_sensitive_win
            or has_redacted_marker
            or sanitized_changed
        )
        if is_secret:
            placeholder_flag = True
        clean_step = WorkflowStep(
            step_id=step.step_id or f"step_{idx:03d}",
            order=idx,
            action="secret_input"
            if (is_secret and step.action in ("type", "hotkey", "secret_input"))
            else step.action,
            target_app="[REDACTED_APP]"
            if is_sensitive_win
            else ZeroPiiSanitizer.sanitize_ui_text(step.target_app, redact_emails=False),
            target_window="[REDACTED_WINDOW]"
            if is_secret and step.target_window
            else ZeroPiiSanitizer.sanitize_ui_text(step.target_window, redact_emails=False),
            anchor=cloned_anchor,
            text=""
            if is_secret
            else (sanitized_text if sanitized_changed or has_redacted_marker else raw_text),
            keys=[] if is_secret else list(step.keys),
            scroll_delta=int(step.scroll_delta),
            delay_ms=max(0, int(step.delay_ms)),
            is_secret_placeholder=is_secret,
            requires_approval=bool(step.requires_approval),
            metadata=dict(step.metadata),
        )
        if clean_step.anchor:
            if is_sensitive_win:
                clean_step.anchor.name = "[REDACTED_SECRET]" if clean_step.anchor.name else ""
                clean_step.anchor.window_title = "[REDACTED_WINDOW]"
                clean_step.anchor.process_name = "[REDACTED_APP]"
            else:
                clean_step.anchor.name = (
                    "[REDACTED_SECRET]"
                    if (clean_step.is_secret_placeholder and clean_step.anchor.name)
                    else ZeroPiiSanitizer.sanitize_ui_text(clean_step.anchor.name, redact_emails=False)
                )
                clean_step.anchor.window_title = ZeroPiiSanitizer.sanitize_ui_text(
                    clean_step.anchor.window_title, redact_emails=False
                )
        if not clean_step.is_secret_placeholder and clean_step.text:
            text_fragments.append(clean_step.text)
        if clean_step.target_window:
            text_fragments.append(clean_step.target_window)
        scrubbed_steps.append(clean_step)

    injection_err = validate_evolution_payload(
        workflow_summary=name or normalized_slug,
        instructions=description or "Deterministic workflow replay",
        solutions_found=text_fragments,
    )
    if injection_err:
        raise ValueError(f"Rejected unsafe workflow payload: {injection_err}")

    resolved_os = normalize_os_family(os_family, default=get_current_os_family())
    workflow = WorkflowDefinition(
        slug=normalized_slug,
        name=ZeroPiiSanitizer.sanitize_ui_text(name or normalized_slug, redact_emails=False),
        description=ZeroPiiSanitizer.sanitize_ui_text(description, redact_emails=False),
        os_family=resolved_os,
        healing={
            "level1_fuzzy": True,
            "provider": str(healing_provider or "none").strip().lower() or "none",
            "model": str(healing_model or "").strip(),
            "max_attempts": 1,
        },
        safety={
            "has_secret_placeholder": placeholder_flag,
            "requires_confirmation": any(s.requires_approval for s in scrubbed_steps),
        },
        steps=scrubbed_steps,
    )

    flow_path = save_workflow_definition(workflow, skills_dir=skills_dir)
    skill_md_content = _render_workflow_skill_md(workflow)
    skill_md_path = get_workflow_skill_path(normalized_slug, skills_dir=skills_dir)
    tmp_skill = skill_md_path.with_suffix(".md.tmp")
    tmp_skill.write_text(skill_md_content, encoding="utf-8")
    os.replace(tmp_skill, skill_md_path)

    delta_emitted = False
    if emit_sync_delta:
        try:
            from extra.core.sync.delta_log import append_delta_event

            append_delta_event(
                event_type="skill.upsert",
                entity_key=normalized_slug,
                os_family=resolved_os,
                sync_dir=sync_dir,
                payload={
                    "app_name": normalized_slug,
                    "skill_name": normalized_slug,
                    "workflow_slug": normalized_slug,
                    "step_count": len(scrubbed_steps),
                    "has_secret_placeholder": placeholder_flag,
                    "os_family": resolved_os,
                    "content": skill_md_content,
                },
            )
            delta_emitted = True
        except Exception as exc:
            logger.debug("Sync delta emission skipped for workflow '%s': %s", normalized_slug, exc)

    return {
        "success": True,
        "slug": normalized_slug,
        "step_count": len(scrubbed_steps),
        "has_secret_placeholder": placeholder_flag,
        "flow_path": str(flow_path),
        "skill_md_path": str(skill_md_path),
        "delta_emitted": delta_emitted,
        "workflow": workflow.to_dict(),
    }


def _norm(s: str) -> str:
    return re.sub(r"\s+", " ", (s or "").strip().lower())


def _match_exact_anchor(anchor: WorkflowAnchor, elements: List[UIElement]) -> Optional[UIElement]:
    target_id = _norm(anchor.automation_id)
    target_name = _norm(anchor.name)
    target_type = _norm(anchor.control_type)

    if target_id:
        for el in elements:
            if not getattr(el, "is_enabled", True) or getattr(el, "is_offscreen", False):
                continue
            if _norm(getattr(el, "automation_id", "")) == target_id:
                cand_type = _norm(getattr(el, "control_type", ""))
                if not target_type or not cand_type or cand_type == target_type:
                    return el

    if target_name and target_name != "[redacted_secret]":
        for el in elements:
            if not getattr(el, "is_enabled", True) or getattr(el, "is_offscreen", False):
                continue
            if _norm(getattr(el, "name", "")) == target_name:
                cand_type = _norm(getattr(el, "control_type", ""))
                if not target_type or not cand_type or cand_type == target_type:
                    return el

    return None


def _score_fuzzy_candidate(anchor: WorkflowAnchor, candidate: UIElement) -> Tuple[float, bool]:
    """
    Computes normalized `[0.0, 1.0]` similarity for Level-1 `$0` anchor healing.
    Returns `(score, passed_minimum_semantic_gate)`.
    """
    target_name = _norm(anchor.name)
    target_id = _norm(anchor.automation_id)
    target_type = _norm(anchor.control_type)
    target_class = _norm(anchor.class_name)

    cand_name = _norm(getattr(candidate, "name", ""))
    cand_id = _norm(getattr(candidate, "automation_id", ""))
    cand_type = _norm(getattr(candidate, "control_type", ""))
    cand_class = _norm(getattr(candidate, "class_name", ""))

    # Reject completely unrelated button labels sharing control_type
    name_ratio = SequenceMatcher(None, target_name, cand_name).ratio() if (target_name and cand_name) else 0.0
    id_ratio = SequenceMatcher(None, target_id, cand_id).ratio() if (target_id and cand_id) else 0.0
    if target_name and target_name != "[redacted_secret]" and name_ratio < 0.45 and id_ratio < 0.65:
        return (0.0, False)
    if target_id and not target_name and id_ratio < 0.55:
        return (0.0, False)

    weighted_sum = 0.0
    total_weight = 0.0

    if target_name and target_name != "[redacted_secret]":
        weighted_sum += 0.55 * name_ratio
        total_weight += 0.55
    if target_id:
        weighted_sum += 0.25 * id_ratio
        total_weight += 0.25
    if target_type:
        weighted_sum += 0.12 * (1.0 if cand_type == target_type else 0.0)
        total_weight += 0.12
    if target_class:
        weighted_sum += 0.04 * (1.0 if cand_class == target_class else 0.0)
        total_weight += 0.04

    if anchor.fallback_xy != (0, 0) and getattr(candidate, "center", (0, 0)) != (0, 0):
        cx, cy = candidate.center
        fx, fy = anchor.fallback_xy
        dist = ((cx - fx) ** 2 + (cy - fy) ** 2) ** 0.5
        prox = max(0.0, 1.0 - min(dist, 300.0) / 300.0)
        weighted_sum += 0.04 * prox
        total_weight += 0.04

    if total_weight <= 0.0:
        return (0.0, False)
    return (round(weighted_sum / total_weight, 4), True)


def _heal_anchor_level1(
    anchor: WorkflowAnchor, elements: List[UIElement]
) -> Optional[Tuple[UIElement, float]]:
    best_el: Optional[UIElement] = None
    best_score = 0.0
    for el in elements:
        if not getattr(el, "is_enabled", True) or getattr(el, "is_offscreen", False):
            continue
        if getattr(el, "is_password", False):
            continue
        score, ok = _score_fuzzy_candidate(anchor, el)
        if ok and score > best_score:
            best_score = score
            best_el = el
    if best_el is not None and best_score >= _FUZZY_MATCH_THRESHOLD:
        return (best_el, best_score)
    return None


def _normalize_loopback_ollama_endpoint(raw_url: str) -> str:
    """Validates loopback-only Ollama URL and appends `/api/generate` when path is omitted."""
    clean = validate_loopback_ollama_url(raw_url)
    if not clean:
        return _LOCAL_OLLAMA_URL
    parsed = urllib.parse.urlparse(clean)
    if parsed.path in ("", "/"):
        return f"{clean.rstrip('/')}/api/generate"
    return clean


def _default_ollama_caller(
    prompt: str, model: str, endpoint: str = _LOCAL_OLLAMA_URL
) -> Optional[Dict[str, Any]]:
    """Localhost-only Ollama call (`127.0.0.1` / `localhost` / `::1`); never contacts any cloud service."""
    validated_endpoint = _normalize_loopback_ollama_endpoint(endpoint)
    payload = json.dumps(
        {"model": model or "llama3.2:3b", "prompt": prompt, "stream": False, "format": "json"}
    ).encode("utf-8")
    req = urllib.request.Request(
        validated_endpoint,
        data=payload,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=8.0) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    raw = data.get("response") or ""
    if isinstance(raw, str) and raw.strip():
        return json.loads(raw)
    if isinstance(data, dict):
        return data
    return None


_BYOK_STRICT_ENDPOINTS = {
    "byok": ("https://api.openai.com/v1/chat/completions", "api.openai.com"),
    "byok_openai": ("https://api.openai.com/v1/chat/completions", "api.openai.com"),
    "byok_anthropic": ("https://api.anthropic.com/v1/messages", "api.anthropic.com"),
    "byok_gemini": ("https://generativelanguage.googleapis.com", "generativelanguage.googleapis.com"),
}


def _extract_json_dict(raw_text: str) -> Optional[Dict[str, Any]]:
    text = str(raw_text or "").strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text, flags=re.IGNORECASE | re.DOTALL).strip()
    if not text:
        return None
    parsed = json.loads(text)
    return parsed if isinstance(parsed, dict) else None


def _default_byok_caller(prompt: str, provider: str, model: str, api_key: str) -> Optional[Dict[str, Any]]:
    """
    Executes user-supplied BYOK Level-2 anchor healing strictly against pinned
    official provider HTTPS hosts using stdlib `urllib.request`.
    """
    clean_key = str(api_key or "").strip()
    if not clean_key or clean_key.startswith("***"):
        return None
    prov = str(provider or "").strip().lower()
    if prov not in _BYOK_STRICT_ENDPOINTS:
        return None

    base_url, expected_host = _BYOK_STRICT_ENDPOINTS[prov]
    headers: Dict[str, str] = {"Content-Type": "application/json"}
    if prov in ("byok", "byok_openai"):
        endpoint = base_url
        body_obj: Dict[str, Any] = {
            "model": model or "gpt-4o-mini",
            "messages": [
                {"role": "system", "content": "Return strict JSON matching the requested schema."},
                {"role": "user", "content": prompt},
            ],
            "response_format": {"type": "json_object"},
            "temperature": 0,
        }
        headers["Authorization"] = f"Bearer {clean_key}"
    elif prov == "byok_anthropic":
        endpoint = base_url
        body_obj = {
            "model": model or "claude-3-5-haiku-latest",
            "max_tokens": 256,
            "messages": [{"role": "user", "content": prompt}],
        }
        headers["x-api-key"] = clean_key
        headers["anthropic-version"] = "2023-06-01"
    else:
        gemini_model = urllib.parse.quote(model or "gemini-2.5-flash", safe="-_.")
        endpoint = f"{base_url}/v1beta/models/{gemini_model}:generateContent"
        body_obj = {
            "contents": [{"parts": [{"text": prompt}]}],
            "generationConfig": {"responseMimeType": "application/json"},
        }
        headers["x-goog-api-key"] = clean_key

    parsed_ep = urllib.parse.urlparse(endpoint)
    if parsed_ep.scheme != "https" or (parsed_ep.hostname or "").lower() != expected_host:
        raise ValueError(f"Refusing non-pinned BYOK endpoint '{endpoint}'")

    req = urllib.request.Request(
        endpoint,
        data=json.dumps(body_obj).encode("utf-8"),
        headers=headers,
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=12.0) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except Exception as exc:
        safe_msg = str(exc).replace(clean_key, "***")
        raise RuntimeError(f"BYOK provider '{prov}' request failed: {safe_msg}") from None

    if not isinstance(data, dict):
        return None
    if prov in ("byok", "byok_openai"):
        choices = data.get("choices") or []
        msg = choices[0].get("message", {}) if choices and isinstance(choices[0], dict) else {}
        return _extract_json_dict(str(msg.get("content") or ""))
    if prov == "byok_anthropic":
        blocks = data.get("content") or []
        text_parts = [
            str(b.get("text") or "") for b in blocks if isinstance(b, dict) and b.get("type") == "text"
        ]
        return _extract_json_dict("\n".join(text_parts))
    cands = data.get("candidates") or []
    parts = (
        ((cands[0].get("content") or {}).get("parts") or []) if cands and isinstance(cands[0], dict) else []
    )
    part_text = str(parts[0].get("text") or "") if parts and isinstance(parts[0], dict) else ""
    return _extract_json_dict(part_text)


class _DefaultRuntimeDriver:
    """Thin wrapper over `extra.core.platform` so WorkflowRunner uses native PAL in production."""

    def launch_app(self, app_name: str, args: Optional[List[str]] = None) -> Any:
        from extra.core.platform import launch_app

        return launch_app(app_name, args=args)

    def find_and_focus_window(self, title: str, timeout: float = 2.0) -> bool:
        from extra.core.platform import find_window_by_title, force_activate_window

        win = find_window_by_title(title, timeout=timeout)
        if win is None:
            return False
        return bool(force_activate_window(win.hwnd))

    def get_foreground_window(self) -> Any:
        from extra.core.platform import get_foreground_window

        return get_foreground_window()

    def inspect_window(
        self, window_title: str = "", interactive_only: bool = True, max_elements: int = 80
    ) -> List[UIElement]:
        from extra.core.platform import UIAutomationPlane, find_window_by_title

        plane = UIAutomationPlane()
        hwnd = None
        if window_title:
            win = find_window_by_title(window_title, timeout=0.5)
            if win is not None:
                hwnd = win.hwnd
        return list(
            plane.inspect_window(hwnd=hwnd, interactive_only=interactive_only, max_elements=max_elements)
            or ()
        )

    def click(self, x: int, y: int, button: str = "left") -> bool:
        from extra.core.platform import mouse_click

        return bool(mouse_click(x, y, button=button))

    def double_click(self, x: int, y: int) -> bool:
        from extra.core.platform import mouse_double_click

        return bool(mouse_double_click(x, y))

    def type_text(self, text: str) -> bool:
        from extra.core.platform import instant_type

        return bool(instant_type(text))

    def send_hotkey(self, keys: List[str]) -> bool:
        from extra.core.platform import send_hotkey

        return bool(send_hotkey(keys))

    def scroll(self, delta: int) -> bool:
        from extra.core.platform import mouse_scroll

        return bool(mouse_scroll(delta))


class WorkflowRunner:
    """
    Deterministic `$0` workflow replay engine (`run_slug`) with self-healing anchor
    resolution, shared Firewall & secret gate enforcement (`R6`), Pre-Run
    Workspace Snapshot (`P1.4`), and SHA-256 Chained Execution Receipts (`P1.1`).
    """

    def __init__(
        self,
        driver: Optional[Any] = None,
        skills_dir: Optional[Path] = None,
        workspace_dir: Optional[Path] = None,
        snapshots_dir: Optional[Path] = None,
        receipts_path: Optional[Path] = None,
        firewall_config_path: Optional[Path] = None,
        firewall_audit_path: Optional[Path] = None,
        ollama_caller: Optional[Callable[[str, str], Optional[Dict[str, Any]]]] = None,
        byok_caller: Optional[Callable[[str, str, str], Optional[Dict[str, Any]]]] = None,
    ) -> None:
        self._driver = driver or _DefaultRuntimeDriver()
        self.skills_dir = skills_dir
        self.workspace_dir = workspace_dir
        self.snapshots_dir = snapshots_dir
        self.receipts_path = receipts_path
        self.firewall_config_path = firewall_config_path
        self.firewall_audit_path = firewall_audit_path
        self._ollama_caller = ollama_caller
        self._byok_caller = byok_caller

    def _heal_anchor(
        self,
        anchor: WorkflowAnchor,
        elements: List[UIElement],
        workflow: WorkflowDefinition,
        provider_override: Optional[str] = None,
    ) -> Tuple[Optional[UIElement], Optional[Dict[str, Any]]]:
        """
        Attempts deterministic `$0` Level-1 fuzzy anchor healing before opt-in
        Level-2 (local Ollama or user-configured BYOK). Strictly fails closed
        when `provider == "none"` with zero outbound calls.
        """
        # Level 1: $0 local fuzzy UIA/AX/AT-SPI heuristic
        if bool(workflow.healing.get("level1_fuzzy", True)):
            l1 = _heal_anchor_level1(anchor, elements)
            if l1 is not None:
                el, score = l1
                return (
                    el,
                    {
                        "level": 1,
                        "method": "local_fuzzy",
                        "provider": "local",
                        "score": score,
                        "cost_usd": 0.0,
                        "healed_element_id": el.element_id,
                    },
                )

        # Level 2: Opt-in local Ollama or User BYOK (never Extra hosted tokens)
        cfg_healing: Dict[str, Any] = {}
        try:
            cfg_file = Path.home() / ".extra" / "config.json"
            if cfg_file.is_file():
                raw_cfg = json.loads(cfg_file.read_text(encoding="utf-8"))
                if isinstance(raw_cfg, dict) and isinstance(raw_cfg.get("workflow_healing"), dict):
                    cfg_healing = raw_cfg["workflow_healing"]
        except Exception:
            cfg_healing = {}

        wf_provider = str(workflow.healing.get("provider") or "").strip().lower()
        provider = (
            str(
                provider_override
                if provider_override is not None
                else (
                    wf_provider
                    if wf_provider not in ("", "none")
                    else (
                        cfg_healing.get("provider")
                        or os.environ.get("EXTRA_WORKFLOW_HEALING_PROVIDER")
                        or "none"
                    )
                )
            )
            .strip()
            .lower()
        )
        model = str(
            workflow.healing.get("model")
            or cfg_healing.get("model")
            or os.environ.get("EXTRA_WORKFLOW_HEALING_MODEL")
            or ""
        ).strip()

        if provider in ("", "none", "disabled", "off"):
            return (None, None)

        safe_candidates = []
        for el in elements[:40]:
            if getattr(el, "is_password", False) or not getattr(el, "is_enabled", True):
                continue
            safe_candidates.append(
                {
                    "element_id": el.element_id,
                    "name": ZeroPiiSanitizer.sanitize_ui_text(
                        getattr(el, "name", "") or "", redact_emails=False
                    ),
                    "control_type": getattr(el, "control_type", ""),
                    "automation_id": getattr(el, "automation_id", ""),
                    "center": list(getattr(el, "center", (0, 0))),
                }
            )
        prompt_payload = {
            "target_anchor": {
                "name": ZeroPiiSanitizer.sanitize_ui_text(anchor.name, redact_emails=False),
                "control_type": anchor.control_type,
                "automation_id": anchor.automation_id,
                "fallback_xy": list(anchor.fallback_xy),
            },
            "candidates": safe_candidates,
            "instruction": 'Return JSON {"element_id": <int>} matching the moved target, or {"element_id": null}.',
        }
        prompt_str = json.dumps(prompt_payload, ensure_ascii=False)

        response_obj: Optional[Dict[str, Any]] = None
        if provider == "ollama":
            try:
                raw_ollama_url = str(
                    workflow.healing.get("ollama_url")
                    or cfg_healing.get("ollama_url")
                    or os.environ.get("EXTRA_OLLAMA_URL")
                    or _LOCAL_OLLAMA_URL
                ).strip()
                validated_ep = _normalize_loopback_ollama_endpoint(raw_ollama_url)
                if self._ollama_caller is not None:
                    try:
                        response_obj = self._ollama_caller(prompt_str, model, endpoint=validated_ep)
                    except TypeError:
                        response_obj = self._ollama_caller(prompt_str, model)
                else:
                    response_obj = _default_ollama_caller(prompt_str, model, endpoint=validated_ep)
            except Exception as exc:
                logger.warning("Level-2 Ollama anchor healing failed: %s", exc)
                return (None, None)
        elif provider in ("byok", "byok_openai", "byok_anthropic", "byok_gemini"):
            if self._byok_caller is not None:
                try:
                    response_obj = self._byok_caller(prompt_str, provider, model)
                except Exception as exc:
                    logger.warning("Level-2 BYOK anchor healing failed: %s", exc)
                    return (None, None)
            else:
                from extra.core.config_secrets import unprotect_local_secret

                raw_byok = str(
                    cfg_healing.get("byok_api_key") or os.environ.get("EXTRA_BYOK_API_KEY") or ""
                ).strip()
                byok_key = unprotect_local_secret(raw_byok).strip()
                if not byok_key or byok_key.startswith("***"):
                    return (None, None)
                try:
                    response_obj = _default_byok_caller(prompt_str, provider, model, byok_key)
                except Exception as exc:
                    safe_err = str(exc).replace(byok_key, "***")
                    logger.warning("Level-2 BYOK anchor healing failed: %s", safe_err)
                    return (None, None)
        else:
            # Unknown provider must fail closed rather than leaking to external defaults
            return (None, None)

        if not isinstance(response_obj, dict):
            return (None, None)
        chosen_id = response_obj.get("element_id")
        if chosen_id is None or isinstance(chosen_id, bool) or not isinstance(chosen_id, int):
            return (None, None)
        for el in elements:
            if el.element_id == chosen_id and not getattr(el, "is_password", False):
                return (
                    el,
                    {
                        "level": 2,
                        "method": "semantic_heal",
                        "provider": provider,
                        "model": model,
                        "score": 1.0,
                        "cost_usd": 0.0,
                        "healed_element_id": el.element_id,
                    },
                )
        return (None, None)

    def _resolve_target_xy(
        self,
        step: WorkflowStep,
        workflow: WorkflowDefinition,
        healing_provider: Optional[str],
    ) -> Tuple[Optional[Tuple[int, int]], Optional[Dict[str, Any]], str]:
        anchor = step.anchor
        if anchor is None:
            return (None, None, "missing_anchor")

        elements: List[UIElement] = []
        try:
            elements = list(
                self._driver.inspect_window(
                    window_title=anchor.window_title or step.target_window,
                    interactive_only=True,
                    max_elements=100,
                )
                or ()
            )
        except Exception:
            elements = []

        exact = _match_exact_anchor(anchor, elements)
        if exact is not None and getattr(exact, "center", (0, 0)) != (0, 0):
            return (tuple(int(v) for v in exact.center), None, "exact")

        has_semantic = bool((anchor.name and anchor.name != "[REDACTED_SECRET]") or anchor.automation_id)
        if elements and has_semantic:
            healed, heal_meta = self._heal_anchor(
                anchor,
                elements,
                workflow,
                provider_override=healing_provider,
            )
            if healed is not None and getattr(healed, "center", (0, 0)) != (0, 0):
                return (tuple(int(v) for v in healed.center), heal_meta, "healed")
            return (None, None, "heal_failed")

        # Pure coordinate canvas clicks (no semantic anchor recorded) may fall back cleanly
        if not has_semantic and anchor.fallback_xy != (0, 0):
            return (tuple(int(v) for v in anchor.fallback_xy), None, "coordinate_fallback")

        if anchor.fallback_xy != (0, 0) and not elements:
            # Headless / opaque canvas window without UIA elements: explicit fallback coordinates
            return (tuple(int(v) for v in anchor.fallback_xy), None, "opaque_fallback")

        return (None, None, "anchor_not_found")

    def run_slug(
        self,
        slug: str,
        trigger_id: str = "",
        unattended: bool = False,
        dry_run: bool = False,
        create_snapshot: bool = True,
        rollback_on_failure: bool = False,
        healing_provider: Optional[str] = None,
        caller_context: Optional[str] = None,
        approval_wait_sec: Optional[float] = None,
        approved_by_id: str = "",
        ghost_mode: bool = False,  # Accepted for signature parity; Ghost Mode stays retired.
    ) -> Dict[str, Any]:
        """Executes a compiled `flow.json` workflow deterministically at `$0` Tier-1 cost."""
        del ghost_mode
        t0 = time.perf_counter()
        try:
            clean_slug = validate_workflow_slug(slug)
        except ValueError as exc:
            return {"success": False, "status": "invalid_slug", "error": str(exc), "steps_executed": 0}

        try:
            workflow = load_workflow_definition(clean_slug, skills_dir=self.skills_dir)
        except FileNotFoundError:
            return {
                "success": False,
                "status": "workflow_not_found",
                "slug": clean_slug,
                "error": f"No compiled workflow found for slug '{clean_slug}'.",
                "steps_executed": 0,
            }
        except Exception as exc:
            return {
                "success": False,
                "status": "invalid_workflow",
                "slug": clean_slug,
                "error": str(exc),
                "steps_executed": 0,
            }

        ws_dir = Path(self.workspace_dir) if self.workspace_dir is not None else get_default_workspace_dir()
        if caller_context is not None and str(caller_context).strip():
            caller_ctx = str(caller_context).strip().lower()
        else:
            caller_ctx = "cron" if unattended else ("bridge" if trigger_id else "local")

        if approval_wait_sec is not None:
            eff_wait_sec = max(0.0, float(approval_wait_sec))
        elif unattended or caller_ctx == "cron":
            eff_wait_sec = 0.0
        elif caller_ctx == "mcp":
            eff_wait_sec = 10.0
        else:
            eff_wait_sec = 300.0
        baseline = start_task_receipt_baseline(
            task_name=f"workflow:{clean_slug}",
            task_objective=f"Deterministic workflow replay ({clean_slug})",
            workspace_dir=ws_dir,
        )
        snapshot_id = str(baseline.get("snapshot_id") or "")
        snapshot_created = False
        if create_snapshot and not dry_run:
            snap_res = create_workspace_snapshot(
                target_dir=ws_dir,
                task_id=snapshot_id,
                label=f"workflow:{clean_slug}",
                snapshots_dir=self.snapshots_dir,
            )
            if snap_res.get("success") and snap_res.get("snapshot_id"):
                snapshot_id = str(snap_res["snapshot_id"])
                snapshot_created = True

        steps_executed = 0
        healing_events: List[Dict[str, Any]] = []
        final_status = "completed"
        final_error = ""
        success = False
        fg_win: Any = None
        try:
            fg_win = self._driver.get_foreground_window()
        except Exception:
            fg_win = None

        approved_by_verified = False
        if approved_by_id:
            if unattended:
                return self._finalize(
                    clean_slug=clean_slug,
                    trigger_id=trigger_id,
                    success=False,
                    status="approval_rejected",
                    error="Unattended workflow cannot reuse approved_by_id.",
                    steps_executed=0,
                    healing_events=healing_events,
                    snapshot_id=snapshot_id,
                    ws_dir=ws_dir,
                    t0=t0,
                )
            try:
                from extra.core.security.approval_gate import get_approval_gate

                consume_res = get_approval_gate().consume_approval(
                    str(approved_by_id).strip(),
                    expected_tools=("extra_workflow_run",),
                    expected_tool_prefixes=("workflow.",),
                    expected_workflow_slug=clean_slug,
                    allowed_statuses=("approved",),
                    timeout_sec=0.0,
                    mode="mcp_inline",
                    poll_cloud=True,
                )
                if not consume_res.approved:
                    return self._finalize(
                        clean_slug=clean_slug,
                        trigger_id=trigger_id,
                        success=False,
                        status=consume_res.status or "approval_rejected",
                        error=consume_res.error
                        or consume_res.resume_poll_hint
                        or "Approval token is invalid, expired, consumed, or out of scope.",
                        steps_executed=0,
                        healing_events=healing_events,
                        snapshot_id=snapshot_id,
                        ws_dir=ws_dir,
                        t0=t0,
                    )
                approved_by_verified = True
            except Exception as exc:
                return self._finalize(
                    clean_slug=clean_slug,
                    trigger_id=trigger_id,
                    success=False,
                    status="approval_rejected",
                    error=f"Approval verification failed: {exc}",
                    steps_executed=0,
                    healing_events=healing_events,
                    snapshot_id=snapshot_id,
                    ws_dir=ws_dir,
                    t0=t0,
                )

        try:
            # Shared R6 firewall & secret gate before running any steps
            wf_has_secret = bool(workflow.safety.get("has_secret_placeholder")) or any(
                s.is_secret_placeholder or s.action == "secret_input" for s in workflow.steps
            )
            secret_pre_approved = False
            if wf_has_secret:
                if approved_by_verified or dry_run:
                    static_dec = check_action_allowed(
                        tool_name="extra_workflow_run",
                        target_app=workflow.steps[0].target_app if workflow.steps else clean_slug,
                        fg_window=fg_win,
                        config_path=self.firewall_config_path,
                        audit_path=self.firewall_audit_path,
                    )
                    if not static_dec.allowed:
                        final_status = static_dec.action_taken or "blocked"
                        final_error = static_dec.reason
                        return self._finalize(
                            clean_slug=clean_slug,
                            trigger_id=trigger_id,
                            success=False,
                            status=final_status,
                            error=final_error,
                            steps_executed=0,
                            healing_events=healing_events,
                            snapshot_id=snapshot_id,
                            ws_dir=ws_dir,
                            t0=t0,
                        )
                    if approved_by_verified:
                        secret_pre_approved = True
                else:
                    pre_decision = evaluate_or_request_approval(
                        tool_name="extra_workflow_run",
                        target_app=workflow.steps[0].target_app if workflow.steps else clean_slug,
                        fg_window=fg_win,
                        requires_approval=True,
                        approval_reason=f"Workflow '{clean_slug}' contains secret input placeholder",
                        risk_level="high",
                        kind="secret_input",
                        caller_context=caller_ctx,
                        unattended=unattended,
                        has_secret_placeholder=True,
                        wait_sec=eff_wait_sec,
                        cloud_dispatch=not unattended,
                        config_path=self.firewall_config_path,
                        audit_path=self.firewall_audit_path,
                        metadata={"workflow_slug": clean_slug},
                    )
                    if not pre_decision.allowed:
                        final_status = pre_decision.action_taken or "secret_input_required"
                        final_error = pre_decision.reason or "Secret input cannot run autonomously."
                        return self._finalize(
                            clean_slug=clean_slug,
                            trigger_id=trigger_id,
                            success=False,
                            status=final_status,
                            error=final_error,
                            steps_executed=0,
                            healing_events=healing_events,
                            snapshot_id=snapshot_id,
                            ws_dir=ws_dir,
                            t0=t0,
                        )
                    secret_pre_approved = True

            for step in workflow.steps:
                try:
                    fg_win = self._driver.get_foreground_window()
                except Exception:
                    fg_win = None

                step_secret = bool(step.is_secret_placeholder) or step.action == "secret_input"
                eff_requires_approval = (bool(step.requires_approval) and not approved_by_verified) or (
                    step_secret and not secret_pre_approved
                )
                eff_step_secret = step_secret and not secret_pre_approved
                eff_target_app = step.target_app or clean_slug
                eff_target_url = str((step.metadata or {}).get("url") or "").strip()
                if step.action == "launch":
                    eff_launch = str(step.target_app or step.text or clean_slug).strip()
                    eff_target_app = eff_launch
                    if not eff_target_url and "://" in eff_launch:
                        eff_target_url = eff_launch
                elif step.action == "focus":
                    eff_focus = str(step.target_window or step.text or "").strip()
                    if eff_focus:
                        eff_target_app = (
                            eff_focus if not step.target_app else f"{step.target_app} {eff_focus}"
                        )

                planned_win_title = str(
                    step.target_window
                    or (step.anchor.window_title if step.anchor is not None else "")
                    or (step.text if step.action == "focus" else "")
                ).strip()
                if planned_win_title and step.action not in ("launch", "wait"):
                    win_probe = type(
                        "_PlannedWin", (), {"process_name": step.target_app or "", "title": planned_win_title}
                    )()
                    planned_dec = check_action_allowed(
                        tool_name=f"workflow.{step.action}",
                        target_app=eff_target_app,
                        target_url=eff_target_url,
                        fg_window=win_probe,
                        config_path=self.firewall_config_path,
                        audit_path=self.firewall_audit_path,
                    )
                    if not planned_dec.allowed:
                        final_status = planned_dec.action_taken or "blocked"
                        final_error = planned_dec.reason
                        if rollback_on_failure and snapshot_created:
                            rollback_snapshot(snapshot_id, snapshots_dir=self.snapshots_dir)
                        return self._finalize(
                            clean_slug=clean_slug,
                            trigger_id=trigger_id,
                            success=False,
                            status=final_status,
                            error=final_error,
                            steps_executed=steps_executed,
                            healing_events=healing_events,
                            snapshot_id=snapshot_id,
                            ws_dir=ws_dir,
                            t0=t0,
                        )

                if dry_run:
                    dry_dec = check_action_allowed(
                        tool_name=f"workflow.{step.action}",
                        target_app=eff_target_app,
                        target_url=eff_target_url,
                        fg_window=fg_win,
                        config_path=self.firewall_config_path,
                        audit_path=self.firewall_audit_path,
                    )
                    if not dry_dec.allowed:
                        final_status = dry_dec.action_taken or "blocked"
                        final_error = dry_dec.reason
                        return self._finalize(
                            clean_slug=clean_slug,
                            trigger_id=trigger_id,
                            success=False,
                            status=final_status,
                            error=final_error,
                            steps_executed=steps_executed,
                            healing_events=healing_events,
                            snapshot_id=snapshot_id,
                            ws_dir=ws_dir,
                            t0=t0,
                        )
                    steps_executed += 1
                    continue

                step_decision = evaluate_or_request_approval(
                    tool_name=f"workflow.{step.action}",
                    target_app=eff_target_app,
                    target_url=eff_target_url,
                    fg_window=fg_win,
                    requires_approval=eff_requires_approval,
                    approval_reason=f"Workflow '{clean_slug}' step {step.order} ({step.action})",
                    risk_level="high" if step_secret or step.requires_approval else "medium",
                    kind="secret_input" if eff_step_secret else "approval",
                    caller_context=caller_ctx,
                    unattended=unattended,
                    has_secret_placeholder=eff_step_secret,
                    wait_sec=eff_wait_sec,
                    cloud_dispatch=not unattended,
                    config_path=self.firewall_config_path,
                    audit_path=self.firewall_audit_path,
                    metadata={"workflow_slug": clean_slug},
                )
                if not step_decision.allowed:
                    final_status = step_decision.action_taken or "blocked"
                    final_error = step_decision.reason
                    if rollback_on_failure and snapshot_created:
                        rollback_snapshot(snapshot_id, snapshots_dir=self.snapshots_dir)
                    return self._finalize(
                        clean_slug=clean_slug,
                        trigger_id=trigger_id,
                        success=False,
                        status=final_status,
                        error=final_error,
                        steps_executed=steps_executed,
                        healing_events=healing_events,
                        snapshot_id=snapshot_id,
                        ws_dir=ws_dir,
                        t0=t0,
                    )

                if step.target_window and step.action not in ("launch", "focus", "wait"):
                    try:
                        self._driver.find_and_focus_window(step.target_window, timeout=0.5)
                        fg_win = self._driver.get_foreground_window()
                    except Exception:
                        pass
                    if fg_win is not None:
                        post_focus_dec = check_action_allowed(
                            tool_name=f"workflow.{step.action}",
                            fg_window=fg_win,
                            config_path=self.firewall_config_path,
                            audit_path=self.firewall_audit_path,
                        )
                        if not post_focus_dec.allowed:
                            final_status = post_focus_dec.action_taken or "blocked"
                            final_error = post_focus_dec.reason
                            if rollback_on_failure and snapshot_created:
                                rollback_snapshot(snapshot_id, snapshots_dir=self.snapshots_dir)
                            return self._finalize(
                                clean_slug=clean_slug,
                                trigger_id=trigger_id,
                                success=False,
                                status=final_status,
                                error=final_error,
                                steps_executed=steps_executed,
                                healing_events=healing_events,
                                snapshot_id=snapshot_id,
                                ws_dir=ws_dir,
                                t0=t0,
                            )

                ok = True
                if step.action == "launch":
                    res = self._driver.launch_app(step.target_app or step.text)
                    ok = bool(getattr(res, "success", res))
                elif step.action == "focus":
                    ok = bool(
                        self._driver.find_and_focus_window(step.target_window or step.text, timeout=2.0)
                    )
                elif step.action in ("click", "double_click", "right_click"):
                    coords, heal_meta, mode = self._resolve_target_xy(step, workflow, healing_provider)
                    if coords is None:
                        final_status = mode or "anchor_not_found"
                        final_error = f"Step {step.order} failed to resolve anchor ({mode})."
                        if rollback_on_failure and snapshot_created:
                            rollback_snapshot(snapshot_id, snapshots_dir=self.snapshots_dir)
                        return self._finalize(
                            clean_slug=clean_slug,
                            trigger_id=trigger_id,
                            success=False,
                            status=final_status,
                            error=final_error,
                            steps_executed=steps_executed,
                            healing_events=healing_events,
                            snapshot_id=snapshot_id,
                            ws_dir=ws_dir,
                            t0=t0,
                        )
                    if heal_meta is not None:
                        heal_meta["step_id"] = step.step_id
                        healing_events.append(heal_meta)
                    if step.action == "double_click":
                        ok = bool(self._driver.double_click(coords[0], coords[1]))
                    elif step.action == "right_click":
                        ok = bool(self._driver.click(coords[0], coords[1], button="right"))
                    else:
                        ok = bool(self._driver.click(coords[0], coords[1], button="left"))
                elif step.action == "type":
                    if step.anchor is not None and (
                        (step.anchor.name and step.anchor.name != "[REDACTED_SECRET]")
                        or step.anchor.automation_id
                    ):
                        coords, heal_meta, mode = self._resolve_target_xy(step, workflow, healing_provider)
                        if coords is None:
                            final_status = mode or "anchor_not_found"
                            final_error = f"Step {step.order} failed to resolve type anchor ({mode})."
                            if rollback_on_failure and snapshot_created:
                                rollback_snapshot(snapshot_id, snapshots_dir=self.snapshots_dir)
                            return self._finalize(
                                clean_slug=clean_slug,
                                trigger_id=trigger_id,
                                success=False,
                                status=final_status,
                                error=final_error,
                                steps_executed=steps_executed,
                                healing_events=healing_events,
                                snapshot_id=snapshot_id,
                                ws_dir=ws_dir,
                                t0=t0,
                            )
                        if heal_meta is not None:
                            heal_meta["step_id"] = step.step_id
                            healing_events.append(heal_meta)
                        self._driver.click(coords[0], coords[1], button="left")
                    ok = bool(self._driver.type_text(step.text))
                elif step.action == "hotkey":
                    ok = bool(self._driver.send_hotkey(list(step.keys)))
                elif step.action == "scroll":
                    ok = bool(self._driver.scroll(int(step.scroll_delta)))
                elif step.action == "wait":
                    time.sleep(min(2.0, max(0.0, float(step.delay_ms) / 1000.0)))
                    ok = True
                elif step.action == "secret_input":
                    # Only reachable when an operator explicitly approved interactive continuation
                    ok = True
                else:
                    final_status = "unsupported_action"
                    final_error = f"Unsupported step action '{step.action}'"
                    ok = False

                if not ok:
                    final_status = "step_failed"
                    final_error = final_error or f"Step {step.order} ({step.action}) failed."
                    if rollback_on_failure and snapshot_created:
                        rollback_snapshot(snapshot_id, snapshots_dir=self.snapshots_dir)
                    return self._finalize(
                        clean_slug=clean_slug,
                        trigger_id=trigger_id,
                        success=False,
                        status=final_status,
                        error=final_error,
                        steps_executed=steps_executed,
                        healing_events=healing_events,
                        snapshot_id=snapshot_id,
                        ws_dir=ws_dir,
                        t0=t0,
                    )

                steps_executed += 1

            success = True
            final_status = "dry_run_ok" if dry_run else "completed"
            return self._finalize(
                clean_slug=clean_slug,
                trigger_id=trigger_id,
                success=success,
                status=final_status,
                error="",
                steps_executed=steps_executed,
                healing_events=healing_events,
                snapshot_id=snapshot_id,
                ws_dir=ws_dir,
                t0=t0,
            )
        except Exception as exc:
            if rollback_on_failure and snapshot_created:
                rollback_snapshot(snapshot_id, snapshots_dir=self.snapshots_dir)
            return self._finalize(
                clean_slug=clean_slug,
                trigger_id=trigger_id,
                success=False,
                status="runner_error",
                error=str(exc),
                steps_executed=steps_executed,
                healing_events=healing_events,
                snapshot_id=snapshot_id,
                ws_dir=ws_dir,
                t0=t0,
            )

    def _finalize(
        self,
        *,
        clean_slug: str,
        trigger_id: str,
        success: bool,
        status: str,
        error: str,
        steps_executed: int,
        healing_events: List[Dict[str, Any]],
        snapshot_id: str,
        ws_dir: Path,
        t0: float,
    ) -> Dict[str, Any]:
        duration_sec = round(max(0.0, time.perf_counter() - t0), 4)
        receipt = finalize_execution_receipt(
            summary=f"Workflow '{clean_slug}' {status}",
            success=success,
            status=status,
            duration_sec=duration_sec,
            actions_count=steps_executed,
            tools_used=["extra_workflow_run"],
            workspace_dir=ws_dir,
            receipts_path=self.receipts_path,
        )
        out: Dict[str, Any] = {
            "success": success,
            "status": status,
            "slug": clean_slug,
            "trigger_id": trigger_id,
            "steps_executed": steps_executed,
            "duration_sec": duration_sec,
            "cost_usd": 0.0,
            "healing_events": healing_events,
            "snapshot_id": snapshot_id,
            "receipt_hash": receipt.get("receipt_hash", ""),
            "execution_receipt": receipt,
        }
        if error:
            out["error"] = error
        return out
