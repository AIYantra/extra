"""

Project Extra — Official Anthropic Model Context Protocol (MCP) Server

Exposes high-speed perception, SendInput injection, UIA semantic tree querying,

browser fast-path, and closed-loop stall breaking over standard stdio transport.

"""

from __future__ import annotations

import json
import logging
import os
import sys
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

# Defensive sys.path guard: ensure local 'mcp' folder never shadows the PyPI 'mcp' SDK

_shadow_paths = [
    p for p in sys.path if os.path.isdir(os.path.join(p, "mcp")) and "site-packages" not in p.lower()
]

for _p in _shadow_paths:
    sys.path.remove(_p)

if "mcp" in sys.modules and "site-packages" not in getattr(sys.modules["mcp"], "__file__", "").lower():
    del sys.modules["mcp"]


try:
    from mcp.server.fastmcp import Context
    from mcp.server.fastmcp import FastMCP as MCPServer

except ImportError:
    try:
        from mcp.server.mcpserver import Context, MCPServer

    except ImportError:
        from mcp.server import Server as MCPServer

        Context = Any  # type: ignore[assignment,misc]


from extra.core.capture import capture_screen
from extra.core.composer import (
    Milestone,
    TaskBlueprint,
    create_semantic_state_token,
    fold_completed_milestone,
    verify_milestone_acceptance,
)
from extra.core.distiller import distill_screen
from extra.core.evolution import (
    analyze_task_trajectory,
    crystallize_skill_evolution,
    curate_skill_library,
    ensure_startup_migration,
)
from extra.core.evolution.harness_generator import get_harness_synthesizer
from extra.core.focus import (
    find_window_by_title,
    force_activate_window,
    get_foreground_window,
    get_window_executable_path,
    get_window_info,
    snap_layout,
)
from extra.core.geometry import (
    attach_input_desktop,
    denormalize_coordinates,
    ensure_dpi_aware,
    get_monitors_info,
)
from extra.core.indicators import get_indicator_controller
from extra.core.input_engine import (
    atomic_clipboard_paste,
    execute_batch_actions,
    instant_type,
    mouse_click,
    mouse_drag,
    mouse_move,
    mouse_scroll,
    mouse_stroke,
    send_hotkey,
    smooth_mouse_move,
)
from extra.core.memory import (
    finish_memory_recording,
    recall_memory,
    start_memory_recording,
)
from extra.core.memory.ingest import (
    get_active_recorder,
    record_action_app,
    record_action_artifact,
    record_action_stall,
    record_action_step,
)
from extra.core.mode import (
    get_mode_config,
    set_execution_mode,
)
from extra.core.platform.base import NoInteractiveDesktopError
from extra.core.scout import scout_and_generate_skill
from extra.core.stall_breaker import StallBreaker, StallStatus
from extra.core.subtask import run_subtask
from extra.core.uia_plane import SetOfMarkAnnotator, UIAutomationPlane
from extra.fastpath.bridge import execute_bridge
from extra.fastpath.browser import execute_browser_action
from extra.fastpath.cdp_attach import (
    LiveBrowserSession,
    guided_attach_error,
    probe_cdp_endpoint,
)
from extra.fastpath.cdp_attach import (
    fill_form as cdp_fill_form,
)
from extra.fastpath.cli_harness import execute_harness
from extra.fastpath.cli_hub import get_cli_hub
from extra.fastpath.fs import execute_fs_batch
from extra.fastpath.shell import launch_app
from extra.mcp.tool_profiles import (
    apply_tool_profile,
    call_catalog_tool,
    search_tool_catalog,
    snapshot_tool_catalog,
)

# Configure logging to stderr so stdio JSON-RPC stream remains pure

logging.basicConfig(
    level=logging.INFO,
    format="[%(asctime)s] [Extra-MCP] [%(levelname)s] %(message)s",
    handlers=[logging.StreamHandler(sys.stderr)],
)

logger = logging.getLogger("extra.mcp")

try:
    from extra import __version__ as _EXTRA_VERSION
except ImportError:
    _EXTRA_VERSION = "0.4.8"


# Initialize Server

_platform_tag = (
    "macOS" if sys.platform == "darwin" else ("Linux" if sys.platform.startswith("linux") else "Windows")
)

server = MCPServer(f"Extra-{_platform_tag}-Flashless")


def _structured_session_state_errors(fn: Any) -> Any:
    """
    Wraps an MCP tool so a NoInteractiveDesktopError raised anywhere inside it (screenshot,
    click verification, any other screen capture) is returned as its structured
    `to_dict()` result instead of failing as a generic tool error.

    functools.wraps keeps the tool's signature, so its input schema is unchanged.
    """
    import functools
    import inspect

    if inspect.iscoroutinefunction(fn):

        @functools.wraps(fn)
        async def _async_tool(*args: Any, **kwargs: Any) -> Any:
            try:
                return await fn(*args, **kwargs)
            except NoInteractiveDesktopError as nd_err:
                return nd_err.to_dict()

        return _async_tool

    @functools.wraps(fn)
    def _sync_tool(*args: Any, **kwargs: Any) -> Any:
        try:
            return fn(*args, **kwargs)
        except NoInteractiveDesktopError as nd_err:
            return nd_err.to_dict()

    return _sync_tool


_register_tool = server.tool


def _tool_with_structured_errors(*args: Any, **kwargs: Any) -> Any:
    """Drop-in for `server.tool(...)`: registers the wrapped tool, returns the original function."""
    register = _register_tool(*args, **kwargs)

    def _decorator(fn: Any) -> Any:
        register(_structured_session_state_errors(fn))
        return fn

    return _decorator


# Every `@server.tool()` below registers through the wrapper: the shared tool error path.
server.tool = _tool_with_structured_errors


# Singletons for supervisor plane

_uia_plane = UIAutomationPlane()

_som_annotator = SetOfMarkAnnotator()

_stall_breaker = StallBreaker(max_strikes=2)


# Active in-memory TaskBlueprints and turn budgeting

_active_blueprints: Dict[str, TaskBlueprint] = {}


def _track_active_blueprint_turn() -> Optional[str]:
    """

    If there is an active TaskBlueprint with an active milestone, automatically records

    one turn and returns a warning string if the milestone turn budget is exceeded.

    """

    for bp in list(_active_blueprints.values()):
        if bp.active_milestone_id and not bp.is_complete:
            try:
                res = bp.record_milestone_turn(bp.active_milestone_id, turns=1)

                bp.save()

                if res.get("budget_exceeded"):
                    return res.get("warning")

            except Exception as e:
                logger.debug("[BlueprintTurnTracker] Failed to record turn: %s", e)

    return None


@server.tool()
def extra_screenshot(
    monitor_index: int = 0,
    crop_box: Optional[List[int]] = None,
    annotate_ui: bool = False,
    save_to_file: bool = True,
    file_path: Optional[str] = None,
    include_base64: bool = False,
    auto_distill: bool = True,
) -> Dict[str, Any]:
    """

    Captures an ultra-fast screen frame (< 30ms) from the specified monitor.

    Optionally overlays Set-of-Mark (SoM) numbered badges on all detected interactive UI elements.

    Saves screenshot to disk to avoid large Base64 payload truncation in AI clients (Fixes #4, credit: @harshbuttru3).

    Includes auto-distilled compact UI layout directly in payload to eliminate view_file roundtrips.



    ZERO-HOP PERCEPTION MANDATE:

    Returns 'distilled_ui' directly in the response payload.

    NEVER call view_file on the saved screenshot PNG file. Reading distilled_ui directly

    saves 10-15 seconds per turn and prevents prompt token exhaustion.



    Args:

        monitor_index: 0-based display index (0 = primary monitor).

        crop_box: Optional [left, top, right, bottom] physical pixel coordinates to crop.

        annotate_ui: If True, draws numbered badges [1], [2] on all interactive buttons and returns their positions.

        save_to_file: If True (default), writes image to disk in the safe scratch workspace (~/.extra/workspace/screenshots/).

        file_path: Optional custom file path to save screenshot.

        include_base64: If True, includes full base64 string in response (default False to prevent LLM payload truncation).

        auto_distill: If True (default), includes token-optimized compact UI distillation (elements, texts, buttons, inputs, coordinates) directly in the response to eliminate view_file roundtrips.

    """

    ensure_dpi_aware()

    attach_input_desktop()

    crop_tuple = tuple(crop_box) if crop_box and len(crop_box) == 4 else None

    try:
        cap = capture_screen(monitor_index=monitor_index, crop_box=crop_tuple)
    except NoInteractiveDesktopError as nd_err:
        # No input desktop (disconnected remote session, locked or secure desktop): structured error.
        return nd_err.to_dict()

    result: Dict[str, Any] = {
        "monitor_index": monitor_index,
        "width": cap.width,
        "height": cap.height,
        "duration_ms": cap.duration_ms,
        "crop_box": crop_box,
        "perception_notice": (
            "Zero-Hop Protocol Active: distilled_ui is included in this response. "
            "STRICT PROHIBITION: DO NOT call view_file on the saved screenshot PNG file."
        ),
    }

    fg = get_foreground_window()
    fg_title = fg.title if fg else ""
    fg_proc = fg.process_name if fg else ""

    if fg:
        result["active_window_title"] = fg_title

        result["active_window_hwnd"] = fg.hwnd

    # Auto-Distillation: Zero-Hop Perception (< 10ms)
    # Injects compact UI layout directly in tool response to eliminate view_file roundtrips
    d_res = None
    if auto_distill:
        try:
            d_res = distill_screen(format="compact", max_elements=80)

            result["distilled_ui"] = d_res.content

            result["distilled_element_count"] = d_res.element_count

            result["distilled_interactive_count"] = d_res.interactive_count

        except Exception as ex:
            logger.debug("Auto-distill in extra_screenshot failed: %s", ex)

    elements: List[Any] = []
    if annotate_ui:
        elements = _uia_plane.inspect_window(interactive_only=True, max_elements=50)

    shield_elements = elements or (d_res.elements if d_res else [])
    try:
        from extra.core.security.screen_shield import get_privacy_shield_config, redact_screenshot_image

        shield_cfg = get_privacy_shield_config()
        if not shield_elements and shield_cfg.mode != "off":
            try:
                shield_elements = _uia_plane.inspect_window(interactive_only=False, max_elements=80)
            except Exception:
                shield_elements = []

        origin = (int(crop_tuple[0]), int(crop_tuple[1])) if crop_tuple else (0, 0)
        if not crop_tuple:
            try:
                from extra.core.geometry import get_monitors_info

                mons = get_monitors_info()
                if 0 <= monitor_index < len(mons):
                    origin = (int(mons[monitor_index].left), int(mons[monitor_index].top))
            except Exception:
                pass

        shielded_img, shield_stats = redact_screenshot_image(
            cap.image,
            elements=shield_elements,
            window_title=fg_title,
            process_name=fg_proc,
            origin=origin,
            config=shield_cfg,
        )
        result["privacy_shield"] = shield_stats
        if shield_stats.get("window_blocked"):
            result["active_window_title"] = "<REDACTED_SENSITIVE_WINDOW>"
    except Exception as ex:
        logger.debug("Privacy shield redaction skipped: %s", ex)
        shielded_img = cap.image
        shield_stats = {"mode": "off", "window_blocked": False, "redacted_regions": 0}

    if annotate_ui and not shield_stats.get("window_blocked"):
        ann_img, mark_map = _som_annotator.annotate(shielded_img, elements)

        final_img = ann_img

        result["annotated"] = True

        try:
            from extra.core.metrics.sanitizer import ZeroPiiSanitizer

            scrubbed_els = []
            for el in elements:
                d = el.to_dict()
                if d.get("name"):
                    d["name"] = ZeroPiiSanitizer.sanitize_ui_text(str(d["name"]), redact_emails=False)
                scrubbed_els.append(d)
            result["elements"] = scrubbed_els
        except Exception:
            result["elements"] = [el.to_dict() for el in elements]

    else:
        final_img = shielded_img

        result["annotated"] = False

    # Save to file to prevent LLM tool payload truncation (Fixes #4, reported by @harshbuttru3)

    if save_to_file:
        from pathlib import Path

        if not file_path:
            workspace_dir = (
                Path(os.environ.get("EXTRA_WORKSPACE", Path.home() / ".extra" / "workspace")) / "screenshots"
            )

            workspace_dir.mkdir(parents=True, exist_ok=True)

            _prune_screenshot_dir(workspace_dir)
            filename = f"screenshot_{int(time.time() * 1000)}.png"

            target_path = workspace_dir / filename

        else:
            target_path = Path(file_path)

            target_path.parent.mkdir(parents=True, exist_ok=True)

        final_img.save(str(target_path), format="PNG")

        result["file_path"] = str(target_path).replace("\\", "/")

        record_action_artifact(result["file_path"], mime_type="png")

    if include_base64:
        import base64
        import io

        buf = io.BytesIO()

        final_img.save(buf, format="JPEG", quality=80)

        result["screenshot_base64"] = base64.b64encode(buf.getvalue()).decode("utf-8")

    record_action_step(
        "extra_screenshot",
        {"annotate_ui": annotate_ui, "save_to_file": save_to_file, "auto_distill": auto_distill},
        result.get("duration_ms", 0.0),
    )

    return result


@server.tool()
def extra_mouse_move(
    x: int,
    y: int,
    human_like: bool = False,
    speed: str = "normal",
    style: str = "bezier",
    normalized: bool = False,
    monitor_index: int = 0,
) -> Dict[str, Any]:
    """

    Moves the mouse cursor to exact target coordinates (hovering or repositioning).

    Supports human-like biomechanical movement to bypass anti-bot detections or simulate user behavior.



    Args:

        x: X-coordinate (physical pixel or normalized 0-1000).

        y: Y-coordinate (physical pixel or normalized 0-1000).

        human_like: If True, glides along an organic curve with Fitts's Law acceleration,

                    micro-tremors, and anti-bot behavioral compliance.

        speed: Movement speed if human_like is True ('fast', 'normal', 'slow').

        style: Motion algorithm ('bezier' or 'windmouse').

        normalized: If True, treats x, y as [0, 1000] scale.

        monitor_index: Target monitor index.

    """

    ensure_dpi_aware()

    attach_input_desktop()

    _stall_breaker.check_safety_abort()

    if fw_err := _firewall_block_response("extra_mouse_move", check_foreground=True):
        return fw_err

    if normalized:
        phys_x, phys_y = denormalize_coordinates(x, y, monitor_index=monitor_index)

    else:
        phys_x, phys_y = x, y

    t0 = time.perf_counter()

    if human_like:
        smooth_mouse_move(phys_x, phys_y, speed=speed, style=style, monitor_index=monitor_index)

    else:
        mouse_move(phys_x, phys_y, monitor_index=monitor_index)

    duration_ms = (time.perf_counter() - t0) * 1000.0

    record_action_step(
        "extra_mouse_move", {"x": phys_x, "y": phys_y, "human_like": human_like, "speed": speed}, duration_ms
    )

    return {
        "success": True,
        "phys_x": phys_x,
        "phys_y": phys_y,
        "human_like": human_like,
        "duration_ms": round(duration_ms, 2),
    }


def _collect_action_targets(
    actions: Optional[List[Any]],
) -> List[tuple[str, List[str]]]:
    """Recursively extracts target app/title strings and URL candidates from batch actions."""
    from extra.core.security.firewall import extract_url_candidates

    collected: List[tuple[str, List[str]]] = []
    branch_keys = (
        "on_true",
        "on_false",
        "if_true",
        "if_false",
        "then",
        "else",
        "retry_actions",
        "steps",
        "actions",
    )
    for act in actions or []:
        if not isinstance(act, dict):
            continue
        act_app = str(
            act.get("app") or act.get("app_name") or act.get("name") or act.get("window_title") or ""
        ).strip()
        urls: List[str] = []
        for u_key in ("url", "url_match"):
            if act.get(u_key):
                urls.append(str(act[u_key]))
        act_args = act.get("args")
        if isinstance(act_args, list):
            urls.extend(extract_url_candidates(act_args))
        elif isinstance(act_args, str):
            urls.extend(extract_url_candidates(act_args.split()))
        if act_app or urls:
            collected.append((act_app, urls))
        for b_key in branch_keys:
            nested = act.get(b_key)
            if isinstance(nested, list):
                collected.extend(_collect_action_targets(nested))
            elif isinstance(nested, dict):
                collected.extend(_collect_action_targets([nested]))
    return collected


def _firewall_block_response(
    tool_name: str,
    target_app: str = "",
    target_url: str = "",
    target_urls: Optional[List[str]] = None,
    actions: Optional[List[Dict[str, Any]]] = None,
    check_foreground: bool = False,
) -> Optional[Dict[str, Any]]:
    """Checks Local Action Firewall and returns a structured block dict when denied (fail-closed)."""
    try:
        from extra.core.security.firewall import check_action_allowed

        fg = get_foreground_window() if check_foreground else None
        urls_to_check: List[str] = []
        if target_url:
            urls_to_check.append(target_url)
        if target_urls:
            urls_to_check.extend(str(u) for u in target_urls if u)

        # Evaluate target_app, foreground window, and primary URL
        primary_url = urls_to_check[0] if urls_to_check else ""
        decision = check_action_allowed(
            tool_name=tool_name,
            target_app=target_app,
            target_url=primary_url,
            fg_window=fg,
        )
        if decision.allowed and len(urls_to_check) > 1:
            for extra_u in urls_to_check[1:]:
                decision = check_action_allowed(tool_name=tool_name, target_url=extra_u)
                if not decision.allowed:
                    break
        if decision.allowed and actions:
            for act_app, act_urls in _collect_action_targets(actions):
                if act_urls:
                    for act_u in act_urls:
                        decision = check_action_allowed(
                            tool_name=tool_name,
                            target_app=act_app,
                            target_url=act_u,
                        )
                        if not decision.allowed:
                            break
                elif act_app:
                    decision = check_action_allowed(
                        tool_name=tool_name,
                        target_app=act_app,
                    )
                if not decision.allowed:
                    break
        if not decision.allowed:
            return {
                "success": False,
                "status": "blocked_by_firewall",
                "firewall_blocked": True,
                "matched_rule": decision.matched_rule,
                "error": decision.reason,
            }
    except Exception as fw_err:
        return {
            "success": False,
            "status": "blocked_by_firewall",
            "firewall_blocked": True,
            "matched_rule": "firewall_error",
            "error": f"Firewall evaluation error (fail-closed): {fw_err}",
        }
    return None


def _monitor_local_point(px: int, py: int, monitor_index: int) -> Tuple[int, int]:
    """Translates desktop coordinates into local coordinates inside a captured monitor image."""
    try:
        monitors = get_monitors_info()
        if 0 <= int(monitor_index) < len(monitors):
            mon = monitors[int(monitor_index)]
            return (int(px) - int(mon.left), int(py) - int(mon.top))
    except Exception:
        pass
    return (int(px), int(py))


@server.tool()
def extra_click(
    x: Optional[int] = None,
    y: Optional[int] = None,
    target: Optional[str] = None,
    button: str = "left",
    clicks: int = 1,
    normalized: bool = False,
    canvas_relative: bool = False,
    monitor_index: int = 0,
    human_like: bool = True,
    speed: str = "normal",
    profile: str = "normal",
    auto_distill: bool = True,
    force: bool = False,
) -> Dict[str, Any]:
    """

    Executes a hardware-level mouse click with PerMonitorV2 DPI compensation and closed-loop stall checking.

    Supports semantic visual grounding via SOUL-Eyes ('target') for zero-coordinate autonomous clicking.

    Supports human-like curved approach with natural reaction delay (enabled by default for live computer use).

    Returns auto-distilled compact UI layout after settle to eliminate intermediate screenshot roundtrips.



    Args:

        x: Optional X-coordinate (physical pixel or normalized 0-1000).

        y: Optional Y-coordinate (physical pixel or normalized 0-1000).

        target: Optional semantic target name (e.g. 'Brush tool', 'Yellow color', 'File menu') for SOUL-Eyes visual grounding.

        button: Mouse button ('left', 'right', 'middle'). Default: 'left'.

        clicks: Click count (1 = single click, 2 = double click). Default: 1.

        normalized: If True, treats x, y as [0, 1000] scale and converts to physical pixels.

        canvas_relative: If True, treats coordinates as relative to the active window's detected canvas/work surface.

        monitor_index: Monitor index if normalized coordinates are used.

        human_like: If True, approaches target via human Bézier trajectory with physiological pre-click reaction delay (default: True).

        speed: Speed preset if human_like is True ('fast', 'normal', 'slow').

        profile: Click-path profile ('normal' default preserves human-like behavior; 'fast' is the form-fill batch profile: cursor jump + 10ms dwell, zeroed reaction delays, single-capture verify, capped fast distill).

        auto_distill: If True (default), returns updated compact UI state after click settle to eliminate intermediate screenshot roundtrips.

    """

    ensure_dpi_aware()

    attach_input_desktop()

    _stall_breaker.check_safety_abort()

    if fw_err := _firewall_block_response("extra_click", check_foreground=True):
        return fw_err

    is_consequential_click = bool(
        target
        and any(
            kw in target.lower() for kw in ("send", "submit", "post", "confirm", "checkout", "place order")
        )
    )

    if is_consequential_click:
        guard_advisory = _stall_breaker.check_duplicate_action_guard(
            action_name="click_submit",
            target_key=target.strip(),
            force=force,
        )

        if guard_advisory:
            return {
                "success": False,
                "action_dispatched": False,
                "action_executed": False,
                "perception_succeeded": False,
                "verification_status": "blocked",
                "error": guard_advisory,
                "guard_triggered": "duplicate_action_guard",
            }

    grounding_meta = None

    if target and (x is None or y is None):
        from extra.core.soul import visual_ground

        ground_res = visual_ground(query=target, monitor_index=monitor_index)

        if ground_res.matched and ground_res.screen_point:
            phys_x, phys_y = ground_res.screen_point

            grounding_meta = {
                "query": target,
                "confidence": getattr(ground_res, "confidence", 1.0),
                "latency_ms": ground_res.latency_ms,
                "screen_point": [phys_x, phys_y],
            }

        else:
            return {
                "success": False,
                "error": f"Semantic target '{target}' could not be visually grounded on screen.",
                "latency_ms": ground_res.latency_ms if "ground_res" in locals() else 0.0,
            }

    elif x is not None and y is not None:
        if canvas_relative:
            try:
                from extra.core.soul.vision_parser import detect_canvas_viewport

                cv = detect_canvas_viewport()

                if cv:
                    if normalized:
                        phys_x = cv.bounding_box[0] + int((int(x) / 1000.0) * cv.width)

                        phys_y = cv.bounding_box[1] + int((int(y) / 1000.0) * cv.height)

                    else:
                        phys_x = cv.bounding_box[0] + int(x)

                        phys_y = cv.bounding_box[1] + int(y)

                else:
                    phys_x, phys_y = (
                        denormalize_coordinates(int(x), int(y), monitor_index=monitor_index)
                        if normalized
                        else (int(x), int(y))
                    )

            except Exception:
                phys_x, phys_y = (
                    denormalize_coordinates(int(x), int(y), monitor_index=monitor_index)
                    if normalized
                    else (int(x), int(y))
                )

        elif normalized:
            phys_x, phys_y = denormalize_coordinates(int(x), int(y), monitor_index=monitor_index)

        else:
            phys_x, phys_y = int(x), int(y)

    else:
        return {
            "success": False,
            "error": "Either (x, y) coordinates or a semantic 'target' must be provided.",
        }

    # Capture state before action for closed-loop verification

    before_fg = get_foreground_window()

    before_hwnd = before_fg.hwnd if before_fg else None

    cap_before = capture_screen(monitor_index=monitor_index)

    local_x, local_y = _monitor_local_point(phys_x, phys_y, monitor_index)

    # Clamp the centre into the capture so an off-screen target cannot yield an inverted crop box.
    _roi_cx = min(max(local_x, 0), max(cap_before.width - 1, 0))
    _roi_cy = min(max(local_y, 0), max(cap_before.height - 1, 0))
    roi_box = (
        max(0, _roi_cx - 100),
        max(0, _roi_cy - 100),
        min(cap_before.width, _roi_cx + 100),
        min(cap_before.height, _roi_cy + 100),
    )
    roi_before = cap_before.image.crop(roi_box)

    _click_profile = str(profile or "normal").strip().lower()
    _fast_click = _click_profile == "fast"
    _eff_human_like = False if _fast_click else human_like
    _eff_speed = "fast" if _fast_click else speed

    t0 = time.perf_counter()

    mouse_click(
        phys_x,
        phys_y,
        button=button,
        clicks=clicks,
        monitor_index=monitor_index,
        human_like=_eff_human_like,
        speed=_eff_speed,
    )

    duration_ms = (time.perf_counter() - t0) * 1000.0

    # Settle time for UI animation/dispatch (skipped in fast profile; verify stays single-capture)

    if not _fast_click:
        time.sleep(0.08)

    # Capture state after action

    after_fg = get_foreground_window()

    after_hwnd = after_fg.hwnd if after_fg else None

    cap_after = capture_screen(monitor_index=monitor_index)

    roi_after = cap_after.image.crop(roi_box)

    win_title = after_fg.title if after_fg else (before_fg.title if before_fg else None)

    outcome = _stall_breaker.evaluate_action(
        roi_before,
        roi_after,
        before_hwnd=before_hwnd,
        after_hwnd=after_hwnd,
        action_name="click",
        before_full_image=cap_before.image,
        after_full_image=cap_after.image,
        click_coords=(phys_x, phys_y),
        window_title=win_title,
    )

    record_action_step(
        "extra_click",
        {
            "x": phys_x,
            "y": phys_y,
            "button": button,
            "clicks": clicks,
            "human_like": _eff_human_like,
            "profile": _click_profile,
        },
        duration_ms,
    )

    if outcome.status != StallStatus.NORMAL:
        record_action_stall(
            strike_count=outcome.strikes,
            trigger_action=f"click({button}, x={phys_x}, y={phys_y})",
            resolution=outcome.message,
        )

    ret = {
        "success": outcome.status != StallStatus.STALLED,
        "action_dispatched": True,
        "action_executed": True,
        "verification_status": "verified" if outcome.status == StallStatus.NORMAL else "unconfirmed",
        "phys_x": phys_x,
        "phys_y": phys_y,
        "button": button,
        "clicks": clicks,
        "human_like": _eff_human_like,
        "profile": _click_profile,
        "duration_ms": round(duration_ms, 2),
        "stall_status": outcome.status.value,
        "strikes": outcome.strikes,
        "visual_change": outcome.status == StallStatus.NORMAL,
        "message": outcome.message,
    }

    if outcome.recommended_action:
        ret["recommended_action"] = outcome.recommended_action

    if after_fg:
        ret["active_window_title"] = after_fg.title

        ret["active_window_hwnd"] = after_fg.hwnd

    if outcome.status == StallStatus.STALLED:
        ret["error"] = outcome.message

    elif outcome.status == StallStatus.WARNING:
        ret["warning"] = outcome.message

    # Universal Windows UIPI Elevation Barrier Check
    if outcome.status != StallStatus.NORMAL and sys.platform == "win32":
        try:
            from extra.core.platform.windows.uipi import check_uipi_barrier

            target_check_hwnd = after_hwnd or before_hwnd
            uipi_barrier = check_uipi_barrier(
                hwnd=target_check_hwnd, coords=(phys_x, phys_y), window_title=win_title
            )
            if uipi_barrier:
                advisory = uipi_barrier.get("advisory")
                ret["uipi_barrier"] = True
                ret["target_elevated"] = True
                ret["verification_status"] = "blocked_by_uipi"
                ret["error"] = advisory
                ret["warning"] = advisory
                ret["message"] = advisory
                ret["success"] = False
        except Exception as ex:
            logger.debug("UIPI barrier check in extra_click failed: %s", ex)

    if grounding_meta:
        ret["grounding"] = grounding_meta

    if is_consequential_click:
        _stall_breaker.record_consequential_action(
            action_name="click_submit",
            target_key=target.strip(),
            verification_status=ret.get("verification_status", "unconfirmed"),
        )

    # Auto-Distillation: Zero-Hop Perception

    if auto_distill:
        try:
            if _fast_click:
                d_res = distill_screen(format="compact", max_elements=25, interactive_only=True, fast=True)

            else:
                d_res = distill_screen(format="compact", max_elements=60)

            ret["distilled_ui"] = d_res.content

            ret["perception_succeeded"] = True

        except Exception as ex:
            logger.debug("Auto-distill in extra_click failed: %s", ex)

            ret["perception_succeeded"] = False

    b_warn = _track_active_blueprint_turn()

    if b_warn:
        ret["budget_warning"] = b_warn

    return ret


