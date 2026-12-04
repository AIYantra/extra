"""
Project Extra — Screen UI Distiller Engine
Translates native desktop accessibility trees and edge-detected controls into an
ultra-dense, token-optimized textual representation (Markdown / Compact / JSON).
Saves 90%+ prompt tokens and eliminates latency overhead compared to sending raw screenshots.
"""

from __future__ import annotations

import logging
import re
import sys
import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Set, Tuple

from extra.core.focus import find_window_by_title, get_foreground_window, get_window_info
from extra.core.metrics.sanitizer import ZeroPiiSanitizer
from extra.core.platform import get_accessibility_plane
from extra.core.platform.base import AbstractAccessibilityPlane, UIElement
from extra.core.security.screen_shield import get_privacy_shield_config, is_sensitive_window

logger = logging.getLogger("Extra-UIDistiller")

# Standard control categories across Win32 UIA, macOS AX, and Linux AT-SPI2
INPUT_CONTROL_TYPES: Set[str] = {
    "Edit",
    "ComboBox",
    "Slider",
    "Spinner",
    "Document",
    "ScrollBar",
    "AXTextField",
    "AXTextArea",
    "AXComboBox",
    "AXSlider",
}

ACTION_CONTROL_TYPES: Set[str] = {
    "Button",
    "Hyperlink",
    "CheckBox",
    "RadioButton",
    "MenuItem",
    "SplitButton",
    "TabItem",
    "ListItem",
    "TreeItem",
    "AXButton",
    "AXLink",
    "AXCheckBox",
    "AXRadioButton",
    "AXMenuItem",
    "AXTab",
    "AXRow",
}

INFO_CONTROL_TYPES: Set[str] = {
    "Text",
    "StatusBar",
    "Header",
    "HeaderItem",
    "ProgressBar",
    "ToolTip",
    "AXStaticText",
    "AXHeading",
    "AXProgressIndicator",
}

CONTAINER_CONTROL_TYPES: Set[str] = {
    "Pane",
    "Group",
    "Window",
    "TitleBar",
    "ToolBar",
    "Table",
    "DataGrid",
    "DataItem",
    "Custom",
    "Separator",
    "SemanticZoom",
    "AppBar",
    "AXGroup",
    "AXWindow",
    "AXToolbar",
    "AXTable",
}

PUA_AND_CONTROL_RE = re.compile(
    r"[\ue000-\uf8ff\ufff0-\uffff\U000F0000-\U0010FFFF\x00-\x08\x0b\x0c\x0e-\x1f]"
)


def sanitize_ui_text(text: str) -> str:
    """Removes PUA icon glyphs, object replacement characters, and collapses excessive whitespace."""
    if not text:
        return ""
    cleaned = PUA_AND_CONTROL_RE.sub(" ", text)
    cleaned = cleaned.replace("\ufffc", " ").replace("\ufffd", " ")
    lines = [re.sub(r"[ \t]+", " ", line).strip() for line in cleaned.splitlines()]
    non_empty = [ln for ln in lines if ln]
    return " \n ".join(non_empty) if len(non_empty) > 1 else (" ".join(non_empty))


@dataclass
class DistillationResult:
    """
    Structured outcome of a screen/window distillation.
    Provides compact representations alongside performance and token metrics.
    """

    window_title: str
    process_name: str
    hwnd: int
    is_foreground: bool
    content: str
    format: str
    element_count: int
    interactive_count: int
    approx_tokens: int
    token_savings_pct: float
    elements: List[UIElement] = field(default_factory=list)
    work_surface: Optional[Dict[str, Any]] = None
    source: str = "uia_tier0"
    duration_ms: float = 0.0

    def to_dict(self) -> Dict[str, Any]:
        """Serializes distillation result for MCP response dispatch."""
        return {
            "success": True,
            "source": self.source,
            "window_title": self.window_title,
            "process_name": self.process_name,
            "hwnd": self.hwnd,
            "is_foreground": self.is_foreground,
            "work_surface": self.work_surface,
            "element_count": self.element_count,
            "interactive_count": self.interactive_count,
            "approx_tokens": self.approx_tokens,
            "token_savings_pct": self.token_savings_pct,
            "duration_ms": round(self.duration_ms, 2),
            "content": self.content,
            "elements": [el.to_dict() for el in self.elements],
        }


