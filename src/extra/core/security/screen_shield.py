"""On-Device PII & Secret Shield for screenshots and distilled UI trees."""

from __future__ import annotations

import json
import logging
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

from PIL import Image, ImageDraw

from extra.core.metrics.sanitizer import ZeroPiiSanitizer
from extra.core.platform.base import UIElement

logger = logging.getLogger("Extra-Privacy-Shield")

VALID_SHIELD_MODES = ("standard", "strict", "off")

_NON_OCCLUDING_PROCESSES = frozenset(
    {
        "textinputhost.exe",
        "shellexperiencehost.exe",
        "searchhost.exe",
        "startmenuexperiencehost.exe",
    }
)

_NON_OCCLUDING_TITLES = frozenset(
    {
        "windows input experience",
        "program manager",
        "msctfime ui",
        "default ime",
    }
)

_EXTRA_OVERLAY_TITLES = frozenset({"extraedgeoverlay", "extrahalooverlay"})
_EXTRA_OVERLAY_CLASSES = frozenset({"extraedgeoverlayclass", "extrahalooverlayclass"})

DEFAULT_BLOCKED_WINDOW_KEYWORDS: Tuple[str, ...] = (
    "1password",
    "bitwarden",
    "keepass",
    "lastpass",
    "dashlane",
    "proton pass",
    "credential manager",
    "windows security",
    ".env",
)

STRICT_BLOCKED_WINDOW_KEYWORDS: Tuple[str, ...] = (
    "whatsapp",
    "telegram",
    "signal",
    "authenticator",
    "incognito",
    "inprivate",
)

_OCR_ENGINE: Any = None
_OCR_TRIED = False


@dataclass(frozen=True)
class PrivacyShieldConfig:
    """Resolved on-device Privacy Shield configuration."""

    mode: str = "standard"
    blocked_keywords: Tuple[str, ...] = field(default_factory=lambda: DEFAULT_BLOCKED_WINDOW_KEYWORDS)


def _normalize_mode(raw: Any) -> str:
    val = str(raw or "").strip().lower()
    if val in ("1", "true", "yes", "on", "standard", "default"):
        return "standard"
    if val in ("strict", "high", "max"):
        return "strict"
    if val in ("0", "false", "no", "off", "disabled"):
        return "off"
    return "standard"


def get_privacy_shield_config(config_path: Optional[Path] = None) -> PrivacyShieldConfig:
    """Loads Privacy Shield mode and blocked keywords from env and ~/.extra/config.json."""
    cfg_data: Dict[str, Any] = {}
    target_path = config_path or (Path.home() / ".extra" / "config.json")
    if target_path.exists():
        try:
            with open(target_path, "r", encoding="utf-8") as fh:
                loaded = json.load(fh)
            if isinstance(loaded, dict):
                cfg_data = loaded
        except Exception:
            cfg_data = {}

    env_mode = os.environ.get("EXTRA_PRIVACY_SHIELD")
    if env_mode is not None and env_mode.strip() != "":
        mode = _normalize_mode(env_mode)
    elif "privacy_shield" in cfg_data:
        mode = _normalize_mode(cfg_data.get("privacy_shield"))
    else:
        mode = "standard"

    keywords: List[str] = list(DEFAULT_BLOCKED_WINDOW_KEYWORDS)
    if mode == "strict":
        keywords.extend(STRICT_BLOCKED_WINDOW_KEYWORDS)

    custom = cfg_data.get("privacy_blocked_windows")
    if isinstance(custom, list):
        for item in custom:
            kw = str(item or "").strip().lower()
            if kw and kw not in keywords:
                keywords.append(kw)

    return PrivacyShieldConfig(mode=mode, blocked_keywords=tuple(keywords))


def is_sensitive_window(
    title: str,
    process_name: str = "",
    config: Optional[PrivacyShieldConfig] = None,
) -> bool:
    """Returns True if the window title or process name matches a protected keyword."""
    cfg = config or get_privacy_shield_config()
    if cfg.mode == "off":
        return False
    haystack = f"{title or ''} {process_name or ''}".lower()
    if not haystack.strip():
        return False
    return any(kw in haystack for kw in cfg.blocked_keywords if kw)


