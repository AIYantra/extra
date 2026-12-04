"""Unit tests for P1.3 CLI & Cockpit QR Phone-to-Desktop pairing (`extra.relay.pairing`)."""

from __future__ import annotations

import json
from types import SimpleNamespace

from extra import cli
from extra.relay import pairing


def test_render_terminal_qr_generates_compact_matrix():
    out = pairing.render_terminal_qr("https://extra.yantraos.com/dashboard?pair_code=ABCD-2345&confirm=7392")
    assert len(out.strip().splitlines()) >= 10


def test_cli_qr_pairing_handles_slow_down_persists_config_and_connects(tmp_path, monkeypatch):
    cfg_path = tmp_path / "config.json"
    sleeps: list[float] = []
    responses = [
        (
            200,
            {
                "success": True,
                "user_code": "ABCD-2345",
                "device_code": "secret_dev_code",
                "confirm_code": "7392",
                "device_id": "dev_qr_1",
                "verification_uri": "https://extra.yantraos.com/dashboard",
                "verification_uri_complete": "https://extra.yantraos.com/dashboard?pair_code=ABCD-2345&confirm=7392",
                "expires_in": 300,
                "interval": 2,
            },
        ),
        (202, {"success": False, "status": "authorization_pending", "interval": 2}),
        (202, {"success": False, "status": "slow_down", "interval": 4}),
        (
            200,
            {
                "success": True,
                "status": "approved",
                "relay_token": "extra_rel_qr_paired_123",
                "device_id": "dev_qr_1",
                "user_id": "usr_qr_1",
                "email": "qr@yantraos.com",
                "plan": "pro",
            },
        ),
    ]

    def _fake_post(url: str, payload: dict, timeout: float = 10.0):
        return responses.pop(0)

    monkeypatch.setattr(pairing, "_post_json", _fake_post)

    res = pairing.run_cli_qr_pairing(
        device_name="QR-Workstation",
        sleep_fn=lambda s: sleeps.append(s),
        cfg_path=cfg_path,
    )
    assert res is not None
    assert res["relay_token"] == "extra_rel_qr_paired_123"
    # First 2 sleeps at interval=2, third after slow_down at interval=4
    assert sleeps == [2.0, 2.0, 4.0]

    saved = json.loads(cfg_path.read_text(encoding="utf-8"))
    assert saved["relay_token"] == "extra_rel_qr_paired_123"
    assert saved["user_id"] == "usr_qr_1"
    assert saved["email"] == "qr@yantraos.com"
    assert saved["plan"] == "pro"
    assert saved["is_local_mode"] is False


def test_cmd_connect_with_qr_flag_starts_relay(monkeypatch):
    started: dict = {}

    monkeypatch.setattr(
        "extra.relay.pairing.run_cli_qr_pairing",
        lambda device_name=None: {
            "relay_token": "extra_rel_cli_qr_999",
            "device_id": "dev_cli_qr",
        },
    )
    monkeypatch.setattr(
        "extra.relay.start_relay",
        lambda **kwargs: started.update(kwargs),
    )

    rc = cli.cmd_connect(
        SimpleNamespace(
            elevate=False,
            qr=True,
            hub=None,
            token="anonymous",
            name="StudioPC",
        )
    )
    assert rc == 0
    assert started["token"] == "extra_rel_cli_qr_999"
    assert started["device_id"] == "dev_cli_qr"
    assert started["device_name"] == "StudioPC"
