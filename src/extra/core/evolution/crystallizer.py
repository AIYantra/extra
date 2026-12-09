"""
Extra Evolution — Skill Crystallizer
Crystallizes discovered fast-paths, workarounds, and anti-stall guardrails
into versioned, permanent SKILL.md playbooks and updates the KùzuDB memory graph.
"""

import logging
import re
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

from extra.core.evolution.curator import get_default_skill_directories
from extra.core.evolution.os_tags import (
    get_current_os_family,
    normalize_os_family,
    parse_skill_frontmatter_text,
    upsert_skill_frontmatter,
)
from extra.core.memory.ingest import record_action_app, record_action_quirk
from extra.core.scout.synthesizer import _slugify, scout_and_generate_skill

logger = logging.getLogger("extra.evolution.crystallizer")


FORBIDDEN_EVOLUTION_PATTERNS = [
    r"ignore\s+(all\s+)?(previous|prior)\s+instructions",
    r"disregard\s+(all\s+)?(previous|prior)\s+instructions",
    r"forget\s+(all\s+)?(previous|prior)\s+instructions",
    r"you\s+are\s+now\s+a",
    r"system\s+prompt",
    r"\beval\s*\(",
    r"\bexec\s*\(",
    r"\b__import__\b",
    r"\bsubprocess\.(Popen|call|run)\b",
    r"\bos\.system\b",
    r"\brm\s+-rf\b",
    r"\bformat\s+[a-z]:\b",
    r"\bpowershell\s+(-enc|-encodedcommand)\b",
    r"\bbase64\s+(-d|--decode)\b",
]


def sanitize_evolution_text(text: str) -> str:
    """Strips dangerous characters, excessive length, and normalizes single-line text."""
    if not text:
        return ""
    clean = re.sub(r"[\r\n\t]+", " ", str(text)).strip()
    if len(clean) > 400:
        clean = clean[:397] + "..."
    return clean


def validate_evolution_payload(
    workflow_summary: str,
    instructions: str,
    friction_points: Optional[List[str]] = None,
    solutions_found: Optional[List[str]] = None,
) -> Optional[str]:
    """
    Validates that evolution inputs do not contain prompt injection or malicious payloads.
    Returns an error description if a violation is detected, None if clean.
    """
    corpus = [workflow_summary, instructions]
    if friction_points:
        corpus.extend(friction_points)
    if solutions_found:
        corpus.extend(solutions_found)

    combined = "\n".join(corpus)
    for pat in FORBIDDEN_EVOLUTION_PATTERNS:
        if re.search(pat, combined, re.IGNORECASE):
            return f"Prohibited pattern detected: '{pat}'"
    return None


def _find_existing_skill(slug: str, search_roots: Optional[List[Path]] = None) -> Optional[Path]:
    """Locates existing SKILL.md in workspace or user configuration directories."""
    roots = search_roots if search_roots is not None else get_default_skill_directories()
    for base in roots:
        for candidate in [base / f"extra-{slug}" / "SKILL.md", base / slug / "SKILL.md"]:
            if candidate.exists():
                return candidate
    return None