def _clamp_box_to_image(
    rect: Tuple[int, int, int, int],
    origin: Tuple[int, int],
    img_w: int,
    img_h: int,
) -> Optional[Tuple[int, int, int, int]]:
    ox, oy = origin
    x1 = max(0, min(img_w, int(rect[0]) - ox))
    y1 = max(0, min(img_h, int(rect[1]) - oy))
    x2 = max(0, min(img_w, int(rect[2]) - ox))
    y2 = max(0, min(img_h, int(rect[3]) - oy))
    if x2 - x1 <= 2 or y2 - y1 <= 2:
        return None
    return (x1, y1, x2, y2)


def _get_optional_ocr_engine() -> Any:
    """Lazily initializes optional local RapidOCR when Strict mode is enabled."""
    global _OCR_ENGINE, _OCR_TRIED
    if _OCR_TRIED:
        return _OCR_ENGINE
    _OCR_TRIED = True
    for mod_name in ("rapidocr", "rapidocr_onnxruntime"):
        try:
            mod = __import__(mod_name, fromlist=["RapidOCR"])
            _OCR_ENGINE = mod.RapidOCR()
            return _OCR_ENGINE
        except Exception:
            continue
    _OCR_ENGINE = None
    return _OCR_ENGINE


def _iter_ocr_boxes(raw_res: Any) -> Iterable[Tuple[Any, str]]:
    """Normalizes both rapidocr (>=2.0) RapidOCROutput and legacy tuple outputs."""
    if raw_res is None:
        return ()
    boxes = getattr(raw_res, "boxes", None)
    txts = getattr(raw_res, "txts", None)
    if boxes is not None and txts is not None:
        return tuple(zip(boxes, txts, strict=False))

    items = raw_res[0] if isinstance(raw_res, tuple) and len(raw_res) == 2 else raw_res
    normalized: List[Tuple[Any, str]] = []
    for item in items or ():
        if isinstance(item, (list, tuple)) and len(item) >= 2:
            normalized.append((item[0], str(item[1] or "")))
    return normalized


def _paint_shield_box(
    draw: ImageDraw.ImageDraw,
    box: Tuple[int, int, int, int],
    label: str = "REDACTED",
) -> None:
    draw.rectangle(box, fill=(15, 23, 42))
    x1, y1, x2, y2 = box
    if (x2 - x1) >= 72 and (y2 - y1) >= 18:
        draw.text((x1 + 6, y1 + 3), label, fill=(148, 163, 184))


def _is_window_cloaked(hwnd: Any) -> bool:
    """Returns True if a Win32 window is cloaked by DWM (hidden UWP/virtual-desktop frame)."""
    if not hwnd:
        return False
    try:
        import ctypes
        import sys

        if sys.platform != "win32":
            return False
        cloaked = ctypes.c_int(0)
        hr = ctypes.windll.dwmapi.DwmGetWindowAttribute(
            int(hwnd), 14, ctypes.byref(cloaked), ctypes.sizeof(cloaked)
        )
        return hr == 0 and cloaked.value != 0
    except Exception:
        return False


def _get_visible_frame_rect(
    hwnd: Any,
    fallback_rect: Tuple[int, int, int, int],
) -> Tuple[int, int, int, int]:
    """Queries DWMWA_EXTENDED_FRAME_BOUNDS on Windows so invisible resize borders do not over-occlude."""
    if not hwnd:
        return fallback_rect
    try:
        import ctypes
        import sys
        from ctypes import wintypes

        if sys.platform != "win32":
            return fallback_rect
        rect = wintypes.RECT()
        hr = ctypes.windll.dwmapi.DwmGetWindowAttribute(int(hwnd), 9, ctypes.byref(rect), ctypes.sizeof(rect))
        if hr == 0 and rect.right > rect.left and rect.bottom > rect.top:
            return (rect.left, rect.top, rect.right, rect.bottom)
    except Exception:
        pass
    return fallback_rect