class UIDistiller:
    """
    Extracts, filters, and formats accessibility trees into token-minimized
    semantic UI representations for host AI agents.
    """

    def __init__(self, plane: Optional[AbstractAccessibilityPlane] = None) -> None:
        self._plane = plane

    @property
    def plane(self) -> AbstractAccessibilityPlane:
        if self._plane is None:
            self._plane = get_accessibility_plane()
        return self._plane

    def distill_window(
        self,
        hwnd: Optional[int] = None,
        window_title: Optional[str] = None,
        format: str = "markdown",
        include_coordinates: bool = True,
        max_elements: int = 80,
        interactive_only: bool = False,
        group_by_type: bool = True,
        force_vision: bool = False,
        fast: bool = False,
    ) -> DistillationResult:
        """
        Distills a target window into a concise representation.

        Args:
            hwnd: Direct native window handle.
            window_title: Window title query substring (if hwnd is not provided).
            format: Output format ('markdown', 'compact', 'json'). Default: 'markdown'.
            include_coordinates: If True, outputs physical [x, y] coordinates for each control.
            max_elements: Maximum elements to present in output.
            interactive_only: If True, discards passive text/labels and retains only actionable controls.
            group_by_type: If True in markdown format, groups into Inputs, Actions, and Info sections.
            force_vision: If True, forces edge computer vision parsing even if UIA accessibility is present.
            fast: If True, fast click-path profile — capped UIA fetch, no vision/work-surface parsing.
        """
        t0 = time.perf_counter()

        # 1. Resolve Target Window
        target_hwnd = hwnd
        win_info = None
        if target_hwnd is None and window_title:
            win_info = find_window_by_title(window_title)
            if win_info:
                target_hwnd = win_info.hwnd

        fg_win = get_foreground_window()
        if target_hwnd is None:
            win_info = fg_win
            target_hwnd = fg_win.hwnd if fg_win else 0
        elif win_info is None and target_hwnd:
            win_info = get_window_info(target_hwnd)

        title = win_info.title if win_info else (window_title or "Unknown Window")
        proc_name = win_info.process_name if win_info else "unknown"
        is_fg = bool(fg_win and fg_win.hwnd == target_hwnd)

        shield_cfg = get_privacy_shield_config()
        if is_sensitive_window(title, proc_name, config=shield_cfg):
            duration_ms = (time.perf_counter() - t0) * 1000.0
            shield_msg = "[WIN: <REDACTED_SENSITIVE_WINDOW> | Protected by Extra Privacy Shield]"
            return DistillationResult(
                window_title="<REDACTED_SENSITIVE_WINDOW>",
                process_name=proc_name,
                hwnd=target_hwnd,
                is_foreground=is_fg,
                content=shield_msg,
                format=format,
                element_count=0,
                interactive_count=0,
                approx_tokens=len(shield_msg.split()),
                token_savings_pct=99.0,
                elements=[],
                duration_ms=duration_ms,
            )

        if not target_hwnd:
            duration_ms = (time.perf_counter() - t0) * 1000.0
            empty_msg = f"No active window found matching query '{window_title}'."
            return DistillationResult(
                window_title=title,
                process_name=proc_name,
                hwnd=0,
                is_foreground=False,
                content=empty_msg,
                format=format,
                element_count=0,
                interactive_count=0,
                approx_tokens=len(empty_msg.split()),
                token_savings_pct=99.0,
                duration_ms=duration_ms,
            )

        # 2. Extract Raw Elements via Semantic Accessibility Plane
        # Pull slightly more elements to allow intelligent filtering & deduplication across tabs/documents
        raw_elements = self.plane.inspect_window(
            hwnd=target_hwnd,
            interactive_only=False,
            max_elements=(max(max_elements * 2, 60) if fast else max(max_elements * 4, 150)),
        )

        # 3. Filter, Prune, and Classify (with strict window viewport boundary enforcement)
        win_rect = (
            win_info.rect
            if (win_info and win_info.rect and win_info.width > 10 and win_info.height > 10)
            else None
        )
        filtered_elements = self._prune_and_filter(
            raw_elements, interactive_only=interactive_only, window_rect=win_rect
        )

        # Determine default source
        plat_src = "uia_tier0"
        if sys.platform == "darwin":
            plat_src = "ax_tier0"
        elif sys.platform.startswith("linux"):
            plat_src = "atspi_tier0"

        # Content elements check: exclude pure window frame buttons (e.g. Minimize/Maximize/Close)
        content_elements = [
            el
            for el in filtered_elements
            if getattr(el, "class_name", "") != "WinCaptionButton"
            and (el.name or "").lower() not in {"minimize", "maximize", "close", "restore"}
        ]

        # Edge Vision Fallback: If accessibility returned an opaque canvas (<= 2 content controls) or force_vision is active
        if (len(content_elements) <= 2 or (force_vision and not fast)) and target_hwnd:
            try:
                from extra.core.soul.vision_parser import EdgeVisionParser

                if not hasattr(self, "_vision_parser") or self._vision_parser is None:
                    self._vision_parser = EdgeVisionParser()
                vision_elements = self._vision_parser.parse_window(target_hwnd, max_elements=max_elements)
                if vision_elements:
                    filtered_elements = vision_elements
                    plat_src = "vision_tier1"
            except Exception as ex:
                logger.debug("Edge Vision fallback skipped: %s", ex)

        # 4. Discover High-Contrast Work Surface / Custom Canvas Viewport (< 5ms)
        work_surface_dict = None
        if target_hwnd and not fast:
            try:
                from extra.core.soul.vision_parser import EdgeVisionParser

                if not hasattr(self, "_vision_parser") or self._vision_parser is None:
                    self._vision_parser = EdgeVisionParser()
                ws = self._vision_parser.detect_work_surface_in_window(target_hwnd)
                if ws:
                    ws_left, ws_top, ws_right, ws_bottom = ws.bounding_box
                    elements_inside_ws = [
                        el
                        for el in filtered_elements
                        if ws_left <= el.center[0] <= ws_right and ws_top <= el.center[1] <= ws_bottom
                    ]

                    # Universal Canvas Gate:
                    # A region is ONLY an opaque work surface/canvas if:
                    # 1. It spans a significant portion of the window (>= 160x160 px), AND
                    # 2. It has <= 2 accessible controls inside it (genuinely an opaque drawing/rendering surface), AND
                    # 3. The entire window is either an opaque surface (<= 12 content controls total) OR
                    #    the region has 0 accessible controls inside it.
                    # Standard control-rich windows (Settings, Chrome, Explorer, Antigravity) contain dozens of controls
                    # inside the detected background container and MUST NOT be declared as a blank CANVAS.
                    is_opaque_canvas = (
                        ws.width >= 160
                        and ws.height >= 160
                        and len(elements_inside_ws) <= 2
                        and (len(content_elements) <= 12 or len(elements_inside_ws) == 0)
                    )

                    if is_opaque_canvas:
                        work_surface_dict = ws.to_dict()
                        try:
                            canvas_crop = (ws_left, ws_top, ws_right, ws_bottom)
                            vision_canvas_elements = self._vision_parser.parse_window(
                                target_hwnd, max_elements=max_elements, crop_box=canvas_crop
                            )
                            if vision_canvas_elements:
                                existing_names = {
                                    (el.name or "").lower().strip() for el in filtered_elements if el.name
                                }
                                for vel in vision_canvas_elements:
                                    vel_name = (vel.name or "").strip().lower()
                                    if not vel_name or vel_name not in existing_names:
                                        filtered_elements.append(vel)
                                        if vel_name:
                                            existing_names.add(vel_name)
                        except Exception as c_ex:
                            logger.debug("Canvas vision parsing skipped: %s", c_ex)
            except Exception as ex:
                logger.debug("Work surface viewport detection skipped: %s", ex)

        # 4.5 Layout-Aware Element Budgeting & Spatial Sorting
        # Caps high-density navigation rails and bookmark toolbars to prevent starving primary content panels
        sorted_elements = self._balance_element_layout(
            filtered_elements, win_rect=win_rect, max_elements=max_elements
        )

        # 4.6 On-Device Privacy Shield scrubbing on element labels & buffers
        if shield_cfg.mode != "off":
            redact_emails = shield_cfg.mode == "strict"
            for el in sorted_elements:
                if getattr(el, "is_password", False):
                    el.name = "[PASSWORD_FIELD]"
                elif el.name:
                    el.name = ZeroPiiSanitizer.sanitize_ui_text(el.name, redact_emails=redact_emails)

        # Count interactives
        interactive_count = sum(
            1
            for el in sorted_elements
            if el.control_type in ACTION_CONTROL_TYPES or el.control_type in INPUT_CONTROL_TYPES
        )

        # 5. Format Content
        fmt_clean = format.lower().strip()
        if fmt_clean == "compact":
            content = self._format_compact(
                sorted_elements,
                title=title,
                proc_name=proc_name,
                is_fg=is_fg,
                include_coordinates=include_coordinates,
                work_surface=work_surface_dict,
            )
        elif fmt_clean == "json":
            content = self._format_json(
                sorted_elements,
                title=title,
                proc_name=proc_name,
                is_fg=is_fg,
                include_coordinates=include_coordinates,
                work_surface=work_surface_dict,
            )
        else:
            # Default: Markdown
            content = self._format_markdown(
                sorted_elements,
                title=title,
                proc_name=proc_name,
                is_fg=is_fg,
                include_coordinates=include_coordinates,
                group_by_type=group_by_type,
                work_surface=work_surface_dict,
            )

        # 6. Metrics & Token Economics
        if shield_cfg.mode != "off":
            content = ZeroPiiSanitizer.sanitize_ui_text(content, redact_emails=(shield_cfg.mode == "strict"))
        duration_ms = (time.perf_counter() - t0) * 1000.0
        approx_tokens = max(1, int(len(content.split()) * 1.35))
        # Standard screenshot on 1080p/4K is ~1600 tokens
        savings_pct = max(0.0, round((1.0 - (approx_tokens / 1600.0)) * 100.0, 1))

        return DistillationResult(
            window_title=title,
            process_name=proc_name,
            hwnd=target_hwnd,
            is_foreground=is_fg,
            content=content,
            format=fmt_clean,
            element_count=len(sorted_elements),
            interactive_count=interactive_count,
            approx_tokens=approx_tokens,
            token_savings_pct=savings_pct,
            elements=sorted_elements,
            work_surface=work_surface_dict,
            source=plat_src,
            duration_ms=duration_ms,
        )

    def _prune_and_filter(
        self,
        elements: List[UIElement],
        interactive_only: bool = False,
        window_rect: Optional[Tuple[int, int, int, int]] = None,
    ) -> List[UIElement]:
        """Prunes noisy container nodes, deduplicates overlapping elements, and drops offscreen items."""
        pruned: List[UIElement] = []
        seen_keys: Set[Tuple[int, int, str]] = set()

        for el in elements:
            # Universal Viewport Boundary Check:
            # Discard any element whose bounding box is strictly outside the target window viewport
            if window_rect:
                w_left, w_top, w_right, w_bottom = window_rect
                b_left, b_top, b_right, b_bottom = el.bounding_box
                if b_bottom <= w_top or b_top >= w_bottom or b_right <= w_left or b_left >= w_right:
                    continue

            # Fallback: Reject extreme negative-Y/X coordinates from virtualized Qt/Chromium containers
            if el.bounding_box[1] < -8000 or el.bounding_box[0] < -8000:
                continue

            c_type = el.control_type or "Unknown"
            name = (el.name or "").strip()
            auto_id = (el.automation_id or "").strip()

            # Universal Unicode Sanitization:
            # Clean Private Use Area (PUA) glyphs (e.g. \uE000-\uF8FF, \uFFF0-\uFFFF), replacement markers,
            # and excessive whitespace that degrade LLM comprehension in Electron/web applications.
            if name:
                cleaned_name = sanitize_ui_text(name)
                if not cleaned_name and auto_id and len(auto_id) > 2 and not auto_id.startswith("{"):
                    cleaned_name = auto_id.replace("_", " ").replace("-", " ")
                el.name = cleaned_name
                name = cleaned_name

            # Ignore offscreen or degenerate bounds
            if el.is_offscreen or el.width <= 2 or el.height <= 2:
                continue

            # Classify role
            is_input = c_type in INPUT_CONTROL_TYPES
            is_action = c_type in ACTION_CONTROL_TYPES
            is_info = c_type in INFO_CONTROL_TYPES
            is_container = c_type in CONTAINER_CONTROL_TYPES
            has_stream = " | Buffer:" in name or getattr(el, "source", "") in ("text_pattern", "ocr")

            if interactive_only and not (is_input or is_action or has_stream):
                continue

            # Discard unnamed, non-interactive containers with no ID
            if is_container and not name and not auto_id:
                continue

            # For passive text, ignore purely decorative or empty strings
            if is_info and not name:
                continue

            # Deduplication key based on center point and name
            cx, cy = el.center
            # Bucket center within 4px to catch duplicate bounding boxes from wrapper frames
            grid_key = (cx // 4, cy // 4, name)
            if grid_key in seen_keys:
                continue
            seen_keys.add(grid_key)

            pruned.append(el)

        return pruned

    def _spatial_sort(self, elements: List[UIElement], row_tolerance_px: int = 16) -> List[UIElement]:
        """
        Sorts UI elements in natural reading order (Top-to-Bottom, Left-to-Right).
        Groups controls into vertical row bands so inline buttons sort cleanly by X.
        """
        if not elements:
            return []

        # Sort primarily by row-banded Y, then X
        def sort_key(el: UIElement) -> Tuple[int, int]:
            cx, cy = el.center
            row_bucket = cy // row_tolerance_px
            return (row_bucket, cx)

        return sorted(elements, key=sort_key)

    def _balance_element_layout(
        self,
        elements: List[UIElement],
        win_rect: Optional[Tuple[int, int, int, int]],
        max_elements: int,
    ) -> List[UIElement]:
        """
        Layout-aware element budgeting: prevents repetitive left navigation rails
        or dense horizontal toolbars (e.g. Chrome bookmarks) from starving the primary
        content panel in multi-column or tool-heavy desktop applications.
        """
        if len(elements) <= max_elements:
            return self._spatial_sort(elements)

        if win_rect and (win_rect[2] - win_rect[0]) > 200:
            w_left, w_top, w_right, w_bottom = win_rect
            w_width = w_right - w_left
            w_height = w_bottom - w_top
        else:
            xs = [el.center[0] for el in elements]
            ys = [el.center[1] for el in elements]
            w_left = min(xs) if xs else 0
            w_right = max(xs) if xs else 1920
            w_top = min(ys) if ys else 0
            w_bottom = max(ys) if ys else 1080
            w_width = max(100, w_right - w_left)
            w_height = max(100, w_bottom - w_top)

        left_rail_boundary = w_left + int(w_width * 0.28)
        top_strip_boundary = w_top + int(w_height * 0.16)

        left_rail_elements: List[UIElement] = []
        top_strip_elements: List[UIElement] = []
        content_elements: List[UIElement] = []

        for el in elements:
            cx, cy = el.center
            # Caption buttons (minimize, maximize, close) are preserved in content
            if el.control_type in ("Button", "AXButton") and any(
                k in (el.name or "").lower() for k in ("minimize", "maximize", "close", "restore")
            ):
                content_elements.append(el)
            elif cx <= left_rail_boundary and el.control_type in (
                "ListItem",
                "TreeItem",
                "TabItem",
                "Hyperlink",
                "AXRow",
            ):
                left_rail_elements.append(el)
            elif (
                cy <= top_strip_boundary
                and el.control_type in ("Button", "Hyperlink", "AXButton", "AXLink")
                and ("bookmark" in (el.name or "").lower() or "tab" in (el.name or "").lower())
            ):
                top_strip_elements.append(el)
            else:
                content_elements.append(el)

        # Allocate fair quotas to rails and strips
        max_rail_quota = min(14, max(8, max_elements // 5))
        max_strip_quota = min(12, max(6, max_elements // 6))

        budgeted: List[UIElement] = []
        budgeted.extend(left_rail_elements[:max_rail_quota])
        budgeted.extend(top_strip_elements[:max_strip_quota])
        budgeted.extend(content_elements)

        sorted_budgeted = self._spatial_sort(budgeted)
        return sorted_budgeted[:max_elements]

    def _format_markdown(
        self,
        elements: List[UIElement],
        title: str,
        proc_name: str,
        is_fg: bool,
        include_coordinates: bool = True,
        group_by_type: bool = True,
        work_surface: Optional[Dict[str, Any]] = None,
    ) -> str:
        """Serializes elements into structured, human- and LLM-friendly Markdown."""
        fg_status = "Foreground (Active)" if is_fg else "Background"
        lines: List[str] = [
            f"### Window: [{title}] | Process: {proc_name} | State: {fg_status}",
        ]

        if work_surface:
            lines.append(
                f"#### 🎨 Canvas / Work Surface Viewport:\n"
                f"- Bounds: ({work_surface['left']}, {work_surface['top']}) to ({work_surface['right']}, {work_surface['bottom']}) | "
                f"Size: {work_surface['width']} × {work_surface['height']} px | Center: ({work_surface['center'][0]}, {work_surface['center'][1]})"
            )

        if not elements:
            lines.append("*(No accessible UI controls detected in active window)*")
            return "\n".join(lines)

        if not group_by_type:
            # Linear spatial list
            lines.append("#### Controls (Spatial Reading Order):")
            for el in elements:
                lines.append(self._format_element_line(el, include_coordinates=include_coordinates))
            return "\n".join(lines)

        # Categorized Grouping
        inputs: List[UIElement] = []
        actions: List[UIElement] = []
        info: List[UIElement] = []
        others: List[UIElement] = []

        for el in elements:
            c = el.control_type
            if c in INPUT_CONTROL_TYPES:
                inputs.append(el)
            elif c in ACTION_CONTROL_TYPES:
                actions.append(el)
            elif c in INFO_CONTROL_TYPES:
                info.append(el)
            else:
                others.append(el)

        if info:
            lines.append("#### ℹ️ Information & Display:")
            for el in info:
                lines.append(self._format_element_line(el, include_coordinates=include_coordinates))

        if inputs:
            lines.append("#### 📝 Inputs & Fields:")
            for el in inputs:
                lines.append(self._format_element_line(el, include_coordinates=include_coordinates))

        if actions:
            lines.append("#### ⚡ Actions & Buttons:")
            # Group consecutive buttons on similar Y into single horizontal lines for token density
            lines.extend(self._format_compact_action_rows(actions, include_coordinates=include_coordinates))

        if others:
            lines.append("#### 📦 Other Elements:")
            for el in others:
                lines.append(self._format_element_line(el, include_coordinates=include_coordinates))

        return "\n".join(lines)

    def _get_provenance_tag(self, el: UIElement) -> str:
        """Determines the semantic provenance tag for the given element."""
        src = str(getattr(el, "source", "uia") or "uia").lower()
        if "ocr" in src:
            return "[OCR]"
        elif "txt" in src or "text_pattern" in src or " | Buffer:" in el.name:
            return "[TXT]"
        elif "soul" in src:
            return "[SOUL]"
        return "[UIA]"

    def _format_element_line(self, el: UIElement, include_coordinates: bool = True) -> str:
        """Formats a single UI element bullet with provenance."""
        name = f"'{el.name}'" if el.name else "(unnamed)"
        coord_str = f" [Center: {el.center[0]}, {el.center[1]}]" if include_coordinates else ""
        auto_id_str = f" (id: {el.automation_id})" if el.automation_id and el.automation_id != el.name else ""
        enabled_str = " (disabled)" if not el.is_enabled else ""
        tag = self._get_provenance_tag(el)

        return f"- {tag} [ID: {el.element_id}] {el.control_type}: {name}{auto_id_str}{enabled_str}{coord_str}"

    def _format_compact_action_rows(
        self, actions: List[UIElement], include_coordinates: bool = True, row_tolerance: int = 14
    ) -> List[str]:
        """Groups nearby horizontal action buttons into single markdown lines to save tokens."""
        if not actions:
            return []

        rows: List[List[UIElement]] = []
        curr_row: List[UIElement] = [actions[0]]

        for el in actions[1:]:
            last_el = curr_row[-1]
            if abs(el.center[1] - last_el.center[1]) <= row_tolerance:
                curr_row.append(el)
            else:
                rows.append(curr_row)
                curr_row = [el]
        rows.append(curr_row)

        output_lines: List[str] = []
        for row in rows:
            items: List[str] = []
            for el in row:
                name = f"'{el.name}'" if el.name else "(unnamed)"
                coord_str = f" ({el.center[0]},{el.center[1]})" if include_coordinates else ""
                items.append(f"[ID: {el.element_id}] {el.control_type} {name}{coord_str}")
            output_lines.append("- " + " | ".join(items))

        return output_lines

    def _format_compact(
        self,
        elements: List[UIElement],
        title: str,
        proc_name: str,
        is_fg: bool,
        include_coordinates: bool = True,
        work_surface: Optional[Dict[str, Any]] = None,
    ) -> str:
        """Formats into an ultra-dense, token-minimal representation."""
        fg_tag = "Focused" if is_fg else "Background"
        parts = [f"[WIN: {title} | Proc: {proc_name} | {fg_tag}]"]

        if work_surface:
            parts.append(
                f"CANVAS: [Box: ({work_surface['left']},{work_surface['top']}) to ({work_surface['right']},{work_surface['bottom']}) | "
                f"Size: {work_surface['width']}x{work_surface['height']} | Center: ({work_surface['center'][0]},{work_surface['center'][1]})]"
            )

        # Streams & Buffers (Terminals, Console stdout, Rich Documents, OCR Text)
        terminal_buffers = []
        stream_items = []
        for el in elements:
            src_tag = self._get_provenance_tag(el)
            if src_tag in ("[TXT]", "[OCR]") or " | Buffer:" in el.name:
                coords = f"({el.center[0]},{el.center[1]})" if include_coordinates else ""
                stream_items.append(f"{src_tag} [{el.element_id}] {el.name}{coords}")
            if " | Buffer:" in el.name:
                clean_buf = el.name.split(" | Buffer:", 1)[1].strip()
                lines = [ln.strip() for ln in clean_buf.splitlines() if ln.strip()]
                clean_lines = " \n ".join(lines)
                terminal_buffers.append(f"[{el.element_id}] {clean_lines}")

        if terminal_buffers:
            parts.append("TERMINAL_BUFFER: " + " | ".join(terminal_buffers[:4]))
        if stream_items:
            parts.append("STREAMS: " + " | ".join(stream_items[:4]))

        info_items = [f"{el.name}" for el in elements if el.control_type in INFO_CONTROL_TYPES and el.name]
        if info_items:
            parts.append("INFO: " + "; ".join(info_items[:25]))

        input_items = []
        for el in elements:
            if el.control_type in INPUT_CONTROL_TYPES:
                # Avoid duplicating multiline stream buffers in the INPUTS list
                name_clean = el.name.split(" | Buffer:")[0].strip() if el.name else el.control_type
                coords = f"({el.center[0]},{el.center[1]})" if include_coordinates else ""
                input_items.append(f"[{el.element_id}] {name_clean}{coords}")
        if input_items:
            parts.append("INPUTS: " + " | ".join(input_items))

        action_items = []
        for el in elements:
            if el.control_type in ACTION_CONTROL_TYPES:
                coords = f"({el.center[0]},{el.center[1]})" if include_coordinates else ""
                action_items.append(f"[{el.element_id}] '{el.name or el.control_type}'{coords}")
        if action_items:
            parts.append("ACTIONS: " + " | ".join(action_items))

        other_items = []
        for el in elements:
            if (
                el.control_type not in INPUT_CONTROL_TYPES
                and el.control_type not in ACTION_CONTROL_TYPES
                and el.control_type not in INFO_CONTROL_TYPES
            ):
                if el.name and el.name != title:
                    coords = f"({el.center[0]},{el.center[1]})" if include_coordinates else ""
                    other_items.append(f"[{el.element_id}] {el.control_type} '{el.name}'{coords}")
        if other_items:
            parts.append("CONTAINERS: " + " | ".join(other_items[:15]))

        return "\n".join(parts)

    def _format_json(
        self,
        elements: List[UIElement],
        title: str,
        proc_name: str,
        is_fg: bool,
        include_coordinates: bool = True,
        work_surface: Optional[Dict[str, Any]] = None,
    ) -> str:
        """Serializes elements into structured JSON string."""
        import json

        payload = {
            "window": {
                "title": title,
                "process": proc_name,
                "is_foreground": is_fg,
            },
            "work_surface": work_surface,
            "controls": [
                {
                    "id": el.element_id,
                    "type": el.control_type,
                    "name": el.name,
                    "provenance": self._get_provenance_tag(el),
                    "source": getattr(el, "source", "uia"),
                    "center": list(el.center) if include_coordinates else None,
                    "enabled": el.is_enabled,
                }
                for el in elements
            ],
        }
        return json.dumps(payload, indent=2)


_default_distiller = UIDistiller()


def distill_screen(
    hwnd: Optional[int] = None,
    window_title: Optional[str] = None,
    format: str = "markdown",
    include_coordinates: bool = True,
    max_elements: int = 80,
    interactive_only: bool = False,
    group_by_type: bool = True,
    force_vision: bool = False,
    fast: bool = False,
) -> DistillationResult:
    """Convenience top-level function for screen distillation."""
    return _default_distiller.distill_window(
        hwnd=hwnd,
        window_title=window_title,
        format=format,
        include_coordinates=include_coordinates,
        max_elements=max_elements,
        interactive_only=interactive_only,
        group_by_type=group_by_type,
        force_vision=force_vision,
        fast=fast,
    )