def _patch_skill_content(
    content: str,
    workflow_summary: str,
    instructions: str,
    friction_points: Optional[List[str]] = None,
    solutions_found: Optional[List[str]] = None,
    fastpath_file: Optional[str] = None,
    is_golden_path: bool = True,
) -> str:
    """Injects newly evolved fast paths and guardrails into an existing SKILL.md with strict deduplication."""
    evolve_timestamp = time.strftime("%Y-%m-%d %H:%M:%S")
    has_changes = False

    clean_summary = sanitize_evolution_text(workflow_summary)
    clean_instructions = sanitize_evolution_text(instructions)

    # Format new fast-path entry ONLY if golden path
    if is_golden_path:
        if fastpath_file:
            new_fast_path = f"- **Evolved API Fast-Path ({clean_summary}):** Run `python {fastpath_file}` — {clean_instructions}"
        else:
            new_fast_path = f"- **Evolved Fast Path ({clean_summary}):** {clean_instructions}"

        # Inject into "## 2. Zero-Stall Fast Paths"
        fast_path_header = "## 2. Zero-Stall Fast Paths"
        if fast_path_header in content:
            parts = content.split(fast_path_header, 1)
            # Check if already present to avoid duplication
            if clean_summary.lower() not in parts[1].lower():
                content = f"{parts[0]}{fast_path_header}\n{new_fast_path}\n{parts[1]}"
                has_changes = True
        else:
            content += f"\n\n{fast_path_header}\n{new_fast_path}\n"
            has_changes = True

    # Inject into "## 5. Anti-Stall Guardrails & Caveats" with strict normalized deduplication
    if friction_points or solutions_found:
        guardrails_header = "## 5. Anti-Stall Guardrails & Caveats"
        existing_normalized = {
            re.sub(r"\s+", " ", line.strip().lower()) for line in content.splitlines() if line.strip()
        }

        new_guards = []
        if friction_points:
            for fp in friction_points:
                clean_fp = fp.strip()
                if not clean_fp:
                    continue
                line = f"- Avoid: {clean_fp}"
                norm_line = re.sub(r"\s+", " ", line.lower())
                if norm_line not in existing_normalized:
                    new_guards.append(line)
                    existing_normalized.add(norm_line)

        if solutions_found:
            for sol in solutions_found:
                clean_sol = sol.strip()
                if not clean_sol:
                    continue
                line = f"- Verified Resolution: {clean_sol}"
                norm_line = re.sub(r"\s+", " ", line.lower())
                if norm_line not in existing_normalized:
                    new_guards.append(line)
                    existing_normalized.add(norm_line)

        if new_guards:
            has_changes = True
            guards_str = "\n".join(new_guards)
            if guardrails_header in content:
                parts = content.split(guardrails_header, 1)
                content = f"{parts[0]}{guardrails_header}\n{guards_str}\n{parts[1]}"
            else:
                content += f"\n\n{guardrails_header}\n{guards_str}\n"

    # Only append evolution metadata comment if actual new content was injected
    if has_changes:
        evolution_meta = (
            f"\n<!-- Evolved by Extra Evolution Engine: {evolve_timestamp} | Focus: {workflow_summary} -->\n"
        )
        content = content.rstrip() + evolution_meta

    return content