def _rect_difference(
    rect: Tuple[int, int, int, int],
    cutter: Tuple[int, int, int, int],
) -> List[Tuple[int, int, int, int]]:
    """Subtracts `cutter` from `rect` and returns remaining visible strips (> 2px on both axes)."""
    rx1, ry1, rx2, ry2 = rect
    cx1, cy1, cx2, cy2 = cutter
    ix1, iy1 = max(rx1, cx1), max(ry1, cy1)
    ix2, iy2 = min(rx2, cx2), min(ry2, cy2)
    if ix2 <= ix1 or iy2 <= iy1:
        return [rect]

    strips: List[Tuple[int, int, int, int]] = []
    if iy1 - ry1 > 2:
        strips.append((rx1, ry1, rx2, iy1))
    if ry2 - iy2 > 2:
        strips.append((rx1, iy2, rx2, ry2))
    if ix1 - rx1 > 2 and iy2 - iy1 > 2:
        strips.append((rx1, iy1, ix1, iy2))
    if rx2 - ix2 > 2 and iy2 - iy1 > 2:
        strips.append((ix2, iy1, rx2, iy2))
    return strips


def _subtract_occluders(
    rect: Tuple[int, int, int, int],
    occluders: Iterable[Tuple[int, int, int, int]],
) -> List[Tuple[int, int, int, int]]:
    """Returns sub-rectangles of `rect` not covered by any window above it in Z-order."""
    remaining = [rect]
    for occ in occluders:
        next_remaining: List[Tuple[int, int, int, int]] = []
        for piece in remaining:
            next_remaining.extend(_rect_difference(piece, occ))
        remaining = next_remaining
        if not remaining:
            break
    return remaining


def _is_transparent_layered_hwnd(hwnd: Optional[int]) -> bool:
    """Returns True on Windows when an HWND is click-through transparent layered HUD."""
    if not hwnd or os.name != "nt":
        return False
    try:
        import win32con
        import win32gui

        ex_style = int(win32gui.GetWindowLong(int(hwnd), win32con.GWL_EXSTYLE))
        transparent_layered = int(win32con.WS_EX_TRANSPARENT) | int(win32con.WS_EX_LAYERED)
        return (ex_style & transparent_layered) == transparent_layered
    except Exception:
        return False


def _is_opaque_occluder(
    title: str,
    process_name: str,
    *,
    class_name: str = "",
    process_id: int = 0,
    hwnd: Optional[int] = None,
) -> bool:
    t_low = (title or "").strip().lower()
    p_low = (process_name or "").strip().lower()
    c_low = (class_name or "").strip().lower()
    if p_low in _NON_OCCLUDING_PROCESSES or t_low in _NON_OCCLUDING_TITLES:
        return False
    if (
        process_id
        and process_id == os.getpid()
        and (c_low in _EXTRA_OVERLAY_CLASSES or t_low in _EXTRA_OVERLAY_TITLES)
    ):
        return False
    if c_low in _EXTRA_OVERLAY_CLASSES and "extra" in p_low:
        return False
    if _is_transparent_layered_hwnd(hwnd):
        return False
    return True


