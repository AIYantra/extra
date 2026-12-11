"""Unit and integration tests for P0.2 On-Device PII & Secret Shield."""

from __future__ import annotations

import json
from pathlib import Path
from typing import List, Optional
from unittest.mock import patch

from PIL import Image

from extra.core import distiller as distiller_mod
from extra.core.distiller import UIDistiller
from extra.core.metrics.sanitizer import ZeroPiiSanitizer
from extra.core.platform.base import AbstractAccessibilityPlane, UIElement, WindowInfo
from extra.core.security import screen_shield
from extra.core.security.screen_shield import (
    PrivacyShieldConfig,
    get_privacy_shield_config,
    is_sensitive_window,
    redact_screenshot_image,
)


class _StubPlane(AbstractAccessibilityPlane):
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
        return None

    def invoke_element(self, element_or_id) -> bool:  # type: ignore[no-untyped-def]
        return True


def test_sanitizer_redacts_secrets_cards_otps_and_preserves_non_luhn() -> None:
    sample = (
        "OPENAI_API_KEY=sk-proj-1234567890abcdefghij "  # gitleaks:allow
        "ghp_abcdefghijklmnopqrstuvwxyz1234 "  # gitleaks:allow
        "AKIAIOSFODNN7EXAMPLE "  # gitleaks:allow
        "Bearer eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJzdWIiOiIxMjMifQ.sig1234567890 "  # gitleaks:allow
        "PASSWORD=super_secret_pw "
        "OTP: 482910 "
        "Card: 4111 1111 1111 1111 "
        "Order: 12345678901234 "
        "user@example.com"
    )
    std_clean = ZeroPiiSanitizer.sanitize_ui_text(sample, redact_emails=False)
    assert "sk-proj-1234567890abcdefghij" not in std_clean
    assert "ghp_abcdefghijklmnopqrstuvwxyz1234" not in std_clean
    assert "AKIAIOSFODNN7EXAMPLE" not in std_clean
    assert "super_secret_pw" not in std_clean
    assert "482910" not in std_clean
    assert "4111 1111 1111 1111" not in std_clean
    assert "[REDACTED_CARD]" in std_clean
    assert "[REDACTED_OTP]" in std_clean
    assert "12345678901234" in std_clean  # non-Luhn ID preserved
    assert "user@example.com" in std_clean  # emails preserved in standard mode

    strict_clean = ZeroPiiSanitizer.sanitize_ui_text(sample, redact_emails=True)
    assert "user@example.com" not in strict_clean
    assert "[REDACTED_EMAIL]" in strict_clean


