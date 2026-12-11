"""
Unit tests for Playwright Thread Affinity Executor, BrowserFastPath lifecycle/PID reaping,
registry eviction, and LiveBrowserSession CDP attach affinity.
"""

from __future__ import annotations

import concurrent.futures
import os
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any, List, Optional
from unittest.mock import MagicMock

import pytest


class _ThreadAffinityError(RuntimeError):
    """Simulates Playwright greenlet.error: Cannot switch to a different thread."""


class _FakeKeyboard:
    def __init__(self, owner_getter: Any, call_log: List[tuple[str, int]]) -> None:
        self._owner_getter = owner_getter
        self._call_log = call_log
        self.pressed: List[str] = []

    def _assert_owner(self, op: str) -> None:
        tid = threading.get_ident()
        self._call_log.append((op, tid))
        owner = self._owner_getter()
        if owner is not None and tid != owner:
            raise _ThreadAffinityError(
                f"greenlet.error: Cannot switch to a different thread ({op}: expected {owner}, got {tid})"
            )

    def press(self, key: str) -> None:
        self._assert_owner("keyboard.press")
        self.pressed.append(key)


class _FakeAffinitizedPage:
    def __init__(self, owner_tid: int, call_log: List[tuple[str, int]]) -> None:
        self._owner_tid = owner_tid
        self._call_log = call_log
        self._url = "https://example.com/start"
        self._closed = False
        self.keyboard = _FakeKeyboard(lambda: self._owner_tid, call_log)
        self.filled: dict[str, str] = {}
        self.clicked: List[str] = []
        self.selected: dict[str, str] = {}

    def _assert_owner(self, op: str) -> int:
        tid = threading.get_ident()
        self._call_log.append((op, tid))
        if tid != self._owner_tid:
            raise _ThreadAffinityError(
                f"greenlet.error: Cannot switch to a different thread ({op}: expected {self._owner_tid}, got {tid})"
            )
        return tid

    @property
    def url(self) -> str:
        self._assert_owner("page.url")
        return self._url

    def is_closed(self) -> bool:
        self._assert_owner("page.is_closed")
        return self._closed

    def goto(self, url: str, **_kwargs: Any) -> SimpleNamespace:
        self._assert_owner("page.goto")
        self._url = url
        return SimpleNamespace(status=200)

    def title(self) -> str:
        self._assert_owner("page.title")
        return "Example Page"

    def content(self) -> str:
        self._assert_owner("page.content")
        return "<html><body><h1>Hello</h1><p>World</p></body></html>"

    def query_selector(self, _selector: str) -> SimpleNamespace:
        self._assert_owner("page.query_selector")
        return SimpleNamespace(inner_html=lambda: "<p>Selected</p>")

    def click(self, selector: str, **_kwargs: Any) -> None:
        self._assert_owner("page.click")
        self.clicked.append(selector)

    def fill(self, selector: str, value: str, **_kwargs: Any) -> None:
        self._assert_owner("page.fill")
        self.filled[selector] = value

    def select_option(self, selector: str, value: str, **_kwargs: Any) -> None:
        self._assert_owner("page.select_option")
        self.selected[selector] = value

    def check(self, selector: str, **_kwargs: Any) -> None:
        self._assert_owner("page.check")
        self.filled[selector] = "checked"

    def uncheck(self, selector: str, **_kwargs: Any) -> None:
        self._assert_owner("page.uncheck")
        self.filled[selector] = "unchecked"

    def evaluate(self, script: str) -> Any:
        self._assert_owner("page.evaluate")
        return f"eval:{script}"

    def eval_on_selector(self, selector: str, _js: str) -> dict[str, str]:
        self._assert_owner("page.eval_on_selector")
        if selector == "#topic":
            return {"tag": "select", "type": "select-one"}
        return {"tag": "input", "type": "text"}

    def eval_on_selector_all(self, _selector: str, _js: str) -> list[Any]:
        self._assert_owner("page.eval_on_selector_all")
        return [{"selector": "#name", "tag": "input", "type": "text", "name": "name", "id": "name"}]

    def screenshot(self, **_kwargs: Any) -> bytes:
        self._assert_owner("page.screenshot")
        return b"fake-jpeg-bytes"

    def wait_for_load_state(self, *_args: Any, **_kwargs: Any) -> None:
        self._assert_owner("page.wait_for_load_state")

    def bring_to_front(self) -> None:
        self._assert_owner("page.bring_to_front")


