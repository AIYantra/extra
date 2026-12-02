"""Golden fixture regression tests for UIDistiller, PUA sanitization, and Universal Canvas Gate."""

from __future__ import annotations

import json
from pathlib import Path
from typing import List, Optional, Tuple

import pytest

from extra.core import distiller as distiller_mod
from extra.core.distiller import UIDistiller, sanitize_ui_text
from extra.core.platform.base import AbstractAccessibilityPlane, UIElement, WindowInfo
from extra.core.soul.schemas import WorkSurfaceViewport
from extra.core.soul.vision_parser import EdgeVisionParser

FIXTURES_DIR = Path(__file__).resolve().parents[1] / "fixtures" / "uia_trees"


class FixtureAccessibilityPlane(AbstractAccessibilityPlane):
    """Deterministic accessibility plane backed by captured UIA JSON fixtures."""

    def __init__(self, elements: List[UIElement]) -> None:
        self._elements = elements

    def inspect_window(
        self,
        hwnd: Optional[int] = None,
        interactive_only: bool = False,
        max_elements: int = 50,
    ) -> List[UIElement]:
        return list(self._elements)

    def find_element(
        self, query: str, exact: bool = False, interactive_only: bool = True
    ) -> Optional[UIElement]:
        for el in self._elements:
            if exact and el.name == query:
                return el
            if not exact and query.lower() in el.name.lower():
                return el
        return None

    def invoke_element(self, element_or_id) -> bool:  # type: ignore[no-untyped-def]
        return True


def _load_fixture(
    filename: str,
) -> Tuple[WindowInfo, List[UIElement], Optional[WorkSurfaceViewport]]:
    data = json.loads((FIXTURES_DIR / filename).read_text(encoding="utf-8"))
    win = data["window"]
    win_info = WindowInfo(
        hwnd=win["hwnd"],
        title=win["title"],
        class_name=win["class_name"],
        process_id=win["process_id"],
        process_name=win["process_name"],
        rect=tuple(win["rect"]),
        is_visible=True,
        is_minimized=False,
    )
    elements = [
        UIElement(
            element_id=item["element_id"],
            name=item["name"],
            control_type=item["control_type"],
            automation_id=item.get("automation_id", ""),
            bounding_box=tuple(item["bounding_box"]),
            center=tuple(item["center"]),
        )
        for item in data["elements"]
    ]
    ws_raw = data.get("work_surface")
    ws = (
        WorkSurfaceViewport(
            bounding_box=tuple(ws_raw["bounding_box"]),
            width=ws_raw["width"],
            height=ws_raw["height"],
            center=tuple(ws_raw["center"]),
            aspect_ratio=ws_raw.get("aspect_ratio", 1.0),
            confidence=ws_raw.get("confidence", 0.9),
        )
        if ws_raw
        else None
    )
    return win_info, elements, ws


def _run_golden_distill(
    monkeypatch: pytest.MonkeyPatch,
    fixture_name: str,
    max_elements: int = 80,
    fmt: str = "compact",
):
    win_info, elements, ws = _load_fixture(fixture_name)
    monkeypatch.setattr(distiller_mod, "get_foreground_window", lambda: win_info)
    monkeypatch.setattr(distiller_mod, "get_window_info", lambda _hwnd: win_info)
    monkeypatch.setattr(EdgeVisionParser, "detect_work_surface_in_window", lambda self, _hwnd: ws)
    monkeypatch.setattr(EdgeVisionParser, "parse_window", lambda self, _hwnd, **kw: [])

    distiller = UIDistiller(plane=FixtureAccessibilityPlane(elements))
    return distiller.distill_window(hwnd=win_info.hwnd, format=fmt, max_elements=max_elements)


def test_settings_fixture_avoids_false_canvas_and_exposes_right_panel(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Control-rich left rail must not starve right-hand settings or emit a false CANVAS."""
    result = _run_golden_distill(monkeypatch, "windows_settings.json", max_elements=18)
    assert result.work_surface is None
    assert "CANVAS:" not in result.content
    assert "Wi-Fi" in result.content
    assert "Sound" in result.content
    assert "Taskbar" in result.content


def test_electron_fixture_strips_pua_glyphs_and_uses_automation_id_fallback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Codicon PUA glyphs are stripped and pure-icon buttons fall back to automation_id."""
    result = _run_golden_distill(monkeypatch, "electron_ide.json")
    assert "\uea60" not in result.content
    assert "\ueb38" not in result.content
    assert "\ufffc" not in result.content
    assert "\ufffd" not in result.content
    assert "editor action split" in result.content
    assert "Launch Profile" in result.content


def test_chrome_fixture_caps_bookmark_strip_and_exposes_search_box(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Dense horizontal bookmark toolbar must not crowd out Google Search input."""
    result = _run_golden_distill(monkeypatch, "chrome_new_tab.json", max_elements=14)
    assert "Search Google or type a URL" in result.content
    assert "Ask AI Mode in Google Search" in result.content


def test_paint_fixture_emits_work_surface_via_universal_canvas_gate(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Genuine opaque drawing canvas with zero controls inside emits work_surface & CANVAS."""
    result = _run_golden_distill(monkeypatch, "opaque_canvas_paint.json")
    assert result.work_surface is not None
    assert result.work_surface["width"] == 1000
    assert result.work_surface["height"] == 520
    assert "CANVAS:" in result.content


def test_sanitize_ui_text_preserves_multiline_and_strips_pua() -> None:
    """PUA ranges, replacement chars, and extra tabs/spaces normalize cleanly."""
    raw = "\uea60  Header\tLine  \n\n\U000f0123  Body \ufffc Text  "
    assert sanitize_ui_text(raw) == "Header Line \n Body Text"