def redact_screenshot_image(
    image: Image.Image,
    elements: Optional[Iterable[UIElement]] = None,
    window_title: str = "",
    process_name: str = "",
    origin: Tuple[int, int] = (0, 0),
    visible_windows: Optional[Iterable[Any]] = None,
    config: Optional[PrivacyShieldConfig] = None,
) -> Tuple[Image.Image, Dict[str, Any]]:
    """
    Applies on-device PII & secret redaction to a screenshot before it leaves the process.
    Masks:
      1. Entire frame when foreground window matches a sensitive app/keyword.
      2. Visible sensitive background window rectangles (when provided or enumerable).
      3. Native OS password fields (UIElement.is_password=True).
      4. (Strict mode + optional rapidocr-onnxruntime) OCR-detected secrets, cards, OTPs, emails.
    """
    cfg = config or get_privacy_shield_config()
    stats: Dict[str, Any] = {
        "mode": cfg.mode,
        "window_blocked": False,
        "redacted_regions": 0,
        "ocr_redactions": 0,
    }
    if cfg.mode == "off":
        return image, stats

    # 1. Foreground / target window full-frame shield
    if is_sensitive_window(window_title, process_name, config=cfg):
        shielded = Image.new("RGB", image.size, color=(15, 23, 42))
        draw = ImageDraw.Draw(shielded)
        cx, cy = max(16, image.width // 2 - 190), max(16, image.height // 2 - 16)
        draw.text(
            (cx, cy),
            "[PROTECTED BY EXTRA PRIVACY SHIELD]",
            fill=(226, 232, 240),
        )
        stats["window_blocked"] = True
        stats["redacted_regions"] = 1
        return shielded, stats

    out_img = image.copy()
    draw = ImageDraw.Draw(out_img)
    w, h = out_img.size

    # 2. Visible sensitive background windows peeking behind active window (Z-order occlusion aware)
    win_iter = visible_windows
    if win_iter is None:
        try:
            from extra.core.focus import list_windows

            win_iter = list_windows()
        except Exception:
            win_iter = ()

    occluders: List[Tuple[int, int, int, int]] = []
    for win in win_iter or ():
        try:
            if not getattr(win, "is_visible", True) or getattr(win, "is_minimized", False):
                continue
            hwnd = getattr(win, "hwnd", None)
            if _is_window_cloaked(hwnd):
                continue
            w_title = str(getattr(win, "title", "") or "")
            w_proc = str(getattr(win, "process_name", "") or "")
            rect = getattr(win, "rect", None)
            if not rect or len(rect) != 4:
                continue
            vis_rect = _get_visible_frame_rect(hwnd, rect)
            clamped = _clamp_box_to_image(vis_rect, origin, w, h)
            if not clamped:
                continue

            if is_sensitive_window(w_title, w_proc, config=cfg):
                exposed_parts = _subtract_occluders(clamped, occluders)
                if exposed_parts:
                    for part in exposed_parts:
                        _paint_shield_box(draw, part, label="PROTECTED APP")
                    stats["redacted_regions"] += 1

            if _is_opaque_occluder(
                w_title,
                w_proc,
                class_name=str(getattr(win, "class_name", "") or ""),
                process_id=int(getattr(win, "process_id", 0) or 0),
                hwnd=hwnd,
            ):
                occluders.append(clamped)
        except Exception:
            continue

    # 3. OS-tagged password controls (CurrentIsPassword / AXSecureTextField / password-text)
    for el in elements or ():
        if not getattr(el, "is_password", False):
            continue
        bbox = getattr(el, "bounding_box", None)
        if not bbox or len(bbox) != 4:
            continue
        clamped = _clamp_box_to_image(bbox, origin, w, h)
        if clamped:
            _paint_shield_box(draw, clamped, label="PASSWORD")
            stats["redacted_regions"] += 1

    # 4. Strict mode: optional local RapidOCR pixel-level secret redaction
    if cfg.mode == "strict":
        ocr = _get_optional_ocr_engine()
        if ocr is not None:
            try:
                import numpy as np

                raw_ocr = ocr(np.array(out_img.convert("RGB")))
                for poly, text in _iter_ocr_boxes(raw_ocr):
                    text_str = str(text or "")
                    if not text_str:
                        continue
                    scrubbed = ZeroPiiSanitizer.sanitize_ui_text(text_str, redact_emails=True)
                    if scrubbed != text_str and poly is not None and len(poly) > 0:
                        xs = [int(pt[0]) for pt in poly]
                        ys = [int(pt[1]) for pt in poly]
                        clamped = _clamp_box_to_image(
                            (min(xs), min(ys), max(xs), max(ys)),
                            (0, 0),
                            w,
                            h,
                        )
                        if clamped:
                            _paint_shield_box(draw, clamped, label="SECRET")
                            stats["ocr_redactions"] += 1
                            stats["redacted_regions"] += 1
            except Exception as ex:
                logger.debug("Optional OCR redaction skipped: %s", ex)

    return out_img, stats