class _FakeAffinitizedContext:
    def __init__(
        self,
        owner_tid: int,
        call_log: List[tuple[str, int]],
        *,
        page: Optional[_FakeAffinitizedPage] = None,
        close_hook: Optional[Any] = None,
        close_error: Optional[Exception] = None,
    ) -> None:
        self._owner_tid = owner_tid
        self._call_log = call_log
        self._page = page or _FakeAffinitizedPage(owner_tid, call_log)
        self.pages = [self._page]
        self._close_hook = close_hook
        self._close_error = close_error
        self.closed = False

    def _assert_owner(self, op: str) -> None:
        tid = threading.get_ident()
        self._call_log.append((op, tid))
        if tid != self._owner_tid:
            raise _ThreadAffinityError(
                f"greenlet.error: Cannot switch to a different thread ({op}: expected {self._owner_tid}, got {tid})"
            )

    def new_page(self) -> _FakeAffinitizedPage:
        self._assert_owner("context.new_page")
        return self._page

    def close(self) -> None:
        self._assert_owner("context.close")
        if self._close_hook is not None:
            self._close_hook()
        if self._close_error is not None:
            raise self._close_error
        self.closed = True


class _FakeAffinitizedBrowser:
    def __init__(
        self,
        owner_tid: int,
        call_log: List[tuple[str, int]],
        *,
        pid: Optional[int] = None,
        close_hook: Optional[Any] = None,
        close_error: Optional[Exception] = None,
        ctx_close_error: Optional[Exception] = None,
    ) -> None:
        self._owner_tid = owner_tid
        self._call_log = call_log
        self.pid = pid
        self._close_hook = close_hook
        self._close_error = close_error
        self._ctx_close_error = ctx_close_error
        self._ctx = _FakeAffinitizedContext(owner_tid, call_log, close_error=ctx_close_error)
        self.contexts = [self._ctx]
        self.closed = False

    def _assert_owner(self, op: str) -> None:
        tid = threading.get_ident()
        self._call_log.append((op, tid))
        if tid != self._owner_tid:
            raise _ThreadAffinityError(
                f"greenlet.error: Cannot switch to a different thread ({op}: expected {self._owner_tid}, got {tid})"
            )

    def new_context(self, **_kwargs: Any) -> _FakeAffinitizedContext:
        self._assert_owner("browser.new_context")
        return self._ctx

    def close(self) -> None:
        self._assert_owner("browser.close")
        if self._close_hook is not None:
            self._close_hook()
        if self._close_error is not None:
            raise self._close_error
        self.closed = True


class _FakeAffinitizedPlaywright:
    def __init__(
        self,
        call_log: List[tuple[str, int]],
        *,
        browser_pid: Optional[int] = None,
        driver_pid: Optional[int] = None,
        browser_close_hook: Optional[Any] = None,
        browser_close_error: Optional[Exception] = None,
        stop_error: Optional[Exception] = None,
    ) -> None:
        self.owner_tid = threading.get_ident()
        self._call_log = call_log
        self._call_log.append(("pw.start", self.owner_tid))
        self._browser_pid = browser_pid
        self._browser_close_hook = browser_close_hook
        self._browser_close_error = browser_close_error
        self._stop_error = stop_error
        self.stopped = False
        if driver_pid is not None:
            self._impl_obj = SimpleNamespace(
                _connection=SimpleNamespace(_transport=SimpleNamespace(_proc=SimpleNamespace(pid=driver_pid)))
            )
        self.chromium = self

    def _assert_owner(self, op: str) -> None:
        tid = threading.get_ident()
        self._call_log.append((op, tid))
        if tid != self.owner_tid:
            raise _ThreadAffinityError(
                f"greenlet.error: Cannot switch to a different thread ({op}: expected {self.owner_tid}, got {tid})"
            )

    def launch(self, **_kwargs: Any) -> _FakeAffinitizedBrowser:
        self._assert_owner("chromium.launch")
        return _FakeAffinitizedBrowser(
            self.owner_tid,
            self._call_log,
            pid=self._browser_pid,
            close_hook=self._browser_close_hook,
            close_error=self._browser_close_error,
        )

    def launch_persistent_context(self, **_kwargs: Any) -> _FakeAffinitizedContext:
        self._assert_owner("chromium.launch_persistent_context")
        return _FakeAffinitizedContext(self.owner_tid, self._call_log)

    def connect_over_cdp(self, _endpoint: str) -> _FakeAffinitizedBrowser:
        self._assert_owner("chromium.connect_over_cdp")
        return _FakeAffinitizedBrowser(
            self.owner_tid,
            self._call_log,
            pid=self._browser_pid,
            close_hook=self._browser_close_hook,
            close_error=self._browser_close_error,
        )

    def stop(self) -> None:
        self._assert_owner("pw.stop")
        if self._stop_error is not None:
            raise self._stop_error
        self.stopped = True


