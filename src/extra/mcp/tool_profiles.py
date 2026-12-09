"""
MCP Tool Profiles & Progressive Disclosure Catalog (P0.3).

Partitions Extra's 43 desktop automation tools into 5 focused profile groups
plus 2 progressive-disclosure meta-tools (`extra_tool_search`, `extra_call_tool`)
so default MCP sessions expose 13 essential tools (~71% token reduction) while
allowing dynamic on-demand discovery and activation of the full 45-tool catalog.
"""

from __future__ import annotations

import asyncio
import functools
import inspect
import logging
import os
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

logger = logging.getLogger("extra.mcp.profiles")

META_TOOLS: Tuple[str, ...] = (
    "extra_tool_search",
    "extra_call_tool",
)

TOOL_GROUPS: Dict[str, Tuple[str, ...]] = {
    "core": (
        "extra_screenshot",
        "extra_click",
        "extra_click_element",
        "extra_type",
        "extra_hotkey",
        "extra_inspect_ui",
        "extra_launch",
        "extra_focus_window",
        "extra_snap_layout",
        "extra_batch_actions",
        "extra_task_complete",
    ),
    "browser": (
        "extra_browser",
        "extra_form_fill",
        "extra_scroll",
        "extra_confirm_modal",
        "extra_soul_wait",
    ),
    "creative": (
        "extra_mouse_move",
        "extra_drag",
        "extra_stroke",
        "extra_translate_screen",
    ),
    "automation": (
        "extra_set_mode",
        "extra_subtask_run",
        "extra_fs_batch",
        "extra_task_start",
        "extra_stats",
        "extra_scout_app",
        "extra_evolve_skill",
        "extra_recall_memory",
        "extra_indicate_status",
        "extra_curate_skills",
        "extra_execute_bridge",
        "extra_harness_run",
        "extra_hub_manage",
        "extra_harness_synthesize",
        "extra_blueprint_start",
        "extra_blueprint_milestone",
        "extra_workspace_export",
        "extra_workflow_record",
        "extra_workflow_run",
    ),
    "verification": (
        "extra_verify_lineage",
        "extra_verify_state",
        "extra_child_session_status",
        "extra_request_approval",
    ),
}

_TOOL_TO_GROUP: Dict[str, str] = {
    tool_name: group_name for group_name, names in TOOL_GROUPS.items() for tool_name in names
}
for _meta_name in META_TOOLS:
    _TOOL_TO_GROUP[_meta_name] = "meta"

# Full catalog snapshot populated once all tools are decorated on the MCPServer
_TOOL_CATALOG: Dict[str, Dict[str, Any]] = {}


def get_tool_group(tool_name: str) -> str:
    """Returns the profile group name for a given Extra tool."""
    return _TOOL_TO_GROUP.get(tool_name, "automation")


def snapshot_tool_catalog(mcp_server: Any) -> Dict[str, Dict[str, Any]]:
    """
    Captures all tools currently registered on `mcp_server` into `_TOOL_CATALOG`.
    Safe to call repeatedly; existing catalog entries are preserved even after
    `remove_tool()` hides them from active `tools/list`.
    """
    tool_manager = getattr(mcp_server, "_tool_manager", None)
    if tool_manager is None:
        return _TOOL_CATALOG

    for tool in list(tool_manager.list_tools()):
        if tool.name not in _TOOL_CATALOG:
            _TOOL_CATALOG[tool.name] = {
                "name": tool.name,
                "fn": tool.fn,
                "title": getattr(tool, "title", None),
                "description": getattr(tool, "description", None),
                "annotations": getattr(tool, "annotations", None),
                "icons": getattr(tool, "icons", None),
                "meta": getattr(tool, "meta", None),
                "parameters": getattr(tool, "parameters", {}) or {},
                "group": get_tool_group(tool.name),
            }
    return _TOOL_CATALOG


def get_catalog_names() -> List[str]:
    """Returns all known tool names from the catalog (or static groups before snapshot)."""
    if _TOOL_CATALOG:
        return list(_TOOL_CATALOG.keys())
    ordered: List[str] = []
    for names in TOOL_GROUPS.values():
        ordered.extend(names)
    ordered.extend(META_TOOLS)
    return ordered


