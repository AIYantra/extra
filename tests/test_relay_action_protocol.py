"""Tests for A08 desktop relay deduplication, delayed-ack recovery, restart persistence, and cancellation."""

from __future__ import annotations

import asyncio
import json
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from extra.relay import client as relay_client


class _FakeWebSocket:
    def __init__(self, inbound_script, on_send=None):
        self._queue: asyncio.Queue[str] = asyncio.Queue()
        for item in inbound_script:
            self._queue.put_nowait(json.dumps(item))
        self.sent: list[dict] = []
        self._on_send = on_send

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False

    async def recv(self) -> str:
        item = await self._queue.get()
        if item == "__CLOSE__":
            raise ConnectionResetError("simulated disconnect")
        return item

    async def send(self, payload: str) -> None:
        parsed = json.loads(payload)
        self.sent.append(parsed)
        if self._on_send:
            self._on_send(parsed)


def test_a08_desktop_duplicate_frames_delayed_ack_reconnect_and_restart(tmp_path: Path) -> None:
    cache_path = tmp_path / "relay_action_cache.json"
    side_effect_counter = {"count": 0}
    sent_all: list[dict] = []

    async def fake_execute_local_tool(tool_name, tool_args, action_id=None, relay_token=None):
        side_effect_counter["count"] += 1
        return {"success": True, "result": {"count": side_effect_counter["count"], "tool": tool_name}}

    # Session 1: receive 2 duplicate frames for act_dup_1, then disconnect
    ws1_frames = [
        {"action": "execute", "action_id": "act_dup_1", "tool": "extra_click", "arguments": {"x": 10}},
        {"action": "execute", "action_id": "act_dup_1", "tool": "extra_click", "arguments": {"x": 10}},
    ]
    ws1 = _FakeWebSocket(ws1_frames, on_send=sent_all.append)
    stop_evt1 = threading.Event()

    async def _run_session_1():
        orig_wait_for = asyncio.wait_for

        async def fast_wait_for(awaitable, timeout=2.0):
            return await orig_wait_for(awaitable, timeout=0.05)

        def fake_connect(url, **kwargs):
            return ws1

        # Stop shortly after first result is sent
        async def stopper():
            for _ in range(40):
                if len(ws1.sent) >= 1:
                    await asyncio.sleep(0.03)
                    stop_evt1.set()
                    return
                await asyncio.sleep(0.01)
            stop_evt1.set()

        fake_ws_mod = SimpleNamespace(connect=fake_connect, ConnectionClosed=ConnectionResetError)
        with (
            patch.object(Path, "home", return_value=tmp_path),
            patch.dict(sys.modules, {"websockets": fake_ws_mod}),
            patch.object(relay_client, "execute_local_tool", side_effect=fake_execute_local_tool),
            patch("extra.relay.client.asyncio.wait_for", side_effect=fast_wait_for),
        ):
            await asyncio.gather(
                relay_client.run_relay_loop(
                    hub_url="wss://example.invalid",
                    token="extra_rel_a08_test",
                    device_id="dev_a08",
                    device_name="TestPC",
                    reconnect_delay=0.01,
                    stop_event=stop_evt1,
                    dedup_cache_path=cache_path,
                ),
                stopper(),
            )

    asyncio.run(_run_session_1())
    assert side_effect_counter["count"] == 1
    assert len(ws1.sent) == 1
    assert ws1.sent[0]["result"]["result"]["count"] == 1

    # Session 2 (simulated client restart): deliver act_dup_1 again -> served from persistent disk cache
    ws2_frames = [
        {"action": "execute", "action_id": "act_dup_1", "tool": "extra_click", "arguments": {"x": 10}},
    ]
    ws2 = _FakeWebSocket(ws2_frames)
    stop_evt2 = threading.Event()

    async def _run_session_2():
        async def stopper():
            for _ in range(40):
                if len(ws2.sent) >= 1:
                    await asyncio.sleep(0.02)
                    stop_evt2.set()
                    return
                await asyncio.sleep(0.01)
            stop_evt2.set()

        fake_ws_mod = SimpleNamespace(
            connect=lambda url, **kwargs: ws2, ConnectionClosed=ConnectionResetError
        )
        with (
            patch.object(Path, "home", return_value=tmp_path),
            patch.dict(sys.modules, {"websockets": fake_ws_mod}),
            patch.object(relay_client, "execute_local_tool", side_effect=fake_execute_local_tool),
        ):
            await asyncio.gather(
                relay_client.run_relay_loop(
                    hub_url="wss://example.invalid",
                    token="extra_rel_a08_test",
                    device_id="dev_a08",
                    device_name="TestPC",
                    reconnect_delay=0.01,
                    stop_event=stop_evt2,
                    dedup_cache_path=cache_path,
                ),
                stopper(),
            )

    asyncio.run(_run_session_2())
    assert side_effect_counter["count"] == 1  # NEVER re-executed across restart
    assert ws2.sent[0]["action"] == "result"
    assert ws2.sent[0]["deduplicated"] is True
    assert ws2.sent[0]["result"]["result"]["count"] == 1