@pytest.fixture(autouse=True)
def _clean_browser_registry(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    from extra.fastpath import browser as browser_mod

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    browser_mod.close_all_browsers(timeout=1.0)
    yield
    browser_mod.close_all_browsers(timeout=1.0)


def test_browser_parallel_calls_and_pid_cleanup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """
    Verifies:
      1. Concurrent worker threads calling BrowserFastPath & execute_browser_action
         run all Playwright calls and property reads (including _page.url) on the same owner thread.
      2. _browser_registry bounds accumulation and closes evicted executors cleanly.
      3. Stuck close() logs teardown exceptions/timeouts and reaps ONLY owned child PIDs.
    """
    from extra.fastpath import browser as browser_mod

    call_log: List[tuple[str, int]] = []
    created_pws: List[_FakeAffinitizedPlaywright] = []

    def _start_pw() -> _FakeAffinitizedPlaywright:
        pw = _FakeAffinitizedPlaywright(call_log)
        created_pws.append(pw)
        return pw

    monkeypatch.setattr(
        browser_mod,
        "sync_playwright",
        lambda: SimpleNamespace(start=_start_pw),
    )

    # 1) Parallel worker calls through execute_browser_action & BrowserFastPath
    def _worker_task(idx: int) -> dict[str, Any]:
        nav = browser_mod.execute_browser_action("navigate", url=f"https://example.com/item/{idx}")
        content = browser_mod.execute_browser_action("content")
        clicked = browser_mod.execute_browser_action("click", selector=f"#btn-{idx}")
        filled = browser_mod.execute_browser_action("fill", selector="#inp", value=f"val-{idx}")
        settled = browser_mod.execute_browser_action("settle", value="500")
        return {
            "nav": nav,
            "content": content,
            "clicked": clicked,
            "filled": filled,
            "settled": settled,
        }

    with concurrent.futures.ThreadPoolExecutor(max_workers=6) as caller_pool:
        futures = [caller_pool.submit(_worker_task, i) for i in range(12)]
        results = [f.result(timeout=5.0) for f in futures]

    assert len(results) == 12
    for res in results:
        assert res["nav"]["success"] is True
        assert res["content"]["url"].startswith("https://example.com/item/")
        assert "Hello" in res["content"]["content"]
        assert res["clicked"]["success"] is True
        assert res["filled"]["success"] is True
        assert res["settled"]["settled"] is True

    default_inst = browser_mod.get_browser_fastpath()
    owner_tid = default_inst.owner_thread_id
    assert owner_tid is not None
    assert len(created_pws) == 1
    assert {tid for _, tid in call_log} == {owner_tid}
    assert ("page.url", owner_tid) in call_log

    # Closing via execute_browser_action closes executor and unregisters _default_browser
    close_res = browser_mod.execute_browser_action("close")
    assert close_res == {"closed": True}
    assert default_inst.is_closed is True
    assert default_inst.owner_thread_id is None
    assert created_pws[0].stopped is True

    # 2) _browser_registry capacity & eviction closes old executors cleanly
    monkeypatch.setattr(browser_mod, "_MAX_BROWSER_REGISTRY_SIZE", 2)
    monkeypatch.setattr(browser_mod, "_BROWSER_IDLE_TTL_SEC", 60.0)

    evict_pws: List[_FakeAffinitizedPlaywright] = []
    monkeypatch.setattr(
        browser_mod,
        "sync_playwright",
        lambda: SimpleNamespace(
            start=lambda: evict_pws.append(_FakeAffinitizedPlaywright([])) or evict_pws[-1]
        ),
    )

    insts = []
    for i in range(4):
        inst = browser_mod.get_browser_fastpath(headless=True, persist_session=True, profile_dir=f"prof_{i}")
        inst.navigate(f"https://example.com/p/{i}")
        insts.append(inst)

    assert len(browser_mod._browser_registry) == 2
    assert insts[0].is_closed is True
    assert insts[1].is_closed is True
    assert insts[0]._executor.is_started is False
    assert insts[1]._executor.is_started is False
    assert evict_pws[0].stopped is True
    assert evict_pws[1].stopped is True
    assert insts[2].is_closed is False
    assert insts[3].is_closed is False

    closed_cnt = browser_mod.close_all_browsers(timeout=1.0)
    assert closed_cnt == 2
    assert len(browser_mod._browser_registry) == 0
    assert insts[2].is_closed is True
    assert insts[3].is_closed is True

    # 3) Stuck close() logs timeout + reaps ONLY owned child PID (never external PID)
    owned_child_pid = 424242
    external_user_pid = 999999
    terminated_pids: List[int] = []
    killed_pids: List[int] = []
    hang_release = threading.Event()

    class _FakeProc:
        def __init__(self, pid: int) -> None:
            self.pid = pid

        def create_time(self) -> float:
            return 1000.0

        def children(self, recursive: bool = False) -> list[Any]:
            return []

        def terminate(self) -> None:
            terminated_pids.append(self.pid)
            hang_release.set()

        def kill(self) -> None:
            killed_pids.append(self.pid)

    fake_psutil = SimpleNamespace(
        NoSuchProcess=RuntimeError,
        Process=lambda pid: _FakeProc(pid),
        wait_procs=lambda procs, timeout=1.0: (list(procs), []),
    )
    monkeypatch.setattr(browser_mod, "psutil", fake_psutil)

    hung_log: List[tuple[str, int]] = []
    monkeypatch.setattr(
        browser_mod,
        "sync_playwright",
        lambda: SimpleNamespace(
            start=lambda: _FakeAffinitizedPlaywright(
                hung_log,
                browser_pid=owned_child_pid,
                browser_close_hook=lambda: hang_release.wait(timeout=5.0),
                stop_error=RuntimeError("driver stop boom"),
            )
        ),
    )

    stuck = browser_mod.BrowserFastPath(headless=True)
    try:
        stuck.navigate("https://example.com/hung")
        assert owned_child_pid in stuck._owned_pids
        assert external_user_pid not in stuck._owned_pids

        caplog.clear()
        t0 = time.perf_counter()
        stuck.close(timeout=0.15)
        elapsed = time.perf_counter() - t0

        assert elapsed < 1.5
        assert terminated_pids == [owned_child_pid]
        assert external_user_pid not in terminated_pids
        assert os.getpid() not in terminated_pids
        assert any("timed out" in rec.message.lower() for rec in caplog.records)
    finally:
        hang_release.set()


def test_cdp_attach_thread_affinity(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """
    Verifies LiveBrowserSession serializes sync_playwright().start(), page proxy calls,
    form fills, and close() onto a single owner thread and NEVER kills external browser PIDs.
    """
    from extra.fastpath import cdp_attach as cdp_mod

    call_log: List[tuple[str, int]] = []
    external_browser_pid = 777777
    created_pws: List[_FakeAffinitizedPlaywright] = []

    def _start_pw() -> _FakeAffinitizedPlaywright:
        pw = _FakeAffinitizedPlaywright(
            call_log,
            browser_pid=external_browser_pid,
            browser_close_error=RuntimeError("cdp disconnect warning"),
            stop_error=RuntimeError("pw stop warning"),
        )
        created_pws.append(pw)
        return pw

    monkeypatch.setattr(
        cdp_mod,
        "sync_playwright",
        lambda: SimpleNamespace(start=_start_pw),
    )

    kill_attempts: List[int] = []
    monkeypatch.setattr(
        os,
        "kill",
        lambda pid, sig: kill_attempts.append(pid),
    )

    sess = cdp_mod.LiveBrowserSession.attach(endpoint="http://127.0.0.1:9222")
    try:
        owner_tid = sess.owner_thread_id
        assert owner_tid is not None
        assert owner_tid != threading.get_ident()

        def _cross_thread_ops(idx: int) -> tuple[dict[str, Any], dict[str, Any], str, str]:
            # Mimic server.py direct sess.page usage across worker threads
            page = sess.page
            page.goto(f"https://example.com/live/{idx}")
            live_url = page.url
            live_title = page.title()
            snap = sess.snapshot_forms()
            filled = sess.fill_many({"#name": f"Ada-{idx}", "#topic": "bug"}, submit=True)
            clicked = sess.click_selector("#submit")
            eval_res = sess.eval_js("1 + 1")
            assert clicked["success"] is True
            assert eval_res == "eval:1 + 1"
            return snap, filled, live_url, live_title

        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
            futs = [pool.submit(_cross_thread_ops, i) for i in range(8)]
            outs = [f.result(timeout=5.0) for f in futs]

        for snap, filled, live_url, live_title in outs:
            assert snap["success"] is True
            assert filled["success"] is True
            assert filled["submitted"] is True
            assert live_url.startswith("https://example.com/live/")
            assert live_title == "Example Page"

        caplog.clear()
        sess.close(timeout=1.0)
        assert sess.owner_thread_id is None
        assert {tid for _, tid in call_log} == {owner_tid}
        assert ("pw.stop", owner_tid) in call_log
        assert ("browser.close", owner_tid) in call_log
        assert kill_attempts == []
        assert any("failed" in rec.message.lower() for rec in caplog.records)
    finally:
        sess.close(timeout=0.5)


def test_browser_registry_ttl_eviction_and_reopen(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Verifies idle TTL eviction and clean re-creation after execute_browser_action('close')."""
    from extra.fastpath import browser as browser_mod

    pws: List[_FakeAffinitizedPlaywright] = []
    monkeypatch.setattr(
        browser_mod,
        "sync_playwright",
        lambda: SimpleNamespace(start=lambda: pws.append(_FakeAffinitizedPlaywright([])) or pws[-1]),
    )
    monkeypatch.setattr(browser_mod, "_BROWSER_IDLE_TTL_SEC", 0.05)

    first = browser_mod.get_browser_fastpath(headless=False, persist_session=True, profile_dir="ttl_test")
    first.navigate("https://example.com/one")
    first._last_used_at -= 10.0  # Simulate aged idle entry

    second = browser_mod.get_browser_fastpath(headless=False, persist_session=True, profile_dir="ttl_test")
    assert second is not first
    assert first.is_closed is True
    assert pws[0].stopped is True

    # Default browser close + subsequent navigate creates a clean fresh instance
    nav1 = browser_mod.execute_browser_action("navigate", url="https://example.com/a")
    assert nav1["success"] is True
    b1 = browser_mod.get_browser_fastpath()
    browser_mod.execute_browser_action("close")
    assert b1.is_closed is True

    nav2 = browser_mod.execute_browser_action("navigate", url="https://example.com/b")
    assert nav2["success"] is True
    b2 = browser_mod.get_browser_fastpath()
    assert b2 is not b1
    assert b2.is_closed is False


def test_playwright_affinity_executor_timeout_and_shutdown() -> None:
    """Verifies PlayWrightAffinityExecutor bounded shutdown returns False on hung worker without blocking."""
    from extra.fastpath.browser import PlaywrightAffinityExecutor

    ex = PlaywrightAffinityExecutor(name="TestAffinityExec")
    gate = threading.Event()
    started = threading.Event()

    def _hang() -> None:
        started.set()
        gate.wait(timeout=5.0)

    ex.submit(_hang)
    assert started.wait(timeout=1.0)

    t0 = time.perf_counter()
    clean = ex.shutdown(timeout=0.1)
    elapsed = time.perf_counter() - t0
    try:
        assert clean is False
        assert elapsed < 1.0
        assert ex.is_started is False
    finally:
        gate.set()


def test_browser_reaps_driver_children_when_only_driver_pid_known(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verifies _reap_owned_pids expands Playwright driver PID children and ignores mocked PIDs."""
    from extra.fastpath import browser as browser_mod

    # MagicMock pid attributes must be ignored safely
    b = browser_mod.BrowserFastPath(headless=True)
    b._pw = MagicMock()
    b._browser = MagicMock()
    assert b._extract_playwright_pids() == set()

    # Real int driver_pid expands recursive children via psutil
    terminated: List[int] = []

    class _Proc:
        def __init__(self, pid: int, kids: list[int] | None = None) -> None:
            self.pid = pid
            self._kids = kids or []

        def create_time(self) -> float:
            return 500.0

        def children(self, recursive: bool = False) -> list[Any]:
            return [_Proc(k) for k in self._kids]

        def terminate(self) -> None:
            terminated.append(self.pid)

        def kill(self) -> None:
            pass

    driver_pid = 31313
    child_browser_pid = 31314
    fake_psutil = SimpleNamespace(
        NoSuchProcess=RuntimeError,
        Process=lambda pid: _Proc(pid, [child_browser_pid] if pid == driver_pid else []),
        wait_procs=lambda procs, timeout=1.0: (list(procs), []),
    )
    monkeypatch.setattr(browser_mod, "psutil", fake_psutil)

    b2 = browser_mod.BrowserFastPath(headless=True)
    b2._pw = SimpleNamespace(
        _impl_obj=SimpleNamespace(
            _connection=SimpleNamespace(_transport=SimpleNamespace(_proc=SimpleNamespace(pid=driver_pid)))
        )
    )
    b2._record_owned_pids()
    assert driver_pid in b2._owned_pids
    assert child_browser_pid in b2._owned_pids

    reaped = b2._reap_owned_pids()
    assert driver_pid in reaped
    assert child_browser_pid in reaped
    assert set(terminated) == {driver_pid, child_browser_pid}