def resolve_profile_tools(
    profile: Optional[str] = None,
    available_names: Optional[Iterable[str]] = None,
) -> Set[str]:
    """
    Resolves a profile specification (e.g. 'core', 'core,browser', 'full')
    into the set of tool names that should be exposed on `tools/list`.
    Meta-tools (`extra_tool_search`, `extra_call_tool`) are always included.
    """
    known: Set[str] = set(available_names) if available_names is not None else set(get_catalog_names())
    raw = (profile if profile is not None else os.environ.get("EXTRA_MCP_PROFILE", "core")).strip().lower()
    if not raw:
        raw = "core"

    tokens = [tok.strip() for tok in raw.split(",") if tok.strip()]
    if not tokens:
        tokens = ["core"]

    selected: Set[str] = {m for m in META_TOOLS if not known or m in known}

    for token in tokens:
        if token in ("full", "all", "*"):
            return set(known)
        if token in TOOL_GROUPS:
            for name in TOOL_GROUPS[token]:
                if not known or name in known:
                    selected.add(name)
        elif token in known:
            selected.add(token)
        else:
            valid = ", ".join(list(TOOL_GROUPS.keys()) + ["full"])
            raise ValueError(f"Unknown MCP profile or tool '{token}'. Valid profiles: {valid}")

    return selected


def _restore_tool(mcp_server: Any, entry: Dict[str, Any]) -> bool:
    """Re-registers a snapshotted tool onto `mcp_server`."""
    tool_manager = getattr(mcp_server, "_tool_manager", None)
    if tool_manager is not None and tool_manager.get_tool(entry["name"]) is not None:
        return False

    mcp_server.add_tool(
        entry["fn"],
        name=entry["name"],
        title=entry.get("title"),
        description=entry.get("description"),
        annotations=entry.get("annotations"),
        icons=entry.get("icons"),
        meta=entry.get("meta"),
    )
    return True


def apply_tool_profile(mcp_server: Any, profile: Optional[str] = None) -> Dict[str, Any]:
    """
    Applies a profile to `mcp_server` by removing tools outside the profile
    and restoring tools included in the profile from `_TOOL_CATALOG`.
    """
    snapshot_tool_catalog(mcp_server)
    target_names = resolve_profile_tools(profile, available_names=_TOOL_CATALOG.keys())

    tool_manager = getattr(mcp_server, "_tool_manager", None)
    if tool_manager is None:
        return {"profile": profile or "core", "active_count": 0, "active_tools": [], "hidden_count": 0}

    current_names = {t.name for t in tool_manager.list_tools()}

    removed: List[str] = []
    for name in sorted(current_names):
        if name not in target_names and name in _TOOL_CATALOG:
            mcp_server.remove_tool(name)
            removed.append(name)

    added: List[str] = []
    for name, entry in _TOOL_CATALOG.items():
        if name in target_names and name not in current_names:
            if _restore_tool(mcp_server, entry):
                added.append(name)

    active_names = [t.name for t in tool_manager.list_tools()]
    hidden_names = [name for name in _TOOL_CATALOG if name not in set(active_names)]

    resolved_label = (profile or os.environ.get("EXTRA_MCP_PROFILE") or "core").strip().lower() or "core"
    logger.info(
        "[MCP-Profile] Applied '%s': %d active tools, %d hidden tools available via extra_tool_search",
        resolved_label,
        len(active_names),
        len(hidden_names),
    )

    return {
        "profile": resolved_label,
        "active_count": len(active_names),
        "active_tools": active_names,
        "hidden_count": len(hidden_names),
        "hidden_tools": hidden_names,
        "added": added,
        "removed": removed,
    }


def _summarize_schema(parameters: Dict[str, Any]) -> Dict[str, Any]:
    props = parameters.get("properties", {}) if isinstance(parameters, dict) else {}
    required = list(parameters.get("required", [])) if isinstance(parameters, dict) else []
    fields = {}
    for key, spec in props.items():
        if isinstance(spec, dict):
            fields[key] = spec.get("type") or (
                " | ".join(
                    str(opt.get("type", "any")) for opt in spec.get("anyOf", []) if isinstance(opt, dict)
                )
                or "any"
            )
    return {"required": required, "parameters": fields}