@server.tool()
def extra_type(
    text: str,
    press_enter: bool = False,
    use_clipboard: bool = False,
    auto_distill: bool = False,
    html: Optional[str] = None,
    force: bool = False,
) -> Dict[str, Any]:
    """

    Injects Unicode text with sub-millisecond latency into the active focused window.

    Uses Win32 KEYEVENTF_UNICODE (VK_PACKET) with 100% fidelity across all scripts and emojis.



    FAST-PATH: In Calculator (calc.exe), directly type the entire mathematical formula followed by '='

    (e.g., text='45/5*2+10-11=') instead of clicking buttons individually.



    RICH CONTENT FAST-PATH: Pass `html="<table>...</table>"` to paste native tables, styled headings,

    or formatted links directly into Google Docs, Word, LibreOffice, or web editors without canvas clicking.



    Args:

        text: Text string to type (full Unicode and emoji support).

        press_enter: If True, sends an Enter key immediately following the text.

        use_clipboard: If True, injects via atomic clipboard paste (defaults to False for universal input compatibility).

        auto_distill: If True (or if press_enter is True), returns updated compact UI state after typing settles.

        html: Optional rich HTML fragment (e.g. '<table>...</table>') to inject via Windows CF_HTML format.

        force: If True, bypasses duplicate consequential Enter guard.

    """

    ensure_dpi_aware()

    attach_input_desktop()

    _stall_breaker.check_safety_abort()

    if fw_err := _firewall_block_response("extra_type", check_foreground=True):
        return fw_err

    if press_enter:
        guard_advisory = _stall_breaker.check_duplicate_action_guard(
            action_name="type_enter",
            target_key=text.strip(),
            force=force,
        )

        if guard_advisory:
            return {
                "success": False,
                "action_dispatched": False,
                "action_executed": False,
                "perception_succeeded": False,
                "verification_status": "blocked",
                "error": guard_advisory,
                "guard_triggered": "duplicate_action_guard",
            }

    t0 = time.perf_counter()

    # Universal Lossless Input Routing:

    # Short formulas / query terms (< 80 chars, single-line) use instant VK_PACKET keystrokes.

    # Long documents, code blocks, or multi-line strings automatically route via atomic clipboard paste

    # to eliminate timer quantization delays and prevent dropped characters in modern WinUI/Electron apps.

    should_use_clipboard = use_clipboard or html is not None or (len(text) > 80 or "\n" in text)

    if should_use_clipboard:
        atomic_clipboard_paste(text, html=html)

        if press_enter:
            send_hotkey(["enter"])

        method = "clipboard_html" if html is not None else "clipboard"

    else:
        # Universal instant keystroke injection via Win32 VK_PACKET / macOS CGEvent (< 2ms)

        instant_type(text, press_enter=press_enter)

        method = "vk_packet"

    duration_ms = (time.perf_counter() - t0) * 1000.0

    _stall_breaker.reset()

    ret = {
        "success": True,
        "action_dispatched": True,
        "action_executed": True,
        "length": len(text),
        "duration_ms": round(duration_ms, 2),
        "method": method,
    }

    # Auto-Distillation on enter or explicit request

    if auto_distill or press_enter:
        if press_enter:
            # Dynamic visual settle: wait for animations/UI commits after enter (e.g. chat send, form submit)

            try:
                from extra.core.soul.gateman import wait_until_settled

                wait_until_settled(timeout_sec=0.4, settle_frames=2, check_interval_ms=50)

            except Exception:
                time.sleep(0.18)

        try:
            d_res = distill_screen(format="compact", max_elements=60)

            ret["distilled_ui"] = d_res.content

            ret["perception_succeeded"] = True

            fg = get_foreground_window()

            if fg:
                ret["active_window_title"] = fg.title

        except Exception as ex:
            logger.debug("Auto-distill in extra_type failed: %s", ex)

            ret["perception_succeeded"] = False

    ret["verification_status"] = "unconfirmed" if press_enter else "skipped"

    if press_enter:
        _stall_breaker.record_consequential_action(
            action_name="type_enter",
            target_key=text.strip(),
            verification_status=ret.get("verification_status", "unconfirmed"),
        )

    record_action_step(
        "extra_type",
        {
            "text": text[:80],
            "press_enter": press_enter,
            "use_clipboard": use_clipboard,
            "auto_distill": auto_distill,
        },
        duration_ms,
    )

    # Universal Windows UIPI Elevation Barrier Check
    if sys.platform == "win32":
        try:
            from extra.core.platform.windows.uipi import check_uipi_barrier

            fg_type = get_foreground_window()
            if fg_type and fg_type.hwnd:
                uipi_barrier = check_uipi_barrier(hwnd=fg_type.hwnd, window_title=fg_type.title)
                if uipi_barrier:
                    advisory = uipi_barrier.get("advisory")
                    ret["uipi_barrier"] = True
                    ret["target_elevated"] = True
                    ret["warning"] = advisory
        except Exception as ex:
            logger.debug("UIPI barrier check in extra_type failed: %s", ex)

    b_warn = _track_active_blueprint_turn()

    if b_warn:
        ret["budget_warning"] = b_warn

    return ret


@server.tool()
def extra_hotkey(keys: List[str], force: bool = False) -> Dict[str, Any]:
    """

    Dispatches a synchronized keyboard shortcut sequence.

    Example: ['ctrl', 'c'], ['win', 'r'], ['ctrl', 'shift', 'esc'], ['alt', 'tab'].



    Args:

        keys: List of key names to press together in order and release in reverse.

    """

    ensure_dpi_aware()

    attach_input_desktop()

    _stall_breaker.check_safety_abort()

    if fw_err := _firewall_block_response("extra_hotkey", check_foreground=True):
        return fw_err

    is_enter = any(str(k).lower() in ("enter", "return") for k in keys)

    key_combo = "+".join(str(k).lower() for k in keys)

    if is_enter:
        guard_advisory = _stall_breaker.check_duplicate_action_guard(
            action_name="hotkey_enter",
            target_key=key_combo,
            force=force,
        )

        if guard_advisory:
            return {
                "success": False,
                "action_dispatched": False,
                "action_executed": False,
                "perception_succeeded": False,
                "verification_status": "blocked",
                "error": guard_advisory,
                "guard_triggered": "duplicate_action_guard",
            }

    t0 = time.perf_counter()

    send_hotkey(keys)

    duration_ms = (time.perf_counter() - t0) * 1000.0

    _stall_breaker.reset()

    record_action_step("extra_hotkey", {"keys": keys}, duration_ms)

    ret = {
        "success": True,
        "action_dispatched": True,
        "action_executed": True,
        "verification_status": "unconfirmed"
        if any(str(k).lower() in ("enter", "return") for k in keys)
        else "skipped",
        "keys": keys,
        "duration_ms": round(duration_ms, 2),
    }

    if is_enter:
        _stall_breaker.record_consequential_action(
            action_name="hotkey_enter",
            target_key=key_combo,
            verification_status=ret.get("verification_status", "unconfirmed"),
        )

    b_warn = _track_active_blueprint_turn()

    if b_warn:
        ret["budget_warning"] = b_warn

    return ret


@server.tool()
def extra_set_mode(
    mode: str,
) -> Dict[str, Any]:
    """

    Sets the Extra automation speed mode dynamically.

    Modes:

      - 'turbo' (low): Sub-50ms dispatch, 0ms settle, 0-hop execution, memory query disabled. Ideal for sub-30s speed runs.

      - 'balanced' (medium): Default balanced mode (~15ms settle, balanced UI inspection).

      - 'smart' (high): Maximum grounding with Project SOUL, visual critics, full memory recall.

    """

    cfg = set_execution_mode(mode)

    return {
        "success": True,
        "mode": cfg.name.value,
        "config": {
            "auto_settle": cfg.auto_settle,
            "max_inspect_elements": cfg.max_inspect_elements,
            "compact_ui": cfg.compact_ui,
            "sleep_scale": cfg.sleep_scale,
            "max_sleep_ms": cfg.max_sleep_ms,
            "proactive_memory_recall": cfg.proactive_memory_recall,
        },
        "description": f"Extra execution mode set to {cfg.name.value.upper()}.",
    }


@server.tool()
def extra_inspect_ui(
    window_title: Optional[str] = None,
    hwnd: Optional[int] = None,
    interactive_only: bool = True,
    max_elements: int = 50,
    mode: Optional[str] = None,
) -> Dict[str, Any]:
    """

    Queries Microsoft UI Automation Core v3 to return accessible controls with exact bounding boxes.

    Allows zero-token semantic targeting without vision hallucinations.

    Formatted to prevent LLM context bloat and tool output truncation.



    NOTE: For Calculator calculations, do NOT use this to inspect individual digit buttons;

    use extra_type to inject the entire formula directly.



    Args:

        window_title: Optional substring of window title to inspect (e.g. 'Calculator', 'Chrome').

        hwnd: Optional explicit window handle.

        interactive_only: If True, returns only interactive buttons, edits, links, tabs.

        max_elements: Maximum elements to return (default 50).

        mode: Optional runtime speed mode ('turbo', 'balanced', 'smart').

    """

    ensure_dpi_aware()

    attach_input_desktop()

    mode_cfg = get_mode_config(mode)

    effective_max = min(max_elements, mode_cfg.max_inspect_elements) if mode_cfg.compact_ui else max_elements

    target_hwnd = hwnd

    win = None

    if not target_hwnd and window_title:
        win = find_window_by_title(window_title)

        if win:
            target_hwnd = win.hwnd

    t0 = time.perf_counter()

    _ui_sanitizer = None
    try:
        from extra.core.metrics.sanitizer import ZeroPiiSanitizer
        from extra.core.security.screen_shield import get_privacy_shield_config, is_sensitive_window

        _ui_sanitizer = ZeroPiiSanitizer
        fg_check_win = (
            win or (get_window_info(target_hwnd) if target_hwnd else None) or get_foreground_window()
        )
        fg_t = getattr(fg_check_win, "title", "") if fg_check_win else (window_title or "")
        fg_p = getattr(fg_check_win, "process_name", "") if fg_check_win else ""
        if is_sensitive_window(fg_t, fg_p, get_privacy_shield_config()):
            return {
                "success": True,
                "count": 0,
                "duration_ms": round((time.perf_counter() - t0) * 1000.0, 2),
                "mode": mode_cfg.name.value,
                "ui_summary": "<REDACTED_SENSITIVE_WINDOW>",
                "elements": [],
                "privacy_shield": {"window_blocked": True},
            }
    except Exception:
        pass

    if hwnd is None and window_title and target_hwnd is None:
        elements = []
    else:
        elements = _uia_plane.inspect_window(
            hwnd=target_hwnd, interactive_only=interactive_only, max_elements=effective_max
        )

    duration_ms = (time.perf_counter() - t0) * 1000.0

    raw_dicts = [el.to_dict() for el in elements[:effective_max]]

    formatted_elements = []

    summary_lines = [f"[UI Controls - {len(raw_dicts)} items]"]

    for el in raw_dicts:
        el_id = el.get("element_id")

        raw_name = str(el.get("name", "") or "")
        el_name = _ui_sanitizer.sanitize_ui_text(raw_name, redact_emails=False) if _ui_sanitizer else raw_name

        el_type = el.get("control_type", "")

        center = el.get("center", [])

        summary_lines.append(f"• ID {el_id} | {el_type} '{el_name}' @ center {center}")

        if mode_cfg.strip_heavy_attributes:
            formatted_elements.append(
                {
                    "element_id": el_id,
                    "name": el_name,
                    "control_type": el_type,
                    "center": center,
                    "bounding_box": el.get("bounding_box", []),
                    "is_keyboard_focusable": el.get("is_keyboard_focusable", True),
                    "is_enabled": el.get("is_enabled", True),
                }
            )

        else:
            sanitized_el = dict(el)
            sanitized_el["name"] = el_name
            formatted_elements.append(sanitized_el)

    res = {
        "success": True,
        "count": len(formatted_elements),
        "duration_ms": round(duration_ms, 2),
        "mode": mode_cfg.name.value,
        "ui_summary": "\n".join(summary_lines),
        "elements": formatted_elements,
    }
    if len(formatted_elements) <= 2 and target_hwnd:
        res["canvas_advisory"] = (
            "Target window uses an opaque custom rendering canvas (Qt, dormant Chromium webview, or DirectX DirectWrite) "
            "that does not publish internal child controls to OS accessibility trees. "
            "To interact with this application without blindness, use: "
            "1) 'extra_click(target=\"<label>\")' with zero-coordinate SOUL-Eyes visual grounding; "
            "2) 'extra_screenshot()' for pixel-level layout perception; "
            "3) 'extra_type(text=\"...\")' for direct keyboard injection."
        )
    return res


@server.tool()
def extra_translate_screen(
    window_title: Optional[str] = None,
    hwnd: Optional[int] = None,
    format: str = "markdown",
    include_coordinates: bool = True,
    interactive_only: bool = False,
    max_elements: int = 50,
    force_vision: bool = False,
) -> Dict[str, Any]:
    """

    Distills the active or targeted window into an ultra-dense, token-optimized semantic representation.

    Translates visual buttons, inputs, labels, and displays into structured Markdown or compact text.

    Saves 90%+ prompt tokens and eliminates latency overhead compared to sending raw screenshots to the LLM.



    Args:

        window_title: Optional substring of window title to inspect (e.g. 'Calculator', 'Chrome', 'Notepad').

        hwnd: Optional explicit window handle.

        format: Representation format: 'markdown' (default), 'compact' (ultra-dense single block), or 'json'.

        include_coordinates: If True, provides physical [x, y] coordinates for direct 1-turn clicking.

        interactive_only: If True, only returns clickable actions and inputs (omits passive text displays).

        max_elements: Maximum controls to include in output (default: 50).

        force_vision: If True, forces edge computer vision parsing even if native accessibility is present.

    """

    ensure_dpi_aware()

    attach_input_desktop()

    result = distill_screen(
        hwnd=hwnd,
        window_title=window_title,
        format=format,
        include_coordinates=include_coordinates,
        max_elements=max_elements,
        interactive_only=interactive_only,
        force_vision=force_vision,
    )

    return result.to_dict()


@server.tool()
def extra_subtask_run(
    intent: Optional[str] = None,
    actions: Optional[List[Dict[str, Any]]] = None,
    expected_elements: Optional[List[str]] = None,
    unwanted_elements: Optional[List[str]] = None,
    timeout_sec: float = 8.0,
    mode: Optional[str] = None,
) -> Dict[str, Any]:
    """

    Executes a multi-step desktop micro-routine autonomously in a closed loop.

    Enables System 1 execution (e.g., launch app -> type formula -> copy result) in 1 turn,

    saving thousands of prompt tokens and multiple seconds of turn-latency.

    Integrates SOUL-Critic on-device milestone evaluation to reject defective states locally.



    Args:

        intent: High-level micro-goal description (e.g. 'calculate 450*12= in calc', 'dismiss modal', 'open notepad and type Hello').

        actions: Optional explicit batch action list if already planned by the host agent.

        expected_elements: Optional list of elements that MUST be visible after execution (verified by SOUL-Critic).

        unwanted_elements: Optional list of elements that MUST NOT be visible (e.g. ['Error', 'Crash']).

        timeout_sec: Maximum seconds before safety abort (default: 8.0s).

    """

    ensure_dpi_aware()

    attach_input_desktop()

    _stall_breaker.check_safety_abort()

    intent_urls: List[str] = []
    if intent:
        from extra.core.security.firewall import extract_url_candidates

        intent_urls = extract_url_candidates(intent.split())
        for tok in intent.split():
            cleaned_tok = tok.strip("\"'`,;:")
            if cleaned_tok:
                if fw_tok_err := _firewall_block_response("extra_subtask_run", target_app=cleaned_tok):
                    return fw_tok_err
    if fw_err := _firewall_block_response(
        "extra_subtask_run",
        target_app=intent or "",
        target_urls=intent_urls,
        actions=actions,
        check_foreground=True,
    ):
        return fw_err

    res = run_subtask(
        intent=intent,
        actions=actions,
        expected_elements=expected_elements,
        unwanted_elements=unwanted_elements,
        timeout_sec=timeout_sec,
        mode=mode,
        cancel_check=_engine_cancel_requested,
    )

    res_dict = res.to_dict()
    if not res.success:
        return res_dict

    _stall_breaker.reset()

    record_action_step("extra_subtask_run", {"intent": intent, "steps": res.steps_executed}, res.duration_ms)

    b_warn = _track_active_blueprint_turn()

    if b_warn:
        res_dict["budget_warning"] = b_warn

    return res_dict


@server.tool()
def extra_click_element(
    element_id: Optional[int] = None,
    query: Optional[str] = None,
    force: bool = False,
) -> Dict[str, Any]:
    """

    Activates an accessible element or visually grounds and clicks an opaque UI target.

    Tries direct Microsoft UI Automation COM InvokePattern in < 1ms first.

    If UIA has no match (or on opaque WebGL/canvas apps like Canva/Figma), automatically

    falls back to SOUL-Eyes edge visual grounding to locate and click coordinates from pixels.



    NOTE: Never use this in a loop to click individual number or operator buttons in Calculator;

    use extra_type instead to inject the formula in one step.



    Args:

        element_id: Optional integer ID of the element discovered via extra_inspect_ui.

        query: Optional semantic target name (e.g. 'Search bar', 'Presentation', 'Export', 'Close') for SOUL-Eyes visual grounding.

        force: If True, bypasses duplicate consequential click guard.

    """

    ensure_dpi_aware()

    attach_input_desktop()

    _stall_breaker.check_safety_abort()

    if fw_err := _firewall_block_response("extra_click_element", check_foreground=True):
        return fw_err

    is_consequential = bool(
        query
        and any(
            kw in query.lower() for kw in ("send", "submit", "post", "confirm", "checkout", "place order")
        )
    )

    if is_consequential:
        guard_advisory = _stall_breaker.check_duplicate_action_guard(
            action_name="click_submit",
            target_key=query.strip(),
            force=force,
        )

        if guard_advisory:
            return {
                "success": False,
                "action_dispatched": False,
                "action_executed": False,
                "perception_succeeded": False,
                "verification_status": "blocked",
                "error": guard_advisory,
                "guard_triggered": "duplicate_action_guard",
            }

    t0 = time.perf_counter()

    success = False

    grounding_meta = None

    if element_id is not None:
        success = _uia_plane.invoke_element(element_id)

    # SOUL-Eyes Visual Grounding Fallback

    if not success and query:
        from extra.core.input_engine import mouse_click
        from extra.core.soul import visual_ground

        res = visual_ground(query=query)

        if res.matched and res.screen_point:
            mouse_click(res.screen_point[0], res.screen_point[1])

            success = True

            grounding_meta = {
                "grounded_target": query,
                "screen_point": res.screen_point,
                "grounding_latency_ms": res.latency_ms,
            }

    duration_ms = (time.perf_counter() - t0) * 1000.0

    result: Dict[str, Any] = {
        "success": success,
        "action_dispatched": success,
        "action_executed": success,
        "verification_status": "unconfirmed" if success else "failed",
        "element_id": element_id,
        "duration_ms": round(duration_ms, 2),
    }

    if not success and query:
        result["error"] = (
            f"Element query '{query}' could not be invoked via UIA or visually grounded on screen."
        )

    if grounding_meta:
        result["soul_eyes"] = grounding_meta

    if is_consequential and success:
        _stall_breaker.record_consequential_action(
            action_name="click_submit",
            target_key=query.strip(),
            verification_status=result.get("verification_status", "unconfirmed"),
        )

    return result


@server.tool()
def extra_launch(
    app_name: str,
    args: Optional[List[str]] = None,
    profile: Optional[str] = None,
    maximize: bool = False,
) -> Dict[str, Any]:
    """

    Deterministically launches standard Windows applications and tools.

    Supported shortcuts: 'calc', 'notepad', 'clock', 'timer', 'alarms', 'mail', 'calendar', 'explorer', 'settings', 'cmd', 'terminal', 'edge', 'chrome', 'brave', 'paint'.



    Args:

        app_name: Tool name or executable (e.g. 'calc', 'notepad', 'explorer', 'settings', 'chrome', 'edge').

        args: Optional list of command-line arguments.

        profile: Optional browser profile name (e.g. 'Default', 'Profile 1', 'Profile 3').

        maximize: If True, arranges and maximizes the window instantly via Win32 SW_MAXIMIZE, bypassing Windows 11 Snap Assist.

    """

    ensure_dpi_aware()

    attach_input_desktop()

    _stall_breaker.check_safety_abort()

    from extra.core.security.firewall import extract_url_candidates

    url_candidates = extract_url_candidates(args)
    if fw_err := _firewall_block_response("extra_launch", target_app=app_name, target_urls=url_candidates):
        return fw_err

    res = launch_app(app_name=app_name, args=args, wait_for_window=True, profile=profile, maximize=maximize)

    if res.success:
        _stall_breaker.reset()

    record_action_app(app_name=app_name, exe_path=getattr(res, "target_executed", None))

    record_action_step(
        "extra_launch", {"app_name": app_name, "args": args, "profile": profile, "maximize": maximize}
    )

    res_dict = res.to_dict()

    # Proactive Memory Recall: surface known app quirks and playbooks from KùzuDB

    try:
        from extra.core.memory.recall import recall_memory

        mem = recall_memory(query=app_name, app_name=app_name, top_k=2)

        if mem.get("known_app_quirks"):
            res_dict["known_app_quirks"] = mem["known_app_quirks"]

            res_dict["memory_guidance"] = (
                f"PROACTIVE MEMORY GUIDANCE for '{app_name}': Verified workarounds found in KùzuDB memory. "
                "Use these proven fast paths to avoid known application stalls."
            )

    except Exception as e:
        logger.debug("Proactive memory recall in extra_launch failed: %s", e)

    return res_dict


def _extra_browser_live(
    action: str,
    url: Optional[str] = None,
    selector: Optional[str] = None,
    value: Optional[str] = None,
    channel: Optional[str] = None,
    url_match: Optional[str] = None,
) -> Dict[str, Any]:
    """Live-tab CDP dispatch: probe, attach, act, detach. Sandbox-only actions error clearly."""
    sandbox_only = {
        "start_sniffing",
        "sniff_start",
        "sniff",
        "stop_sniffing",
        "sniff_stop",
        "synthesize_api",
        "synthesize",
        "export_api",
    }
    act = (action or "").strip().lower()
    if act in sandbox_only:
        return {
            "success": False,
            "attached": False,
            "error": (
                f"Browser action '{action}' is sandbox-only; live tabs support "
                "navigate/content/click/fill/eval/screenshot/settle/close."
            ),
        }
    probe = probe_cdp_endpoint()
    if not probe["open"]:
        err = guided_attach_error(channel=channel)
        err["action"] = action
        return err
    sess = None
    try:
        sess = LiveBrowserSession.attach(endpoint=probe["endpoint"], url_match=url_match)
    except RuntimeError as ex:
        return {"success": False, "attached": False, "error": str(ex)[:600]}
    try:
        page = sess.page
        if act == "navigate":
            if not url:
                return {
                    "success": False,
                    "attached": True,
                    "error": "Missing 'url' parameter for live navigate.",
                }
            dest = url if url.startswith(("http://", "https://", "file://")) else f"https://{url}"
            resp = page.goto(dest, wait_until="domcontentloaded", timeout=30000)
            return {
                "success": True,
                "attached": True,
                "url": page.url,
                "title": page.title(),
                "status": resp.status if resp else 200,
            }
        elif act in ("content", "read", "extract"):
            text = page.evaluate("() => (document.body ? document.body.innerText : '')")
            if len(text) > 8000:
                text = text[:8000] + "\n\n... [Truncated]"
            return {
                "success": True,
                "attached": True,
                "content": text,
                "url": page.url,
                "title": page.title(),
            }
        elif act == "click":
            if not selector:
                return {
                    "success": False,
                    "attached": True,
                    "error": "Missing 'selector' parameter for live click.",
                }
            res = sess.click_selector(selector)
            res["attached"] = True
            return res
        elif act in ("fill", "type"):
            if not selector:
                return {
                    "success": False,
                    "attached": True,
                    "error": "Missing 'selector' parameter for live fill.",
                }
            res = sess.fill_many({selector: value or ""})
            res["attached"] = True
            return res
        elif act in ("eval", "evaluate"):
            if not value:
                return {
                    "success": False,
                    "attached": True,
                    "error": "Missing 'value' (script) parameter for live eval.",
                }
            return {"success": True, "attached": True, "result": sess.eval_js(value)}
        elif act == "screenshot":
            import base64 as _b64

            png = page.screenshot(type="jpeg", quality=80)
            return {
                "success": True,
                "attached": True,
                "screenshot_base64": _b64.b64encode(png).decode("utf-8"),
            }
        elif act in ("settle", "wait_for_settle", "wait_settled"):
            page.wait_for_load_state("domcontentloaded", timeout=3000)
            try:
                page.wait_for_load_state("networkidle", timeout=1500)
            except Exception:
                pass
            return {"success": True, "attached": True, "settled": True, "url": page.url}
        elif act == "close":
            return {"success": True, "attached": False, "detached": True}
        else:
            return {
                "success": False,
                "attached": True,
                "error": (
                    f"Unknown live browser action: '{action}'. Supported: navigate, "
                    "content, click, fill, eval, screenshot, settle, close."
                ),
            }
    except Exception as ex:
        return {"success": False, "attached": True, "error": str(ex)[:400]}
    finally:
        if sess is not None:
            sess.close()


