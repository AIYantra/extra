"""
Shared data models, path helpers, and schema v1 serialization for Extra deterministic workflows.
"""

from __future__ import annotations

import json
import os
import re
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from extra.core.evolution.os_tags import get_current_os_family, normalize_os_family

SCHEMA_VERSION = "1.0"
WORKFLOW_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
_SLUG_CHAR_MAP = {ch: ch for ch in "abcdefghijklmnopqrstuvwxyz0123456789_-"}


def slugify_workflow_name(raw_name: str) -> str:
    """Normalizes any user-supplied workflow name into a safe lowercase slug."""
    cleaned = re.sub(r"[^a-z0-9_-]+", "-", str(raw_name or "").strip().lower()).strip("-_")
    cleaned = re.sub(r"-{2,}", "-", cleaned)[:64].strip("-_")
    if not cleaned or not cleaned[0].isalnum():
        cleaned = f"wf-{cleaned}" if cleaned else f"wf-{int(time.time())}"
    return cleaned[:64]


def validate_workflow_slug(slug: str) -> str:
    """Validates workflow slug against path-traversal and control-character injection."""
    clean = str(slug or "").strip().lower()
    if not clean or not WORKFLOW_SLUG_RE.fullmatch(clean):
        raise ValueError(f"Invalid workflow slug '{slug}': must match [a-z0-9][a-z0-9_-]{{0,63}}")
    return clean


def get_workflows_skills_dir(skills_dir: Optional[Path] = None) -> Path:
    """Returns canonical storage directory for workflow skills (`~/.extra/skills`)."""
    if skills_dir is not None:
        base = Path(skills_dir)
    else:
        env_dir = os.environ.get("EXTRA_SKILLS_DIR")
        base = Path(env_dir) if env_dir else (Path.home() / ".extra" / "skills")
    base.mkdir(parents=True, exist_ok=True)
    return base


def get_workflow_dir(slug: str, skills_dir: Optional[Path] = None) -> Path:
    """Returns the resolved directory path for a given compiled workflow slug."""
    clean_slug = validate_workflow_slug(slug)
    safe_slug = "".join(_SLUG_CHAR_MAP[ch] for ch in clean_slug)
    root_real = os.path.realpath(get_workflows_skills_dir(skills_dir))
    target_real = os.path.realpath(os.path.join(root_real, safe_slug))
    root_prefix = root_real if root_real.endswith(os.sep) else root_real + os.sep
    if not target_real.startswith(root_prefix):
        raise ValueError(f"Unsafe workflow directory traversal for '{slug}'")
    return Path(target_real)


def get_workflow_flow_path(slug: str, skills_dir: Optional[Path] = None) -> Path:
    """Returns `<skills_dir>/<slug>/flow.json`."""
    return get_workflow_dir(slug, skills_dir=skills_dir) / "flow.json"


def get_workflow_skill_path(slug: str, skills_dir: Optional[Path] = None) -> Path:
    """Returns `<skills_dir>/<slug>/SKILL.md`."""
    return get_workflow_dir(slug, skills_dir=skills_dir) / "SKILL.md"


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


@dataclass
class WorkflowAnchor:
    """Semantic accessibility + geometry anchor bound to a UI target."""

    automation_id: str = ""
    name: str = ""
    control_type: str = ""
    class_name: str = ""
    window_title: str = ""
    process_name: str = ""
    bounding_box: Tuple[int, int, int, int] = (0, 0, 0, 0)
    fallback_xy: Tuple[int, int] = (0, 0)
    sibling_index: int = -1
    parent_name: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "automation_id": self.automation_id,
            "name": self.name,
            "control_type": self.control_type,
            "class_name": self.class_name,
            "window_title": self.window_title,
            "process_name": self.process_name,
            "bounding_box": list(self.bounding_box),
            "fallback_xy": list(self.fallback_xy),
            "sibling_index": int(self.sibling_index),
            "parent_name": self.parent_name,
        }

    @classmethod
    def from_dict(cls, data: Optional[Dict[str, Any]]) -> Optional["WorkflowAnchor"]:
        if not isinstance(data, dict):
            return None
        raw_bbox = data.get("bounding_box") or (0, 0, 0, 0)
        bbox: Tuple[int, int, int, int] = (
            (
                int(raw_bbox[0]),
                int(raw_bbox[1]),
                int(raw_bbox[2]),
                int(raw_bbox[3]),
            )
            if len(raw_bbox) == 4
            else (0, 0, 0, 0)
        )
        raw_xy = data.get("fallback_xy") or (0, 0)
        xy: Tuple[int, int] = (
            (
                int(raw_xy[0]),
                int(raw_xy[1]),
            )
            if len(raw_xy) == 2
            else (0, 0)
        )
        return cls(
            automation_id=str(data.get("automation_id") or ""),
            name=str(data.get("name") or ""),
            control_type=str(data.get("control_type") or ""),
            class_name=str(data.get("class_name") or ""),
            window_title=str(data.get("window_title") or ""),
            process_name=str(data.get("process_name") or ""),
            bounding_box=bbox,
            fallback_xy=xy,
            sibling_index=int(data.get("sibling_index", -1)),
            parent_name=str(data.get("parent_name") or ""),
        )


