"""Property-style and boundary tests for coordinate math across multi-monitor topologies."""

from __future__ import annotations

import importlib
import random
import sys

import pytest

from extra.core import geometry as geo
from extra.core.platform.base import MonitorInfo, get_bbox_center

_PLATFORM_GEO_MOD = {
    "win32": "extra.core.platform.windows.geometry",
    "darwin": "extra.core.platform.macos.geometry",
}.get(sys.platform, "extra.core.platform.linux.geometry")


def _active_geo_module():
    return importlib.import_module(_PLATFORM_GEO_MOD)


def _make_monitor(
    left: int = 0,
    top: int = 0,
    width: int = 1920,
    height: int = 1080,
    is_primary: bool = True,
) -> MonitorInfo:
    return MonitorInfo(
        index=0,
        left=left,
        top=top,
        right=left + width,
        bottom=top + height,
        width=width,
        height=height,
        is_primary=is_primary,
        device_name="TEST_DISPLAY_0",
        dpi_x=96,
        dpi_y=96,
        scale_factor=1.0,
    )


def test_normalize_denormalize_roundtrip_arbitrary_monitors(monkeypatch: pytest.MonkeyPatch) -> None:
    """Normalization -> denormalization stays within 1% tolerance across 80 arbitrary monitors."""
    rng = random.Random(20261202)
    mod = _active_geo_module()

    for _ in range(80):
        left = rng.randint(-3840, 3840)
        top = rng.randint(-2160, 2160)
        width = rng.randint(320, 5120)
        height = rng.randint(240, 2880)
        px = left + rng.randint(0, width - 1)
        py = top + rng.randint(0, height - 1)

        mon = _make_monitor(left=left, top=top, width=width, height=height)
        monkeypatch.setattr(mod, "get_monitors_info", lambda m=mon: [m])

        nx, ny = geo.normalize_coordinates(px, py, monitor_index=0)
        assert 0 <= nx <= 1000
        assert 0 <= ny <= 1000

        rx, ry = geo.denormalize_coordinates(nx, ny, monitor_index=0)
        assert mon.left <= rx < mon.right
        assert mon.top <= ry < mon.bottom
        assert abs(rx - px) <= max(4, width // 500 + 2)
        assert abs(ry - py) <= max(4, height // 500 + 2)


@pytest.mark.parametrize(
    ("raw_x", "raw_y"),
    [
        (-20000, -20000),
        (-1921, -1),
        (-1920, 0),
        (-1, 1079),
        (0, 1080),
        (50000, 50000),
    ],
)
def test_clamp_coordinates_always_inside_monitor(
    monkeypatch: pytest.MonkeyPatch, raw_x: int, raw_y: int
) -> None:
    """Clamping extreme or boundary pixels always lands strictly inside monitor bounds."""
    mon = _make_monitor(left=-1920, top=0, width=1920, height=1080, is_primary=False)
    mod = _active_geo_module()
    monkeypatch.setattr(mod, "get_monitors_info", lambda: [mon])

    cx, cy = geo.clamp_coordinates(raw_x, raw_y, monitor_index=0)
    assert mon.left <= cx < mon.right
    assert mon.top <= cy < mon.bottom


def test_bbox_center_and_roundtrip(monkeypatch: pytest.MonkeyPatch) -> None:
    """Bounding box centers stay inside the box and normalize_bbox preserves ordering."""
    rng = random.Random(20261202)
    mon = _make_monitor()
    mod = _active_geo_module()
    monkeypatch.setattr(mod, "get_monitors_info", lambda: [mon])

    for _ in range(50):
        x1 = rng.randint(0, 1500)
        y1 = rng.randint(0, 900)
        w = rng.randint(2, 400)
        h = rng.randint(2, 200)
        rect = (x1, y1, x1 + w, y1 + h)

        cx, cy = get_bbox_center(rect)
        assert rect[0] <= cx <= rect[2]
        assert rect[1] <= cy <= rect[3]

        nx1, ny1, nx2, ny2 = geo.normalize_bbox(rect, monitor_index=0)
        assert 0 <= nx1 <= nx2 <= 1000
        assert 0 <= ny1 <= ny2 <= 1000
