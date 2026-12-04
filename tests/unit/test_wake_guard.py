from __future__ import annotations

import json
import os
import sys
import threading
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from extra.core.platform import power as power_mod
from extra.core.platform.power import WakeGuardController, get_keep_awake_config
from extra.core.stall_breaker import EmergencyAbortError, StallBreaker


class _FakeWakeCtx:
    entered_threads: list[int] = []
    exited_threads: list[int] = []
    modes: list[str] = []

    def __init__(self, mode_name: str) -> None:
        self.mode_name = mode_name
        self.active = True

    def __enter__(self):
        self.entered_threads.append(threading.get_ident())
        self.modes.append(self.mode_name)
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        self.exited_threads.append(threading.get_ident())
        return False


def test_keep_awake_config_reads_file_and_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cfg_file = tmp_path / "config.json"
    monkeypatch.delenv("EXTRA_KEEP_AWAKE", raising=False)
    monkeypatch.delenv("EXTRA_KEEP_AWAKE_MODE", raising=False)

    default_cfg = get_keep_awake_config(config_path=cfg_file)
    assert default_cfg.enabled is True
    assert default_cfg.relay_keep_awake is False
    assert default_cfg.mode == "running"

    cfg_file.write_text(
        json.dumps({"keep_awake": False, "keep_awake_relay": True, "keep_awake_mode": "presenting"}),
        encoding="utf-8",
    )
    disk_cfg = get_keep_awake_config(config_path=cfg_file)
    assert disk_cfg.enabled is False
    assert disk_cfg.mode == "presenting"

    monkeypatch.setenv("EXTRA_KEEP_AWAKE", "1")
    monkeypatch.setenv("EXTRA_KEEP_AWAKE_MODE", "running")
    env_cfg = get_keep_awake_config(config_path=cfg_file)
    assert env_cfg.enabled is True
    assert env_cfg.relay_keep_awake is True
    assert env_cfg.mode == "running"