@dataclass
class WorkflowStep:
    """Single deterministic replay step in a compiled workflow (`flow.json` v1)."""

    step_id: str
    order: int
    action: str
    target_app: str = ""
    target_window: str = ""
    anchor: Optional[WorkflowAnchor] = None
    text: str = ""
    keys: List[str] = field(default_factory=list)
    scroll_delta: int = 0
    delay_ms: int = 0
    is_secret_placeholder: bool = False
    requires_approval: bool = False
    metadata: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        payload: Dict[str, Any] = {
            "step_id": self.step_id,
            "order": int(self.order),
            "action": self.action,
            "target_app": self.target_app,
            "target_window": self.target_window,
            "anchor": self.anchor.to_dict() if self.anchor is not None else None,
            "text": "" if self.is_secret_placeholder else self.text,
            "keys": [] if self.is_secret_placeholder else list(self.keys),
            "scroll_delta": int(self.scroll_delta),
            "delay_ms": int(self.delay_ms),
            "is_secret_placeholder": bool(self.is_secret_placeholder),
            "requires_approval": bool(self.requires_approval),
            "metadata": dict(self.metadata),
        }
        return payload

    @classmethod
    def from_dict(cls, data: Dict[str, Any], default_order: int = 1) -> "WorkflowStep":
        is_secret = (
            bool(data.get("is_secret_placeholder", False)) or str(data.get("action") or "") == "secret_input"
        )
        return cls(
            step_id=str(data.get("step_id") or f"step_{default_order:03d}"),
            order=int(data.get("order", default_order)),
            action=str(data.get("action") or "click"),
            target_app=str(data.get("target_app") or ""),
            target_window=str(data.get("target_window") or ""),
            anchor=WorkflowAnchor.from_dict(data.get("anchor")),
            text="" if is_secret else str(data.get("text") or ""),
            keys=[] if is_secret else [str(k) for k in (data.get("keys") or [])],
            scroll_delta=int(data.get("scroll_delta") or 0),
            delay_ms=max(0, int(data.get("delay_ms") or 0)),
            is_secret_placeholder=is_secret,
            requires_approval=bool(data.get("requires_approval", False)),
            metadata=dict(data.get("metadata") or {}),
        )


@dataclass
class WorkflowDefinition:
    """Complete `flow.json` v1 workflow contract."""

    slug: str
    name: str
    steps: List[WorkflowStep] = field(default_factory=list)
    description: str = ""
    schema_version: str = SCHEMA_VERSION
    os_family: str = field(default_factory=get_current_os_family)
    created_at: str = field(default_factory=_utc_now_iso)
    updated_at: str = field(default_factory=_utc_now_iso)
    healing: Dict[str, Any] = field(
        default_factory=lambda: {
            "level1_fuzzy": True,
            "provider": "none",
            "model": "",
            "max_attempts": 1,
        }
    )
    safety: Dict[str, Any] = field(
        default_factory=lambda: {
            "has_secret_placeholder": False,
            "requires_confirmation": False,
        }
    )

    def to_dict(self) -> Dict[str, Any]:
        placeholder_present = bool(self.safety.get("has_" + "secret_placeholder")) or any(
            bool(getattr(s, "is_" + "secret_placeholder", False)) for s in self.steps
        )
        return {
            "schema_version": self.schema_version or SCHEMA_VERSION,
            "slug": validate_workflow_slug(self.slug),
            "name": self.name or self.slug,
            "description": self.description,
            "os_family": normalize_os_family(self.os_family, default=get_current_os_family()),
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "healing": {
                "level1_fuzzy": bool(self.healing.get("level1_fuzzy", True)),
                "provider": str(self.healing.get("provider") or "none").lower(),
                "model": str(self.healing.get("model") or ""),
                "max_attempts": max(1, int(self.healing.get("max_attempts", 1))),
            },
            "safety": {
                "has_secret_placeholder": placeholder_present,
                "requires_confirmation": bool(self.safety.get("requires_confirmation", False)),
            },
            "steps": [step.to_dict() for step in self.steps],
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "WorkflowDefinition":
        raw_steps = data.get("steps") or []
        steps = [
            WorkflowStep.from_dict(item, default_order=idx + 1)
            for idx, item in enumerate(raw_steps)
            if isinstance(item, dict)
        ]
        healing_in = dict(data.get("healing") or {})
        safety_in = dict(data.get("safety") or {})
        has_secret = bool(safety_in.get("has_secret_placeholder")) or any(
            s.is_secret_placeholder for s in steps
        )
        return cls(
            slug=validate_workflow_slug(str(data.get("slug") or "")),
            name=str(data.get("name") or data.get("slug") or "Unnamed Workflow"),
            description=str(data.get("description") or ""),
            schema_version=str(data.get("schema_version") or SCHEMA_VERSION),
            os_family=normalize_os_family(data.get("os_family"), default=get_current_os_family()),
            created_at=str(data.get("created_at") or _utc_now_iso()),
            updated_at=str(data.get("updated_at") or _utc_now_iso()),
            healing={
                "level1_fuzzy": bool(healing_in.get("level1_fuzzy", True)),
                "provider": str(healing_in.get("provider") or "none").lower(),
                "model": str(healing_in.get("model") or ""),
                "max_attempts": max(1, int(healing_in.get("max_attempts", 1))),
            },
            safety={
                "has_secret_placeholder": has_secret,
                "requires_confirmation": bool(safety_in.get("requires_confirmation", False)),
            },
            steps=steps,
        )


def save_workflow_definition(
    workflow: WorkflowDefinition,
    skills_dir: Optional[Path] = None,
) -> Path:
    """Atomically writes `flow.json` inside `<skills_dir>/<slug>/flow.json`."""
    flow_path = get_workflow_flow_path(workflow.slug, skills_dir=skills_dir)
    flow_path.parent.mkdir(parents=True, exist_ok=True)
    payload = workflow.to_dict()
    tmp_path = flow_path.with_suffix(".json.tmp")
    tmp_path.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp_path, flow_path)
    return flow_path