def test_a08_desktop_cancellation_before_and_during_execution(tmp_path: Path) -> None:
    cache_path = tmp_path / "relay_cancel_cache.json"
    started = asyncio.Event()
    release_exec = asyncio.Event()
    counter = {"count": 0}

    async def slow_execute_local_tool(tool_name, tool_args, action_id=None, relay_token=None):
        counter["count"] += 1
        started.set()
        await release_exec.wait()
        return {"success": True, "result": {"executed": True}}

    ws = _FakeWebSocket(
        [
            # 1. Cancel before execute arrives
            {"action": "cancel", "action_id": "act_pre_cancel"},
            {"action": "execute", "action_id": "act_pre_cancel", "tool": "extra_click", "arguments": {}},
            # 2. Execute slow action, then cancel arrives while in flight
            {"action": "execute", "action_id": "act_inflight"},
        ]
    )
    stop_evt = threading.Event()

    async def _run():
        async def driver():
            await asyncio.wait_for(started.wait(), timeout=2.0)
            ws._queue.put_nowait(json.dumps({"action": "cancel", "action_id": "act_inflight"}))
            for _ in range(50):
                if any(
                    m.get("action") == "cancel_ack" and m.get("action_id") == "act_inflight" for m in ws.sent
                ):
                    break
                await asyncio.sleep(0.01)
            release_exec.set()
            for _ in range(50):
                if any(m.get("action") == "result" and m.get("action_id") == "act_inflight" for m in ws.sent):
                    break
                await asyncio.sleep(0.01)
            stop_evt.set()

        # Put 'tool' on second execute cleanly
        ws._queue = asyncio.Queue()
        ws._queue.put_nowait(json.dumps({"action": "cancel", "action_id": "act_pre_cancel"}))
        ws._queue.put_nowait(
            json.dumps(
                {"action": "execute", "action_id": "act_pre_cancel", "tool": "extra_click", "arguments": {}}
            )
        )
        ws._queue.put_nowait(
            json.dumps(
                {"action": "execute", "action_id": "act_inflight", "tool": "extra_click", "arguments": {}}
            )
        )

        fake_ws_mod = SimpleNamespace(connect=lambda url, **kwargs: ws, ConnectionClosed=ConnectionResetError)
        with (
            patch.object(Path, "home", return_value=tmp_path),
            patch.dict(sys.modules, {"websockets": fake_ws_mod}),
            patch.object(relay_client, "execute_local_tool", side_effect=slow_execute_local_tool),
        ):
            await asyncio.gather(
                relay_client.run_relay_loop(
                    hub_url="wss://example.invalid",
                    token="extra_rel_a08_cancel",
                    device_id="dev_cancel",
                    device_name="TestPC",
                    reconnect_delay=0.01,
                    stop_event=stop_evt,
                    dedup_cache_path=cache_path,
                ),
                driver(),
            )

    asyncio.run(_run())
    assert counter["count"] == 1  # act_pre_cancel NEVER ran

    pre_acks = [
        m for m in ws.sent if m.get("action") == "cancel_ack" and m.get("action_id") == "act_pre_cancel"
    ]
    assert len(pre_acks) == 1
    assert pre_acks[0]["status"] == "canceled"
    assert pre_acks[0]["canceled"] is True
    assert pre_acks[0]["effect_known"] is True

    inflight_acks = [
        m for m in ws.sent if m.get("action") == "cancel_ack" and m.get("action_id") == "act_inflight"
    ]
    assert len(inflight_acks) == 1
    assert inflight_acks[0]["status"] == "completion_unknown"
    assert inflight_acks[0]["canceled"] is False
    assert inflight_acks[0]["effect_known"] is False


def test_a08_dedup_store_prunes_expired_entries(tmp_path: Path) -> None:
    cache_path = tmp_path / "ttl_cache.json"
    store = relay_client.PersistentActionDedupStore(cache_path=cache_path, ttl_sec=0.05)
    store.record("acct1", "dev1", "act_ttl", status="completed", result={"success": True})
    assert store.get("acct1", "dev1", "act_ttl") is not None
    time.sleep(0.08)
    assert store.get("acct1", "dev1", "act_ttl") is None


def test_p01_screenshot_upload_consumes_dynamic_ephemeral_s3_key(tmp_path: Path) -> None:
    from PIL import Image

    img_path = tmp_path / "shot.png"
    Image.new("RGB", (64, 48), color=(12, 34, 56)).save(img_path)

    class _FakeResp:
        status_code = 200

        def json(self):
            return {
                "success": True,
                "action_id": "act_p01",
                "s3_key": "ephemeral-screenshots/usr_abc/act_p01.jpg",
                "image_url": "https://s3.ap-south-1.amazonaws.com/presigned?X-Amz-Signature=deadbeef",
                "expires_in": 180,
            }

    class _FakeSession:
        def __init__(self):
            self.calls = []

        def post(self, url, data=None, headers=None, timeout=6):
            self.calls.append((url, len(data or b""), headers))
            return _FakeResp()

    fake_session = _FakeSession()

    async def _fake_exec(tool_name, args):
        return {"file_path": str(img_path), "distilled_ui": "[WIN: Test]"}

    with (
        patch.object(relay_client, "_CUSTOM_TOOL_EXECUTOR", _fake_exec),
        patch.object(relay_client, "get_upload_session", return_value=fake_session),
    ):
        outcome = asyncio.run(
            relay_client.execute_local_tool(
                "extra_screenshot",
                {},
                action_id="act_p01",
                relay_token="extra_rel_p01",
            )
        )

    assert outcome["success"] is True
    res = outcome["result"]
    assert res["s3_image_key"] == "ephemeral-screenshots/usr_abc/act_p01.jpg"
    assert "X-Amz-Signature=deadbeef" in res["image_url"]
    assert "/screenshots/" not in res["image_url"]
    assert len(fake_session.calls) == 1
    sent_headers = fake_session.calls[0][2]
    assert sent_headers["Authorization"] == "Bearer extra_rel_p01"
    assert sent_headers["X-Extra-Passkey"] == "extra_rel_p01"