def test_privacy_shield_config_reads_file_and_env(tmp_path: Path, monkeypatch) -> None:
    cfg_file = tmp_path / "config.json"
    cfg_file.write_text(
        json.dumps(
            {
                "privacy_shield": "strict",
                "privacy_blocked_windows": ["AcmeBanking"],
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.delenv("EXTRA_PRIVACY_SHIELD", raising=False)
    cfg = get_privacy_shield_config(config_path=cfg_file)
    assert cfg.mode == "strict"
    assert is_sensitive_window("AcmeBanking Portal", "chrome.exe", config=cfg) is True
    assert is_sensitive_window("WhatsApp", "WhatsApp.exe", config=cfg) is True

    monkeypatch.setenv("EXTRA_PRIVACY_SHIELD", "off")
    off_cfg = get_privacy_shield_config(config_path=cfg_file)
    assert off_cfg.mode == "off"
    assert is_sensitive_window("1Password", "1password.exe", config=off_cfg) is False


def test_redact_screenshot_masks_password_fields_and_background_sensitive_windows() -> None:
    img = Image.new("RGB", (400, 300), color=(240, 240, 240))
    pw_el = UIElement(
        element_id=1,
        name="[PASSWORD_FIELD]",
        control_type="Edit",
        bounding_box=(20, 30, 180, 70),
        center=(100, 50),
        is_password=True,
    )
    bg_sensitive = WindowInfo(
        hwnd=99,
        title="1Password Vault",
        class_name="VaultClass",
        process_id=999,
        process_name="1Password.exe",
        rect=(220, 40, 380, 200),
        is_visible=True,
        is_minimized=False,
    )
    cfg = PrivacyShieldConfig(mode="standard")

    redacted, stats = redact_screenshot_image(
        img,
        elements=[pw_el],
        window_title="Chrome - Login",
        process_name="chrome.exe",
        origin=(0, 0),
        visible_windows=[bg_sensitive],
        config=cfg,
    )
    assert stats["window_blocked"] is False
    assert stats["redacted_regions"] == 2
    assert redacted.getpixel((100, 50)) == (15, 23, 42)
    assert redacted.getpixel((300, 120)) == (15, 23, 42)
    assert redacted.getpixel((10, 10)) == (240, 240, 240)

    # Foreground sensitive window blocks entire frame
    blocked, b_stats = redact_screenshot_image(
        img,
        window_title=".env - Visual Studio Code",
        process_name="Code.exe",
        visible_windows=[],
        config=cfg,
    )
    assert b_stats["window_blocked"] is True
    assert blocked.getpixel((10, 10)) == (15, 23, 42)


def test_redact_screenshot_skips_fully_occluded_background_sensitive_window() -> None:
    img = Image.new("RGB", (400, 300), color=(240, 240, 240))
    cfg = PrivacyShieldConfig(mode="standard")

    fg_safe_max = WindowInfo(
        hwnd=0,
        title="Calculator",
        class_name="ApplicationFrameWindow",
        process_id=100,
        process_name="ApplicationFrameHost.exe",
        rect=(0, 0, 400, 300),
        is_visible=True,
        is_minimized=False,
    )
    bg_sensitive = WindowInfo(
        hwnd=0,
        title="qa_secret.env - Notepad",
        class_name="Notepad",
        process_id=101,
        process_name="Notepad.exe",
        rect=(180, 20, 390, 280),
        is_visible=True,
        is_minimized=False,
    )

    # Full occlusion: safe maximized window sits in front of sensitive window -> 0 redactions
    redacted, stats = redact_screenshot_image(
        img,
        elements=[],
        window_title="Calculator",
        process_name="ApplicationFrameHost.exe",
        origin=(0, 0),
        visible_windows=[fg_safe_max, bg_sensitive],
        config=cfg,
    )
    assert stats["window_blocked"] is False
    assert stats["redacted_regions"] == 0
    assert redacted.getpixel((250, 150)) == (240, 240, 240)

    # Partial overlap: left half safe Calculator (0..200), sensitive window spans 120..380 -> only 200..380 masked
    fg_left = WindowInfo(
        hwnd=0,
        title="Calculator",
        class_name="ApplicationFrameWindow",
        process_id=100,
        process_name="ApplicationFrameHost.exe",
        rect=(0, 0, 200, 300),
        is_visible=True,
        is_minimized=False,
    )
    partial_img, partial_stats = redact_screenshot_image(
        img,
        elements=[],
        window_title="Calculator",
        process_name="ApplicationFrameHost.exe",
        origin=(0, 0),
        visible_windows=[fg_left, bg_sensitive],
        config=cfg,
    )
    assert partial_stats["redacted_regions"] == 1
    assert partial_img.getpixel((150, 100)) == (240, 240, 240)
    assert partial_img.getpixel((300, 100)) == (15, 23, 42)


def test_strict_mode_ocr_redaction_masks_detected_secret_box(monkeypatch) -> None:
    img = Image.new("RGB", (300, 160), color=(255, 255, 255))

    def _fake_ocr(_arr):
        poly = [[40, 50], [220, 50], [220, 80], [40, 80]]
        return [(poly, "sk-proj-secret1234567890abcdef")], None

    monkeypatch.setattr(screen_shield, "_get_optional_ocr_engine", lambda: _fake_ocr)
    redacted, stats = redact_screenshot_image(
        img,
        elements=[],
        window_title="Notes",
        process_name="notepad.exe",
        visible_windows=[],
        config=PrivacyShieldConfig(mode="strict"),
    )
    assert stats["ocr_redactions"] == 1
    assert redacted.getpixel((100, 65)) == (15, 23, 42)
    assert redacted.getpixel((10, 10)) == (255, 255, 255)

    class _RapidOCROutput:
        boxes = [[[40, 50], [220, 50], [220, 80], [40, 80]]]
        txts = ("ghp_1234567890abcdef1234567890abcdef1234",)  # gitleaks:allow

    monkeypatch.setattr(screen_shield, "_get_optional_ocr_engine", lambda: lambda _arr: _RapidOCROutput())
    redacted2, stats2 = redact_screenshot_image(
        img,
        elements=[],
        window_title="Notes",
        process_name="notepad.exe",
        visible_windows=[],
        config=PrivacyShieldConfig(mode="strict"),
    )
    assert stats2["ocr_redactions"] == 1
    assert redacted2.getpixel((100, 65)) == (15, 23, 42)


def test_distiller_blocks_sensitive_window_and_masks_password_and_secrets(monkeypatch) -> None:
    monkeypatch.setenv("EXTRA_PRIVACY_SHIELD", "standard")

    # 1. Sensitive foreground window returns redacted placeholder only
    sensitive_win = WindowInfo(
        hwnd=501,
        title="Bitwarden",
        class_name="Chrome_WidgetWin_1",
        process_id=501,
        process_name="Bitwarden.exe",
        rect=(0, 0, 1000, 700),
        is_visible=True,
        is_minimized=False,
    )
    d = UIDistiller(plane=_StubPlane([]))
    with patch.object(distiller_mod, "get_foreground_window", return_value=sensitive_win):
        blocked_res = d.distill_window(format="compact")
    assert blocked_res.element_count == 0
    assert "REDACTED_SENSITIVE_WINDOW" in blocked_res.content

    # 2. Normal window masks password elements and API keys in distilled output
    normal_win = WindowInfo(
        hwnd=502,
        title="Terminal",
        class_name="CASCADIA_HOSTING_WINDOW_CLASS",
        process_id=502,
        process_name="WindowsTerminal.exe",
        rect=(0, 0, 1280, 800),
        is_visible=True,
        is_minimized=False,
    )
    elements = [
        UIElement(
            element_id=1,
            name="leaked_plain_text_if_any",
            control_type="Edit",
            bounding_box=(100, 100, 300, 140),
            center=(200, 120),
            is_password=True,
        ),
        UIElement(
            element_id=2,
            name="API_KEY=sk-proj-secret1234567890abcdef",  # gitleaks:allow
            control_type="Text",
            bounding_box=(100, 160, 500, 200),
            center=(300, 180),
            is_password=False,
        ),
    ]
    d2 = UIDistiller(plane=_StubPlane(elements))
    with patch.object(distiller_mod, "get_foreground_window", return_value=normal_win):
        res = d2.distill_window(format="compact")
    assert "leaked_plain_text_if_any" not in res.content
    assert "[PASSWORD_FIELD]" in res.content
    assert "sk-proj-secret1234567890abcdef" not in res.content
    assert "[REDACTED_KEY]" in res.content


def test_extra_screenshot_applies_privacy_shield_before_saving(tmp_path: Path, monkeypatch) -> None:
    from extra.core.platform.base import CaptureResult
    from extra.mcp import server as mcp_server

    monkeypatch.setenv("EXTRA_PRIVACY_SHIELD", "standard")
    raw_img = Image.new("RGB", (240, 160), color=(250, 250, 250))
    cap = CaptureResult(image=raw_img, duration_ms=1.0, monitor_index=0, width=240, height=160)
    pw_el = UIElement(
        element_id=1,
        name="[PASSWORD_FIELD]",
        control_type="Edit",
        bounding_box=(30, 40, 190, 80),
        center=(110, 60),
        is_password=True,
    )
    win = WindowInfo(
        hwnd=777,
        title="Sign In",
        class_name="Browser",
        process_id=777,
        process_name="msedge.exe",
        rect=(0, 0, 240, 160),
        is_visible=True,
        is_minimized=False,
    )
    out_file = tmp_path / "shielded.png"

    with (
        patch.object(mcp_server, "capture_screen", return_value=cap),
        patch.object(mcp_server, "get_foreground_window", return_value=win),
        patch.object(mcp_server._uia_plane, "inspect_window", return_value=[pw_el]),
        patch.object(
            screen_shield, "get_privacy_shield_config", return_value=PrivacyShieldConfig(mode="standard")
        ),
        patch("extra.core.focus.list_windows", return_value=[]),
    ):
        res = mcp_server.extra_screenshot(
            annotate_ui=False,
            save_to_file=True,
            file_path=str(out_file),
            auto_distill=False,
        )

    assert res["privacy_shield"]["redacted_regions"] == 1
    saved = Image.open(out_file)
    assert saved.getpixel((110, 60)) == (15, 23, 42)
    assert saved.getpixel((5, 5)) == (250, 250, 250)


def test_is_opaque_occluder_blocks_arbitrary_extra_pip_and_ignores_extra_overlay() -> None:
    import os

    from extra.core.security.screen_shield import _is_opaque_occluder

    # Stale 'extra pip' title prefix must never bypass occlusion checks
    assert (
        _is_opaque_occluder(
            "Extra PiP Fake Window",
            "notepad.exe",
            class_name="Notepad",
            process_id=999999,
        )
        is True
    )
    assert (
        _is_opaque_occluder(
            "Extra Indicator Spoof",
            "evil.exe",
            class_name="CustomClass",
            process_id=999999,
        )
        is True
    )

    # Extra's own full-screen transparent indicator overlay must NEVER occlude background secrets
    img = Image.new("RGB", (400, 300), color=(240, 240, 240))
    cfg = PrivacyShieldConfig(mode="standard")
    own_overlay = WindowInfo(
        hwnd=0,
        title="ExtraEdgeOverlay",
        class_name="ExtraEdgeOverlayClass",
        process_id=os.getpid(),
        process_name="python.exe",
        rect=(0, 0, 400, 300),
        is_visible=True,
        is_minimized=False,
    )
    bg_sensitive = WindowInfo(
        hwnd=0,
        title="1Password Vault",
        class_name="VaultClass",
        process_id=888,
        process_name="1Password.exe",
        rect=(40, 40, 220, 180),
        is_visible=True,
        is_minimized=False,
    )
    redacted, stats = redact_screenshot_image(
        img,
        elements=[],
        window_title="Notepad",
        process_name="notepad.exe",
        origin=(0, 0),
        visible_windows=[own_overlay, bg_sensitive],
        config=cfg,
    )
    assert stats["redacted_regions"] == 1
    assert redacted.getpixel((120, 100)) == (15, 23, 42)


def test_sanitizer_redacts_pem_and_resists_redos_payloads() -> None:
    import time

    pem_begin = "-----" + "BEGIN RSA PRIVATE KEY" + "-----"
    pem_end = "-----" + "END RSA PRIVATE KEY" + "-----"
    pem = f"{pem_begin}\nMIIEpAIBAAKCAQEAtokenbody\n{pem_end}"
    assert ZeroPiiSanitizer.sanitize_text(pem) == "<REDACTED_PRIVATE_KEY>"
    assert ZeroPiiSanitizer.sanitize_ui_text(pem) == "[REDACTED_PRIVATE_KEY]"
    assert "[REDACTED_OTP]" in ZeroPiiSanitizer.sanitize_ui_text("OTP:482910")
    assert "[REDACTED_OTP]" in ZeroPiiSanitizer.sanitize_ui_text("2FA is 918273")

    adversarial_inputs = [
        ("-----" + "BEGIN PRIVATE KEY" + "-----") * 2000,
        "0" * 50000,
        "otp" + (" " * 50000) + "end",
        "+" * 50000,
    ]
    t0 = time.monotonic()
    for payload in adversarial_inputs:
        out = ZeroPiiSanitizer.sanitize_ui_text(payload, redact_emails=True)
        assert isinstance(out, str)
    assert (time.monotonic() - t0) < 0.5