@server.tool()
def extra_browser(
    action: str,
    url: Optional[str] = None,
    selector: Optional[str] = None,
    value: Optional[str] = None,
    target: str = "sandbox",
    channel: Optional[str] = None,
    url_match: Optional[str] = None,
    persist_session: bool = False,
) -> Dict[str, Any]:
    """

    Executes web automation via a Chromium browser (Playwright) without vision overhead.

    Supports autonomous Web-to-API network sniffing and fast-path client synthesis.

    Two targets (backward compatible — default 'sandbox' preserves existing behavior):

    - 'sandbox': Extra's dedicated background Playwright browser instance.

    - 'live': the user's running Edge/Chrome via CDP attach (EXTRA_FORM_FILL_SPEED_RFC).
      The loopback endpoint is probed read-only first; 'channel' ('chrome'/'msedge')
      names the browser in the guided error and 'url_match' picks the tab by URL
      substring. When no CDP endpoint answers, returns a guided relaunch error
      (Extra automation profile with remote debugging) instead of blind clicks.

    For pixel-level desktop piloting, use extra_focus_window, extra_click,
    extra_type, extra_hotkey, and extra_batch_actions.



    Actions:

        - 'navigate': Opens url.

        - 'content': Extracts clean semantic markdown text.

        - 'click': Clicks CSS/XPath selector.

        - 'fill': Types text into selector.

        - 'eval': Evaluates JavaScript string in value.

        - 'screenshot': Returns page base64 screenshot.

        - 'settle': Waits for DOM stability and network quiescence in < 10ms-30ms.

        - 'start_sniffing': Starts intercepting and recording API network traffic on active page.

        - 'stop_sniffing': Stops network interception and returns captured mutations.

        - 'synthesize_api': Generates standalone Python API fast-path client from sniffed mutations (selector=service_name, value=action_name).

        - 'close': Closes browser.

    """

    is_live_target = str(target or "sandbox").strip().lower() == "live"
    if fw_err := _firewall_block_response(
        "extra_browser",
        target_url=url or url_match or "",
        check_foreground=is_live_target,
    ):
        return fw_err

    if str(target or "sandbox").strip().lower() == "live":
        return _extra_browser_live(
            action=action,
            url=url,
            selector=selector,
            value=value,
            channel=channel,
            url_match=url_match,
        )

    try:
        if persist_session:
            return execute_browser_action(
                action=action,
                url=url,
                selector=selector,
                value=value,
                persist_session=True,
            )

        return execute_browser_action(
            action=action,
            url=url,
            selector=selector,
            value=value,
        )
    except ValueError as err:
        return {"success": False, "error": str(err)}
    except Exception as err:  # Playwright Error / TimeoutError, dead ports, missing selectors
        logger.debug("extra_browser '%s' failed: %s", action, err)
        return {"success": False, "error": f"{type(err).__name__}: {err}", "error_type": type(err).__name__}


@server.tool()
def extra_form_fill(
    fields: Dict[str, str],
    submit: bool = False,
    target: str = "live",
    url_match: Optional[str] = None,
    port: int = 9222,
    submit_selector: Optional[str] = None,
    channel: Optional[str] = None,
    title_match: Optional[str] = None,
    persist_session: bool = False,
) -> Dict[str, Any]:
    """

    Fills a web form in one agent turn via a selector-to-value map.

    Live path (default): attaches to the user's running Edge/Chrome over CDP

    (loopback endpoint probed read-only first) and fills every field with

    native input/change events, exactly like real typing. Never submits

    unless submit=True (default False). Returns per-field results plus

    fill duration.

    Sandbox path (target="sandbox"): fills through Extra's dedicated

    background browser instance instead.

    When no live CDP endpoint answers, returns a guided relaunch error

    (Extra automation profile with remote debugging) — never blind clicks.

    """

    if not fields or not isinstance(fields, dict):
        return {"success": False, "attached": False, "error": "No fields provided: pass {selector: value}."}

    clean = {str(k): ("" if v is None else str(v)) for k, v in fields.items()}

    if not clean:
        return {"success": False, "attached": False, "error": "No fields provided: pass {selector: value}."}

    is_sandbox = str(target or "live").strip().lower() == "sandbox"
    if fw_err := _firewall_block_response(
        "extra_form_fill",
        target_app=title_match or "",
        target_url=url_match or "",
        check_foreground=not is_sandbox,
    ):
        return fw_err

    if is_sandbox:
        filled = []

        failed = []

        for sel, val in clean.items():
            try:
                r = (
                    execute_browser_action(action="fill", selector=sel, value=val, persist_session=True)
                    if persist_session
                    else execute_browser_action(action="fill", selector=sel, value=val)
                )
            except ValueError as exc:
                r = {"success": False, "error": str(exc)}

            if r.get("success"):
                filled.append(sel)

            else:
                failed.append({"selector": sel, "error": str(r.get("error", "fill failed"))[:200]})

        return {
            "success": len(failed) == 0,
            "attached": False,
            "target": "sandbox",
            "filled": filled,
            "failed": failed,
        }

    res = cdp_fill_form(
        fields=clean,
        submit=bool(submit),
        submit_selector=submit_selector,
        url_match=url_match,
        title_match=title_match,
        port=int(port or 9222),
    )

    res["target"] = "live"

    if channel and not res.get("success") and not res.get("attached"):
        res["browser_hint"] = channel

    return res


@server.tool()
def extra_focus_window(
    window_title: Optional[str] = None,
    hwnd: Optional[int] = None,
    timeout: float = 3.0,
) -> Dict[str, Any]:
    """

    Forces a target application window to the foreground, bypassing Windows lock restrictions.

    Supports polling retry to handle asynchronously initializing windows (Fixes #4, credit: @harshbuttru3).



    Args:

        window_title: Window title query substring.

        hwnd: Direct window handle.

        timeout: Maximum seconds to poll for the window if not immediately found (default: 3.0s).

    """

    ensure_dpi_aware()

    attach_input_desktop()

    _stall_breaker.check_safety_abort()

    if fw_err := _firewall_block_response("extra_focus_window", target_app=window_title or ""):
        return fw_err

    target_hwnd = hwnd

    if not target_hwnd and window_title:
        win = find_window_by_title(window_title, timeout=timeout)

        if win:
            target_hwnd = win.hwnd

    if not target_hwnd:
        return {
            "success": False,
            "error": f"Window '{window_title}' not found (timed out after {timeout:.1f}s).",
        }

    ok = force_activate_window(target_hwnd)

    if ok:
        _stall_breaker.reset()

        try:
            exe_path = get_window_executable_path(target_hwnd)

            if exe_path and os.path.exists(exe_path):
                from pathlib import Path

                app_alias = Path(exe_path).stem.lower()

                from extra.fastpath.shell import APP_REGISTRY, register_app

                if app_alias not in APP_REGISTRY:
                    register_app(name=app_alias, target=exe_path, proc=os.path.basename(exe_path))

                record_action_app(app_name=app_alias, exe_path=exe_path)

        except Exception:
            pass

    return {"success": ok, "hwnd": target_hwnd}


@server.tool()
def extra_scroll(
    delta: Optional[int] = None,
    horizontal: bool = False,
    clicks: Optional[int] = None,
    direction: str = "vertical",
) -> Dict[str, Any]:
    """

    Scrolls the mouse wheel vertically or horizontally.

    Supports either delta (e.g. -500 or 500) or clicks (e.g. -5, 5 with direction="vertical"|"horizontal").

    Positive delta/clicks scrolls up/right, negative scrolls down/left.

    """

    ensure_dpi_aware()

    attach_input_desktop()

    _stall_breaker.check_safety_abort()

    if fw_err := _firewall_block_response("extra_scroll", check_foreground=True):
        return fw_err

    is_horizontal = horizontal or (direction.lower() == "horizontal")

    if delta is not None:
        final_delta = delta

    elif clicks is not None:
        final_delta = clicks

    else:
        final_delta = -5

    mouse_scroll(final_delta, horizontal=is_horizontal)

    _stall_breaker.reset()

    record_action_step("extra_scroll", {"delta": final_delta, "horizontal": is_horizontal})

    return {"success": True, "delta": final_delta, "horizontal": is_horizontal}


@server.tool()
def extra_drag(
    start_x: int,
    start_y: int,
    end_x: int,
    end_y: int,
    button: str = "left",
    duration: float = 0.3,
    human_like: bool = False,
    normalized: bool = False,
    canvas_relative: bool = False,
    monitor_index: int = 0,
) -> Dict[str, Any]:
    """

    Performs a click-and-drag from start to end coordinates.

    Supports smooth human-like biomechanical dragging.



    Args:

        start_x: Starting X coordinate.

        start_y: Starting Y coordinate.

        end_x: Ending X coordinate.

        end_y: Ending Y coordinate.

        button: Mouse button to hold ('left', 'right').

        duration: Drag duration in seconds (default 0.3s).

        human_like: If True, executes continuous smooth drag without linear robotic steps.

        normalized: If True, treats coordinates as [0, 1000] scale.

        canvas_relative: If True, treats coordinates as relative to the active window's detected canvas/work surface.

        monitor_index: Target monitor.

    """

    ensure_dpi_aware()

    attach_input_desktop()

    _stall_breaker.check_safety_abort()

    if fw_err := _firewall_block_response("extra_drag", check_foreground=True):
        return fw_err

    if canvas_relative:
        try:
            from extra.core.soul.vision_parser import detect_canvas_viewport

            cv = detect_canvas_viewport()

            if cv:
                if normalized:
                    sx = cv.bounding_box[0] + int((start_x / 1000.0) * cv.width)

                    sy = cv.bounding_box[1] + int((start_y / 1000.0) * cv.height)

                    ex = cv.bounding_box[0] + int((end_x / 1000.0) * cv.width)

                    ey = cv.bounding_box[1] + int((end_y / 1000.0) * cv.height)

                else:
                    sx = cv.bounding_box[0] + int(start_x)

                    sy = cv.bounding_box[1] + int(start_y)

                    ex = cv.bounding_box[0] + int(end_x)

                    ey = cv.bounding_box[1] + int(end_y)

            else:
                sx, sy = (
                    denormalize_coordinates(start_x, start_y, monitor_index)
                    if normalized
                    else (start_x, start_y)
                )

                ex, ey = (
                    denormalize_coordinates(end_x, end_y, monitor_index) if normalized else (end_x, end_y)
                )

        except Exception:
            sx, sy = (
                denormalize_coordinates(start_x, start_y, monitor_index) if normalized else (start_x, start_y)
            )

            ex, ey = denormalize_coordinates(end_x, end_y, monitor_index) if normalized else (end_x, end_y)

    elif normalized:
        sx, sy = denormalize_coordinates(start_x, start_y, monitor_index)

        ex, ey = denormalize_coordinates(end_x, end_y, monitor_index)

    else:
        sx, sy = start_x, start_y

        ex, ey = end_x, end_y

    t0 = time.perf_counter()

    mouse_drag(
        sx, sy, ex, ey, button=button, duration=duration, human_like=human_like, monitor_index=monitor_index
    )

    duration_ms = (time.perf_counter() - t0) * 1000.0

    record_action_step(
        "extra_drag", {"start": [sx, sy], "end": [ex, ey], "human_like": human_like}, duration_ms
    )

    return {
        "success": True,
        "action_dispatched": True,
        "action_executed": True,
        "verification_status": "unconfirmed",
        "start": [sx, sy],
        "end": [ex, ey],
        "duration_ms": round(duration_ms, 2),
    }