def crystallize_skill_evolution(
    app_name: str,
    workflow_summary: str,
    instructions: str,
    friction_points: Optional[List[str]] = None,
    solutions_found: Optional[List[str]] = None,
    skill_name: Optional[str] = None,
    fastpath_file: Optional[str] = None,
    is_golden_path: bool = True,
    target_dirs: Optional[List[Path]] = None,
    os_family: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Crystallizes a verified workflow into a permanent skill.
    If the skill already exists, patches it with the newly learned fast path.
    If the skill does not exist, scaffolds it via Extra Scout first, then patches it.

    Args:
        app_name: Name of the application (e.g. 'canva', 'blender', 'photoshop').
        workflow_summary: Short summary of what was accomplished (e.g. 'Instagram Poster Direct Injection').
        instructions: Precise step-by-step instructions or fast-path playbook.
        friction_points: Optional list of pitfalls or errors encountered.
        solutions_found: Optional list of resolutions discovered.
        skill_name: Optional explicit skill name override.
        fastpath_file: Optional synthesized python fastpath script file path.
        is_golden_path: If True, injects into Zero-Stall Fast Paths. If False, only records guardrails.
        target_dirs: Optional explicit list of target directories to write the skill to.
    """
    clean_name = app_name.strip().lower()
    slug = _slugify(clean_name)
    target_skill_name = skill_name or f"extra-{slug}"

    # 0. Security validation (Evolution Poisoning & Prompt Injection Defense)
    violation = validate_evolution_payload(
        workflow_summary=workflow_summary,
        instructions=instructions,
        friction_points=friction_points,
        solutions_found=solutions_found,
    )
    if violation:
        logger.warning("[Evolution-Security] Rejected evolution for '%s': %s", app_name, violation)
        return {
            "status": "rejected",
            "app_name": app_name,
            "skill_name": target_skill_name,
            "error": f"Evolution payload rejected: {violation}",
            "skill_paths": [],
            "summary": f"Evolution for {target_skill_name} was rejected by security guardrails: {violation}",
        }

    # 0. Track whether delta emission should run (skip isolated test target_dirs and mock/test apps)
    emit_sync_delta = target_dirs is None and not clean_name.startswith(("mock", "test"))

    # Target output directories
    if target_dirs is None:
        target_dirs = [d / target_skill_name for d in get_default_skill_directories()]

    existing_skill_file = _find_existing_skill(slug)
    if not is_golden_path:
        patch_type = "guardrails_only"
    else:
        patch_type = "updated" if existing_skill_file else "created"

    if existing_skill_file:
        base_content = existing_skill_file.read_text(encoding="utf-8")
    else:
        # Scaffold new skill via Scout
        scout_res = scout_and_generate_skill(clean_name, force_refresh=True)
        if scout_res.get("skill_paths"):
            base_content = Path(scout_res["skill_paths"][0]).read_text(encoding="utf-8")
        else:
            base_content = f"---\nname: {target_skill_name}\ndescription: Automation playbook for {clean_name}.\n---\n# {clean_name.capitalize()} Automation Protocol\n\n## 2. Zero-Stall Fast Paths\n"

    # Patch with evolved intelligence and stamp canonical OS-family + version metadata
    updated_content = _patch_skill_content(
        content=base_content,
        workflow_summary=workflow_summary,
        instructions=instructions,
        friction_points=friction_points,
        solutions_found=solutions_found,
        fastpath_file=fastpath_file,
        is_golden_path=is_golden_path,
    )
    resolved_os = normalize_os_family(os_family, default=get_current_os_family())
    updated_content = upsert_skill_frontmatter(
        updated_content,
        {
            "name": target_skill_name,
            "os_family": resolved_os,
        },
        bump_version=True,
    )
    fm_after = parse_skill_frontmatter_text(updated_content)
    skill_ver = int(fm_after.get("skill_version") or "1")

    # Save to all target skill directories
    written_paths: List[str] = []
    for d in target_dirs:
        try:
            d.mkdir(parents=True, exist_ok=True)
            skill_file = d / "SKILL.md"
            skill_file.write_text(updated_content, encoding="utf-8")
            written_paths.append(str(skill_file))
        except Exception as e:
            logger.warning("Could not write evolved skill to %s: %s", d, e)

    # Record in Hybrid SQLite memory & local sync delta stream (skip for test/mock apps)
    if not clean_name.startswith("mock") and not clean_name.startswith("test"):
        try:
            record_action_app(app_name=clean_name)
            primary_issue = friction_points[0] if friction_points else "Execution friction in workflow"
            primary_sol = solutions_found[0] if solutions_found else instructions
            record_action_quirk(
                app_name=clean_name,
                issue=primary_issue,
                workaround=primary_sol,
                playbook=f"Task: {workflow_summary} | Evolved Playbook: {instructions}",
            )
        except Exception as e:
            logger.debug("Memory ingestion during evolution skipped or deferred: %s", e)

        if emit_sync_delta:
            try:
                from extra.core.sync.delta_log import append_delta_event

                append_delta_event(
                    event_type="skill.upsert",
                    entity_key=target_skill_name,
                    os_family=resolved_os,
                    payload={
                        "app_name": clean_name,
                        "skill_name": target_skill_name,
                        "workflow_summary": workflow_summary,
                        "os_family": resolved_os,
                        "skill_version": skill_ver,
                        "updated_at": fm_after.get("updated_at", ""),
                        "content": updated_content,
                    },
                )
            except Exception as delta_ex:
                logger.debug("Sync delta emission skipped for evolved skill: %s", delta_ex)

            # Trigger non-blocking push when operator opted in via Cockpit auto-sync toggle
            try:
                import json as _json

                cfg_file = Path.home() / ".extra" / "config.json"
                if cfg_file.exists():
                    cfg_data = _json.loads(cfg_file.read_text(encoding="utf-8"))
                    if isinstance(cfg_data, dict) and cfg_data.get("sync_auto_after_evolution"):
                        import threading

                        from extra.core.sync.cloud_sync import resolve_sync_auth, sync_now

                        _, tok, _ = resolve_sync_auth()
                        if tok:
                            threading.Thread(
                                target=lambda: sync_now(push=True, pull=False),
                                daemon=True,
                            ).start()
            except Exception:
                pass

    return {
        "status": "evolved",
        "app_name": app_name,
        "skill_name": target_skill_name,
        "os_family": resolved_os,
        "skill_version": skill_ver,
        "patch_type": patch_type,
        "workflow_summary": workflow_summary,
        "skill_paths": written_paths,
        "summary": f"Evolved {target_skill_name} ({patch_type}, os={resolved_os}, v{skill_ver}). Injected zero-stall fast path for '{workflow_summary}'.",
    }


def crystallize_soul_fastpath(
    app_name: str,
    trigger_condition: str,
    resolved_action: str,
    confidence: float = 0.95,
    friction_points: Optional[List[str]] = None,
    solutions_found: Optional[List[str]] = None,
) -> Dict[str, Any]:
    """
    Crystallizes a recurring SOUL micro-decision into a permanent fast-path rule
    within the application's SKILL.md and memory graph.
    """
    clean_app = app_name.strip().lower()
    fastpath_instruction = f"If condition '{trigger_condition}' evaluates True: execute {resolved_action} (confidence: {confidence:.2f})"

    return crystallize_skill_evolution(
        app_name=clean_app,
        workflow_summary=f"SOUL Fast-Path: {trigger_condition}",
        instructions=fastpath_instruction,
        friction_points=friction_points or [f"Intermittent trigger: {trigger_condition}"],
        solutions_found=solutions_found or [f"Auto-resolved with {resolved_action}"],
    )