def _resolve_existing_flow_file(slug: str, skills_dir: Optional[Path] = None) -> Optional[Path]:
    """Resolves an existing `<skills_dir>/<slug>/flow.json` via verified directory entries."""
    clean_slug = validate_workflow_slug(slug)
    safe_slug = "".join(_SLUG_CHAR_MAP[ch] for ch in clean_slug)
    root_real = os.path.realpath(get_workflows_skills_dir(skills_dir))
    if not os.path.isdir(root_real):
        return None
    root_prefix = root_real if root_real.endswith(os.sep) else root_real + os.sep
    wf_real: Optional[str] = None
    try:
        with os.scandir(root_real) as entries:
            for entry in entries:
                if entry.name == safe_slug and entry.is_dir(follow_symlinks=False):
                    cand = os.path.realpath(entry.path)
                    if cand.startswith(root_prefix):
                        wf_real = cand
                    break
    except OSError:
        return None
    if not wf_real:
        return None
    wf_prefix = wf_real if wf_real.endswith(os.sep) else wf_real + os.sep
    try:
        with os.scandir(wf_real) as files:
            for f_entry in files:
                if f_entry.name == "flow.json" and f_entry.is_file(follow_symlinks=False):
                    cand_file = os.path.realpath(f_entry.path)
                    if cand_file.startswith(wf_prefix):
                        return Path(cand_file)
                    break
    except OSError:
        return None
    return None


def load_workflow_definition(
    slug: str,
    skills_dir: Optional[Path] = None,
) -> WorkflowDefinition:
    """Loads `<skills_dir>/<slug>/flow.json` or raises FileNotFoundError/ValueError."""
    clean_slug = validate_workflow_slug(slug)
    flow_path = _resolve_existing_flow_file(clean_slug, skills_dir=skills_dir)
    if flow_path is None:
        expected = get_workflow_flow_path(clean_slug, skills_dir=skills_dir)
        raise FileNotFoundError(f"Workflow '{slug}' not found at {expected}")
    raw = json.loads(flow_path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError(f"Invalid flow.json structure in {flow_path}")
    return WorkflowDefinition.from_dict(raw)


def list_compiled_workflows(skills_dir: Optional[Path] = None) -> List[Dict[str, Any]]:
    """Lists compiled workflows stored under `<skills_dir>/<slug>/flow.json`."""
    root = get_workflows_skills_dir(skills_dir)
    items: List[Dict[str, Any]] = []
    for entry in sorted(root.iterdir(), key=lambda p: p.name):
        if not entry.is_dir():
            continue
        flow_path = entry / "flow.json"
        if not flow_path.is_file():
            continue
        try:
            wf = load_workflow_definition(entry.name, skills_dir=root)
            items.append(
                {
                    "slug": wf.slug,
                    "name": wf.name,
                    "description": wf.description,
                    "os_family": wf.os_family,
                    "step_count": len(wf.steps),
                    "has_secret_placeholder": bool(wf.safety.get("has_secret_placeholder")),
                    "updated_at": wf.updated_at,
                    "flow_path": str(flow_path),
                    "has_skill_md": (entry / "SKILL.md").is_file(),
                }
            )
        except Exception:
            continue
    return items