def search_tool_catalog(
    query: str,
    mcp_server: Any = None,
    activate: bool = True,
    limit: int = 8,
) -> Dict[str, Any]:
    """
    Searches Extra's complete tool catalog by keyword or category and optionally
    activates matched hidden tools dynamically on `mcp_server`.
    """
    if mcp_server is not None:
        snapshot_tool_catalog(mcp_server)

    clamped_limit = max(1, min(int(limit), 20))
    clean_query = (query or "").strip().lower()
    tokens = [tok for tok in clean_query.replace(",", " ").split() if tok]
    match_all = clean_query in ("", "*", "all")

    tool_manager = getattr(mcp_server, "_tool_manager", None) if mcp_server is not None else None
    active_set = {t.name for t in tool_manager.list_tools()} if tool_manager is not None else set()

    scored: List[Tuple[int, str, Dict[str, Any]]] = []
    for name, entry in _TOOL_CATALOG.items():
        if name in META_TOOLS:
            continue

        group = entry.get("group", "automation")
        desc = (entry.get("description") or "").lower()
        params_dict = entry.get("parameters") or {}
        param_names = " ".join((params_dict.get("properties") or {}).keys()).lower()
        name_lower = name.lower()

        if match_all:
            score = 1
        else:
            score = 0
            if clean_query == name_lower or clean_query == name_lower.removeprefix("extra_"):
                score += 100
            elif clean_query in name_lower:
                score += 45
            if clean_query == group:
                score += 35
            for tok in tokens:
                if tok in name_lower:
                    score += 20
                if tok == group or tok in group:
                    score += 15
                if tok in param_names:
                    score += 10
                if tok in desc:
                    score += 5

        if score > 0:
            scored.append((score, name, entry))

    scored.sort(key=lambda item: (-item[0], item[1]))
    top_entries = scored[:clamped_limit]

    activated: List[str] = []
    matches: List[Dict[str, Any]] = []

    for score, name, entry in top_entries:
        was_active = name in active_set
        now_active = was_active
        if activate and not match_all and mcp_server is not None and not was_active:
            if _restore_tool(mcp_server, entry):
                activated.append(name)
                active_set.add(name)
                now_active = True

        first_line = ""
        raw_desc = (entry.get("description") or "").strip()
        for line in raw_desc.splitlines():
            stripped = line.strip()
            if stripped:
                first_line = stripped[:240]
                break

        matches.append(
            {
                "name": name,
                "group": entry.get("group", "automation"),
                "description": first_line,
                "active": now_active,
                "score": score,
                "schema": _summarize_schema(entry.get("parameters") or {}),
            }
        )

    return {
        "success": True,
        "query": query,
        "total_catalog_tools": len(_TOOL_CATALOG),
        "active_tool_count": len(active_set),
        "activated": activated,
        "matches": matches,
        "available_groups": list(TOOL_GROUPS.keys()),
    }


async def call_catalog_tool(
    tool_name: str,
    arguments: Optional[Dict[str, Any]] = None,
    mcp_server: Any = None,
) -> Any:
    """
    Executes any registered Extra tool by name directly from `_TOOL_CATALOG`,
    even if it is currently hidden from `tools/list` under a smaller profile.
    """
    if mcp_server is not None:
        snapshot_tool_catalog(mcp_server)

    clean_name = (tool_name or "").strip()
    if not clean_name.startswith("extra_") or clean_name in META_TOOLS:
        return {
            "success": False,
            "error": f"Invalid or disallowed tool name '{tool_name}'.",
        }

    entry = _TOOL_CATALOG.get(clean_name)
    if entry is None:
        return {
            "success": False,
            "error": f"Unknown tool '{clean_name}'. Use extra_tool_search to discover valid tools.",
        }

    if arguments is None:
        kwargs: Dict[str, Any] = {}
    elif isinstance(arguments, dict):
        kwargs = dict(arguments)
    else:
        return {
            "success": False,
            "error": "arguments must be a JSON object mapping parameter names to values.",
        }

    fn = entry["fn"]
    sig = inspect.signature(fn)
    accepts_var_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values())
    if not accepts_var_kw:
        unknown = [k for k in kwargs if k not in sig.parameters]
        if unknown:
            return {
                "success": False,
                "error": (
                    f"Unexpected arguments for {clean_name}: {', '.join(unknown)}. "
                    f"Valid parameters: {', '.join(p for p in sig.parameters if p != 'ctx')}"
                ),
            }

    if inspect.iscoroutinefunction(fn):
        result = await fn(**kwargs)
    else:
        result = await asyncio.to_thread(functools.partial(fn, **kwargs))
        if inspect.isawaitable(result):
            result = await result
    return result