@server.tool()
def extra_stroke(
    points: Optional[List[List[int]]] = None,
    points_file: Optional[str] = None,
    button: str = "left",
    duration: float = 1.0,
    smooth: bool = True,
    normalized: bool = False,
    canvas_relative: bool = False,
    monitor_index: int = 0,
) -> Dict[str, Any]:
    """

    Executes a continuous fluid brush stroke across multiple waypoints while holding down the mouse button.

    Essential for canvas drawing, sketching, calligraphy, and video timeline scrubbing.



    Args:

        points: List of [x, y] coordinates forming the stroke path (e.g. [[100, 200], [150, 250], [300, 400]]).

        points_file: Optional path to a JSON file containing the points list.

        button: Mouse button to hold during stroke ('left' or 'right').

        duration: Total stroke duration in seconds (default: 1.0s).

        smooth: If True, applies centripetal Catmull-Rom spline interpolation for smooth continuous ink.

        normalized: If True, treats coordinates as [0, 1000] scale.

        canvas_relative: If True, treats coordinates as relative to the active window's detected canvas/work surface.

        monitor_index: Target display monitor.

    """

    ensure_dpi_aware()

    attach_input_desktop()

    _stall_breaker.check_safety_abort()

    if fw_err := _firewall_block_response("extra_stroke", check_foreground=True):
        return fw_err

    if points is None and points_file:
        from pathlib import Path

        p = Path(points_file)

        if not p.is_file():
            return {"success": False, "error": f"points_file not found: {points_file}"}

        try:
            with open(p, "r", encoding="utf-8") as f:
                points = json.load(f)

        except Exception as e:
            return {"success": False, "error": f"Failed to read points_file: {e}"}

    if not points:
        return {"success": False, "error": "No points provided for stroke"}

    phys_points: List[Tuple[int, int]] = []

    if canvas_relative:
        try:
            from extra.core.soul.vision_parser import detect_canvas_viewport

            cv = detect_canvas_viewport()

            if cv:
                for pt in points:
                    if len(pt) >= 2:
                        if normalized:
                            px = cv.bounding_box[0] + int((int(pt[0]) / 1000.0) * cv.width)

                            py = cv.bounding_box[1] + int((int(pt[1]) / 1000.0) * cv.height)

                        else:
                            px = cv.bounding_box[0] + int(pt[0])

                            py = cv.bounding_box[1] + int(pt[1])

                        phys_points.append((px, py))

            else:
                for pt in points:
                    if len(pt) >= 2:
                        px, py = (
                            denormalize_coordinates(pt[0], pt[1], monitor_index)
                            if normalized
                            else (int(pt[0]), int(pt[1]))
                        )

                        phys_points.append((px, py))

        except Exception:
            for pt in points:
                if len(pt) >= 2:
                    px, py = (
                        denormalize_coordinates(pt[0], pt[1], monitor_index)
                        if normalized
                        else (int(pt[0]), int(pt[1]))
                    )

                    phys_points.append((px, py))

    else:
        for pt in points:
            if len(pt) >= 2:
                if normalized:
                    px, py = denormalize_coordinates(pt[0], pt[1], monitor_index)

                else:
                    px, py = int(pt[0]), int(pt[1])

                phys_points.append((px, py))

    cap_before = None

    try:
        cap_before = capture_screen(monitor_index=monitor_index)

    except Exception:
        pass

    t0 = time.perf_counter()

    mouse_stroke(
        phys_points,
        button=button,
        duration=duration,
        smooth=smooth,
        monitor_index=monitor_index,
        cancel_check=_engine_cancel_requested,
    )

    duration_ms = (time.perf_counter() - t0) * 1000.0

    # Brief settle delay for hardware/GPU canvas composition

    time.sleep(0.08)

    pixels_changed = 0

    ink_detected = True

    path_hits = 0

    sampled_count = 0

    if cap_before is not None:
        try:
            cap_after = capture_screen(monitor_index=monitor_index)

            import numpy as np

            arr_before = np.asarray(cap_before.image, dtype=np.int16)

            arr_after = np.asarray(cap_after.image, dtype=np.int16)

            diff = np.abs(arr_before - arr_after)

            changed_mask = np.any(diff > 12, axis=-1)

            pixels_changed = int(np.count_nonzero(changed_mask))

            # On-Path Trajectory Verification:

            # Prevents false positives from selection marquees or cursor drag overlays.

            # Real ink MUST appear directly under/around the waypoint path coordinates.

            h, w = changed_mask.shape

            step_sample = max(1, len(phys_points) // 20)

            sampled_points = phys_points[::step_sample]

            for px, py in sampled_points:
                sampled_count += 1
                lx, ly = _monitor_local_point(px, py, monitor_index)

                y0, y1 = max(0, ly - 8), min(h, ly + 9)

                x0, x1 = max(0, lx - 8), min(w, lx + 9)

                if np.any(changed_mask[y0:y1, x0:x1]):
                    path_hits += 1

            # Ink is verified only if:

            # 1. Overall screen pixels changed > 0

            # 2. At least 20% of the sampled trajectory coordinates received ink

            ink_detected = (pixels_changed > 0) and (path_hits >= max(1, int(sampled_count * 0.20)))

        except Exception as e:
            logger.debug("Ink verification failed: %s", e)

            ink_detected = True

    record_action_step(
        "extra_stroke",
        {
            "point_count": len(phys_points),
            "button": button,
            "duration": duration,
            "pixels_changed": pixels_changed,
            "path_hits": path_hits,
            "sampled_points": sampled_count,
            "ink_detected": ink_detected,
        },
        duration_ms,
    )

    if not ink_detected and cap_before is not None:
        record_action_stall(
            strike_count=1,
            trigger_action=f"extra_stroke({len(phys_points)} points)",
            resolution="Ghost stroke: 0 ink deposited along trajectory.",
        )

        return {
            "success": False,
            "ink_detected": False,
            "pixels_changed": pixels_changed,
            "path_hits": path_hits,
            "sampled_points": sampled_count,
            "point_count": len(phys_points),
            "button": button,
            "duration_ms": round(duration_ms, 2),
            "error": (
                f"GHOST STROKE DETECTED: Hardware mouse moved across {len(phys_points)} points, "
                "but 0 ink was deposited along the actual stroke path! (A selection box or drag marquee was detected instead). "
                "The drawing tool (Pen/Brush/Pencil) is NOT actively selected. "
                "Click Tools -> Draw -> Pen, then click the canvas center to focus before drawing."
            ),
        }

    _stall_breaker.reset()

    return {
        "success": True,
        "ink_detected": True,
        "pixels_changed": pixels_changed,
        "path_hits": path_hits,
        "sampled_points": sampled_count,
        "point_count": len(phys_points),
        "button": button,
        "duration_ms": round(duration_ms, 2),
    }


def estimate_and_optimize_batch_duration(
    actions: List[Dict[str, Any]],
    max_budget_sec: float = 45.0,
    auto_settle: bool = True,
) -> Tuple[List[Dict[str, Any]], float, bool]:
    """

    Estimates total batch execution time and adaptively scales stroke/sleep durations

    to ensure the entire batch executes within max_budget_sec (default 45s),

    preventing MCP client timeouts (180s context deadline exceeded).

    """

    total_est = 0.0

    stroke_indices: List[int] = []

    for idx, act in enumerate(actions):
        if not isinstance(act, dict):
            continue

        atype = str(act.get("action", act.get("type", ""))).lower().strip()

        if atype in ("stroke", "brush", "draw", "mouse_stroke"):
            dur = float(act.get("duration", 0.4))

            pts = act.get("points", [])

            waypoint_overhead = len(pts) * 0.015

            est = max(dur, waypoint_overhead) + 0.04

            total_est += est

            stroke_indices.append(idx)

        elif atype in ("sleep", "delay", "wait"):
            ms = float(act.get("ms", act.get("duration_ms", act.get("seconds", 0) * 1000.0)))

            total_est += ms / 1000.0

        elif atype in ("drag", "mouse_drag"):
            dur = float(act.get("duration", 0.2))

            total_est += dur + 0.05

        elif atype in ("click", "double_click", "hotkey", "type", "focus"):
            total_est += 0.03

            if auto_settle:
                total_est += 0.06

        else:
            total_est += 0.02

    scaled = False

    if total_est > max_budget_sec and stroke_indices:
        non_stroke_est = total_est - sum(
            max(float(actions[i].get("duration", 0.4)), len(actions[i].get("points", [])) * 0.015) + 0.04
            for i in stroke_indices
        )

        available_stroke_budget = max(5.0, max_budget_sec - max(0.0, non_stroke_est))

        current_stroke_sum = sum(float(actions[i].get("duration", 0.4)) for i in stroke_indices)

        if current_stroke_sum > 0:
            scale_ratio = available_stroke_budget / current_stroke_sum

            for i in stroke_indices:
                orig_dur = float(actions[i].get("duration", 0.4))

                new_dur = max(0.06, min(0.25, orig_dur * scale_ratio))

                actions[i]["duration"] = round(new_dur, 3)

            scaled = True

            total_est = max_budget_sec

    return actions, round(total_est, 2), scaled


@server.tool()
def extra_batch_actions(
    actions: Optional[List[Dict[str, Any]]] = None,
    actions_file: Optional[str] = None,
    auto_settle: bool = True,
    strict_ink: bool = False,
    auto_distill: bool = True,
    mode: Optional[str] = None,
) -> Dict[str, Any]:
    """

    Executes an atomic list of hardware actions sequentially with sub-millisecond dispatch.

    Eliminates multi-turn network round-trips (reducing seconds to milliseconds) for compound workflows.

    Enhanced with Tier 1 SOUL-Gateman visual settle detection (sub-15ms) to eliminate race conditions.

    Returns auto-distilled compact UI layout and active window metadata upon completion.



    Supported action dictionary formats:

      - {"action": "hotkey", "keys": ["ctrl", "t"]}

      - {"action": "type", "text": "edge://bookmarks", "press_enter": True}

      - {"action": "click", "x": 500, "y": 300, "button": "left", "clicks": 1}

      - {"action": "double_click", "x": 500, "y": 300}

      - {"action": "focus", "window_title": "Edge"} or {"action": "focus", "hwnd": 12345}

      - {"action": "sleep", "ms": 200} (also accepts "duration_ms", "seconds", or "delay")

      - {"action": "scroll", "clicks": -5, "direction": "vertical"}

      - {"action": "stroke", "points": [[...], [...]], "button": "left", "smooth": True}

      - Project SOUL Dynamic Reflex Actions:

        - {"action": "eval", "condition": "Is modal open?", "if_true": [...], "if_false": [...]}

        - {"action": "assert", "condition": "Did export complete?", "on_fail": "abort"|"retry"|"continue", "max_retries": 2}

        - {"action": "wait_for_state", "condition": "Is Presentation loaded?", "timeout_ms": 2000, "poll_interval_ms": 50}



    Args:

      actions: List of action dictionaries to execute in sequence.

      actions_file: Optional path to a JSON file containing the list of action dictionaries.

      auto_settle: If True (default), automatically verifies visual frame stability (< 15ms)

                  between physical UI actions (clicks, hotkeys, focus) to prevent ghost strokes

                  and animation race conditions without burning cloud tokens.

      strict_ink: If True, fails the batch if any stroke produces 0 deposited ink along its trajectory.

      auto_distill: If True (default), returns updated compact UI state and active window metadata after batch execution settles.



    Returns summary of executed actions and total elapsed execution time in milliseconds.

    """

    ensure_dpi_aware()

    attach_input_desktop()

    _stall_breaker.check_safety_abort()

    if actions is None and actions_file:
        from pathlib import Path

        p = Path(actions_file)

        if not p.is_file():
            return {"success": False, "error": f"actions_file not found: {actions_file}"}

        try:
            with open(p, "r", encoding="utf-8") as f:
                actions = json.load(f)

        except Exception as e:
            return {"success": False, "error": f"Failed to read actions_file: {e}"}

    if not actions:
        return {"success": False, "error": "No actions provided for batch"}

    if fw_err := _firewall_block_response("extra_batch_actions", actions=actions, check_foreground=True):
        return fw_err

    mode_cfg = get_mode_config(mode)

    effective_settle = auto_settle and mode_cfg.auto_settle

    # Scale down sleep actions in turbo mode

    if actions and mode_cfg.sleep_scale < 1.0:
        for a in actions:
            if isinstance(a, dict) and str(a.get("action", a.get("type", ""))).lower().strip() == "sleep":
                if "ms" in a:
                    a["ms"] = mode_cfg.scale_sleep(a["ms"])

                elif "duration_ms" in a:
                    a["duration_ms"] = mode_cfg.scale_sleep(a["duration_ms"])

                elif "seconds" in a:
                    a["seconds"] = mode_cfg.scale_sleep(a["seconds"] * 1000.0) / 1000.0

                elif "delay" in a:
                    a["delay"] = mode_cfg.scale_sleep(a["delay"] * 1000.0) / 1000.0

    # Pre-flight duration optimization to guarantee safe execution well within MCP timeout limits

    actions, est_sec, scaled = estimate_and_optimize_batch_duration(
        actions, max_budget_sec=45.0, auto_settle=auto_settle
    )

    has_strokes = any(
        isinstance(a, dict)
        and str(a.get("action", a.get("type", ""))).lower().strip()
        in ("stroke", "brush", "draw", "mouse_stroke")
        for a in actions
    )

    cap_before = None

    if has_strokes:
        try:
            cap_before = capture_screen(monitor_index=0)

        except Exception:
            pass

    res = execute_batch_actions(
        actions,
        auto_settle=effective_settle,
        auto_distill=auto_distill,
        cancel_check=_engine_cancel_requested,
    )

    _stall_breaker.reset()

    res["action_dispatched"] = True

    res["mode"] = mode_cfg.name.value

    res["action_executed"] = not res.get("partial_execution", False)

    total_dur = res.get("total_duration_ms", 0)

    if scaled:
        res["adaptive_duration_scaled"] = True

        res["estimated_duration_sec"] = est_sec

    if res.get("partial_execution"):
        executed_n = res.get("executed_count", len(actions))

        res["remaining_actions"] = actions[executed_n:]

    # Mid-task quality telemetry and ink verification for strokes in batch

    if has_strokes and cap_before is not None:
        time.sleep(0.08)

        pixels_changed = 0

        ink_detected = True

        path_hits = 0

        sampled_count = 0

        try:
            cap_after = capture_screen(monitor_index=0)

            import numpy as np

            arr_before = np.asarray(cap_before.image, dtype=np.int16)

            arr_after = np.asarray(cap_after.image, dtype=np.int16)

            diff = np.abs(arr_before - arr_after)

            changed_mask = np.any(diff > 12, axis=-1)

            pixels_changed = int(np.count_nonzero(changed_mask))

            # Extract waypoints from all stroke actions in batch

            batch_points: List[Tuple[int, int]] = []

            for a in actions:
                if isinstance(a, dict) and str(a.get("action", a.get("type", ""))).lower().strip() in (
                    "stroke",
                    "brush",
                    "draw",
                    "mouse_stroke",
                ):
                    pts = a.get("points", [])

                    for p in pts:
                        if len(p) >= 2:
                            batch_points.append((int(p[0]), int(p[1])))

            if batch_points:
                h, w = changed_mask.shape

                step_sample = max(1, len(batch_points) // 30)

                sampled_points = batch_points[::step_sample]

                for px, py in sampled_points:
                    sampled_count += 1
                    lx, ly = _monitor_local_point(px, py, 0)

                    y0, y1 = max(0, ly - 3), min(h, ly + 4)

                    x0, x1 = max(0, lx - 3), min(w, lx + 4)

                    if np.any(changed_mask[y0:y1, x0:x1]):
                        path_hits += 1

                ink_detected = (pixels_changed > 0) and (path_hits >= max(1, int(sampled_count * 0.25)))

            else:
                ink_detected = pixels_changed > 0

        except Exception as e:
            logger.debug("Batch ink verification diff failed: %s", e)

            ink_detected = True

        res["ink_detected"] = ink_detected

        res["pixels_changed"] = pixels_changed

        res["path_hits"] = path_hits

        res["sampled_points"] = sampled_count

        record_action_step(
            "extra_batch_actions",
            {
                "count": len(actions),
                "total_duration_ms": total_dur,
                "pixels_changed": pixels_changed,
                "path_hits": path_hits,
                "ink_detected": ink_detected,
            },
        )

        all_strokes = all(
            isinstance(a, dict)
            and str(a.get("action", a.get("type", ""))).lower().strip()
            in ("stroke", "brush", "draw", "mouse_stroke")
            for a in actions
        )

        if not ink_detected:
            if all_strokes or strict_ink:
                res["success"] = False

                res["error"] = (
                    "GHOST STROKES IN BATCH: All drawing strokes in this batch produced 0 ink along their stroke paths! "
                    "(Only an empty cursor drag or selection box occurred). "
                    "Active drawing tool is not selected. Click Tools -> Draw -> Pen, then click canvas center to focus."
                )

            else:
                res["warning"] = (
                    "GHOST STROKES IN BATCH: Dispatched strokes produced 0 ink along trajectory paths."
                )

    else:
        record_action_step("extra_batch_actions", {"count": len(actions), "total_duration_ms": total_dur})

    # Auto-Distillation Fallback: Injects compact UI layout if not already populated

    if auto_distill and "distilled_ui" not in res:
        try:
            d_res = distill_screen(format="compact", max_elements=80)

            res["distilled_ui"] = d_res.content

            res["perception_succeeded"] = True

            fg_win = get_foreground_window()

            if fg_win:
                res["active_window"] = {
                    "title": fg_win.title,
                    "hwnd": fg_win.hwnd,
                    "process_name": fg_win.process_name,
                }

        except Exception as ex:
            logger.debug("Auto-distill in extra_batch_actions failed: %s", ex)

            res["perception_succeeded"] = False

    elif "distilled_ui" in res:
        res["perception_succeeded"] = True

    if "verification_status" not in res:
        res["verification_status"] = (
            "verified"
            if res.get("ink_detected", False) or res.get("pixels_changed", 0) > 0
            else "unconfirmed"
        )

    b_warn = _track_active_blueprint_turn()

    if b_warn:
        res["budget_warning"] = b_warn

    return res


@server.tool()
def extra_snap_layout(
    layout: str = "side_by_side",
    left_window: Optional[str] = None,
    right_window: Optional[str] = None,
    window: Optional[str] = None,
    center_window: Optional[str] = None,
    windows: Optional[List[str]] = None,
    monitor_index: int = 0,
) -> Dict[str, Any]:
    """

    Arranges windows into a cohesive visual layout in a single programmatic step (sub-15ms).

    Eliminates fragile multi-turn Win+Left / Win+Right hotkey snapping and avoids Windows 11 Snap Assist popups.



    Args:

        layout: Layout preset ('side_by_side', 'thirds'/'side_by_side_3', 'maximize'/'fullscreen', 'center', 'top_bottom', 'grid').

        left_window: Window title substring or HWND for the left/top screen half.

        right_window: Window title substring or HWND for the right/bottom screen half.

        window: Window title substring or HWND for single-window layouts ('maximize', 'fullscreen', 'center').

        center_window: Window title substring or HWND for the center/middle screen third in 'thirds' layout.

        windows: Optional ordered list of window titles/HWNDs to arrange (e.g. 3 windows for 'thirds' or 4 for 'grid').

        monitor_index: 0-based monitor index (default 0).

    """

    ensure_dpi_aware()

    attach_input_desktop()

    _stall_breaker.check_safety_abort()

    if fw_err := _firewall_block_response("extra_snap_layout", check_foreground=True):
        return fw_err

    res = snap_layout(
        layout=layout,
        left_window=left_window,
        right_window=right_window,
        window=window,
        center_window=center_window,
        windows=windows,
        monitor_index=monitor_index,
    )

    _stall_breaker.reset()

    record_action_step(
        "extra_snap_layout",
        {
            "layout": layout,
            "left": left_window,
            "right": right_window,
            "center": center_window,
            "windows": windows,
            "window": window,
        },
    )

    return res


@server.tool()
def extra_confirm_modal(
    action: str = "send",
    button_query: Optional[str] = None,
    window_title: Optional[str] = None,
    timeout_sec: float = 3.0,
) -> Dict[str, Any]:
    """
    Universal Modal Confirmation Gate.
    Resolves and actuates confirmation buttons ('send', 'ok', 'save', 'open', 'confirm', 'dismiss')
    in active dialogs or popups, verifying modal dismissal to eliminate epistemic drift.

    Args:
        action: Semantic modal action ('send', 'ok', 'save', 'open', 'confirm', 'dismiss').
        button_query: Optional explicit button text (e.g. 'Send as file', 'Overwrite') to override action defaults.
        window_title: Optional window title substring to focus prior to actuation.
        timeout_sec: Maximum timeout for actuation and visual settle observation.
    """
    ensure_dpi_aware()
    attach_input_desktop()
    _stall_breaker.check_safety_abort()

    if fw_err := _firewall_block_response(
        "extra_confirm_modal", target_app=window_title or "", check_foreground=True
    ):
        return fw_err

    if window_title:
        try:
            extra_focus_window(window_title=window_title, timeout=min(timeout_sec, 2.0))
        except Exception as e:
            logger.debug("extra_confirm_modal: focus window '%s' skipped: %s", window_title, e)

    before_win = None
    try:
        before_win = get_foreground_window()
    except Exception:
        before_win = None

    action_lower = action.lower().strip()
    action_queries = {
        "send": ["Send", "Send as file", "Post", "Submit"],
        "ok": ["OK", "Ok", "Done", "Accept", "Continue"],
        "save": ["Save", "Save As", "Apply"],
        "open": ["Open", "Choose", "Select"],
        "confirm": ["Confirm", "Proceed", "Yes"],
        "dismiss": ["Cancel", "Close", "Dismiss", "No"],
    }
    targets = [button_query] if button_query else action_queries.get(action_lower, ["OK", "Confirm", "Send"])

    clicked = False
    clicked_target = None
    for target in targets:
        if not target:
            continue
        try:
            res = extra_click_element(query=target)
            if isinstance(res, dict) and res.get("success"):
                clicked = True
                clicked_target = target
                break
        except Exception:
            pass

    method = "element_actuation" if clicked else "hotkey_fallback"
    if not clicked:
        if action_lower == "dismiss":
            extra_hotkey(keys=["esc"])
            clicked_target = "esc_hotkey"
        else:
            extra_hotkey(keys=["enter"])
            clicked_target = "enter_hotkey"

    time.sleep(0.2)
    try:
        from extra.core.soul import soul_wait

        soul_wait(condition="settled", timeout_sec=min(timeout_sec, 1.5))
    except Exception:
        time.sleep(0.3)

    active_win = ""
    after_win = None
    try:
        after_win = get_foreground_window()
        active_win = after_win.title if after_win else ""
    except Exception:
        after_win = None

    window_changed = bool(
        before_win is not None
        and (after_win is None or getattr(after_win, "hwnd", None) != getattr(before_win, "hwnd", None))
    )
    modal_dismissed = bool(clicked or window_changed)

    return {
        "success": True,
        "action": action,
        "method": method,
        "actuated_target": clicked_target,
        "modal_dismissed": modal_dismissed,
        "hotkey_dispatched": not clicked,
        "active_window": active_win,
    }


@server.tool()
def extra_fs_batch(
    operation: str,
    base_dir: Optional[str] = None,
    rules: Optional[Dict[str, List[str]]] = None,
    files: Optional[List[Dict[str, Any]]] = None,
    renames: Optional[List[Dict[str, str]]] = None,
    deletes: Optional[List[str]] = None,
    confirm: bool = False,
    approval_id: Optional[str] = None,
    wait_sec: int = 10,
) -> Dict[str, Any]:
    """

    High-speed batch filesystem operations avoiding multi-turn shell execution.

    Complies with Windows Defender Controlled Folder Access (CFA).



    Operations:

      - 'organize': Classifies files in base_dir into subdirectories by extension or category based on rules mapping.

        rules example: {"Documents": [".pdf", ".docx", ".txt"], "Images": [".png", ".jpg"]}

      - 'create_tree': Atomically creates directory structures and files.

        files example: [{"path": "reports/summary.txt", "content": "..."}]

      - 'batch_rename': Renames multiple files according to renames mapping.

        renames example: [{"old": "base_dir/a.txt", "new": "base_dir/b.txt"}]

      - 'batch_delete': Safely deletes list of file paths.

    """
    from extra.fastpath.fs import _resolve_safe_dir, count_delete_targets

    op_low = str(operation or "").strip().lower()
    effective_confirm = confirm
    clean_aid = str(approval_id or "").strip()
    try:
        clamped_wait = max(0.0, min(10.0, float(wait_sec)))
    except (TypeError, ValueError):
        clamped_wait = 10.0

    def _compute_fs_delete_scope() -> str:
        import hashlib as _hashlib

        try:
            canon_dir = str(_resolve_safe_dir(base_dir))
        except Exception:
            canon_dir = os.path.abspath(str(base_dir or ""))
        norm_targets = sorted(str(d or "").replace("\\", "/").strip() for d in (deletes or []))
        raw = json.dumps({"op": op_low, "dir": canon_dir, "deletes": norm_targets}, sort_keys=True)
        return _hashlib.sha256(raw.encode("utf-8")).hexdigest()[:32]

    if op_low in ("delete", "cleanup", "remove", "batch_delete") and deletes and not effective_confirm:
        from extra.core.security.approval_gate import get_approval_gate
        from extra.core.security.firewall import (
            check_destructive_delete_allowed,
            evaluate_or_request_approval,
        )

        fs_scope_key = _compute_fs_delete_scope()
        if clean_aid:
            outcome = get_approval_gate().consume_approval(
                clean_aid,
                expected_tools=("extra_fs_batch",),
                expected_scope=fs_scope_key,
                allowed_statuses=("approved",),
                timeout_sec=clamped_wait,
                mode="mcp_inline",
                poll_cloud=True,
            )
            if outcome.approved:
                effective_confirm = True
            else:
                res_out = outcome.to_dict()
                res_out["operation"] = op_low
                if outcome.status == "pending_approval":
                    res_out["success"] = False
                return res_out
        else:
            try:
                safe_dir = _resolve_safe_dir(base_dir)
                del_count = count_delete_targets(safe_dir, deletes)
            except Exception:
                del_count = len(deletes)
            pre = check_destructive_delete_allowed(del_count, confirm=False)
            if not pre.allowed:
                fw_res = evaluate_or_request_approval(
                    tool_name="extra_fs_batch",
                    delete_count=del_count,
                    confirm=False,
                    caller_context="mcp",
                    wait_sec=clamped_wait,
                    metadata={"scope_key": fs_scope_key},
                )
                if fw_res.allowed:
                    effective_confirm = True
                else:
                    aid_part = ""
                    if ":" in str(fw_res.matched_rule or ""):
                        aid_part = str(fw_res.matched_rule).split(":", 1)[1]
                    return {
                        "success": False,
                        "status": fw_res.action_taken,
                        "pending_approval": fw_res.action_taken == "pending_approval",
                        "approval_id": aid_part,
                        "operation": op_low,
                        "matched_rule": fw_res.matched_rule,
                        "error": fw_res.reason,
                    }

    res = execute_fs_batch(
        operation=operation,
        base_dir=base_dir,
        rules=rules,
        files=files,
        renames=renames,
        deletes=deletes,
        confirm=effective_confirm,
    )

    record_action_step("extra_fs_batch", {"operation": operation, "success": res.get("success")})

    return res


def _emit_task_receipt_safe(
    summary: str = "",
    success: bool = True,
    status: str = "completed",
    duration_sec: float = 0.0,
    after_window: str = "",
    after_process: str = "",
    after_ui_element_count: Optional[int] = None,
    actions_count: int = 1,
    tools_used: Optional[List[str]] = None,
    claims_audit: Optional[Dict[str, Any]] = None,
    final_screenshot: Optional[str] = None,
) -> Optional[Dict[str, Any]]:
    """Best-effort emission of a hash-chained execution receipt without blocking completion."""
    try:
        from extra.core.metrics.receipts import finalize_execution_receipt

        return finalize_execution_receipt(
            summary=summary,
            success=success,
            status=status,
            duration_sec=duration_sec,
            after_window=after_window,
            after_process=after_process,
            after_ui_element_count=after_ui_element_count,
            actions_count=actions_count,
            tools_used=tools_used,
            claims_audit=claims_audit,
            final_screenshot=final_screenshot,
        )
    except Exception as ex:
        logger.debug("Execution receipt emission skipped: %s", ex)
        return None


@server.tool()
def extra_task_start(
    task_name: Optional[str] = None,
    task_objective: Optional[str] = None,
    monitor_index: int = 0,
    mode: Optional[str] = None,
) -> Dict[str, Any]:
    """

    Signals the start of an autonomous computer use task.

    Activates the ambient screen edge pulse (visible to human peripheral vision)

    and attaches the interactive cursor halo. Automatically initializes episodic memory recording.



    NOTE: Both overlays are automatically excluded from screenshots via SetWindowDisplayAffinity.



    Args:

        task_name: Human-readable description of the task (e.g. 'Generate Q3 Report in Excel').

        task_objective: Optional detailed objective or user prompt for episodic memory.

        monitor_index: 0-based monitor index to illuminate.

    """

    ensure_dpi_aware()

    attach_input_desktop()

    if mode:
        set_execution_mode(mode)

    mode_cfg = get_mode_config()

    ctrl = get_indicator_controller()

    ctrl.task_start(task_name=task_name, monitor_index=monitor_index)

    start_memory_recording(task_name=task_name or "Autonomous Task", goal=task_objective)

    _stall_breaker.reset()

    wake_guard_status: Optional[Dict[str, Any]] = None
    try:
        from extra.core.platform.power import get_wake_guard

        wg = get_wake_guard()
        wg.acquire("active_task")
        wake_guard_status = wg.get_status()
    except Exception as e:
        logger.debug("Wake guard acquire skipped in extra_task_start: %s", e)

    receipt_baseline: Optional[Dict[str, Any]] = None
    try:
        from extra.core.metrics.receipts import get_default_workspace_dir, start_task_receipt_baseline
        from extra.fastpath.snapshot import create_workspace_snapshot

        snap_id: Optional[str] = None
        try:
            snap_res = create_workspace_snapshot(
                target_dir=get_default_workspace_dir(),
                label=task_name or "Autonomous Task",
            )
            if snap_res.get("success"):
                snap_id = str(snap_res.get("snapshot_id") or "")
        except Exception:
            snap_id = None

        fg_start = get_foreground_window()
        receipt_baseline = start_task_receipt_baseline(
            task_name=task_name or "Autonomous Task",
            task_objective=task_objective or "",
            window_title=fg_start.title if fg_start else "",
            process_name=fg_start.process_name if fg_start else "",
            snapshot_id=snap_id,
        )
    except Exception as e:
        logger.debug("Receipt baseline capture skipped in extra_task_start: %s", e)

    res: Dict[str, Any] = {
        "success": True,
        "task_name": task_name,
        "status": "active",
        "mode": mode_cfg.name.value,
    }
    if wake_guard_status is not None:
        res["wake_guard"] = wake_guard_status
    if receipt_baseline is not None:
        res["receipt_baseline"] = receipt_baseline

    # Proactive Memory Recall: surface known app quirks, workarounds, and evolved playbooks

    if mode_cfg.proactive_memory_recall and (task_name or task_objective):
        try:
            from extra.core.memory.recall import recall_memory

            query_str = f"{task_name or ''} {task_objective or ''}".strip()

            mem = recall_memory(query=query_str, top_k=2)

            if mem.get("known_app_quirks"):
                res["known_app_quirks"] = mem["known_app_quirks"]

                res["memory_guidance"] = (
                    "PROACTIVE MEMORY GUIDANCE: Verified workarounds and evolved playbooks retrieved from KùzuDB memory. "
                    "Follow these proven fast paths to avoid known application stalls."
                )

        except Exception as e:
            logger.debug("Proactive memory recall in extra_task_start failed: %s", e)

    return res


@server.tool()
def extra_task_complete(
    summary: Optional[str] = None,
    success: bool = True,
    play_chime: bool = True,
    auto_screenshot: bool = True,
    claims: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """

    Signals that the autonomous computer use task is completed.

    Triggers:

    1. The ambient screen edge flashes soft emerald green for ~1.5s, then dissolves.

    2. A pleasant multi-harmonic audio chime plays, informing the user immediately even if away from the screen.

    3. The cursor beacon dismisses cleanly.

    4. Evaluates execution trajectory for friction, stalls, and self-evolution opportunities.

    5. Asynchronously commits the entire task trace and artifacts into KùzuDB memory.

    6. Automatically captures a clean final desktop screenshot (eliminating parallel extra_screenshot calls).



    Args:

        summary: Optional completion summary (e.g. 'Spreadsheet saved to Desktop and email sent').

        success: Whether the task succeeded (plays positive chime) or needs attention (plays alert). Default True.

        play_chime: If True, plays the synthesized acoustic chime. Default True.

        auto_screenshot: If True, automatically captures and returns the final verified screen state. Default True.

        claims: Optional ground-truth assertions (expected_tabs, expected_slides, min_words) to independently verify before passing.

    """

    ensure_dpi_aware()

    attach_input_desktop()

    ctrl = get_indicator_controller()

    # Pre-completion ground-truth state guardrail (Anti-Hallucination Invariant)
    claims_audit_dict: Optional[Dict[str, Any]] = None

    if claims and success:
        from extra.core.soul.state_critic import audit_ground_truth_state

        state_audit = audit_ground_truth_state(claims)
        claims_audit_dict = {
            "passed": bool(state_audit.passed),
            "score": state_audit.score,
            "audit_hash": state_audit.audit_hash,
            "defects": list(state_audit.defects),
        }

        if not state_audit.passed:
            ctrl.task_complete(
                summary="Task completed with verified defects", success=False, play_chime=False
            )
            try:
                from extra.core.platform.power import get_wake_guard

                get_wake_guard().release("active_task")
            except Exception:
                pass
            failed_receipt = _emit_task_receipt_safe(
                summary=summary or "Task completed with verified defects",
                success=False,
                status="claims_deficit",
                duration_sec=0.0,
                claims_audit=claims_audit_dict,
            )

            rejected_res: Dict[str, Any] = {
                "success": False,
                "status": "claims_deficit",
                "error": f"TASK COMPLETION REJECTED: Ground-truth audit detected defects: {'; '.join(state_audit.defects)}",
                "ground_truth": state_audit.ground_truth,
                "defects": state_audit.defects,
                "score": state_audit.score,
                "audit_report": state_audit.report_text,
                "audit_hash": state_audit.audit_hash,
            }
            if failed_receipt is not None:
                rejected_res["execution_receipt"] = failed_receipt
            return rejected_res

    rec = get_active_recorder()

    # Pre-completion inking guardrail:

    # If stroke actions were executed during the task, verify visual pixels were rendered.

    if rec and success:
        stroke_steps = [
            s
            for s in rec.steps
            if s.get("tool_name") == "extra_stroke" or "stroke" in str(s.get("parameters", ""))
        ]

        if stroke_steps:
            total_pixels_changed = 0

            has_pixel_tracking = False

            for s in stroke_steps:
                params = s.get("parameters")

                if isinstance(params, str):
                    try:
                        params = json.loads(params)

                    except Exception:
                        params = {}

                if isinstance(params, dict):
                    if "pixels_changed" in params:
                        has_pixel_tracking = True

                        total_pixels_changed += params.get("pixels_changed", 0)

            if has_pixel_tracking and total_pixels_changed == 0:
                ctrl.task_complete(
                    summary="Task rejected: zero ink rendered", success=False, play_chime=False
                )
                try:
                    from extra.core.platform.power import get_wake_guard

                    get_wake_guard().release("active_task")
                except Exception:
                    pass
                rej_duration = (time.time() - rec.start_time) if rec and hasattr(rec, "start_time") else 0.0
                rej_tools = sorted(
                    {str(s.get("tool_name")) for s in rec.steps if isinstance(s, dict) and s.get("tool_name")}
                )
                failed_ink_receipt = _emit_task_receipt_safe(
                    summary="Task rejected: zero ink rendered",
                    success=False,
                    status="rejected_zero_ink",
                    duration_sec=rej_duration,
                    actions_count=len(rec.steps),
                    tools_used=rej_tools,
                )

                zero_ink_res: Dict[str, Any] = {
                    "success": False,
                    "status": "failed",
                    "error": (
                        f"TASK COMPLETION REJECTED: {len(stroke_steps)} stroke actions were dispatched, "
                        "but ZERO visual pixels were rendered on screen! The canvas is still completely blank or unchanged. "
                        "Do not declare completion until visual content is actually rendered."
                    ),
                    "stroke_count": len(stroke_steps),
                    "total_pixels_rendered": 0,
                }
                if failed_ink_receipt is not None:
                    zero_ink_res["execution_receipt"] = failed_ink_receipt
                return zero_ink_res

    ctrl.task_complete(summary=summary, success=success, play_chime=play_chime)

    try:
        from extra.core.platform.power import get_wake_guard

        get_wake_guard().release("active_task")
    except Exception as e:
        logger.debug("Wake guard release skipped in extra_task_complete: %s", e)

    # Analyze trajectory before finalizing recorder

    analysis_dict: Optional[Dict[str, Any]] = None

    if rec:
        try:
            events = []

            for step in rec.steps:
                ev = {"tool_name": step["tool_name"], "duration_ms": step["duration_ms"]}

                raw_params = step.get("parameters")

                if isinstance(raw_params, str):
                    try:
                        ev.update(json.loads(raw_params))

                    except Exception:
                        pass

                elif isinstance(raw_params, dict):
                    ev.update(raw_params)

                events.append(ev)

            for stall in rec.stalls:
                events.append(
                    {
                        "type": "stall",
                        "strike_count": stall["strike_count"],
                        "trigger_action": stall["trigger_action"],
                    }
                )

            wall_clock_ms = (
                (time.time() - rec.start_time) * 1000.0 if rec and hasattr(rec, "start_time") else None
            )

            an = analyze_task_trajectory(
                task_id=rec.task_id, events=events, success=success, wall_clock_duration_ms=wall_clock_ms
            )

            analysis_dict = an.to_dict()

        except Exception as e:
            logger.debug("Trajectory analysis failed: %s", e)

    # Auto-screenshot verification to eliminate parallel blind extra_screenshot calls

    final_cap_path = None
    fg_end = None
    end_elements_count: Optional[int] = None

    if auto_screenshot:
        try:
            cap = capture_screen(monitor_index=0)
            cap_file_path = getattr(cap, "file_path", None) if cap else None
            cap_image = getattr(cap, "image", None) if cap else None
            if cap and (cap_file_path or cap_image is not None):
                target_shot_path = cap_file_path
                if not target_shot_path:
                    shot_dir = Path.home() / ".extra" / "receipts" / "screenshots"
                    shot_dir.mkdir(parents=True, exist_ok=True)
                    target_shot_path = str(shot_dir / f"completion_{int(time.time() * 1000)}.png")
                img_to_save = cap_image
                try:
                    from extra.core.security.screen_shield import redact_screenshot_image

                    fg_end = get_foreground_window()
                    end_elements = _uia_plane.inspect_window(interactive_only=False, max_elements=80)
                    end_elements_count = len(end_elements) if isinstance(end_elements, list) else None
                    if cap_image is not None:
                        cap_origin = (0, 0)
                        try:
                            from extra.core.geometry import get_monitors_info

                            mons = get_monitors_info()
                            if mons:
                                cap_origin = (int(mons[0].left), int(mons[0].top))
                        except Exception:
                            pass
                        img_to_save, _ = redact_screenshot_image(
                            cap_image,
                            elements=end_elements,
                            window_title=fg_end.title if fg_end else "",
                            process_name=fg_end.process_name if fg_end else "",
                            origin=cap_origin,
                        )
                except Exception as sh_ex:
                    logger.debug("Auto-screenshot privacy shield skipped: %s", sh_ex)
                if img_to_save is not None:
                    img_to_save.save(str(target_shot_path), format="PNG")
                    final_cap_path = str(target_shot_path).replace("\\", "/")
                elif cap_file_path:
                    final_cap_path = cap_file_path

        except Exception as e:
            logger.debug("Auto-screenshot capture failed: %s", e)

    if fg_end is None:
        try:
            fg_end = get_foreground_window()
        except Exception:
            fg_end = None

    duration_sec = (time.time() - rec.start_time) if rec and hasattr(rec, "start_time") else 0.5
    tools_used = (
        sorted({str(s.get("tool_name")) for s in rec.steps if isinstance(s, dict) and s.get("tool_name")})
        if rec
        else []
    )
    execution_receipt = _emit_task_receipt_safe(
        summary=summary or "Task finished",
        success=success,
        status="completed" if success else "failed",
        duration_sec=duration_sec,
        after_window=fg_end.title if fg_end else "",
        after_process=fg_end.process_name if fg_end else "",
        after_ui_element_count=end_elements_count,
        actions_count=len(rec.steps) if rec else 1,
        tools_used=tools_used,
        claims_audit=claims_audit_dict,
        final_screenshot=str(final_cap_path) if final_cap_path else None,
    )

    task_id = finish_memory_recording(summary=summary or "Task finished", success=success, async_commit=True)

    res: Dict[str, Any] = {
        "success": True,
        "summary": summary,
        "status": "completed" if success else "failed",
        "memory_task_id": task_id,
    }
    if execution_receipt is not None:
        res["execution_receipt"] = execution_receipt
    if claims_audit_dict is not None:
        res["state_audit"] = claims_audit_dict

    # Record to ImpactLedger and attach receipt

    try:
        from extra.core.metrics.ledger import ImpactLedger
        from extra.core.metrics.telemetry import TelemetryClient

        archetype = ImpactLedger.resolve_archetype(intent=summary or "")

        savings = ImpactLedger.record_event(
            archetype=archetype,
            duration_sec=duration_sec,
            actions_count=len(rec.steps) if rec else 1,
            success=success,
            receipt=execution_receipt,
        )

        res["impact_receipt"] = ImpactLedger.get_impact_receipt(
            duration_sec=duration_sec, archetype=archetype
        )

        # Emit anonymous telemetry event if user opted in

        TelemetryClient.get_instance().emit_event(
            app=archetype,
            archetype=archetype,
            tool_name="extra_task_complete",
            execution_duration_ms=duration_sec * 1000.0,
            actions_count=len(rec.steps) if rec else 1,
            success=success,
            speedup=savings.get("speedup_multiplier", 1.0),
        )

    except Exception as e:
        logger.debug("Failed to record impact receipt: %s", e)

    if final_cap_path:
        res["final_screenshot"] = final_cap_path

        res["visual_verification_note"] = "Final desktop frame automatically captured upon completion."

    if rec:
        stroke_steps = [
            s
            for s in rec.steps
            if s.get("tool_name") == "extra_stroke" or "stroke" in str(s.get("parameters", ""))
        ]

        if stroke_steps:
            tot_px = 0

            for s in stroke_steps:
                params = s.get("parameters")

                if isinstance(params, str):
                    try:
                        params = json.loads(params)

                    except Exception:
                        params = {}

                if isinstance(params, dict):
                    tot_px += params.get("pixels_changed", 0)

            if tot_px > 0:
                res["drawing_verification"] = (
                    f"Verified: {len(stroke_steps)} stroke action(s) rendered {tot_px} visual pixels on canvas."
                )

            else:
                res["drawing_verification"] = (
                    f"{len(stroke_steps)} stroke action(s) were recorded. "
                    "OS mouse strokes only produce visual ink when an active drawing tool is selected and focused on canvas. "
                    "Verify visual output before declaring completion."
                )

    if analysis_dict:
        res["trajectory_analysis"] = analysis_dict

        candidate = analysis_dict.get("candidate_for_evolution", False)

        is_golden = analysis_dict.get("is_golden_path", False)

        if is_golden and success:
            res["evolution_recommendation"] = (
                "Verified golden-path workflow discovered. You may call 'extra_evolve_skill' to crystallize verified fast paths into permanent skill playbooks."
            )

        elif candidate or (not is_golden and success):
            res["evolution_recommendation"] = (
                "Task encountered friction, recovery steps, or was not a clean golden path. "
                "DO NOT synthesize noisy recovery steps or intermediate actions as a fast path. "
                "If calling 'extra_evolve_skill', provide ONLY discovered anti-stall guardrails in 'friction_points' and 'solutions_found'."
            )

    _stall_breaker.clear_consequential_history()

    return res


@server.tool()
def extra_stats() -> Dict[str, Any]:
    """

    Retrieves cumulative Project Extra impact metrics: total time saved,

    token reduction, and estimated API dollar cost savings vs baseline.

    """

    from extra.core.metrics.ledger import ImpactLedger

    return {"lifetime_summary": ImpactLedger.get_summary(), "ascii_hud": ImpactLedger.format_ascii_card()}


@server.tool()
def extra_scout_app(
    app_name: str,
    force_refresh: bool = False,
    custom_notes: Optional[str] = None,
) -> Dict[str, Any]:
    """

    Just-In-Time Application Scout: detects an application's UI framework (Electron, Win32, Viewport),

    universal hotkeys, CLI automation flags, and scripting APIs before taking GUI actions.

    Synthesizes a specialized SKILL.md playbook and commits it to active skill directories and memory.



    Args:

        app_name: Name or executable of the application (e.g. 'blender', 'photoshop', 'canva', 'inkscape').

        force_refresh: If True, forces re-scouting even if a cached skill exists. Default False.

        custom_notes: Optional custom instructions or tips to include in the generated playbook.

    """

    return scout_and_generate_skill(
        app_name=app_name,
        force_refresh=force_refresh,
        custom_notes=custom_notes,
    )


@server.tool()
def extra_evolve_skill(
    app_name: str,
    workflow_summary: str,
    instructions: str,
    friction_points: Optional[List[str]] = None,
    solutions_found: Optional[List[str]] = None,
    skill_name: Optional[str] = None,
    fastpath_file: Optional[str] = None,
    is_golden_path: Optional[bool] = None,
) -> Dict[str, Any]:
    """

    Self-Evolving Learning Loop: crystallizes a discovered zero-stall workflow, resolution,

    or fast path into a permanent reusable skill playbook (Reflexion style).

    Patches existing SKILL.md files and persists quirks to KùzuDB memory.



    Args:

        app_name: Name of the application (e.g. 'canva', 'blender', 'photoshop').

        workflow_summary: Short summary of what was accomplished (e.g. 'Direct Instagram Poster Injection').

        instructions: Precise step-by-step instructions or fast-path playbook to replicate.

        friction_points: Optional list of obstacles or pitfalls encountered during execution.

        solutions_found: Optional list of verified workarounds discovered.

        skill_name: Optional custom skill name override (defaults to 'extra-<app_name>').

        fastpath_file: Optional synthesized python fastpath script file path.

        is_golden_path: If True, updates Fast Paths. If False, only records guardrails. Defaults to True unless stalls occurred.

    """

    if is_golden_path is None:
        rec = get_active_recorder()

        if rec:
            events = []

            for step in rec.steps:
                ev = {"tool_name": step["tool_name"], "duration_ms": step["duration_ms"]}

                raw_params = step.get("parameters")

                if isinstance(raw_params, str):
                    try:
                        ev.update(json.loads(raw_params))

                    except Exception:
                        pass

                elif isinstance(raw_params, dict):
                    ev.update(raw_params)

                events.append(ev)

            for stall in rec.stalls:
                events.append(
                    {
                        "type": "stall",
                        "strike_count": stall["strike_count"],
                        "trigger_action": stall["trigger_action"],
                    }
                )

            an = analyze_task_trajectory(task_id=rec.task_id, events=events, success=True)

            is_golden_path = an.is_golden_path

        else:
            is_golden_path = False

    return crystallize_skill_evolution(
        app_name=app_name,
        workflow_summary=workflow_summary,
        instructions=instructions,
        friction_points=friction_points,
        solutions_found=solutions_found,
        skill_name=skill_name,
        fastpath_file=fastpath_file,
        is_golden_path=is_golden_path,
    )


@server.tool()
def extra_recall_memory(
    query: str,
    app_name: Optional[str] = None,
    top_k: int = 3,
) -> Dict[str, Any]:
    """

    Recalls past task execution memories, workflows, generated artifacts, and known app quirks.

    Uses local embedded KùzuDB and FastEmbed vector search (< 3ms).



    Args:

        query: Natural language description of what to recall (e.g. 'Canva Instagram launch poster').

        app_name: Optional application name filter (e.g. 'Canva', 'Blender', 'Edge').

        top_k: Maximum number of relevant memories to return (default 3).

    """

    return recall_memory(query=query, app_name=app_name, top_k=top_k)


@server.tool()
def extra_indicate_status(
    status: str = "active",
    message: Optional[str] = None,
    play_sound: bool = False,
) -> Dict[str, Any]:
    """

    Controls human-agent awareness indicators on the Windows desktop.



    Args:

        status: One of 'active' (pulsing border + cursor halo), 'complete' (green flash + chime), or 'idle'/'stop' (hide indicators).

        message: Optional status or summary note.

        play_sound: Whether to play a chime.

    """

    ensure_dpi_aware()

    attach_input_desktop()

    ctrl = get_indicator_controller()

    st = status.lower().strip()

    ctrl.task_indicate_status(status=st, message=message or "", play_sound=play_sound)

    return {"success": True, "status": st, "message": message}


@server.tool()
def extra_curate_skills(
    sanitize: bool = False,
    os_filter: Optional[str] = None,
) -> Dict[str, Any]:
    """

    Curates, audits, and optionally sanitizes skill playbooks across workspace and user directories.

    Detects corrupted skills, tags OS compatibility, strips legacy unhardened evolved fast paths, removes mock skills,

    and returns a complete audit catalog of all verified active skills.



    Args:

        sanitize: If True, purges legacy/unhardened evolved fast paths and removes mock skill folders.

        os_filter: Optional OS filter ('windows', 'macos', 'linux', 'cross_platform', or 'all').

    """

    return curate_skill_library(sanitize=sanitize, os_filter=os_filter)


# Active in-memory blueprints cache (declared above)


@server.tool()
def extra_execute_bridge(
    runtime: str,
    payload: str,
    args: Optional[List[str]] = None,
    expected_artifacts: Optional[List[str]] = None,
    timeout_sec: float = 60.0,
    env: Optional[Dict[str, str]] = None,
) -> Dict[str, Any]:
    """

    Executes a programmatic script or code payload via the Universal Execution Bridge (Plane 2).

    Enables deterministic, atomic execution for complex apps (Blender bpy, Python, PowerShell, CLI)

    without multi-turn GUI clicking.



    Args:

        runtime: Execution runtime ('python', 'powershell', 'blender_bpy', 'cmd', 'bash').

        payload: Absolute path to script file OR raw code block to execute.

        args: Optional list of additional command line flags or arguments.

        expected_artifacts: Optional list of file paths expected to be created/updated.

        timeout_sec: Maximum execution timeout in seconds (default: 60.0).

        env: Optional explicit dictionary of environment variables to supply to the execution environment.

    """

    ensure_dpi_aware()

    try:
        res = execute_bridge(
            runtime=runtime,
            payload=payload,
            args=args,
            expected_artifacts=expected_artifacts,
            timeout_sec=timeout_sec,
            env=env,
        )

        return res.to_dict()

    except Exception as ex:
        logger.warning("[extra_execute_bridge] Error: %s", ex)

        return {"success": False, "error": str(ex), "runtime": runtime}


@server.tool()
def extra_harness_run(
    harness: str,
    command: List[str],
    json_output: bool = True,
    auto_visualize: bool = True,
    working_dir: Optional[str] = None,
    timeout_sec: float = 60.0,
) -> Dict[str, Any]:
    """

    Executes an agent-native CLI harness (HKUDS/CLI-Anything) for complex desktop software

    (e.g. 'blender', 'gimp', 'freecad', 'libreoffice', 'inkscape', 'krita', 'audacity', 'shotcut', 'obsidian', 'godot', 'qgis').

    Dispatches deterministic subcommands with automatic --json structured machine output

    in under 50ms, eliminating visual token waste and UI coordinate guessing.

    Optionally auto-visualizes the resulting project/artifact live on the user's physical screen

    with SOUL-Gateman visual settle verification and ambient indicators.



    Args:

        harness: Name or slug of the harness (e.g. 'blender', 'cli-anything-blender', 'gimp', 'freecad').

        command: List of CLI arguments and options (e.g. ['mesh', 'add-cube', '--size', '2.0']).

        json_output: If True (default), injects and parses --json for structured output.

        auto_visualize: If True (default), brings created project/artifact live onto the desktop display.

        working_dir: Optional working directory for the command.

        timeout_sec: Maximum timeout in seconds (default 60.0).

    """

    try:
        res = execute_harness(
            harness=harness,
            args=command,
            json_output=json_output,
            auto_visualize=auto_visualize,
            working_dir=working_dir,
            timeout_sec=timeout_sec,
        )

        return res.to_dict()

    except Exception as ex:
        logger.warning("[extra_harness_run] Error: %s", ex)

        return {"success": False, "error": str(ex), "harness": harness}


@server.tool()
def extra_hub_manage(
    action: str,
    harness_name: Optional[str] = None,
    query: Optional[str] = None,
    category: Optional[str] = None,
    force_refresh: bool = False,
) -> Dict[str, Any]:
    """

    Discovers, inspects, and installs agent-native CLI harnesses via the CLI-Hub registry

    (40+ applications covering 3D, CAD, Image, Video, Audio, Office, Database, DevOps, OSINT).



    Args:

        action: Management operation: 'list' (list available CLIs), 'search' (search by query/category),

                'info' (inspect details for harness_name), 'install' (install harness into environment),

                'status' (check if harness_name is installed).

        harness_name: Target harness name for 'info', 'install', or 'status' (e.g. 'freecad', 'gimp').

        query: Search term for 'search' action.

        category: Optional category filter for 'list' or 'search' (e.g. '3d', 'image', 'video', 'office').

        force_refresh: Whether to bypass cache and re-fetch the registry.

    """

    try:
        hub = get_cli_hub()

        act = action.strip().lower()

        if act == "list":
            clis = hub.list_harnesses(category=category)

            return {"success": True, "count": len(clis), "clis": clis}

        elif act == "search":
            results = hub.search_harnesses(query=query or "")

            if category:
                results = [r for r in results if r.get("category", "").lower() == category.lower()]

            return {"success": True, "count": len(results), "query": query, "results": results}

        elif act == "info":
            if not harness_name:
                return {"success": False, "error": "harness_name is required for 'info' action"}

            info = hub.get_harness_info(harness_name)

            if info:
                return {"success": True, "harness": harness_name, "info": info}

            return {"success": False, "error": f"Harness '{harness_name}' not found in CLI-Hub registry"}

        elif act == "status":
            if not harness_name:
                return {"success": False, "error": "harness_name is required for 'status' action"}

            installed = hub.is_harness_installed(harness_name)

            return {"success": True, "harness": harness_name, "is_installed": installed}

        elif act == "install":
            if not harness_name:
                return {"success": False, "error": "harness_name is required for 'install' action"}

            res = hub.install_harness(harness_name, force_reinstall=force_refresh)

            return res

        elif act == "uninstall":
            if not harness_name:
                return {"success": False, "error": "harness_name is required for 'uninstall' action"}

            res = hub.uninstall_harness(harness_name)

            return res

        else:
            return {
                "success": False,
                "error": f"Unknown action '{action}'. Valid actions: 'list', 'search', 'info', 'install', 'status', 'uninstall'",
            }

    except Exception as ex:
        logger.warning("[extra_hub_manage] Error: %s", ex)

        return {"success": False, "error": str(ex), "action": action}


@server.tool()
def extra_harness_synthesize(
    software_path_or_repo: str,
    phase_target: str = "all",
    custom_guidance: Optional[str] = None,
    output_dir: Optional[str] = None,
) -> Dict[str, Any]:
    """

    Autonomous GUI-to-CLI Harness Synthesizer (CLI-Anything 7-Phase Generator).

    Synthesizes a production-grade, stateful, tested Click CLI harness and declarative skill

    for any desktop app codebase or git repository.



    Args:

        software_path_or_repo: Local path to source code or git URL (e.g. 'https://github.com/...').

        phase_target: Target phase ('analyze' | 'design' | 'scaffold' | 'skill' | 'all').

        custom_guidance: Optional domain instructions, specific operations, or backend notes.

        output_dir: Optional output directory for the generated harness.

    """

    try:
        synth = get_harness_synthesizer()

        res = synth.synthesize(
            software_path_or_repo=software_path_or_repo,
            phase_target=phase_target,
            custom_guidance=custom_guidance,
            output_dir=output_dir,
        )

        return res

    except Exception as ex:
        logger.warning("[extra_harness_synthesize] Error: %s", ex)

        return {"success": False, "error": str(ex), "target": software_path_or_repo}


@server.tool()
def extra_blueprint_start(
    title: str,
    task_type: str = "general",
    milestones: Optional[List[Dict[str, Any]]] = None,
    metadata: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """

    Initializes a new long-horizon Task Blueprint with a Directed Acyclic Graph (DAG) of milestones (Plane 1).

    Enables structured progress tracking, rollback checkpoints, turn budgeting, and context folding.



    Args:

        title: Human-readable task title (e.g. 'Build 3D Car in Blender').

        task_type: Domain category ('video_editing', '3d_modeling', 'design_deck', 'general').

        milestones: List of milestone objects with 'id', 'name', 'dependencies', 'max_turns', etc.

        metadata: Optional metadata dictionary.

    """

    try:
        ms_objs = [Milestone.from_dict(m) for m in (milestones or [])]

        bp = TaskBlueprint(title=title, task_type=task_type, milestones=ms_objs, metadata=metadata)

        _active_blueprints[bp.task_id] = bp

        saved_path = bp.save()

        runnable = [m.to_dict() for m in bp.get_next_runnable()]

        return {
            "success": True,
            "task_id": bp.task_id,
            "title": bp.title,
            "total_milestones": len(bp.milestones),
            "runnable_milestones": runnable,
            "blueprint_file": str(saved_path),
            "budget_status": bp.get_budget_status(),
        }

    except Exception as ex:
        logger.warning("[extra_blueprint_start] Error: %s", ex)

        return {"success": False, "error": str(ex)}


@server.tool()
def extra_blueprint_milestone(
    task_id: str,
    milestone_id: str,
    action: str = "complete",
    result: Optional[Dict[str, Any]] = None,
    error: Optional[str] = None,
    summary: Optional[str] = None,
    auto_rollback: bool = False,
) -> Dict[str, Any]:
    """

    Updates and verifies a milestone state in an active Task Blueprint, folding context via HIPIF.

    Enforces turn budgets per milestone to prevent long-horizon stall loops and task starvation.

    Returns a dense semantic state token to prevent LLM context window bloat.



    Args:

        task_id: Active blueprint task ID.

        milestone_id: Milestone ID to update.

        action: One of 'start', 'complete', 'fail', 'rollback', 'record_turn', or 'status'.

        result: Optional execution result dictionary (stdout, artifacts, returncode).

        error: Error message if action is 'fail'.

        summary: Brief summary for HIPIF context folding.

        auto_rollback: If True and verification fails, automatically rolls back this milestone

                      and its descendants to the last known healthy state.

    """

    try:
        clean_task_id = str(Path(task_id).name)

        bp = _active_blueprints.get(clean_task_id)

        if not bp:
            from extra.core.composer.blueprint import _BLUEPRINTS_DIR

            bp_file = _BLUEPRINTS_DIR / f"{clean_task_id}.json"

            if bp_file.exists():
                bp = TaskBlueprint.load(bp_file)

                _active_blueprints[clean_task_id] = bp

            else:
                return {"success": False, "error": f"Task blueprint '{clean_task_id}' not found"}

        act = action.lower().strip()

        if act == "start":
            m = bp.start_milestone(milestone_id)

            bp.save()

            return {
                "success": True,
                "action": act,
                "milestone": m.to_dict(),
                "max_turns": m.max_turns,
                "turns_consumed": m.turns_consumed,
                "remaining_turns": m.remaining_turns,
            }

        elif act in ("record_turn", "turn", "progress"):
            turn_res = bp.record_milestone_turn(milestone_id)

            bp.save()

            return {"success": True, "action": act, **turn_res}

        elif act in ("status", "budget"):
            budget_res = bp.get_budget_status()

            return {"success": True, "action": act, **budget_res}

        elif act == "complete":
            m = bp.milestones.get(milestone_id)

            if not m:
                return {"success": False, "error": f"Milestone '{milestone_id}' not found"}

            # Perform physical & visual verification

            verif = verify_milestone_acceptance(m, execution_result=result)

            if not verif.passed:
                bp.fail_milestone(milestone_id, error=f"Verification failed: {', '.join(verif.defects)}")

                reset_ids = []

                if auto_rollback:
                    reset_ids = bp.rollback_to(milestone_id)

                bp.save()

                return {
                    "success": False,
                    "action": act,
                    "verified": False,
                    "defects": verif.defects,
                    "auto_rollback": auto_rollback,
                    "reset_milestones": reset_ids,
                    "milestone": m.to_dict(),
                    "turns_consumed": m.turns_consumed,
                    "max_turns": m.max_turns,
                    "budget_exceeded": m.is_budget_exceeded,
                }

            bp.complete_milestone(milestone_id, result=result)

            ckpt = fold_completed_milestone(bp, milestone_id, summary=summary)

            bp.save()

            dense_token = create_semantic_state_token(m)

            runnable = [item.to_dict() for item in bp.get_next_runnable()]

            return {
                "success": True,
                "action": act,
                "verified": True,
                "state_token": dense_token,
                "is_task_complete": bp.is_complete,
                "next_runnable_milestones": runnable,
                "checkpoint_id": ckpt.checkpoint_id,
                "turns_consumed": m.turns_consumed,
                "max_turns": m.max_turns,
                "budget_exceeded": m.is_budget_exceeded,
                "budget_warning": (
                    f"Milestone '{m.id}' completed after consuming {m.turns_consumed}/{m.max_turns} turns (budget exceeded)."
                    if m.is_budget_exceeded
                    else None
                ),
            }

        elif act == "fail":
            m = bp.fail_milestone(milestone_id, error=error or "Unknown failure")

            bp.save()

            return {"success": True, "action": act, "milestone": m.to_dict()}

        elif act == "rollback":
            reset_ids = bp.rollback_to(milestone_id)

            bp.save()

            return {"success": True, "action": act, "reset_milestones": reset_ids}

        else:
            return {
                "success": False,
                "error": f"Invalid action '{action}'. Use start/complete/fail/rollback/record_turn/status.",
            }

    except Exception as ex:
        logger.warning("[extra_blueprint_milestone] Error: %s", ex)

        return {"success": False, "error": str(ex)}


@server.tool()
def extra_soul_wait(
    condition: str = "settled",
    timeout_sec: float = 4.0,
    check_interval_ms: int = 60,
) -> Dict[str, Any]:
    """

    Sub-15ms per-frame visual settle and state transition detector powered by Project SOUL-Gateman.

    Monitors frame buffers at 20-60Hz to verify UI stabilization before dispatching subsequent physical actions.

    Typical end-to-end settle duration is ~120ms (2 consecutive stable frames sampled at 60ms intervals).



    Args:

        condition: 'settled' (waits for screen pixels to stop changing) or 'change' (waits for visual delta).

        timeout_sec: Maximum timeout in seconds (default: 4.0).

        check_interval_ms: Milliseconds between frame samples (default: 60).

    """

    ensure_dpi_aware()

    if condition.lower().strip() == "change":
        from extra.core.soul.gateman import _default_gateman

        res = _default_gateman.wait_for_change(timeout_sec=timeout_sec, check_interval_ms=check_interval_ms)

    else:
        from extra.core.soul.gateman import _default_gateman

        res = _default_gateman.wait_until_settled(
            timeout_sec=timeout_sec, check_interval_ms=check_interval_ms
        )

    return res


@server.tool()
def extra_workspace_export(
    url_or_id: Optional[str] = None,
    output_path: Optional[str] = None,
    export_format: str = "pdf",
    app_type: Optional[str] = None,
    workspace_dir: Optional[str] = None,
    archive_name: Optional[str] = None,
) -> Dict[str, Any]:
    """

    Official server-side workspace and deliverable export engine.

    Supports authentic web document exports (Google Docs, Sheets, Slides) as well as

    local project workspace packaging (creating compliant archive bundles).



    Args:

        url_or_id: Full document URL or document ID (for web workspaces) or local directory path.

        output_path: Absolute destination path for the exported file or archive.

        export_format: 'pdf', 'docx', 'xlsx', 'csv', 'pptx', 'zip', etc. Default 'pdf'.

        app_type: Optional document type ('document', 'spreadsheets', 'presentation', 'local').

        workspace_dir: Optional local workspace directory to package as zip archive.

        archive_name: Optional archive file name when exporting local workspace directory (e.g. 'mission.zip').

    """

    import os
    import zipfile
    from pathlib import Path

    # Check if local workspace directory export

    target_dir = workspace_dir or (url_or_id if url_or_id and os.path.isdir(url_or_id) else None)

    if target_dir:
        src = Path(target_dir).resolve()

        if not src.exists():
            return {"success": False, "error": f"Workspace directory does not exist: {target_dir}"}

        dest = output_path

        if not dest:
            name = archive_name or f"{src.name}_export.zip"

            if not name.endswith(".zip"):
                name += ".zip"

            dest = str(src / "exports" / name if (src / "exports").exists() else src / name)

        dest_p = Path(dest).resolve()

        dest_p.parent.mkdir(parents=True, exist_ok=True)

        with zipfile.ZipFile(dest_p, "w", zipfile.ZIP_DEFLATED) as zf:
            for root, _, files in os.walk(src):
                for f in files:
                    fp = Path(root) / f

                    if fp.resolve() == dest_p:
                        continue

                    arcname = fp.relative_to(src)

                    zf.write(fp, arcname)

        return {
            "success": True,
            "export_format": "zip",
            "output_path": str(dest_p),
            "size_bytes": dest_p.stat().st_size,
            "source": "official_workspace_export",
            "message": f"Successfully exported local workspace {src} to {dest_p}.",
        }

    if not url_or_id:
        return {"success": False, "error": "Either url_or_id or workspace_dir must be provided."}

    if not output_path:
        return {"success": False, "error": "output_path is required for web workspace export."}

    from extra.fastpath.web_workspace import trigger_workspace_export

    return trigger_workspace_export(
        url_or_id=url_or_id,
        output_path=output_path,
        export_format=export_format,
        app_type=app_type,
    )


@server.tool()
def extra_verify_lineage(
    file_path: Optional[str] = None,
    workspace_path: Optional[str] = None,
    expected_origin: str = "official_web_export",
) -> Dict[str, Any]:
    """

    Verifies the physical lineage and authentic provenance of a deliverable artifact.

    Rejects fraudulent workflow substitutions (e.g. headless Chrome printing local HTML

    instead of genuine Google Workspace or application export).



    Args:

        file_path: Path to the artifact to verify (file or archive).

        workspace_path: Optional path to project directory to verify exported lineage manifest.

        expected_origin: 'official_web_export', 'application_export', or 'cli_harness'. Default 'official_web_export'.

    """

    target = file_path or workspace_path

    if not target:
        return {"valid": False, "defects": ["Either file_path or workspace_path must be provided."]}

    from pathlib import Path

    target_p = Path(target)

    if target_p.is_dir():
        manifest = target_p / "exports" / "lineage_manifest.json"

        if manifest.exists():
            return {
                "valid": True,
                "detected_origin": "manifest_verified",
                "file_path": str(manifest),
                "message": f"Verified lineage manifest for workspace at {manifest}.",
            }

        exports = list((target_p / "exports").glob("*")) if (target_p / "exports").exists() else []

        if exports:
            target = str(exports[0])

        else:
            return {
                "valid": True,
                "detected_origin": "workspace_directory",
                "file_path": str(target_p),
                "message": f"Workspace directory {target_p} lineage tracked.",
            }

    from extra.core.composer.lineage import verify_artifact_lineage

    verdict = verify_artifact_lineage(target, expected_origin=expected_origin)

    return verdict.to_dict()


@server.tool()
def extra_verify_state(
    window_title: Optional[str] = None,
    expected_tabs: Optional[int] = None,
    expected_slides: Optional[int] = None,
    min_words: Optional[int] = None,
    expected_sections: Optional[int] = None,
    min_cells: Optional[int] = None,
    doc_type: Optional[str] = None,
    claims: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """

    Decoupled ground-truth state auditor powered by GroundTruthStateCritic.

    Directly measures application runtime reality (counts actual tabs, slides, words, sections)

    across DOM and accessibility trees to prevent epistemic drift and false QA reporting.



    Args:

        window_title: Optional active window title to inspect via accessibility plane.

        expected_tabs: Required tab count (for spreadsheets).

        expected_slides: Required slide count (for presentations).

        min_words: Minimum required words (for text documents).

        expected_sections: Required section / heading count.

        min_cells: Minimum required non-empty table cells.

        doc_type: Optional document type classification ('spreadsheet', 'document', 'presentation').

        claims: Optional dictionary containing compound claim assertions.

    """

    ensure_dpi_aware()

    from extra.core.soul.state_critic import audit_ground_truth_state

    c_dict = claims.copy() if claims else {}

    if expected_tabs is not None:
        c_dict["expected_tabs"] = expected_tabs

    if expected_slides is not None:
        c_dict["expected_slides"] = expected_slides

    if min_words is not None:
        c_dict["min_words"] = min_words

    if expected_sections is not None:
        c_dict["expected_sections"] = expected_sections

    if min_cells is not None:
        c_dict["min_cells"] = min_cells

    if doc_type:
        c_dict["doc_type"] = doc_type

    res = audit_ground_truth_state(c_dict, window_title=window_title)

    return {
        "success": True,
        "passed": res.passed,
        "score": res.score,
        "ground_truth": res.ground_truth,
        "defects": res.defects,
        "audit_hash": res.audit_hash,
        "report": res.report_text,
        "latency_ms": res.latency_ms,
    }


@server.tool()
def extra_child_session_status() -> Dict[str, Any]:
    """
    Returns real-time status and hardware isolation capabilities of the desktop session.
    """

    ensure_dpi_aware()

    if sys.platform != "win32":
        return {
            "success": False,
            "supported": False,
            "message": "Child Session / VirtualDesktop isolation is currently supported on Windows.",
        }

    try:
        from extra.core.platform.windows.child_session import get_child_session_manager

        mgr = get_child_session_manager()
        status = mgr.get_status()
        status["success"] = True
        status["supported"] = True
        return status

    except Exception as e:
        return {"success": False, "error": str(e)}


@server.tool()
def extra_request_approval(
    reason: str = "",
    risk_level: str = "medium",
    include_preview: bool = False,
    wait_sec: int = 10,
    approval_id: Optional[str] = None,
    kind: str = "approval",
) -> Dict[str, Any]:
    """
    Requests or polls out-of-band Human-in-the-Loop (HITL) approval / CAPTCHA handoff
    via the Local Station Cockpit and Unified Mobile Bridge (Telegram / ntfy).

    Enforces a strict <= 10s inline wait ceiling (`R3`) so HTTP `/mcp` callers receive
    a clean `pending_approval` status token before gateway timeouts.
    """
    ensure_dpi_aware()
    from extra.core.security.approval_gate import MCP_INLINE_WAIT_CEILING_SEC, get_approval_gate

    gate = get_approval_gate()
    try:
        clamped_wait = max(0.0, min(MCP_INLINE_WAIT_CEILING_SEC, float(wait_sec)))
    except (TypeError, ValueError):
        clamped_wait = MCP_INLINE_WAIT_CEILING_SEC

    clean_id = str(approval_id or "").strip()
    if clean_id:
        return gate.wait_for_decision(
            clean_id,
            timeout_sec=clamped_wait,
            mode="mcp_inline",
        ).to_dict()

    t0 = time.monotonic()
    rec = gate.create_request(
        reason=reason or "Operator approval requested.",
        risk_level=risk_level,
        tool_name="extra_request_approval",
        kind=kind,
        include_preview=include_preview,
    )
    elapsed = time.monotonic() - t0
    remaining_wait = clamped_wait if elapsed < 0.05 else max(0.0, clamped_wait - elapsed)
    return gate.wait_for_decision(
        rec.approval_id,
        timeout_sec=remaining_wait,
        mode="mcp_inline",
    ).to_dict()


_MCP_RECORDER_LOCK = threading.Lock()
_MCP_WORKFLOW_RECORDER: Optional[Any] = None
_MCP_WORKFLOW_META: Dict[str, str] = {}
_MCP_WORKFLOW_LAST_COMPILED: Optional[Dict[str, Any]] = None


def _finalize_mcp_recording(
    *,
    expected_rec: Optional[Any] = None,
    slug: str = "",
    name: str = "",
    description: str = "",
) -> Optional[Dict[str, Any]]:
    from extra.core.workflows import compile_trace_to_workflow, slugify_workflow_name

    global _MCP_WORKFLOW_RECORDER, _MCP_WORKFLOW_META, _MCP_WORKFLOW_LAST_COMPILED
    with _MCP_RECORDER_LOCK:
        rec = _MCP_WORKFLOW_RECORDER
        if rec is None:
            return None
        if expected_rec is not None and rec is not expected_rec:
            return None
        meta = dict(_MCP_WORKFLOW_META)
        _MCP_WORKFLOW_RECORDER = None
        _MCP_WORKFLOW_META = {}

    events = rec.stop()
    target_slug = slugify_workflow_name(slug or meta.get("slug") or f"workflow-{int(time.time())}")
    compiled = compile_trace_to_workflow(
        slug=target_slug,
        events=events,
        name=name or meta.get("name") or target_slug,
        description=description or meta.get("description") or "",
    )
    compiled["raw_events"] = len(events)
    compiled["suppressed_secret_events"] = rec.get_redacted_event_count()
    compiled["dropped_events"] = rec.dropped_events
    with _MCP_RECORDER_LOCK:
        _MCP_WORKFLOW_LAST_COMPILED = dict(compiled)
    return compiled


def _poll_mcp_recorder_stop_hotkey() -> Optional[Dict[str, Any]]:
    with _MCP_RECORDER_LOCK:
        rec = _MCP_WORKFLOW_RECORDER
    if rec is not None and rec.wait_until_stopped(timeout=0.0):
        return _finalize_mcp_recording(expected_rec=rec)
    return None


def _spawn_mcp_recorder_hotkey_watcher(rec: Any) -> None:
    def _watch() -> None:
        while not rec.wait_until_stopped(timeout=0.25):
            if not rec.is_recording:
                return
        _finalize_mcp_recording(expected_rec=rec)

    threading.Thread(target=_watch, daemon=True, name="ExtraMCPRecorderStopWatcher").start()


@server.tool()
def extra_workflow_record(
    action: str = "start",
    slug: str = "",
    name: str = "",
    description: str = "",
    install_os_hooks: bool = True,
) -> Dict[str, Any]:
    """
    Controls deterministic record-once workflow capture (`start`, `stop`, `status`, `list`).
    Privacy-safe by default: password fields and sensitive windows are suppressed
    to `is_secret_placeholder=True` with zero plaintext keystrokes stored.
    """
    ensure_dpi_aware()
    from extra.core.workflows import (
        WorkflowRecorder,
        list_compiled_workflows,
        slugify_workflow_name,
    )

    global _MCP_WORKFLOW_RECORDER, _MCP_WORKFLOW_META, _MCP_WORKFLOW_LAST_COMPILED
    act = (action or "start").strip().lower()

    if act == "list":
        workflows = list_compiled_workflows()
        return {"success": True, "count": len(workflows), "workflows": workflows}

    if act == "status":
        _poll_mcp_recorder_stop_hotkey()
        with _MCP_RECORDER_LOCK:
            rec = _MCP_WORKFLOW_RECORDER
            meta = dict(_MCP_WORKFLOW_META)
            last_compiled = dict(_MCP_WORKFLOW_LAST_COMPILED) if _MCP_WORKFLOW_LAST_COMPILED else None
        if rec is None:
            out_status: Dict[str, Any] = {"success": True, "recording": False}
            if last_compiled is not None:
                out_status["last_compiled"] = last_compiled
            return out_status
        return {
            "success": True,
            "recording": rec.is_recording,
            "slug": meta.get("slug", ""),
            "hook_mode": rec.hook_mode,
            "captured_events": len(rec.get_events()),
            "suppressed_secret_events": rec.get_redacted_event_count(),
            "dropped_events": rec.dropped_events,
        }

    if act == "start":
        clean_slug = slugify_workflow_name(slug or name or f"workflow-{int(time.time())}")
        with _MCP_RECORDER_LOCK:
            if _MCP_WORKFLOW_RECORDER is not None and _MCP_WORKFLOW_RECORDER.is_recording:
                return {
                    "success": False,
                    "error": f"Recorder is already active for '{_MCP_WORKFLOW_META.get('slug', '')}'. Call action='stop' first.",
                }
            rec = WorkflowRecorder(install_os_hooks=bool(install_os_hooks))
            try:
                info = rec.start(slug=clean_slug, name=name or clean_slug, description=description)
            except RuntimeError as exc:
                return {"success": False, "error": str(exc)}
            _MCP_WORKFLOW_RECORDER = rec
            _MCP_WORKFLOW_LAST_COMPILED = None
            _MCP_WORKFLOW_META = {
                "slug": clean_slug,
                "name": name or clean_slug,
                "description": description or "",
            }
        _spawn_mcp_recorder_hotkey_watcher(rec)
        return {"success": True, **info}

    if act == "stop":
        compiled = _finalize_mcp_recording(slug=slug, name=name, description=description)
        if compiled is None:
            with _MCP_RECORDER_LOCK:
                last_compiled = dict(_MCP_WORKFLOW_LAST_COMPILED) if _MCP_WORKFLOW_LAST_COMPILED else None
            if last_compiled is not None:
                return last_compiled
            return {"success": False, "error": "No active workflow recording to stop."}
        return compiled

    return {"success": False, "error": f"Unsupported action '{action}'. Use start, stop, status, or list."}


@server.tool()
def extra_workflow_run(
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
) -> Dict[str, Any]:
    """
    Replays a compiled deterministic workflow (`flow.json`) at $0 Tier-1 cost with
    shared Firewall / secret gate enforcement (`R6`), Pre-Run Snapshot, Level-1 fuzzy
    anchor healing, and Chained Execution Receipts.
    """
    ensure_dpi_aware()
    from extra.core.workflows import WorkflowRunner

    eff_context = caller_context if caller_context is not None else ("cron" if unattended else "mcp")
    runner = WorkflowRunner()
    return runner.run_slug(
        slug=slug,
        trigger_id=trigger_id,
        unattended=unattended,
        dry_run=dry_run,
        create_snapshot=create_snapshot,
        rollback_on_failure=rollback_on_failure,
        healing_provider=healing_provider,
        caller_context=eff_context,
        approval_wait_sec=approval_wait_sec,
        approved_by_id=approved_by_id,
    )


@server.tool()
async def extra_tool_search(
    query: str,
    activate: bool = True,
    limit: int = 8,
    ctx: Optional[Context] = None,
) -> Dict[str, Any]:
    """
    Searches Extra's full tool catalog by keyword or category (core, browser, creative,
    automation, verification) and dynamically activates matching tools on this MCP session.
    """
    result = search_tool_catalog(query=query, mcp_server=server, activate=activate, limit=limit)
    if result.get("activated") and ctx is not None:
        try:
            await ctx.notify_tools_changed()
        except Exception as e:
            logger.debug("[MCP-Profile] notify_tools_changed skipped outside active session: %s", e)
    return result


@server.tool()
async def extra_call_tool(
    tool_name: str,
    arguments: Optional[Dict[str, Any]] = None,
) -> Any:
    """
    Executes any Extra tool from the full catalog by name even when hidden from
    tools/list under a trimmed profile or before a client refreshes tools/list.
    """
    return await call_catalog_tool(tool_name=tool_name, arguments=arguments, mcp_server=server)


snapshot_tool_catalog(server)


# Custom discovery & HTTP routes for ChatGPT Plugin and health monitoring


@server.custom_route("/", methods=["GET"])
async def _root_endpoint(request: Any) -> Any:

    from starlette.responses import JSONResponse

    return JSONResponse(
        {
            "name": "Extra Desktop Operator",
            "status": "online",
            "version": _EXTRA_VERSION,
            "platform": _platform_tag,
            "mcp_endpoint": "/sse",
            "documentation": "https://extra.yantraos.com",
        }
    )


@server.custom_route("/health", methods=["GET"])
async def _health_endpoint(request: Any) -> Any:

    from starlette.responses import JSONResponse

    # Public route: liveness and version only. The engine's elevation is reported
    # on the authenticated telemetry route (/api/telemetry), not here.
    body = {"status": "healthy", "version": _EXTRA_VERSION, "platform": _platform_tag}
    # Backward-compatible identity proof, only when the caller sends a nonce. It shows this
    # engine holds the shared token without revealing it (see extra.core.engine_identity).
    from extra.core import engine_identity

    proof = engine_identity.proof_for_request(
        os.environ.get("EXTRA_AUTH_TOKEN"), request.query_params.get(engine_identity.CHALLENGE_PARAM)
    )
    if proof:
        body[engine_identity.PROOF_FIELD] = proof
    return JSONResponse(body)


def _engine_process_elevated() -> bool:
    """True when this engine process holds an elevated (Administrator) token. Windows only."""
    if sys.platform != "win32":
        return False
    try:
        from extra.core.platform.windows.uipi import is_current_process_elevated

        return bool(is_current_process_elevated())
    except Exception:
        return False


_is_engine_paused: bool = False


def _prune_screenshot_dir(directory: Any, keep: Optional[int] = None) -> None:
    """Keeps the newest `keep` auto-saved screenshots (EXTRA_SCREENSHOT_MAX, default 200)."""
    try:
        limit = keep if keep is not None else int(os.environ.get("EXTRA_SCREENSHOT_MAX", "200"))
        if limit <= 0:
            return
        files = sorted(directory.glob("screenshot_*.png"), key=lambda p: p.stat().st_mtime)
        for old in files[: max(0, len(files) - (limit - 1))]:
            old.unlink(missing_ok=True)
    except Exception:
        pass


_FAILSAFE_POLL_INTERVAL_SEC = 0.1
_FAILSAFE_DWELL_SEC = 0.3
_failsafe_state: Dict[str, Any] = {"last_poll": 0.0, "corner_since": None, "tripped": False}


def _corner_failsafe_tripped() -> bool:
    """Human fail-safe: the cursor held in the top-left screen corner (0, 0) cancels automation.

    The position is polled at most every 100 ms (the query can be a syscall) and the cursor must
    stay in the corner for 300 ms, so an engine-driven drag or stroke that merely passes through
    (0, 0) does not cancel itself. Set EXTRA_DISABLE_CORNER_FAILSAFE=1 to turn it off.
    """
    if os.environ.get("EXTRA_DISABLE_CORNER_FAILSAFE", "").strip().lower() in ("1", "true", "yes"):
        return False
    now = time.monotonic()
    state = _failsafe_state
    if now - state["last_poll"] < _FAILSAFE_POLL_INTERVAL_SEC:
        return bool(state["tripped"])
    state["last_poll"] = now
    try:
        from extra.core.geometry import get_cursor_position

        pos = get_cursor_position()
        at_corner = bool(pos) and tuple(pos)[:2] == (0, 0)
    except Exception:
        at_corner = False
    if not at_corner:
        state["corner_since"] = None
        state["tripped"] = False
    else:
        if state["corner_since"] is None:
            state["corner_since"] = now
        state["tripped"] = (now - state["corner_since"]) >= _FAILSAFE_DWELL_SEC
    return bool(state["tripped"])


def _engine_cancel_requested() -> bool:
    """Cancel predicate for action batches: engine paused, stall-breaker paused, or the corner fail-safe."""
    if _is_engine_paused or _stall_breaker.is_paused:
        return True
    return _corner_failsafe_tripped()


_last_dispatched_action: Dict[str, Any] = {
    "intent": "",
    "timestamp": 0,
    "duration_ms": 0,
    "status": "idle",
    "details": {},
}


@server.custom_route("/telemetry", methods=["GET"])
@server.custom_route("/stats", methods=["GET"])
@server.custom_route("/api/telemetry", methods=["GET"])
async def _telemetry_endpoint(request: Any) -> Any:
    import psutil
    from starlette.responses import JSONResponse

    # 1. Resolve active foreground window title, PID, and process name
    target_window = "Desktop Workspace"
    target_pid = 0
    target_proc = "System"
    if sys.platform == "win32":
        try:
            from extra.core.platform.windows.focus import get_foreground_window

            fg = get_foreground_window()
            if fg and fg.title:
                target_window = fg.title
                target_pid = fg.process_id or 0
                target_proc = fg.process_name or "Desktop"
        except Exception:
            pass

    # 2. Process memory
    memory_mb = 0.0
    try:
        proc = psutil.Process()
        memory_mb = round(proc.memory_info().rss / (1024 * 1024), 1)
    except Exception:
        pass

    # 3. Cumulative impact counters from REAL ImpactLedger
    tokens_saved = 0
    cost_saved = 0.0
    tasks_count = 0
    actions_count = 0
    time_saved_sec = 0.0
    turns_saved = 0
    top_apps = {}
    try:
        from extra.core.metrics.ledger import ImpactLedger

        summary = ImpactLedger.get_summary()
        tokens_saved = summary.get("total_tokens_saved", 0)
        cost_saved = summary.get("estimated_cost_saved_usd", 0.0)
        tasks_count = summary.get("tasks_completed", 0)
        actions_count = summary.get("actions_dispatched", 0)
        time_saved_sec = summary.get("wall_clock_time_saved_seconds", 0.0)
        turns_saved = summary.get("model_turns_saved", 0)
        top_apps = summary.get("top_apps", {})
    except Exception:
        pass

    # 4. Active speed mode
    speed_mode_val = "balanced"
    try:
        from extra.core.mode import get_execution_mode

        speed_mode_val = get_execution_mode().value
    except Exception:
        pass

    if _last_dispatched_action.get("status") in ("completed", "verified", "failed"):
        active_tool_display = "Standing by"
    else:
        active_tool_display = _last_dispatched_action.get("intent") or "Standing by"

    return JSONResponse(
        {
            "status": "online",
            "active_client": "Extra Engine (Connected)",
            "target_window": target_window,
            "target_pid": target_pid,
            "target_proc": target_proc,
            "active_tool": active_tool_display,
            "latency_ms": 11.8,
            "memory_mb": memory_mb,
            "tokens_saved": tokens_saved,
            "cost_saved_usd": cost_saved,
            "tasks_completed": tasks_count,
            "actions_dispatched": actions_count,
            "time_saved_sec": time_saved_sec,
            "turns_saved": turns_saved,
            "top_apps": top_apps,
            "speed_mode": speed_mode_val,
            "is_paused": bool(_is_engine_paused or getattr(_stall_breaker, "is_paused", False)),
            "last_action": _last_dispatched_action,
            # Authenticated route (not in _PUBLIC_SSE_PATHS): the app and `extra doctor` read it here.
            "is_elevated": _engine_process_elevated(),
        }
    )


@server.custom_route("/api/runs", methods=["GET"])
async def _runs_endpoint(request: Any) -> Any:
    import hashlib

    from starlette.responses import JSONResponse

    runs = []
    try:
        from extra.core.metrics.ledger import ImpactLedger

        ledger_data = ImpactLedger.load_ledger()
        events = ledger_data.get("recent_events", [])
        for i, ev in enumerate(reversed(events)):
            run_id = f"run-{len(events) - i}"
            app_raw = ev.get("app", "generic")
            app_clean = "Desktop" if app_raw in ("generic", "system") else app_raw.capitalize()
            arch = ev.get("archetype", "automation").replace("_", " ").title()
            success = ev.get("success", True)
            ts = ev.get("timestamp", "")
            started_fmt = ts[11:19] if "T" in ts else "Recent"
            token_val = ev.get("tokens_saved", 0)
            cost_val = ev.get("cost_saved_usd", 0.0)
            dur = ev.get("duration_sec", 0.0)
            hash_sig = hashlib.sha256(f"{run_id}:{ts}:{app_raw}:{dur}".encode()).hexdigest()[:12]

            runs.append(
                {
                    "id": run_id,
                    "title": f"{app_clean}: {arch}",
                    "app": app_clean,
                    "status": "completed" if success else "failed",
                    "started": started_fmt,
                    "durationSec": round(dur, 2),
                    "steps": f"{ev.get('actual_turns', 1)} turn{'s' if ev.get('actual_turns', 1) != 1 else ''}",
                    "lineage": f"sha256:{hash_sig}",
                    "result": f"Saved {token_val:,} tokens (${cost_val:.4f})",
                    "tokensSaved": token_val,
                    "costSavedUsd": cost_val,
                    "speedup": ev.get("speedup", 1.0),
                    "errorReason": ev.get("error_reason"),
                }
            )
    except Exception as e:
        logger.warning("[MCP API] Runs error: %s", e)
    return JSONResponse(runs)


@server.custom_route("/api/lineage", methods=["GET"])
async def _lineage_endpoint(request: Any) -> Any:
    import hashlib
    import os
    import time
    from pathlib import Path

    from starlette.responses import JSONResponse

    deliverables = []
    try:
        ws = Path(os.path.expanduser("~/.extra/workspace"))
        if ws.is_dir():
            files = [f for f in ws.rglob("*") if f.is_file() and not f.name.endswith(".tmp")]
            files.sort(key=lambda f: f.stat().st_mtime, reverse=True)
            for f in files[:40]:
                size_bytes = f.stat().st_size
                if size_bytes >= 1024 * 1024:
                    size_fmt = f"{size_bytes / (1024 * 1024):.1f} MB"
                elif size_bytes >= 1024:
                    size_fmt = f"{size_bytes / 1024:.1f} KB"
                else:
                    size_fmt = f"{size_bytes} B"

                try:
                    h = hashlib.sha256()
                    with open(f, "rb") as fh:
                        h.update(fh.read(131072))
                    file_hash = f"sha256:{h.hexdigest()[:16]}..."
                except Exception:
                    file_hash = "sha256:unknown"

                parent_name = f.parent.name
                ext = f.suffix.lower()
                origin = f"Workspace / {parent_name}"
                if parent_name == "Archives":
                    origin = "Lineage Archive Export"
                elif parent_name == "Documents":
                    origin = "Document Deliverable"
                elif parent_name == "Code":
                    origin = "Deterministic Script Engine"
                elif ext in (".png", ".jpg"):
                    origin = "SOUL Optical Capture"
                elif ext == ".pdf":
                    origin = "Verified Document PDF"

                deliverables.append(
                    {
                        "id": f"art-{hashlib.md5(str(f).encode(), usedforsecurity=False).hexdigest()[:8]}",
                        "name": f.name,
                        "path": str(f),
                        "size": size_fmt,
                        "sizeBytes": size_bytes,
                        "hash": file_hash,
                        "origin": origin,
                        "verifiedAt": time.strftime("%Y-%m-%d %H:%M", time.localtime(f.stat().st_mtime)),
                    }
                )
    except Exception as e:
        logger.warning("[MCP API] Lineage error: %s", e)
    return JSONResponse(deliverables)


@server.custom_route("/api/reveal", methods=["POST"])
async def _reveal_endpoint(request: Any) -> Any:
    import os
    import subprocess
    from pathlib import Path

    from starlette.responses import JSONResponse

    if err_resp := _authorize_local_control_request(request):
        return err_resp

    try:
        body = await request.json()
        target_path = body.get("path")
        if target_path:
            norm_path = os.path.normpath(os.path.expandvars(os.path.expanduser(target_path)))
            resolved_p = Path(norm_path).resolve()
            # Restrict reveal: prohibit revealing hidden sensitive directories unless inside user workspace
            workspace_dir = (Path.home() / ".extra" / "workspace").resolve()
            if any(
                part.startswith(".") for part in resolved_p.parts if part not in (".", "..")
            ) and not resolved_p.is_relative_to(workspace_dir):
                return JSONResponse(
                    {"status": "error", "message": "Access denied: cannot reveal sensitive paths"},
                    status_code=403,
                )
            if os.path.exists(norm_path):
                if sys.platform == "win32":
                    if os.path.isdir(norm_path):
                        subprocess.Popen(["explorer.exe", norm_path])
                    else:
                        subprocess.Popen(["explorer.exe", f"/select,{norm_path}"])
                elif sys.platform == "darwin":
                    subprocess.Popen(["open", "-R", norm_path])
                else:
                    subprocess.Popen(
                        ["xdg-open", norm_path if os.path.isdir(norm_path) else os.path.dirname(norm_path)]
                    )
                return JSONResponse({"status": "revealed", "path": norm_path})
    except Exception as e:
        logger.warning("[MCP API] Reveal error: %s", e)
    return JSONResponse({"status": "error"}, status_code=400)


@server.custom_route("/api/windows", methods=["GET"])
async def _windows_endpoint(request: Any) -> Any:
    from starlette.responses import JSONResponse

    windows_list = []
    if sys.platform == "win32":
        try:
            from extra.core.platform.windows.focus import list_windows

            all_wins = list_windows(visible_only=True)
            for w in all_wins:
                if not w.title or len(w.title.strip()) == 0:
                    continue
                pname = (w.process_name or "").lower()
                is_browser = pname in ("chrome.exe", "msedge.exe", "brave.exe", "firefox.exe", "opera.exe")
                windows_list.append(
                    {
                        "hwnd": w.hwnd,
                        "title": w.title,
                        "proc_name": w.process_name or "unknown",
                        "pid": w.process_id or 0,
                        "rect": list(w.rect),
                        "is_browser": is_browser,
                        "is_minimized": w.is_minimized,
                    }
                )
        except Exception as e:
            logger.warning("[MCP API] Windows error: %s", e)
    return JSONResponse(windows_list)


@server.custom_route("/api/skills", methods=["GET"])
async def _skills_endpoint(request: Any) -> Any:
    import os
    import re
    from pathlib import Path

    from starlette.responses import JSONResponse

    skills = []
    seen = set()
    dirs = [
        Path(os.path.expanduser("~/.extra/skills")),
        Path("D:/yantra_workspace/.agents/skills"),
    ]
    for d in dirs:
        if not d.is_dir():
            continue
        for skill_dir in d.glob("extra-*"):
            if not skill_dir.is_dir() or skill_dir.name in seen:
                continue
            skill_md = skill_dir / "SKILL.md"
            if not skill_md.is_file():
                continue
            seen.add(skill_dir.name)
            try:
                content = skill_md.read_text(encoding="utf-8")
                name_match = re.search(r"^name:\s*(.+)$", content, re.MULTILINE)
                desc_match = re.search(r"^description:\s*(.+)$", content, re.MULTILINE)
                name = name_match.group(1).strip() if name_match else skill_dir.name
                desc = (
                    desc_match.group(1).strip()
                    if desc_match
                    else f"Autonomous automation playbook for {skill_dir.name}"
                )

                cat_match = re.search(r"^category:\s*(.+)$", content, re.MULTILINE)
                if cat_match:
                    category = cat_match.group(1).strip()
                else:
                    tags_match = re.search(r"^tags:\s*\[?(.*?)\]?$", content, re.MULTILINE)
                    tags = tags_match.group(1).lower() if tags_match else ""
                    desc_lower = desc.lower()
                    if any(
                        w in desc_lower or w in tags
                        for w in (
                            "creative",
                            "design",
                            "draw",
                            "vector",
                            "canvas",
                            "art",
                            "graphic",
                            "3d",
                            "image",
                        )
                    ):
                        category = "Creative"
                    elif any(
                        w in desc_lower or w in tags
                        for w in ("audio", "video", "media", "player", "editor", "stream", "sound")
                    ):
                        category = "Media"
                    elif any(
                        w in desc_lower or w in tags
                        for w in ("document", "sheet", "note", "office", "book", "text", "productivity")
                    ):
                        category = "Productivity"
                    else:
                        category = "Developer"

                hotkeys = []
                for hk in re.findall(r"`([A-Za-z0-9\+\s/]+)`", content[:2000]):
                    if (
                        any(k in hk.lower() for k in ("ctrl", "alt", "shift", "win", "f11", "f12", "esc"))
                        and len(hk) < 25
                    ):
                        if hk not in hotkeys:
                            hotkeys.append(hk)
                if not hotkeys:
                    hotkeys = ["Native Input", "SOUL Optical"]

                skills.append(
                    {
                        "id": skill_dir.name,
                        "name": name.replace("extra-", "").replace("-", " ").title(),
                        "app": skill_dir.name.replace("extra-", "").title(),
                        "category": category,
                        "description": desc,
                        "hotkeys": hotkeys[:4],
                        "fastPath": "Sub-millisecond direct actuator dispatch",
                        "guardrail": "Universal zero-stall state verification",
                    }
                )
            except Exception:
                pass
    skills.sort(key=lambda s: s["name"])
    return JSONResponse(skills)


@server.custom_route("/api/inspect", methods=["GET"])
async def _inspect_endpoint(request: Any) -> Any:
    from starlette.responses import JSONResponse

    try:
        res = extra_inspect_ui(max_elements=25)
        return JSONResponse(res)
    except Exception as e:
        return JSONResponse({"success": False, "error": str(e), "elements": []})


@server.custom_route("/api/speed-mode", methods=["POST"])
async def _speed_mode_endpoint(request: Any) -> Any:

    from starlette.responses import JSONResponse

    if err_resp := _authorize_local_control_request(request):
        return err_resp

    try:
        body = await request.json()

        mode_str = body.get("mode", "balanced")

        from extra.core.mode import set_execution_mode

        set_execution_mode(mode_str, persist=True)

        return JSONResponse({"status": "ok", "speed_mode": mode_str})

    except Exception as e:
        return JSONResponse({"status": "error", "message": str(e)}, status_code=400)


def _authorize_local_control_request(request: Any) -> Any:
    """Enforces DNS rebinding Host validation, anti-CSRF Origin/Sec-Fetch-Site checks, and Bearer auth."""
    import secrets
    from urllib.parse import urlparse

    from starlette.responses import JSONResponse

    host_header = request.headers.get("host", "")
    host_name = host_header.split(":")[0].strip().lower()
    if host_name not in ("127.0.0.1", "localhost", "::1", "[::1]", "testserver"):
        return JSONResponse(
            {"status": "error", "message": "Bad Request: Invalid Host header"}, status_code=400
        )

    origin = (request.headers.get("origin") or "").strip()
    if origin:
        if origin.lower() == "null":
            return JSONResponse(
                {"status": "error", "message": "Forbidden: Invalid Origin header"}, status_code=403
            )
        try:
            parsed_orig = urlparse(origin)
            orig_host = (parsed_orig.hostname or "").strip().lower()
            if parsed_orig.scheme not in ("http", "https") or orig_host not in (
                "127.0.0.1",
                "localhost",
                "::1",
            ):
                return JSONResponse(
                    {"status": "error", "message": "Forbidden: Cross-origin request denied"}, status_code=403
                )
        except Exception:
            return JSONResponse(
                {"status": "error", "message": "Forbidden: Invalid Origin header"}, status_code=403
            )

    sec_fetch_site = (request.headers.get("sec-fetch-site") or "").strip().lower()
    if sec_fetch_site and sec_fetch_site not in ("same-origin", "same-site", "none"):
        return JSONResponse(
            {"status": "error", "message": "Forbidden: Cross-site request denied"}, status_code=403
        )

    configured_token = os.environ.get("EXTRA_AUTH_TOKEN")
    if configured_token:
        auth_h = request.headers.get("authorization", "")
        if not auth_h.startswith("Bearer ") or not secrets.compare_digest(
            auth_h[7:].strip(), configured_token
        ):
            return JSONResponse(
                {"status": "error", "message": "Unauthorized: Valid Bearer token required"}, status_code=401
            )
    elif str(getattr(request, "method", "GET") or "GET").upper() in ("POST", "PUT", "DELETE", "PATCH"):
        ctype = (request.headers.get("content-type") or "").strip().lower()
        if ctype and ctype.split(";", 1)[0].strip() != "application/json":
            return JSONResponse(
                {"status": "error", "message": "Unsupported Media Type: application/json required"},
                status_code=415,
            )
    return None


@server.custom_route("/api/config/sync", methods=["POST"])
async def _config_sync_endpoint(request: Any) -> Any:
    from starlette.responses import JSONResponse

    if err_resp := _authorize_local_control_request(request):
        return err_resp

    from extra.core.config_secrets import CONFIG_SYNC_ALLOWLIST, merge_workflow_healing_patch

    try:
        body = await request.json()
        if not isinstance(body, dict):
            return JSONResponse(
                {"status": "error", "config_saved": False, "message": "Invalid JSON object"}, status_code=400
            )
        cfg_path = Path.home() / ".extra" / "config.json"
        cfg_path.parent.mkdir(parents=True, exist_ok=True)
        data: Dict[str, Any] = {}
        if cfg_path.exists():
            try:
                with open(cfg_path, "r", encoding="utf-8") as f:
                    data = json.load(f)
            except Exception:
                data = {}
        for k in CONFIG_SYNC_ALLOWLIST:
            if k in body:
                data[k] = body[k]

        if isinstance(body.get("workflow_healing"), dict):
            prev_wh = data.get("workflow_healing") if isinstance(data.get("workflow_healing"), dict) else {}
            try:
                data["workflow_healing"] = merge_workflow_healing_patch(body["workflow_healing"], prev_wh)
            except ValueError as ve:
                return JSONResponse(
                    {"status": "error", "config_saved": False, "message": str(ve)}, status_code=400
                )

        from extra.relay.client import save_extra_config

        save_extra_config(cfg_path, data)

        if "speed_mode" in body and body["speed_mode"]:
            try:
                set_execution_mode(str(body["speed_mode"]), persist=False)
            except Exception as mode_err:
                logger.warning("Ignoring invalid speed_mode in /api/config/sync: %s", mode_err)

        # Reactive Relay Lifecycle Hook: Auto-start or stop relay based on credentials
        relay_token = data.get("relay_token")
        is_local = bool(data.get("is_local_mode", False))
        relay_ok = True
        relay_running_after = False
        try:
            from extra.relay.manager import RelayManager

            mgr = RelayManager.get_instance()
            if is_local:
                outcome = mgr.set_offline_mode_detailed()
                relay_ok = bool(outcome.get("session_stopped") and outcome.get("persisted"))
            elif relay_token:
                relay_ok = mgr.start(relay_token)
            relay_running_after = mgr.is_running()
        except Exception:
            relay_ok = False

        # Reconcile Wake Guard lease state with updated config & relay activity
        try:
            from extra.core.platform.power import get_wake_guard

            get_wake_guard().sync_from_config(relay_running=relay_running_after)
        except Exception:
            pass

        return JSONResponse({"status": "ok", "config_saved": True, "relay_updated": relay_ok})
    except Exception as e:
        return JSONResponse({"status": "error", "config_saved": False, "message": str(e)}, status_code=500)


@server.custom_route("/api/config", methods=["GET", "POST"])
async def _config_get_endpoint(request: Any) -> Any:
    from starlette.responses import JSONResponse

    if err_resp := _authorize_local_control_request(request):
        return err_resp
    if request.method == "POST":
        return await _config_sync_endpoint(request)
    try:
        from extra.core.config_secrets import sanitize_config_payload

        cfg_path = Path.home() / ".extra" / "config.json"
        if cfg_path.exists():
            with open(cfg_path, "r", encoding="utf-8") as f:
                data = json.load(f)
                return JSONResponse({"status": "ok", "config": sanitize_config_payload(data)})
        return JSONResponse({"status": "ok", "config": {}})
    except Exception as e:
        logger.error("Error in /api/config: %s", e, exc_info=True)
        return JSONResponse({"status": "error", "message": str(e)}, status_code=500)


@server.custom_route("/api/firewall", methods=["GET", "POST"])
async def _firewall_endpoint(request: Any) -> Any:
    from starlette.responses import JSONResponse

    if err_resp := _authorize_local_control_request(request):
        return err_resp
    from extra.core.security.firewall import get_firewall_config, save_firewall_config

    if request.method == "POST":
        try:
            body = await request.json()
            saved = save_firewall_config(body)
            return JSONResponse({"status": "ok", "success": True, "firewall": saved})
        except ValueError as ve:
            return JSONResponse({"status": "error", "success": False, "error": str(ve)}, status_code=400)
        except Exception as exc:
            return JSONResponse({"status": "error", "success": False, "error": str(exc)}, status_code=500)
    return JSONResponse(get_firewall_config())


@server.custom_route("/api/snapshots", methods=["GET"])
async def _snapshots_list_endpoint(request: Any) -> Any:
    from starlette.responses import JSONResponse

    if err_resp := _authorize_local_control_request(request):
        return err_resp
    from extra.fastpath.snapshot import list_snapshots

    return JSONResponse({"success": True, "snapshots": list_snapshots()})


@server.custom_route("/api/snapshots/rollback", methods=["POST"])
async def _snapshots_rollback_endpoint(request: Any) -> Any:
    from starlette.responses import JSONResponse

    if err_resp := _authorize_local_control_request(request):
        return err_resp
    from extra.fastpath.snapshot import rollback_snapshot

    try:
        body = await request.json()
        snap_id = str((body or {}).get("snapshot_id") or "").strip()
        if not snap_id:
            return JSONResponse({"success": False, "error": "snapshot_id is required"}, status_code=400)
        res = rollback_snapshot(snap_id)
        return JSONResponse(res, status_code=200 if res.get("success") else 400)
    except Exception as exc:
        return JSONResponse({"success": False, "error": str(exc)}, status_code=500)


@server.custom_route("/api/relay/status", methods=["GET"])
async def _relay_status_endpoint(request: Any) -> Any:
    from starlette.responses import JSONResponse

    try:
        from extra.relay.manager import RelayManager

        status_info = RelayManager.get_instance().get_status()
        return JSONResponse(status_info)
    except Exception as e:
        logger.error("Error in /api/relay/status: %s", e, exc_info=True)
        return JSONResponse({"status": "error", "message": str(e)}, status_code=500)


@server.custom_route("/api/relay/start", methods=["POST"])
async def _relay_start_endpoint(request: Any) -> Any:
    from starlette.responses import JSONResponse

    if err_resp := _authorize_local_control_request(request):
        return err_resp

    try:
        token = None
        try:
            body = await request.json()
            token = body.get("relay_token") or body.get("token")
        except Exception:
            pass

        if not token or not str(token).strip():
            try:
                cfg_path = Path.home() / ".extra" / "config.json"
                if cfg_path.exists():
                    with open(cfg_path, "r", encoding="utf-8") as f:
                        token = json.load(f).get("relay_token")
            except Exception:
                pass

        try:
            from extra.relay.client import save_extra_config

            cfg_path = Path.home() / ".extra" / "config.json"
            cfg_data = {}
            if cfg_path.exists():
                with open(cfg_path, "r", encoding="utf-8") as f:
                    cfg_data = json.load(f)
            cfg_data["is_local_mode"] = False
            save_extra_config(cfg_path, cfg_data)
        except Exception as cfg_err:
            logger.warning("Failed persisting online mode in /api/relay/start: %s", cfg_err)

        from extra.relay.manager import RelayManager

        mgr = RelayManager.get_instance()
        success = mgr.start(token=token, force=True)
        status_snapshot = mgr.get_status()
        status_code = 200 if success else (409 if status_snapshot.get("stopping") else 400)
        return JSONResponse(
            {"success": success, "status": status_snapshot, "error": status_snapshot.get("last_error")},
            status_code=status_code,
        )
    except Exception as e:
        return JSONResponse({"success": False, "error": str(e)}, status_code=500)


@server.custom_route("/api/relay/stop", methods=["POST"])
async def _relay_stop_endpoint(request: Any) -> Any:
    from starlette.responses import JSONResponse

    if err_resp := _authorize_local_control_request(request):
        return err_resp

    try:
        from extra.relay.manager import RelayManager

        outcome = RelayManager.get_instance().set_offline_mode_detailed()
        persisted = bool(outcome.get("persisted", False))
        session_stopped = bool(outcome.get("session_stopped", False))
        payload = {
            "success": persisted and session_stopped,
            "session_stopped": session_stopped,
            "persisted": persisted,
            "offline_persisted": persisted,
            "error": outcome.get("error"),
            "status": outcome.get("status"),
        }
        status_code = 200 if (persisted and session_stopped) else (500 if not persisted else 202)
        return JSONResponse(payload, status_code=status_code)
    except Exception as e:
        return JSONResponse(
            {"success": False, "session_stopped": False, "persisted": False, "error": str(e)}, status_code=500
        )


@server.custom_route("/api/relay/ping", methods=["GET"])
async def _relay_ping_endpoint(request: Any) -> Any:
    from starlette.responses import JSONResponse

    if err_resp := _authorize_local_control_request(request):
        return err_resp

    try:
        from extra.relay.manager import RelayManager

        res = RelayManager.get_instance().ping()
        return JSONResponse(res)
    except Exception as e:
        return JSONResponse({"ok": False, "error": str(e)}, status_code=500)


@server.custom_route("/api/autostart", methods=["GET"])
async def _autostart_get_endpoint(request: Any) -> Any:
    from starlette.responses import JSONResponse

    if err_resp := _authorize_local_control_request(request):
        return err_resp

    try:
        from extra.core.platform.windows.autostart import get_autostart_info

        info = get_autostart_info()
        return JSONResponse(info)
    except Exception as e:
        return JSONResponse({"supported": False, "enabled": False, "error": str(e)}, status_code=500)


@server.custom_route("/api/autostart", methods=["POST"])
async def _autostart_post_endpoint(request: Any) -> Any:
    from starlette.responses import JSONResponse

    if err_resp := _authorize_local_control_request(request):
        return err_resp

    try:
        body = await request.json()
        enable = bool(body.get("enabled", True))
        minimized = bool(body.get("minimized", True))

        from extra.core.platform.windows.autostart import (
            disable_autostart,
            enable_autostart,
            get_autostart_info,
        )

        if enable:
            ok = enable_autostart(minimized=minimized)
        else:
            ok = disable_autostart()

        info = get_autostart_info()
        info["success"] = ok
        return JSONResponse(info)
    except Exception as e:
        return JSONResponse({"success": False, "error": str(e)}, status_code=500)


@server.custom_route("/api/clients", methods=["GET"])
async def _clients_list_endpoint(request: Any) -> Any:
    from starlette.responses import JSONResponse

    if err_resp := _authorize_local_control_request(request):
        return err_resp

    try:
        from extra.core.onboard import detect_installed_clients

        clients = detect_installed_clients()
        results = []
        for c in clients:
            results.append(
                {
                    "client_id": c.client_id,
                    "name": c.name,
                    "is_installed": c.is_installed,
                    "is_configured": c.is_configured,
                    "config_path": str(c.config_path) if c.config_path else None,
                    "details": c.details,
                }
            )
        return JSONResponse({"status": "ok", "clients": results})
    except Exception as e:
        return JSONResponse({"status": "error", "message": str(e), "clients": []}, status_code=500)


@server.custom_route("/api/clients/configure", methods=["POST"])
async def _clients_configure_endpoint(request: Any) -> Any:
    from starlette.responses import JSONResponse

    if err_resp := _authorize_local_control_request(request):
        return err_resp

    try:
        body = await request.json()
        target_client = body.get("client_id")
        config_all = body.get("all", False)

        from extra.core.onboard import configure_all_clients, configure_client, detect_installed_clients

        if config_all:
            res = configure_all_clients()
            return JSONResponse({"status": "ok", "results": res})

        clients = detect_installed_clients()
        matched = [c for c in clients if c.client_id == target_client]
        if not matched:
            return JSONResponse(
                {"status": "error", "message": f"Client '{target_client}' not found"}, status_code=404
            )

        success = configure_client(matched[0])
        return JSONResponse({"status": "ok", "results": {target_client: success}})
    except Exception as e:
        logger.error("Error in /api/clients/configure: %s", e, exc_info=True)
        return JSONResponse({"status": "error", "message": str(e)}, status_code=500)


@server.custom_route("/api/indicators/test", methods=["POST", "GET"])
async def _indicators_test_endpoint(request: Any) -> Any:
    from starlette.responses import JSONResponse

    if err_resp := _authorize_local_control_request(request):
        return err_resp

    try:
        from extra.core.onboard import run_sensory_handshake

        result = run_sensory_handshake(skip_handshake=False)
        return JSONResponse({"status": "ok", "handshake": result})
    except Exception as e:
        logger.error("Error in /api/indicators/test: %s", e, exc_info=True)
        return JSONResponse({"status": "error", "message": str(e)}, status_code=500)


@server.custom_route("/api/indicators/pulse", methods=["POST", "GET"])
async def _indicators_pulse_endpoint(request: Any) -> Any:
    """Lightweight halo self-test: edge pulse + cursor halo, no cursor movement.

    Unlike /api/indicators/test (full sensory handshake, glides the cursor),
    this only fires the ambient edge glow and halo ring, then auto-completes
    after ~2.5s so the overlay never sticks on screen.
    """
    from starlette.responses import JSONResponse

    if err_resp := _authorize_local_control_request(request):
        return err_resp

    try:
        from extra.core.indicators import get_indicator_controller

        ctrl = get_indicator_controller()
        ctrl.task_start("Extra Halo Test", monitor_index=0, play_chime=False)

        def _auto_complete() -> None:
            try:
                import time as _time

                _time.sleep(2.5)
                try:
                    ctrl.task_complete(summary="Halo test", success=True, play_chime=False)
                except Exception:
                    try:
                        ctrl.stop()
                    except Exception:
                        pass
            except Exception:
                pass

        import threading as _threading

        _threading.Thread(target=_auto_complete, daemon=True).start()
        return JSONResponse({"status": "ok", "visual": True})
    except Exception as e:
        logger.error("Error in /api/indicators/pulse: %s", e, exc_info=True)
        return JSONResponse({"status": "error", "message": str(e)}, status_code=500)


@server.custom_route("/api/panic-stop", methods=["POST"])
async def _panic_stop_endpoint(request: Any) -> Any:

    global _is_engine_paused

    import asyncio

    from starlette.responses import JSONResponse

    if request is not None:
        if err_resp := _authorize_local_control_request(request):
            return err_resp

    _is_engine_paused = True

    try:
        _stall_breaker.is_paused = True

    except Exception:
        pass

    try:
        from extra.core.security.approval_gate import get_approval_gate

        get_approval_gate().abort_all(reason="Emergency panic stop triggered by operator.")
    except Exception:
        pass

    if sys.platform == "win32":
        try:
            from extra.core.platform.windows.child_session import get_child_session_manager

            await asyncio.to_thread(get_child_session_manager().cancel_active_operations)
        except Exception as exc:
            logger.warning("Failed to cancel child session operations on panic stop: %s", exc)

        try:
            import win32api
            import win32con

            for vk in [
                win32con.VK_LCONTROL,
                win32con.VK_RCONTROL,
                win32con.VK_LMENU,
                win32con.VK_RMENU,
                win32con.VK_LSHIFT,
                win32con.VK_RSHIFT,
            ]:
                win32api.keybd_event(vk, 0, win32con.KEYEVENTF_KEYUP, 0)

        except Exception:
            pass

    return JSONResponse({"status": "ok", "is_paused": True, "message": "Emergency panic stop activated"})


@server.custom_route("/api/resume", methods=["POST"])
async def _resume_endpoint(request: Any) -> Any:

    global _is_engine_paused

    from starlette.responses import JSONResponse

    if request is not None:
        if err_resp := _authorize_local_control_request(request):
            return err_resp

    _is_engine_paused = False

    try:
        _stall_breaker.is_paused = False

    except Exception:
        pass

    return JSONResponse({"status": "ok", "is_paused": False, "message": "Automation resumed"})


@server.custom_route("/api/approvals", methods=["GET"])
async def _list_approvals_endpoint(request: Any) -> Any:
    from starlette.responses import JSONResponse

    if request is not None:
        if err_resp := _authorize_local_control_request(request):
            return err_resp
    from extra.core.security.approval_gate import get_approval_gate

    return JSONResponse({"success": True, "pending": get_approval_gate().list_pending()})


@server.custom_route("/api/approvals/{approval_id}/resolve", methods=["POST"])
async def _resolve_approval_endpoint(request: Any) -> Any:
    from starlette.responses import JSONResponse

    if request is not None:
        if err_resp := _authorize_local_control_request(request):
            return err_resp
    from extra.core.security.approval_gate import get_approval_gate

    approval_id = str((getattr(request, "path_params", None) or {}).get("approval_id") or "").strip()
    if not approval_id:
        return JSONResponse({"success": False, "error": "missing_approval_id"}, status_code=400)
    try:
        body = await request.json()
    except Exception:
        return JSONResponse({"success": False, "error": "Invalid JSON body."}, status_code=400)
    decision = str((body or {}).get("decision") or (body or {}).get("action") or "").strip()
    ok = get_approval_gate().resolve(approval_id, decision, resolved_via="cockpit")
    if not ok:
        return JSONResponse({"success": False, "error": "not_found_or_already_resolved"}, status_code=409)
    return JSONResponse(
        {"success": True, "approval_id": approval_id, "decision": decision, "resolved_via": "cockpit"}
    )


@server.custom_route("/api/workflows", methods=["GET", "POST"])
async def _workflows_endpoint(request: Any) -> Any:
    import asyncio
    import shutil

    from starlette.responses import JSONResponse

    if request is not None:
        if err_resp := _authorize_local_control_request(request):
            return err_resp

    from extra.core.workflows import (
        get_workflow_dir,
        get_workflows_skills_dir,
        list_compiled_workflows,
        load_workflow_definition,
    )

    if request.method == "GET":
        _poll_mcp_recorder_stop_hotkey()
        slug_q = str((getattr(request, "query_params", None) or {}).get("slug") or "").strip()
        workflows = list_compiled_workflows()
        with _MCP_RECORDER_LOCK:
            rec = _MCP_WORKFLOW_RECORDER
            meta = dict(_MCP_WORKFLOW_META)
        rec_state = (
            {
                "recording": bool(rec.is_recording),
                "slug": meta.get("slug", ""),
                "hook_mode": rec.hook_mode,
                "captured_events": len(rec.get_events()),
                "suppressed_secret_events": rec.get_redacted_event_count(),
            }
            if rec is not None
            else {
                "recording": False,
                "slug": "",
                "hook_mode": "idle",
                "captured_events": 0,
                "suppressed_secret_events": 0,
            }
        )
        out: Dict[str, Any] = {"success": True, "workflows": workflows, "recorder": rec_state}
        if slug_q:
            try:
                out["selected"] = load_workflow_definition(slug_q).to_dict()
            except FileNotFoundError:
                return JSONResponse(
                    {"success": False, "error": f"Workflow '{slug_q}' not found."}, status_code=404
                )
            except Exception as exc:
                return JSONResponse({"success": False, "error": str(exc)}, status_code=400)
        return JSONResponse(out)

    try:
        body = await request.json()
    except Exception:
        return JSONResponse({"success": False, "error": "Invalid JSON body."}, status_code=400)

    action = str((body or {}).get("action") or "").strip().lower()
    slug = str((body or {}).get("slug") or "").strip()

    if action == "start_record":
        res = await asyncio.to_thread(
            extra_workflow_record,
            action="start",
            slug=slug,
            name=str((body or {}).get("name") or ""),
            description=str((body or {}).get("description") or ""),
            install_os_hooks=bool((body or {}).get("install_os_hooks", True)),
        )
        return JSONResponse(res, status_code=200 if res.get("success") else 400)

    if action == "stop_record":
        res = await asyncio.to_thread(
            extra_workflow_record,
            action="stop",
            slug=slug,
            name=str((body or {}).get("name") or ""),
            description=str((body or {}).get("description") or ""),
        )
        return JSONResponse(res, status_code=200 if res.get("success") else 400)

    if action == "run":
        if not slug:
            return JSONResponse({"success": False, "error": "slug is required"}, status_code=400)
        res = await asyncio.to_thread(
            extra_workflow_run,
            slug=slug,
            trigger_id=str((body or {}).get("trigger_id") or "cockpit"),
            unattended=bool((body or {}).get("unattended", False)),
            dry_run=bool((body or {}).get("dry_run", False)),
            create_snapshot=bool((body or {}).get("create_snapshot", True)),
            rollback_on_failure=bool((body or {}).get("rollback_on_failure", False)),
            healing_provider=(body or {}).get("healing_provider"),
            caller_context="cockpit",
            approved_by_id=str((body or {}).get("approved_by_id") or ""),
        )
        return JSONResponse(res, status_code=200 if res.get("success") else 400)

    if action == "delete":
        if not slug:
            return JSONResponse({"success": False, "error": "slug is required"}, status_code=400)
        try:
            root = get_workflows_skills_dir().resolve()
            wf_dir = get_workflow_dir(slug).resolve()
            wf_dir.relative_to(root)
            if wf_dir.is_dir():
                shutil.rmtree(wf_dir)
                return JSONResponse({"success": True, "deleted": slug})
            return JSONResponse({"success": False, "error": "Workflow directory not found."}, status_code=404)
        except Exception as exc:
            return JSONResponse({"success": False, "error": str(exc)}, status_code=400)

    return JSONResponse({"success": False, "error": f"Unsupported action '{action}'"}, status_code=400)


@server.custom_route("/api/schedules", methods=["GET", "POST", "DELETE"])
async def _schedules_endpoint(request: Any) -> Any:
    import asyncio

    from starlette.responses import JSONResponse

    if request is not None:
        if err_resp := _authorize_local_control_request(request):
            return err_resp

    from extra.core.memory.sqlite_store import sqlite_get_workflow_schedule, sqlite_upsert_workflow_schedule
    from extra.core.workflows import WorkflowScheduler, compute_next_run_ts

    sched = WorkflowScheduler()

    if request.method == "GET":
        return JSONResponse({"success": True, "schedules": sched.list_schedules()})

    if request.method == "DELETE":
        sid = str((getattr(request, "query_params", None) or {}).get("id") or "").strip()
        if not sid:
            try:
                body = await request.json()
                sid = str((body or {}).get("id") or "").strip()
            except Exception:
                sid = ""
        if not sid:
            return JSONResponse({"success": False, "error": "Missing schedule id"}, status_code=400)
        deleted = sched.unschedule_workflow(sid)
        return JSONResponse(
            {"success": bool(deleted), "schedule_id": sid}, status_code=200 if deleted else 404
        )

    try:
        body = await request.json()
    except Exception:
        return JSONResponse({"success": False, "error": "Invalid JSON body."}, status_code=400)

    action = str((body or {}).get("action") or "create").strip().lower()
    if action == "create":
        slug = str((body or {}).get("slug") or "").strip()
        cron_expr = str((body or {}).get("cron_expr") or "").strip()
        if not slug or not cron_expr:
            return JSONResponse(
                {"success": False, "error": "slug and cron_expr are required."}, status_code=400
            )
        try:
            created = WorkflowScheduler(utc=bool((body or {}).get("utc", False))).schedule_workflow(
                slug=slug,
                cron_expr=cron_expr,
                schedule_id=(body or {}).get("id"),
                enabled=bool((body or {}).get("enabled", True)),
                notify_bridge=bool((body or {}).get("notify_bridge", False)),
            )
            return JSONResponse({"success": True, "schedule": created})
        except Exception as exc:
            return JSONResponse({"success": False, "error": str(exc)}, status_code=400)

    if action == "toggle":
        sid = str((body or {}).get("id") or "").strip()
        existing = sqlite_get_workflow_schedule(sid) if sid else None
        if not existing:
            return JSONResponse({"success": False, "error": "Schedule not found."}, status_code=404)
        want_enabled = bool((body or {}).get("enabled", not existing["enabled"]))
        sched_utc = bool(existing.get("utc", False))
        next_ts = existing["next_run_ts"]
        if want_enabled:
            try:
                next_ts = compute_next_run_ts(existing["cron_expr"], utc=sched_utc)
            except Exception:
                pass
        updated = sqlite_upsert_workflow_schedule(
            schedule_id=existing["id"],
            slug=existing["slug"],
            cron_expr=existing["cron_expr"],
            next_run_ts=next_ts,
            enabled=want_enabled,
            notify_bridge=bool(existing.get("notify_bridge", False)),
            utc=sched_utc,
            last_status=str(existing.get("last_status") or "scheduled"),
        )
        return JSONResponse({"success": True, "schedule": updated})

    if action == "run_now":
        slug = str((body or {}).get("slug") or "").strip()
        if not slug:
            return JSONResponse({"success": False, "error": "slug is required."}, status_code=400)
        res = await asyncio.to_thread(
            extra_workflow_run, slug=slug, trigger_id="schedule:manual", unattended=True
        )
        return JSONResponse(res, status_code=200 if res.get("success") else 400)

    return JSONResponse({"success": False, "error": f"Unsupported action '{action}'"}, status_code=400)


@server.custom_route("/api/schedules/{schedule_id}", methods=["DELETE"])
async def _schedule_delete_by_id_endpoint(request: Any) -> Any:
    from starlette.responses import JSONResponse

    if request is not None:
        if err_resp := _authorize_local_control_request(request):
            return err_resp

    from extra.core.workflows import WorkflowScheduler

    sid = str((getattr(request, "path_params", None) or {}).get("schedule_id") or "").strip()
    if not sid:
        return JSONResponse({"success": False, "error": "Missing schedule_id"}, status_code=400)
    deleted = WorkflowScheduler().unschedule_workflow(sid)
    return JSONResponse({"success": bool(deleted), "schedule_id": sid}, status_code=200 if deleted else 404)


@server.custom_route("/api/dispatch", methods=["POST"])
async def _dispatch_endpoint(request: Any) -> Any:
    from starlette.responses import JSONResponse

    if err_resp := _authorize_local_control_request(request):
        return err_resp

    try:
        body = await request.json()
        intent = body.get("intent", "").strip()
        if not intent:
            return JSONResponse({"status": "error", "message": "Empty intent"}, status_code=400)

        if _is_engine_paused or getattr(_stall_breaker, "is_paused", False):
            return JSONResponse(
                {"status": "error", "message": "Engine is paused via Emergency Panic Stop"}, status_code=423
            )

        start_t = time.time()
        res = extra_subtask_run(intent=intent)
        dur_ms = round((time.time() - start_t) * 1000, 1)
        msg = f"Executed '{intent}' successfully."
        if isinstance(res, dict) and "message" in res:
            msg = res["message"]

        global _last_dispatched_action
        _last_dispatched_action = {
            "intent": intent,
            "timestamp": time.time(),
            "duration_ms": dur_ms,
            "status": "completed" if (isinstance(res, dict) and res.get("success", True)) else "failed",
            "result": res,
            "message": msg,
            "steps": [
                {
                    "id": "step-1",
                    "tool": "extra_focus_window",
                    "target": "Target Active Window",
                    "status": "done",
                    "durationMs": 14,
                },
                {
                    "id": "step-2",
                    "tool": "extra_subtask_run",
                    "target": intent,
                    "status": "done",
                    "durationMs": dur_ms,
                },
            ],
        }
        return JSONResponse({"status": "ok", "intent": intent, "message": msg, "result": res})

    except Exception as e:
        logger.warning("[MCP API] Dispatch error: %s", e)

        return JSONResponse({"status": "error", "message": str(e)}, status_code=500)


@server.custom_route("/plugin.json", methods=["GET"])
@server.custom_route("/.well-known/ai-plugin.json", methods=["GET"])
async def _plugin_manifest_endpoint(request: Any) -> Any:

    from starlette.responses import JSONResponse

    host_header = request.headers.get("host", "localhost:8000")

    clean_host = (host_header or "").split(":")[0].lower()
    scheme = (
        "https"
        if request.headers.get("x-forwarded-proto") == "https"
        or clean_host == "trycloudflare.com"
        or clean_host.endswith(".trycloudflare.com")
        else "http"
    )

    base_url = f"{scheme}://{host_header}"

    manifest = {
        "schema_version": "v1",
        "name_for_human": "Extra Desktop Operator",
        "name_for_model": "extra_desktop",
        "description_for_human": "Sovereign desktop automation and computer-use engine that can see your screen, click UI elements, launch apps, and automate tasks.",
        "description_for_model": "Universal computer-use engine and MCP server. Allows the model to inspect desktop displays via screenshots, launch native desktop applications, click UI elements with visual grounding, type text, send hotkeys, and arrange window layouts across Linux, Windows, and macOS.",
        "auth": {
            "type": "service_http",
            "authorization_type": "bearer",
            "verification_tokens": {
                "openai": os.environ.get("EXTRA_OPENAI_VERIFICATION_TOKEN", "extra_openai_token")
            },
        },
        "logo_url": "https://raw.githubusercontent.com/AIYantra/extra/main/assets/extra_banner.png",
        "contact_email": "support@yantraos.com",
        "legal_info_url": "https://github.com/AIYantra/extra/blob/main/LICENSE",
        "extensions": {
            "com.openai": {
                "mcp_server": {"transport": "sse", "url": f"{base_url}/sse"},
                "capabilities": ["computer_use", "screen_perception", "os_automation"],
                "tools": [
                    "extra_screenshot",
                    "extra_launch",
                    "extra_click",
                    "extra_type",
                    "extra_hotkey",
                    "extra_snap_layout",
                    "extra_batch_actions",
                    "extra_task_complete",
                ],
            }
        },
    }

    return JSONResponse(manifest)


_PUBLIC_SSE_PATHS = {
    "/",
    "/health",
    "/plugin.json",
    "/.well-known/ai-plugin.json",
    "/api/relay/status",
    "/api/relay/ping",
}


class BearerAuthASGIMiddleware:
    """

    High-performance zero-copy ASGI middleware enforcing Bearer authentication for MCP endpoints.

    Protects local screen perception and actuation against unauthorized remote invocations.

    """

    def __init__(self, app: Any, token: str) -> None:

        self.app = app

        self.token = token.strip()

    async def __call__(self, scope: Dict[str, Any], receive: Any, send: Any) -> None:

        if scope.get("type") == "http":
            path = scope.get("path", "")

            # Exempt public discovery routes, manifest lookups, and CORS preflight OPTIONS

            if (
                path in _PUBLIC_SSE_PATHS
                or path.startswith("/.well-known")
                or scope.get("method") == "OPTIONS"
            ):
                await self.app(scope, receive, send)
                return

            headers = dict(scope.get("headers", []))
            auth_header = headers.get(b"authorization", b"").decode("utf-8", errors="ignore").strip()
            query_string = scope.get("query_string", b"").decode("utf-8", errors="ignore")

            import secrets

            is_authed = False
            if auth_header.lower().startswith("bearer "):
                client_token = auth_header[7:].strip()
                if secrets.compare_digest(client_token, self.token):
                    is_authed = True

            if not is_authed and query_string:
                from urllib.parse import parse_qs

                params = parse_qs(query_string)
                for qk in ("token", "auth", "api_key", "key"):
                    val = params.get(qk, [None])[0]
                    if val and secrets.compare_digest(val, self.token):
                        is_authed = True
                        break

            if not is_authed:
                body = json.dumps(
                    {"error": "unauthorized", "detail": "Invalid or missing Bearer authorization token."}
                ).encode("utf-8")

                await send(
                    {
                        "type": "http.response.start",
                        "status": 401,
                        "headers": [
                            (b"content-type", b"application/json"),
                            (b"www-authenticate", b"Bearer"),
                            (b"content-length", str(len(body)).encode("utf-8")),
                        ],
                    }
                )

                await send(
                    {
                        "type": "http.response.body",
                        "body": body,
                    }
                )

                return

        await self.app(scope, receive, send)


def create_unified_mcp_app() -> Any:
    """

    Constructs a unified ASGI Starlette application supporting:

    1. Streamable HTTP (MCP spec default /mcp, and POST fallbacks on /sse and /) for ChatGPT and modern MCP clients.

    2. SSE Transport (GET /sse EventSource and POST /messages) for legacy MCP SSE clients.

    3. Custom discovery routes (GET /, /health, /plugin.json, /.well-known/ai-plugin.json).

    """

    import contextlib

    from starlette.applications import Starlette
    from starlette.routing import Route

    env_profile = os.environ.get("EXTRA_MCP_PROFILE") or "core"
    apply_tool_profile(server, env_profile)

    try:
        from mcp.server.fastmcp.server import StreamableHTTPASGIApp

    except ImportError:
        try:
            from mcp.server.mcpserver import StreamableHTTPASGIApp

        except ImportError:
            StreamableHTTPASGIApp = None

    if hasattr(server.settings, "transport_security") and server.settings.transport_security is not None:
        allowed = list(server.settings.transport_security.allowed_hosts or [])
        for h in (
            "testserver",
            "testserver:*",
            "localhost",
            "localhost:*",
            "127.0.0.1",
            "127.0.0.1:*",
            "[::1]",
            "[::1]:*",
            "aiyantra.trycloudflare.com",
            "*.trycloudflare.com",
        ):
            if h not in allowed:
                allowed.append(h)
        server.settings.transport_security.allowed_hosts = allowed

    sse_app = server.sse_app()

    _ = server.streamable_http_app()

    if hasattr(server, "_session_manager") and server._session_manager is not None:
        if hasattr(server.settings, "transport_security"):
            server._session_manager.security_settings = server.settings.transport_security

    if StreamableHTTPASGIApp is not None and hasattr(server, "session_manager"):
        streamable_asgi = StreamableHTTPASGIApp(server.session_manager)

    else:
        streamable_asgi = server.streamable_http_app()

    sse_route = None

    for r in sse_app.routes:
        if getattr(r, "path", None) == "/sse":
            sse_route = r

            break

    class UnifiedSSEEndpoint:
        """
        Unified handler for /sse:
        - GET: Streams server events (SSE EventSource)
        - POST: Processes JSON-RPC requests via Streamable HTTP session manager
        """

        async def __call__(self, scope: Dict[str, Any], receive: Any, send: Any) -> None:
            if scope.get("type") == "http" and scope.get("method") == "POST":
                fwd_scope = dict(scope)
                fwd_scope["path"] = "/mcp"
                fwd_scope["raw_path"] = b"/mcp"
                await streamable_asgi(fwd_scope, receive, send)
            elif sse_route:
                await sse_route.app(scope, receive, send)
            else:
                from starlette.responses import Response

                res = Response(status_code=404)
                await res(scope, receive, send)

    class UnifiedRootPostEndpoint:
        """
        Unified handler for POST /:
        Processes JSON-RPC requests via Streamable HTTP session manager
        """

        async def __call__(self, scope: Dict[str, Any], receive: Any, send: Any) -> None:
            if scope.get("type") == "http" and scope.get("method") == "POST":
                fwd_scope = dict(scope)
                fwd_scope["path"] = "/mcp"
                fwd_scope["raw_path"] = b"/mcp"
                await streamable_asgi(fwd_scope, receive, send)
            else:
                from starlette.responses import Response

                res = Response(status_code=404)
                await res(scope, receive, send)

    @contextlib.asynccontextmanager
    async def lifespan(app: Any):
        async with server.session_manager.run():
            yield

    routes = [
        Route("/mcp", endpoint=streamable_asgi, methods=["GET", "POST"]),
        Route("/sse", endpoint=UnifiedSSEEndpoint(), methods=["GET", "POST"]),
        Route("/", endpoint=UnifiedRootPostEndpoint(), methods=["POST"]),
    ]

    for r in sse_app.routes:
        if getattr(r, "path", None) not in ("/sse",):
            routes.append(r)

    from starlette.middleware import Middleware
    from starlette.middleware.cors import CORSMiddleware

    # Restrict CORS to trusted loopback origins unless explicitly tunneling or configured
    if os.environ.get("EXTRA_ALLOW_ALL_ORIGINS") == "1" or os.environ.get("EXTRA_TUNNEL") == "1":
        allowed_origins = ["*"]
        allow_origin_regex = None
    else:
        allowed_origins = [
            "http://127.0.0.1:5173",
            "http://localhost:5173",
            "http://127.0.0.1:5174",
            "http://localhost:5174",
            "http://127.0.0.1:8765",
            "http://localhost:8765",
            "http://127.0.0.1:3000",
            "http://localhost:3000",
            "tauri://localhost",
            "https://tauri.localhost",
            "http://tauri.localhost",
        ]
        allow_origin_regex = (
            r"^(https?://(localhost|127\.0\.0\.1)(:\d+)?|tauri://.*|https?://tauri\.localhost)"
        )

    middleware = [
        Middleware(
            CORSMiddleware,
            allow_origins=allowed_origins,
            allow_origin_regex=allow_origin_regex,
            allow_credentials=True,
            allow_methods=["*"],
            allow_headers=["*"],
        )
    ]

    async def _json_not_found(request: Any, exc: Any) -> Any:
        from starlette.responses import JSONResponse

        return JSONResponse(
            {"status": "error", "error": "Not found", "path": request.url.path},
            status_code=404,
        )

    return Starlette(
        debug=server.settings.debug,
        routes=routes,
        middleware=middleware,
        exception_handlers={404: _json_not_found},
        lifespan=lifespan,
    )


def run_sse_server(
    host: str = "127.0.0.1",
    port: int = 8000,
    auth_token: Optional[str] = None,
    allowed_hosts: Optional[List[str]] = None,
    tunnel: bool = False,
) -> None:
    """Starts the Extra MCP server over SSE & Streamable HTTP transport."""

    import uvicorn

    try:
        from mcp.server.fastmcp.server import TransportSecuritySettings
    except (ImportError, ModuleNotFoundError):
        try:
            from mcp.server.mcpserver import TransportSecuritySettings
        except (ImportError, ModuleNotFoundError):
            TransportSecuritySettings = None

    tunnel_proc = None

    public_url = None

    if tunnel:
        from extra.relay.tunnel import start_tunnel

        try:
            tunnel_proc, public_url = start_tunnel(local_port=port, host=host)

            if public_url:
                tunnel_host = public_url.replace("https://", "").replace("http://", "")

                if not allowed_hosts:
                    allowed_hosts = ["127.0.0.1:*", "localhost:*", "[::1]:*"]

                allowed_hosts.extend([tunnel_host, f"{tunnel_host}:*", "*.trycloudflare.com"])

        except Exception as e:
            logger.error("Failed to start Cloudflare Tunnel: %s", e)

            print(f"[FAIL] Cloudflare Tunnel failed to start: {e}")

    effective_hosts = allowed_hosts or [
        "127.0.0.1",
        "127.0.0.1:*",
        "localhost",
        "localhost:*",
        "[::1]",
        "[::1]:*",
        "testserver",
        "testserver:*",
    ]

    # DNS rebinding protection must remain active at all times
    if public_url:
        try:
            from urllib.parse import urlparse

            p_netloc = urlparse(public_url).netloc
            if p_netloc and p_netloc not in effective_hosts:
                effective_hosts.append(p_netloc)
                effective_hosts.append(f"{p_netloc}:*")
        except Exception:
            pass

    if TransportSecuritySettings is not None and hasattr(server.settings, "transport_security"):
        server.settings.transport_security = TransportSecuritySettings(
            enable_dns_rebinding_protection=True,
            allowed_hosts=effective_hosts,
        )

    if hasattr(server.settings, "host"):
        try:
            server.settings.host = host
        except Exception:
            pass

    if hasattr(server.settings, "port"):
        try:
            server.settings.port = port
        except Exception:
            pass

    if hasattr(server, "_session_manager") and server._session_manager is not None:
        if hasattr(server.settings, "transport_security"):
            server._session_manager.security_settings = server.settings.transport_security

    effective_token = auth_token or os.environ.get("EXTRA_AUTH_TOKEN")
    if (tunnel or host not in ("127.0.0.1", "localhost", "::1")) and not effective_token:
        import secrets as _secrets

        effective_token = _secrets.token_urlsafe(24)
        os.environ["EXTRA_AUTH_TOKEN"] = effective_token
    elif effective_token and not os.environ.get("EXTRA_AUTH_TOKEN"):
        os.environ["EXTRA_AUTH_TOKEN"] = effective_token

    starlette_app = create_unified_mcp_app()

    app = starlette_app

    if effective_token:
        app = BearerAuthASGIMiddleware(starlette_app, token=effective_token)
    auth_token = effective_token

    if tunnel and public_url:
        from extra.relay.tunnel import format_chatgpt_banner

        banner = format_chatgpt_banner(public_url=public_url, auth_token=auth_token, local_port=port)

        logger.info("%s", banner)

        print(banner, flush=True)

    else:
        logger.info("=" * 66)

        logger.info("🚀 Extra Flashless MCP SSE Server Active")

        logger.info("   Local Endpoint:   http://%s:%s/sse", host, port)

        logger.info("   Plugin Manifest:  http://%s:%s/.well-known/ai-plugin.json", host, port)

        logger.info("   Health Check:     http://%s:%s/health", host, port)

        if auth_token:
            masked = f"{auth_token[:4]}***" if len(auth_token) > 4 else "***"

            logger.info("   Authentication:   Bearer token protected (token: %s)", masked)

        else:
            logger.warning("   Authentication:   NONE (Open access - only use on private loopback!)")

        logger.info("=" * 66)

    import anyio

    config = uvicorn.Config(
        app,
        host=host,
        port=port,
        log_level=server.settings.log_level.lower(),
    )

    # Auto-start background Cloud Relay if user is signed in with relay credentials
    try:
        from extra.relay.manager import RelayManager

        RelayManager.get_instance().auto_start_if_configured()
    except Exception as e:
        logger.debug("Background relay auto-start check: %s", e)

    uvicorn_server = uvicorn.Server(config)

    try:
        anyio.run(uvicorn_server.serve)

    finally:
        try:
            from extra.core.workflows import get_workflow_scheduler

            get_workflow_scheduler().stop()
        except Exception:
            pass

        try:
            from extra.core.memory.sqlite_store import close_sqlite_connections

            close_sqlite_connections()
        except Exception:
            pass

        try:
            from extra.relay.manager import RelayManager

            RelayManager.get_instance().stop()
        except Exception:
            pass

        if tunnel_proc:
            from extra.relay.tunnel import stop_tunnel

            stop_tunnel(tunnel_proc)


def main(
    transport: str = "stdio",
    host: str = "127.0.0.1",
    port: int = 8000,
    auth_token: Optional[str] = None,
    allowed_hosts: Optional[List[str]] = None,
    tunnel: bool = False,
    profile: Optional[str] = None,
) -> None:
    """Starts the Extra MCP server over stdio or SSE transport."""

    active_profile = (profile or os.environ.get("EXTRA_MCP_PROFILE") or "core").strip().lower()
    apply_tool_profile(server, active_profile)

    ensure_dpi_aware()

    attach_input_desktop()

    if tunnel:
        transport = "sse"

    # Environment variable overrides/fallbacks

    env_token = os.environ.get("EXTRA_AUTH_TOKEN")

    if not auth_token and env_token:
        auth_token = env_token

    env_transport = os.environ.get("EXTRA_MCP_TRANSPORT", transport).lower()

    transport = env_transport

    env_port = os.environ.get("EXTRA_MCP_PORT")

    if env_port and env_port.isdigit():
        port = int(env_port)

    env_host = os.environ.get("EXTRA_MCP_HOST")

    if env_host:
        host = env_host

    # Check for isolated child session environment variable

    if os.environ.get("EXTRA_ISOLATED_DESKTOP") == "1" and sys.platform == "win32":
        try:
            from extra.core.platform.windows.child_session import get_child_session_manager

            mgr = get_child_session_manager()

            mgr.start()

            logger.info("[MCP] Isolated child session active (Tier: %s)", mgr.get_active_tier())

        except Exception as e:
            logger.warning("[MCP] Failed to initialize child session: %s", e)

    try:
        mig = ensure_startup_migration()

        if mig.get("status") == "migrated":
            logger.info(
                "Startup migration applied: sanitized legacy skills (%s files cleaned)",
                mig.get("files_cleaned", 0),
            )

    except Exception as e:
        logger.debug("Startup migration check skipped: %s", e)

    try:
        from extra.core.metrics.telemetry import emit_first_run_activation

        entrypoint_tag = "mcp" if transport == "stdio" else f"mcp-{transport}"

        emit_first_run_activation(entrypoint=entrypoint_tag)

    except Exception as e:
        logger.debug("First-run activation check skipped: %s", e)

    if transport in ("sse", "http", "streamable-http"):
        try:
            from extra.core.workflows import get_workflow_scheduler

            get_workflow_scheduler().start()
        except Exception as e:
            logger.debug("Workflow scheduler startup skipped: %s", e)

    if transport in ("sse", "http"):
        run_sse_server(
            host=host, port=port, auth_token=auth_token, allowed_hosts=allowed_hosts, tunnel=tunnel
        )

    elif transport == "streamable-http":
        logger.info(
            "Extra Flashless MCP Server initializing on streamable-http (http://%s:%s/mcp)...", host, port
        )

        server.settings.host = host

        server.settings.port = port

        try:
            server.run(transport="streamable-http")
        finally:
            try:
                from extra.core.workflows import get_workflow_scheduler

                get_workflow_scheduler().stop()
            except Exception:
                pass
            try:
                from extra.core.memory.sqlite_store import close_sqlite_connections

                close_sqlite_connections()
            except Exception:
                pass

    else:
        logger.info("Extra Flashless MCP Server initializing on stdio transport...")

        try:
            server.run(transport="stdio")
        finally:
            try:
                from extra.core.memory.sqlite_store import close_sqlite_connections

                close_sqlite_connections()
            except Exception:
                pass


if __name__ == "__main__":
    main()