def test_wake_guard_single_thread_affinity_and_lease_refcount(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _FakeWakeCtx.entered_threads.clear()
    _FakeWakeCtx.exited_threads.clear()
    _FakeWakeCtx.modes.clear()

    monkeypatch.delenv("EXTRA_KEEP_AWAKE", raising=False)
    monkeypatch.delenv("EXTRA_KEEP_AWAKE_MODE", raising=False)
    cfg_file = tmp_path / "config.json"
    cfg_file.write_text(json.dumps({"keep_awake": True, "keep_awake_mode": "running"}), encoding="utf-8")

    ctrl = WakeGuardController()
    monkeypatch.setattr(ctrl, "_open_wakepy_mode", lambda mode_name: _FakeWakeCtx(mode_name))

    assert ctrl.acquire("task_1", config_path=cfg_file) is True
    st1 = ctrl.get_status()
    assert st1["active"] is True
    assert st1["mode"] == "running"
    assert st1["leases"] == ["task_1"]

    # Second lease escalates to presenting cleanly on same worker thread
    assert ctrl.acquire("task_2", mode="presenting", config_path=cfg_file) is True
    assert ctrl.get_status()["mode"] == "presenting"

    # Releasing from a completely different caller thread still exits on the single worker thread
    release_results: list[bool] = []
    t_rel = threading.Thread(target=lambda: release_results.append(ctrl.release("task_1")))
    t_rel.start()
    t_rel.join(timeout=2.0)
    assert release_results == [True]
    assert ctrl.get_status()["active"] is True
    assert ctrl.get_status()["leases"] == ["task_2"]

    assert ctrl.release("task_2") is True
    final_st = ctrl.get_status()
    assert final_st["active"] is False
    assert final_st["leases"] == []

    # Every __enter__ and __exit__ happened on the exact same dedicated worker thread
    assert len(set(_FakeWakeCtx.entered_threads)) == 1
    assert set(_FakeWakeCtx.entered_threads) == set(_FakeWakeCtx.exited_threads)
    assert _FakeWakeCtx.modes == ["running", "presenting"]


def test_wake_guard_relay_opt_in_and_disabled_config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("EXTRA_KEEP_AWAKE", raising=False)
    cfg_file = tmp_path / "config.json"
    cfg_file.write_text(json.dumps({"keep_awake": True, "keep_awake_relay": False}), encoding="utf-8")

    ctrl = WakeGuardController()
    monkeypatch.setattr(ctrl, "_open_wakepy_mode", lambda mode_name: _FakeWakeCtx(mode_name))

    # Relay is skipped unless keep_awake_relay=True or EXTRA_KEEP_AWAKE=1
    assert ctrl.acquire("relay_tunnel", config_path=cfg_file, is_relay=True) is False
    assert ctrl.get_status()["active"] is False

    cfg_file.write_text(json.dumps({"keep_awake": True, "keep_awake_relay": True}), encoding="utf-8")
    assert ctrl.acquire("relay_tunnel", config_path=cfg_file, is_relay=True) is True
    assert ctrl.get_status()["active"] is True
    assert ctrl.release_all() == 1
    assert ctrl.get_status()["active"] is False


def test_panic_abort_releases_wake_guard(monkeypatch: pytest.MonkeyPatch) -> None:
    fake_guard = MagicMock()
    monkeypatch.setattr(power_mod, "get_wake_guard", lambda: fake_guard)

    sb = StallBreaker()
    sb.is_paused = True
    with pytest.raises(EmergencyAbortError):
        sb.check_safety_abort()

    fake_guard.release_all.assert_called_once()


def test_live_wakepy_activation_and_cleanup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("EXTRA_KEEP_AWAKE", raising=False)
    cfg_file = tmp_path / "config.json"
    cfg_file.write_text(json.dumps({"keep_awake": True, "keep_awake_mode": "running"}), encoding="utf-8")

    ctrl = WakeGuardController()
    try:
        assert ctrl.acquire("live_probe", config_path=cfg_file) is True
        st = ctrl.get_status()
        assert st["leases"] == ["live_probe"]
        assert st["last_error"] is None
        if sys.platform.startswith("linux") and not os.environ.get("DBUS_SESSION_BUS_ADDRESS"):
            # Headless Linux containers (e.g. GitHub Actions) lack a D-Bus sleep inhibitor service
            assert isinstance(st["active"], bool)
        else:
            assert st["active"] is True
    finally:
        ctrl.release_all()
    assert ctrl.get_status()["active"] is False


def test_wake_guard_live_sync_from_config_enables_and_switches_mode(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("EXTRA_KEEP_AWAKE", raising=False)
    monkeypatch.delenv("EXTRA_KEEP_AWAKE_MODE", raising=False)
    cfg_file = tmp_path / "config.json"
    cfg_file.write_text(
        json.dumps({"keep_awake": True, "keep_awake_relay": False, "keep_awake_mode": "running"}),
        encoding="utf-8",
    )

    ctrl = WakeGuardController()
    monkeypatch.setattr(ctrl, "_open_wakepy_mode", lambda mode_name: _FakeWakeCtx(mode_name))

    st = ctrl.sync_from_config(config_path=cfg_file, relay_running=True)
    assert st["active"] is False
    assert st["leases"] == []

    # Flip keep_awake_relay=True while relay is running -> relay_tunnel activates live
    cfg_file.write_text(
        json.dumps({"keep_awake": True, "keep_awake_relay": True, "keep_awake_mode": "running"}),
        encoding="utf-8",
    )
    st = ctrl.sync_from_config(config_path=cfg_file, relay_running=True)
    assert st["active"] is True
    assert st["mode"] == "running"
    assert st["leases"] == ["relay_tunnel"]

    # Switch mode to presenting live -> escalates without dropping lease
    cfg_file.write_text(
        json.dumps({"keep_awake": True, "keep_awake_relay": True, "keep_awake_mode": "presenting"}),
        encoding="utf-8",
    )
    st = ctrl.sync_from_config(config_path=cfg_file, relay_running=True)
    assert st["active"] is True
    assert st["mode"] == "presenting"

    # Disable keep_awake globally -> clears immediately
    cfg_file.write_text(
        json.dumps({"keep_awake": False, "keep_awake_relay": True, "keep_awake_mode": "presenting"}),
        encoding="utf-8",
    )
    st = ctrl.sync_from_config(config_path=cfg_file, relay_running=True)
    assert st["active"] is False
    assert st["leases"] == []


def test_run_relay_loop_manages_relay_wake_guard(monkeypatch: pytest.MonkeyPatch) -> None:
    import asyncio
    import threading

    from extra.relay import client as relay_client

    fake_guard = MagicMock()
    monkeypatch.setattr(power_mod, "get_wake_guard", lambda: fake_guard)

    stop_ev = threading.Event()
    stop_ev.set()

    asyncio.run(relay_client.run_relay_loop(token="extra_rel_test_wake", stop_event=stop_ev))
    fake_guard.acquire.assert_called_once_with("relay_tunnel", is_relay=True)
    fake_guard.release.assert_called_once_with("relay_tunnel")
