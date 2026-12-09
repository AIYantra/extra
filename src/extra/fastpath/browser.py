"""
Project Extra — Playwright / Edge CDP Browser Fast-Path Engine
Direct semantic DOM extraction and web interaction bypassing visual token waste.
Uses Microsoft Edge (pre-installed on Windows 10/11) via Playwright.
"""

from __future__ import annotations

import atexit
import base64
import concurrent.futures
import html as html_lib
import logging
import os
import re
import signal
import threading
import time
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Set, Tuple, TypeVar, Union

try:
    import psutil
except ImportError:
    psutil = None  # type: ignore[assignment]

try:
    from bs4 import BeautifulSoup
except ImportError:
    BeautifulSoup = None

try:
    from playwright.sync_api import Browser, BrowserContext, Page, sync_playwright
except ImportError:
    Browser = None
    BrowserContext = None
    Page = None
    sync_playwright = None

from extra.core.evolution.api_synthesizer import ApiSynthesizer
from extra.core.scout.cdp_sniffer import CapturedRequest, NetworkSniffer
from extra.core.scout.session_vault import SessionVault

logger = logging.getLogger("extra.fastpath.browser")

_T = TypeVar("_T")
_PRIMITIVE_PASSTHROUGH_TYPES = (
    type(None),
    bool,
    int,
    float,
    str,
    bytes,
    bytearray,
    list,
    dict,
    tuple,
    set,
    frozenset,
)

DEFAULT_PLAYWRIGHT_SHUTDOWN_TIMEOUT_SEC = 3.0
_MAX_BROWSER_REGISTRY_SIZE = 8
_BROWSER_IDLE_TTL_SEC = 900.0


def _shutdown_executor_nonblocking(
    executor: concurrent.futures.ThreadPoolExecutor,
) -> None:
    """Shuts down a ThreadPoolExecutor without blocking on stuck tasks."""
    try:
        executor.shutdown(wait=False, cancel_futures=True)
    except TypeError:
        executor.shutdown(wait=False)


class PlaywrightAffinityExecutor:
    """
    Single-owner-thread executor for Playwright sync API calls.

    Playwright's sync API binds its greenlet dispatcher to the thread that calls
    ``sync_playwright().start()``. Dispatching subsequent calls, property reads,
    or teardown from any other worker thread raises
    ``greenlet.error: Cannot switch to a different thread``.

    Mirrors ``ScreenCaptureEngine``'s ``ThreadPoolExecutor(max_workers=1)`` pattern
    with same-thread reentrancy and bounded ``shutdown(timeout=...)`` recovery.
    """

    def __init__(self, name: str = "ExtraPlaywrightWorker") -> None:
        self._name = name
        self._lock = threading.Lock()
        self._executor: Optional[concurrent.futures.ThreadPoolExecutor] = None
        self._owner_thread_id: Optional[int] = None
        self._owner_thread: Optional[threading.Thread] = None

    @property
    def owner_thread_id(self) -> Optional[int]:
        """Thread ident of the single Playwright owner worker, or None if not started."""
        return self._owner_thread_id

    @property
    def is_started(self) -> bool:
        """True when a single-worker executor currently exists."""
        with self._lock:
            return self._executor is not None

    def is_owner_thread(self) -> bool:
        """Returns True if the current caller is already running on the owner thread."""
        tid = self._owner_thread_id
        return tid is not None and threading.get_ident() == tid

    def _ensure_executor_locked(self) -> concurrent.futures.ThreadPoolExecutor:
        if self._executor is None:
            self._owner_thread_id = None
            self._owner_thread = None
            self._executor = concurrent.futures.ThreadPoolExecutor(
                max_workers=1,
                thread_name_prefix=self._name,
            )
        return self._executor

    def submit(
        self,
        fn: Callable[..., _T],
        *args: Any,
        **kwargs: Any,
    ) -> concurrent.futures.Future[_T]:
        """Submits a callable onto the dedicated Playwright owner thread."""
        with self._lock:
            executor = self._ensure_executor_locked()

            def _wrapped() -> _T:
                if self._owner_thread_id is None:
                    self._owner_thread_id = threading.get_ident()
                    self._owner_thread = threading.current_thread()
                return fn(*args, **kwargs)

            return executor.submit(_wrapped)

    def run(
        self,
        fn: Callable[..., _T],
        *args: Any,
        timeout: Optional[float] = None,
        **kwargs: Any,
    ) -> _T:
        """
        Executes ``fn(*args, **kwargs)`` synchronously on the single owner thread.
        Re-entrant when already invoked from the owner thread.
        """
        if self.is_owner_thread():
            return fn(*args, **kwargs)
        future = self.submit(fn, *args, **kwargs)
        return future.result(timeout=timeout)

    def shutdown(self, timeout: float = DEFAULT_PLAYWRIGHT_SHUTDOWN_TIMEOUT_SEC) -> bool:
        """
        Shuts down the owner executor with a bounded join timeout.
        Returns True if the owner thread exited cleanly (or was never started),
        or False if the worker remained blocked past ``timeout``.
        """
        with self._lock:
            executor = self._executor
            owner_thread = self._owner_thread
            self._executor = None
            self._owner_thread_id = None
            self._owner_thread = None
            if executor is None:
                return True
            _shutdown_executor_nonblocking(executor)

        if owner_thread is not None and owner_thread is not threading.current_thread():
            owner_thread.join(timeout=max(0.0, float(timeout)))
            return not owner_thread.is_alive()
        return True


def _should_wrap_affinity_object(value: Any) -> bool:
    if isinstance(value, _AffinityObjectProxy):
        return False
    return not isinstance(value, _PRIMITIVE_PASSTHROUGH_TYPES)


class _AffinityObjectProxy:
    """
    Transparent thread-affinity proxy for Playwright objects (e.g. Page, Keyboard, Response).
    Routes attribute/property reads and method calls onto ``PlaywrightAffinityExecutor``.
    """

    def __init__(self, target: Any, executor: PlaywrightAffinityExecutor) -> None:
        object.__setattr__(self, "_target", target)
        object.__setattr__(self, "_executor", executor)

    def __getattr__(self, name: str) -> Any:
        target = object.__getattribute__(self, "_target")
        executor = object.__getattribute__(self, "_executor")
        attr = executor.run(getattr, target, name)
        if callable(attr):

            def _wrapped(*args: Any, **kwargs: Any) -> Any:
                res = executor.run(attr, *args, **kwargs)
                if _should_wrap_affinity_object(res):
                    return _AffinityObjectProxy(res, executor)
                return res

            return _wrapped
        if _should_wrap_affinity_object(attr):
            return _AffinityObjectProxy(attr, executor)
        return attr

    def __setattr__(self, name: str, value: Any) -> None:
        target = object.__getattribute__(self, "_target")
        executor = object.__getattribute__(self, "_executor")
        executor.run(setattr, target, name, value)

    def __repr__(self) -> str:
        target = object.__getattribute__(self, "_target")
        return f"<_AffinityObjectProxy target={target!r}>"


_DEFAULT_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36"
)


def _get_extra_root_dir() -> Path:
    """Returns the canonical ~/.extra root directory."""
    return (Path.home() / ".extra").resolve()


def get_default_browser_profile_dir() -> Path:
    """Returns Extra's dedicated isolated persistent browser profile (~/.extra/browser_profile)."""
    return Path.home() / ".extra" / "browser_profile"


def _resolve_safe_profile_dir(profile_dir: Optional[Union[str, Path]]) -> Path:
    """
    Resolves an isolated browser profile directory safely constrained under ~/.extra.
    Prevents path traversal or escaping into personal browser/system directories.
    """
    extra_root = _get_extra_root_dir()
    if profile_dir is None or str(profile_dir).strip() == "":
        return get_default_browser_profile_dir().resolve()
    raw_str = str(profile_dir).strip()
    cand = Path(raw_str)
    if ".." in cand.parts:
        raise ValueError(f"Invalid profile_dir '{profile_dir}': path traversal is forbidden.")
    resolved = cand.resolve() if cand.is_absolute() else (extra_root / cand).resolve()
    try:
        resolved.relative_to(extra_root)
    except ValueError as exc:
        raise ValueError(
            f"profile_dir '{profile_dir}' escapes allowed isolated root '{extra_root}'."
        ) from exc
    return resolved


def _validate_safe_url(url: str) -> None:
    """Blocks local file:// URLs that point outside ~/.extra."""
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme.lower() != "file":
        return
    if parsed.netloc and parsed.netloc.lower() not in ("", "localhost"):
        raise ValueError(f"Blocked remote/UNC file:// URL: {url}")
    local_path = urllib.request.url2pathname(urllib.parse.unquote(parsed.path))
    resolved = Path(local_path).resolve()
    extra_root = _get_extra_root_dir()
    try:
        resolved.relative_to(extra_root)
    except ValueError as exc:
        raise ValueError(
            f"Blocked file:// navigation outside isolated directory '{extra_root}': {url}"
        ) from exc


class BrowserFastPath:
    """
    Playwright-powered browser fast-path manager.
    Supports both ephemeral isolated contexts (default) and opt-in persistent
    sessions isolated inside ~/.extra/browser_profile without touching personal browser profiles.
    All Playwright calls, property reads, and teardown run on a single owned thread
    via ``PlaywrightAffinityExecutor``.
    """

    def __init__(
        self,
        headless: bool = True,
        persist_session: bool = False,
        profile_dir: Optional[Union[str, Path]] = None,
    ) -> None:
        self.headless = headless
        self.persist_session = bool(persist_session)
        self.profile_dir = _resolve_safe_profile_dir(profile_dir) if profile_dir is not None else None
        self._pw = None
        self._browser: Optional[Browser] = None
        self._context: Optional[BrowserContext] = None
        self._page: Optional[Page] = None
        self._sniffer: Optional[NetworkSniffer] = None
        self._last_captured: List[CapturedRequest] = []
        self._executor = PlaywrightAffinityExecutor(name="ExtraBrowserWorker")
        self._owned_pids: Dict[int, Optional[float]] = {}
        self._state_lock = threading.Lock()
        self._last_used_at: float = time.monotonic()
        self._in_flight: int = 0
        self._closed: bool = False

    @property
    def owner_thread_id(self) -> Optional[int]:
        """Thread ident of the single Playwright owner thread, or None if not started."""
        return self._executor.owner_thread_id

    @property
    def is_closed(self) -> bool:
        """True once close() has been called and before any subsequent re-open."""
        return self._closed

    def _touch(self) -> None:
        with self._state_lock:
            self._last_used_at = time.monotonic()

    def _run_affinitized(self, fn: Callable[..., _T], *args: Any, **kwargs: Any) -> _T:
        with self._state_lock:
            self._closed = False
            self._in_flight += 1
            self._last_used_at = time.monotonic()
        try:
            return self._executor.run(fn, *args, **kwargs)
        finally:
            with self._state_lock:
                self._in_flight = max(0, self._in_flight - 1)
                self._last_used_at = time.monotonic()

    @staticmethod
    def _valid_child_pid(candidate: Any) -> Optional[int]:
        if isinstance(candidate, int) and not isinstance(candidate, bool):
            if candidate > 0 and candidate != os.getpid() and candidate != os.getppid():
                return candidate
        return None

    def _snapshot_child_pids(self) -> Set[int]:
        if psutil is None:
            return set()
        try:
            return {
                p.pid
                for p in psutil.Process(os.getpid()).children(recursive=True)
                if self._valid_child_pid(p.pid) is not None
            }
        except Exception as ex:
            logger.debug("Unable to snapshot child PIDs: %s", ex)
            return set()

    def _extract_playwright_pids(self) -> Set[int]:
        """Extracts driver and browser child PIDs owned strictly by this BrowserFastPath instance."""
        pids: Set[int] = set()
        roots: List[Any] = [self._pw, self._browser, self._context]

        # Inspect Playwright's PipeTransport driver subprocess if present
        if self._pw is not None:
            impl = getattr(self._pw, "_impl_obj", None)
            conn = getattr(impl, "_connection", None) if impl is not None else None
            transport = getattr(conn, "_transport", None) if conn is not None else None
            proc = getattr(transport, "_proc", None) if transport is not None else None
            driver_pid = self._valid_child_pid(getattr(proc, "pid", None))
            if driver_pid is not None:
                pids.add(driver_pid)

        for obj in roots:
            if obj is None:
                continue
            for attr in ("pid", "_pid"):
                pid_val = self._valid_child_pid(getattr(obj, attr, None))
                if pid_val is not None:
                    pids.add(pid_val)
            proc_obj = getattr(obj, "process", None)
            if proc_obj is not None and not callable(proc_obj):
                pid_val = self._valid_child_pid(getattr(proc_obj, "pid", None))
                if pid_val is not None:
                    pids.add(pid_val)

        if psutil is not None and pids:
            expanded: Set[int] = set(pids)
            for pid in list(pids):
                try:
                    for child in psutil.Process(pid).children(recursive=True):
                        if self._valid_child_pid(child.pid) is not None:
                            expanded.add(child.pid)
                except Exception:
                    continue
            return expanded
        return pids

    def _record_owned_pids(self, pre_launch_pids: Optional[Set[int]] = None) -> None:
        """Records owned child PIDs (with creation timestamps to prevent PID-reuse collisions)."""
        discovered = self._extract_playwright_pids()
        if not discovered and pre_launch_pids is not None:
            # Fallback when Playwright transport internals are unavailable: record only new children
            # spawned during our launch window.
            post_pids = self._snapshot_child_pids()
            discovered = post_pids - pre_launch_pids

        for pid in discovered:
            if pid in self._owned_pids:
                continue
            ct: Optional[float] = None
            if psutil is not None:
                try:
                    ct = psutil.Process(pid).create_time()
                except Exception:
                    ct = None
            self._owned_pids[pid] = ct

    def _reap_owned_pids(self) -> List[int]:
        """Terminates and kills ONLY orphaned child PIDs tracked by this BrowserFastPath."""
        if not self._owned_pids:
            return []
        reaped: List[int] = []
        items = list(self._owned_pids.items())
        self._owned_pids.clear()

        if psutil is not None:
            procs_to_wait: List[Any] = []
            seen_pids: Set[int] = set()
            for pid, expected_ct in items:
                if self._valid_child_pid(pid) is None:
                    continue
                try:
                    proc = psutil.Process(pid)
                    if expected_ct is not None and abs(proc.create_time() - expected_ct) > 1.0:
                        logger.debug("Skipping PID %d during reap: creation time mismatch (PID reused).", pid)
                        continue
                    targets = [proc]
                    try:
                        targets.extend(proc.children(recursive=True))
                    except Exception:
                        pass
                    for target in targets:
                        if target.pid in seen_pids or self._valid_child_pid(target.pid) is None:
                            continue
                        seen_pids.add(target.pid)
                        try:
                            target.terminate()
                            procs_to_wait.append(target)
                            reaped.append(target.pid)
                        except psutil.NoSuchProcess:
                            continue
                        except Exception as ex:
                            logger.warning("Failed terminating owned browser PID %d: %s", target.pid, ex)
                except psutil.NoSuchProcess:
                    continue
                except Exception as ex:
                    logger.warning("Failed inspecting owned browser PID %d: %s", pid, ex)

            if procs_to_wait:
                _, alive = psutil.wait_procs(procs_to_wait, timeout=1.0)
                for survivor in alive:
                    try:
                        survivor.kill()
                    except psutil.NoSuchProcess:
                        continue
                    except Exception as ex:
                        logger.warning("Failed force-killing owned browser PID %d: %s", survivor.pid, ex)
        else:
            for pid, _ in items:
                if self._valid_child_pid(pid) is None:
                    continue
                try:
                    os.kill(pid, signal.SIGTERM)
                    reaped.append(pid)
                except ProcessLookupError:
                    continue
                except Exception as ex:
                    logger.warning("Failed signaling owned browser PID %d: %s", pid, ex)

        if reaped:
            logger.warning("Reaped orphaned BrowserFastPath child PID(s): %s", reaped)
        return reaped

    def _is_os_profile_locked(self, target_dir: Optional[Path]) -> bool:
        """Checks whether Chromium's Windows `lockfile` is actively locked by another running process."""
        if target_dir is None or not target_dir.is_dir():
            return False
        lockfile = target_dir / "lockfile"
        if lockfile.exists():
            try:
                with open(lockfile, "r+b"):
                    return False
            except (PermissionError, OSError):
                return True
        return False

    def _is_profile_lock_error(self, exc: Exception, target_dir: Optional[Path] = None) -> bool:
        msg = str(exc).lower()
        if any(
            tok in msg
            for tok in (
                "singletonlock",
                "processsingleton",
                "profile is already in use",
                "user data directory is already in use",
                "already running",
            )
        ):
            return True
        if target_dir is not None and ("exitcode=21" in msg or "has been closed" in msg):
            return self._is_os_profile_locked(target_dir)
        return False

    def _launch_context(self) -> None:
        channels: Tuple[Optional[str], ...] = ("msedge", "chrome", None)
        last_err: Optional[Exception] = None

        if self.persist_session:
            target_dir = _resolve_safe_profile_dir(self.profile_dir)
            target_dir.mkdir(parents=True, exist_ok=True)
            ctx_kwargs: Dict[str, Any] = {
                "headless": self.headless,
                "viewport": {"width": 1280, "height": 800},
                "user_agent": _DEFAULT_UA,
            }
            for ch in channels:
                try:
                    kwargs = dict(ctx_kwargs, channel=ch) if ch else dict(ctx_kwargs)
                    self._context = self._pw.chromium.launch_persistent_context(
                        user_data_dir=str(target_dir), **kwargs
                    )
                    last_err = None
                    break
                except Exception as ex:
                    if self._is_profile_lock_error(ex, target_dir=target_dir):
                        raise RuntimeError(
                            f"Isolated persistent browser profile '{target_dir}' is locked by another process."
                        ) from ex
                    last_err = ex

            if last_err is not None or self._context is None:
                raise last_err or RuntimeError("Failed to launch persistent browser context.")

            self._browser = getattr(self._context, "browser", None)
            pages = getattr(self._context, "pages", []) or []
            self._page = pages[0] if pages else self._context.new_page()
            return

        # Default ephemeral isolated incognito-like session (never shares cookies/locks)
        for ch in channels:
            try:
                self._browser = (
                    self._pw.chromium.launch(channel=ch, headless=self.headless)
                    if ch
                    else self._pw.chromium.launch(headless=self.headless)
                )
                last_err = None
                break
            except Exception as ex:
                last_err = ex

        if last_err is not None or self._browser is None:
            raise last_err or RuntimeError("Failed to launch headless browser.")

        self._context = self._browser.new_context(
            viewport={"width": 1280, "height": 800},
            user_agent=_DEFAULT_UA,
        )
        self._page = self._context.new_page()

    def _ensure_page_on_owner(self) -> Page:
        """Initializes browser and returns active page (must run on owner thread)."""
        if self._page is None or self._page.is_closed():
            if sync_playwright is None:
                raise RuntimeError("Playwright is not installed. Install with: pip install playwright")
            pre_pids = self._snapshot_child_pids()
            try:
                if self._pw is None:
                    self._pw = sync_playwright().start()
                self._launch_context()
            finally:
                self._record_owned_pids(pre_launch_pids=pre_pids)
        return self._page

    def _ensure_page(self) -> Page:
        """Initializes browser and returns active page on the dedicated owner thread."""
        try:
            return self._run_affinitized(self._ensure_page_on_owner)
        except Exception:
            self.close()
            raise

    def _navigate_on_owner(self, url: str, wait_until: str) -> Dict[str, Any]:
        t0 = time.perf_counter()
        page = self._ensure_page()
        response = page.goto(url, wait_until=wait_until, timeout=30000)
        duration_ms = (time.perf_counter() - t0) * 1000.0
        status = response.status if response else 200
        title = page.title()
        return {
            "success": True,
            "url": page.url,
            "title": title,
            "status": status,
            "duration_ms": round(duration_ms, 2),
        }

    def navigate(self, url: str, wait_until: str = "domcontentloaded") -> Dict[str, Any]:
        """Navigates to a destination URL and returns page metadata."""
        if not url.startswith(("http://", "https://", "file://", "data:", "about:")):
            url = f"https://{url}"

        _validate_safe_url(url)
        return self._run_affinitized(self._navigate_on_owner, url, wait_until)

    def _fetch_html_on_owner(self, selector: Optional[str]) -> str:
        page = self._ensure_page()
        if selector:
            element = page.query_selector(selector)
            return element.inner_html() if element else ""
        return page.content()

    def get_current_url(self) -> str:
        """Reads the current page URL safely on the Playwright owner thread."""
        if self._page is None and not self._executor.is_started:
            return ""
        return self._run_affinitized(lambda: self._page.url if self._page else "")

    def get_content(
        self, selector: Optional[str] = None, as_markdown: bool = True, max_length: int = 8000
    ) -> str:
        """
        Extracts clean, readable semantic content from the page.
        Strips script, style, and advert noise using BeautifulSoup.
        """
        html = self._run_affinitized(self._fetch_html_on_owner, selector)

        if not html:
            return ""

        if BeautifulSoup is None:
            stripped = re.sub(
                r"<(script|style|noscript|svg|iframe)[^>]*>.*?</\1>",
                " ",
                html,
                flags=re.IGNORECASE | re.DOTALL,
            )
            stripped = re.sub(r"<[^>]+>", "\n", stripped)
            content = "\n".join(
                line.strip() for line in html_lib.unescape(stripped).splitlines() if line.strip()
            )
            if len(content) > max_length:
                content = (
                    content[:max_length]
                    + f"\n\n... [Truncated: {len(content) - max_length} additional characters]"
                )
            return content

        soup = BeautifulSoup(html, "html.parser")

        # Strip uninformative elements
        for tag in soup(["script", "style", "noscript", "svg", "iframe"]):
            tag.decompose()

        if as_markdown:
            # Extract structured text with headings and links
            lines = []
            for el in soup.find_all(["h1", "h2", "h3", "h4", "p", "li", "a", "button"]):
                text = el.get_text(strip=True)
                if not text:
                    continue

                if el.name == "h1":
                    lines.append(f"\n# {text}\n")
                elif el.name == "h2":
                    lines.append(f"\n## {text}\n")
                elif el.name == "h3":
                    lines.append(f"\n### {text}\n")
                elif el.name == "li":
                    lines.append(f"- {text}")
                elif el.name == "a" and el.get("href"):
                    href = el.get("href")
                    if href.startswith("http"):
                        lines.append(f"[{text}]({href})")
                else:
                    lines.append(text)

            content = "\n".join(lines)
        else:
            content = soup.get_text(separator="\n", strip=True)

        if len(content) > max_length:
            content = (
                content[:max_length]
                + f"\n\n... [Truncated: {len(content) - max_length} additional characters]"
            )

        return content

    def _click_on_owner(self, selector: str) -> Dict[str, Any]:
        page = self._ensure_page()
        t0 = time.perf_counter()
        page.click(selector, timeout=10000)
        duration_ms = (time.perf_counter() - t0) * 1000.0

        return {
            "success": True,
            "selector": selector,
            "duration_ms": round(duration_ms, 2),
            "current_url": page.url,
        }

    def click(self, selector: str) -> Dict[str, Any]:
        """Clicks an element matching CSS or XPath selector."""
        return self._run_affinitized(self._click_on_owner, selector)

    def _fill_on_owner(self, selector: str, value: str) -> Dict[str, Any]:
        page = self._ensure_page()
        t0 = time.perf_counter()
        page.fill(selector, value, timeout=10000)
        duration_ms = (time.perf_counter() - t0) * 1000.0

        return {
            "success": True,
            "selector": selector,
            "value_length": len(value),
            "duration_ms": round(duration_ms, 2),
        }

    def fill(self, selector: str, value: str) -> Dict[str, Any]:
        """Fills an input, textarea, or contenteditable field."""
        return self._run_affinitized(self._fill_on_owner, selector, value)

    def _evaluate_on_owner(self, script: str) -> Any:
        page = self._ensure_page()
        return page.evaluate(script)

    def evaluate(self, script: str) -> Any:
        """Executes custom JavaScript inside page context."""
        return self._run_affinitized(self._evaluate_on_owner, script)

    def _screenshot_base64_on_owner(self) -> str:
        page = self._ensure_page()
        png_bytes = page.screenshot(type="jpeg", quality=80)
        return base64.b64encode(png_bytes).decode("utf-8")

    def screenshot_base64(self) -> str:
        """Captures page screenshot and returns base64 encoded JPEG."""
        return self._run_affinitized(self._screenshot_base64_on_owner)

    def _start_sniffing_on_owner(self) -> Dict[str, Any]:
        page = self._ensure_page()
        if self._sniffer is None:
            self._sniffer = NetworkSniffer()
        self._sniffer.attach_to_page(page)
        return {"success": True, "status": "sniffing_active", "url": page.url}

    def start_sniffing(self) -> Dict[str, Any]:
        """Starts intercepting and recording API network traffic on the active page."""
        return self._run_affinitized(self._start_sniffing_on_owner)

    def _stop_sniffing_on_owner(self) -> Dict[str, Any]:
        if self._sniffer is None or not self._sniffer.is_active:
            return {"success": False, "error": "Sniffer is not active."}
        self._last_captured = self._sniffer.detach()
        mutations = [r.to_dict() for r in self._last_captured if r.is_api and r.is_mutation]
        return {
            "success": True,
            "total_captured": len(self._last_captured),
            "mutations_count": len(mutations),
            "mutations": mutations[:10],
        }

    def stop_sniffing(self) -> Dict[str, Any]:
        """Stops network interception and returns a summary of captured mutations."""
        if not self._executor.is_started and (self._sniffer is None or not self._sniffer.is_active):
            return {"success": False, "error": "Sniffer is not active."}
        return self._run_affinitized(self._stop_sniffing_on_owner)

    def _synthesize_api_on_owner(self, service_name: str, action_name: str) -> Dict[str, Any]:
        if not self._last_captured and self._sniffer and self._sniffer.is_active:
            self._stop_sniffing_on_owner()

        mutations = [r for r in self._last_captured if r.is_api and r.is_mutation]
        if not mutations:
            return {
                "success": False,
                "error": "No mutating API requests found in captured trace. Interact with the website first.",
            }

        target_mutation = mutations[-1]
        session = SessionVault.assemble_session(self._context, self._last_captured, target_mutation.url)
        code = ApiSynthesizer.synthesize_fastpath_module(
            service_name=service_name,
            action_name=action_name,
            captured_request=target_mutation,
            session=session,
        )
        saved_path = ApiSynthesizer.save_fastpath_file(code, service_name)

        return {
            "success": True,
            "service_name": service_name,
            "action_name": action_name,
            "fastpath_file": str(saved_path),
            "endpoint": target_mutation.url,
            "method": target_mutation.method,
            "session_summary": session.to_redacted_dict(),
        }

    def synthesize_api(self, service_name: str, action_name: str = "execute_action") -> Dict[str, Any]:
        """Synthesizes a standalone Python fast-path client from captured API mutations."""
        if not self._executor.is_started and not self._last_captured and self._sniffer is None:
            return {
                "success": False,
                "error": "No mutating API requests found in captured trace. Interact with the website first.",
            }
        return self._run_affinitized(self._synthesize_api_on_owner, service_name, action_name)

    def _wait_for_settle_on_owner(
        self, timeout_ms: int = 3000, wait_for_network: bool = True
    ) -> Dict[str, Any]:
        t0 = time.perf_counter()
        page = self._ensure_page()
        try:
            page.wait_for_load_state("domcontentloaded", timeout=timeout_ms)
            if wait_for_network:
                try:
                    page.wait_for_load_state("networkidle", timeout=min(1500, timeout_ms))
                except Exception as ex:
                    logger.debug("Network idle settle wait finished with note: %s", ex)
            dur = (time.perf_counter() - t0) * 1000.0
            return {
                "success": True,
                "settled": True,
                "duration_ms": round(dur, 2),
                "url": page.url,
                "title": page.title(),
            }
        except Exception as ex:
            dur = (time.perf_counter() - t0) * 1000.0
            return {
                "success": False,
                "settled": False,
                "duration_ms": round(dur, 2),
                "error": str(ex),
            }

    def wait_for_settle(self, timeout_ms: int = 3000, wait_for_network: bool = True) -> Dict[str, Any]:
        """
        Tier 2 Web Settle Hook: Waits for DOM stability and network quiescence in < 10ms-30ms.
        """
        return self._run_affinitized(self._wait_for_settle_on_owner, timeout_ms, wait_for_network)

    def _close_resources_on_owner(self) -> bool:
        """Closes Playwright objects on owner thread. Returns True if clean, False on errors."""
        had_error = False
        if self._sniffer and self._sniffer.is_active:
            try:
                self._sniffer.detach()
            except Exception as ex:
                had_error = True
                logger.warning("Failed detaching NetworkSniffer during BrowserFastPath close: %s", ex)
            self._sniffer = None

        if self._context:
            try:
                self._context.close()
            except Exception as ex:
                had_error = True
                logger.warning("Failed closing BrowserContext during BrowserFastPath close: %s", ex)
            self._context = None

        if self._browser:
            try:
                self._browser.close()
            except Exception as ex:
                had_error = True
                logger.warning("Failed closing Browser during BrowserFastPath close: %s", ex)
            self._browser = None
        self._page = None

        if self._pw:
            try:
                self._pw.stop()
            except Exception as ex:
                had_error = True
                logger.warning("Failed stopping Playwright driver during BrowserFastPath close: %s", ex)
            self._pw = None

        return not had_error

    def close(self, timeout: float = DEFAULT_PLAYWRIGHT_SHUTDOWN_TIMEOUT_SEC) -> None:
        """
        Closes browser session and Playwright driver on the owner thread.
        Logs any teardown errors and reaps ONLY owned orphaned child PIDs if graceful close times out.
        """
        _unregister_browser_instance(self)
        with self._state_lock:
            self._closed = True

        self._record_owned_pids()
        deadline = time.monotonic() + max(0.0, float(timeout))
        timed_out = False
        teardown_had_error = False

        if self._executor.is_started:
            try:
                clean_close = self._executor.run(self._close_resources_on_owner, timeout=timeout)
                if not clean_close:
                    teardown_had_error = True
            except (concurrent.futures.TimeoutError, TimeoutError) as ex:
                timed_out = True
                logger.warning(
                    "BrowserFastPath graceful close timed out after %.2fs; reaping owned child PIDs: %s",
                    timeout,
                    ex,
                )
                # Reap stuck child browser/driver immediately so blocked pipe I/O can unblock.
                self._reap_owned_pids()
            except Exception as ex:
                teardown_had_error = True
                logger.warning("BrowserFastPath graceful close failed: %s", ex)

            remaining = max(0.0, deadline - time.monotonic())
            clean_shutdown = self._executor.shutdown(timeout=remaining)
            if not clean_shutdown:
                timed_out = True
                logger.warning(
                    "BrowserFastPath PlaywrightAffinityExecutor did not exit within %.2fs.",
                    timeout,
                )
        else:
            if not self._close_resources_on_owner():
                teardown_had_error = True
            if not self._executor.shutdown(timeout=timeout):
                timed_out = True

        if timed_out or teardown_had_error:
            self._reap_owned_pids()
        else:
            self._owned_pids.clear()

        self._sniffer = None
        self._context = None
        self._browser = None
        self._page = None
        self._pw = None


# Shared singleton browser instances keyed by (headless, persist_session, canonical_profile_dir)
_default_browser: Optional[BrowserFastPath] = None
_browser_registry: Dict[Tuple[bool, bool, str], BrowserFastPath] = {}
_registry_lock = threading.Lock()


def _unregister_browser_instance(inst: BrowserFastPath) -> None:
    global _default_browser
    with _registry_lock:
        if _default_browser is inst:
            _default_browser = None
        stale_keys = [k for k, v in _browser_registry.items() if v is inst]
        for k in stale_keys:
            _browser_registry.pop(k, None)


def _is_browser_stale(inst: BrowserFastPath, now: float, idle_ttl: float) -> bool:
    with inst._state_lock:
        if inst._closed:
            return True
        if inst._in_flight > 0:
            return False
        if idle_ttl > 0 and (now - inst._last_used_at) > idle_ttl:
            return True
    return False


def close_all_browsers(timeout: float = DEFAULT_PLAYWRIGHT_SHUTDOWN_TIMEOUT_SEC) -> int:
    """Closes all tracked BrowserFastPath instances (default + registry) and clears registry."""
    global _default_browser
    to_close: List[BrowserFastPath] = []
    with _registry_lock:
        if _default_browser is not None:
            to_close.append(_default_browser)
            _default_browser = None
        to_close.extend(_browser_registry.values())
        _browser_registry.clear()

    closed = 0
    for inst in to_close:
        try:
            inst.close(timeout=timeout)
            closed += 1
        except Exception as ex:
            logger.warning("Failed closing BrowserFastPath during close_all_browsers: %s", ex)
    return closed


atexit.register(close_all_browsers)


def get_browser_fastpath(
    headless: bool = True,
    persist_session: bool = False,
    profile_dir: Optional[Union[str, Path]] = None,
) -> BrowserFastPath:
    """Returns or initializes the shared BrowserFastPath instance, evicting stale/excess entries."""
    global _default_browser
    to_close: List[BrowserFastPath] = []
    now = time.monotonic()

    with _registry_lock:
        if not persist_session and profile_dir is None and headless is True:
            if _default_browser is not None and _is_browser_stale(
                _default_browser, now, _BROWSER_IDLE_TTL_SEC
            ):
                to_close.append(_default_browser)
                _default_browser = None
            if _default_browser is None:
                _default_browser = BrowserFastPath(headless=True, persist_session=False)
            _default_browser._touch()
            selected = _default_browser
        else:
            if profile_dir is not None:
                canonical_dir = str(_resolve_safe_profile_dir(profile_dir))
            elif persist_session:
                canonical_dir = str(get_default_browser_profile_dir().resolve())
            else:
                canonical_dir = ""

            stale_keys = [
                k for k, v in _browser_registry.items() if _is_browser_stale(v, now, _BROWSER_IDLE_TTL_SEC)
            ]
            for sk in stale_keys:
                evicted = _browser_registry.pop(sk, None)
                if evicted is not None:
                    to_close.append(evicted)

            key = (bool(headless), bool(persist_session), canonical_dir)
            inst = _browser_registry.get(key)
            if inst is None:
                while len(_browser_registry) >= max(1, _MAX_BROWSER_REGISTRY_SIZE):
                    idle_items = [(k, v) for k, v in _browser_registry.items() if v._in_flight <= 0]
                    if not idle_items:
                        break
                    lru_key, lru_inst = min(idle_items, key=lambda kv: kv[1]._last_used_at)
                    _browser_registry.pop(lru_key, None)
                    to_close.append(lru_inst)

                inst = BrowserFastPath(
                    headless=headless,
                    persist_session=persist_session,
                    profile_dir=canonical_dir if profile_dir is not None else None,
                )
                _browser_registry[key] = inst
            inst._touch()
            selected = inst

    for old_inst in to_close:
        try:
            old_inst.close()
        except Exception as ex:
            logger.warning("Failed closing evicted BrowserFastPath instance: %s", ex)

    return selected


def execute_browser_action(
    action: str,
    url: Optional[str] = None,
    selector: Optional[str] = None,
    value: Optional[str] = None,
    persist_session: bool = False,
) -> Dict[str, Any]:
    """
    Unified high-level dispatcher for browser fast-path MCP operations.

    Supported actions:
        - 'navigate': Opens url.
        - 'content': Extracts semantic DOM text/markdown.
        - 'click': Clicks selector.
        - 'fill': Fills selector with value.
        - 'eval': Evaluates JavaScript value.
        - 'screenshot': Returns base64 screenshot.
        - 'close': Closes browser.
    """
    browser = get_browser_fastpath(persist_session=persist_session)
    act = action.strip().lower()

    if act == "navigate":
        if not url:
            return {"error": "Missing 'url' parameter for navigate action."}
        return browser.navigate(url)

    elif act in ("content", "read", "extract"):
        content = browser.get_content(selector=selector, as_markdown=True)
        return {"content": content, "url": browser.get_current_url()}

    elif act == "click":
        if not selector:
            return {"error": "Missing 'selector' parameter for click action."}
        return browser.click(selector)

    elif act in ("fill", "type"):
        if not selector:
            return {"error": "Missing 'selector' parameter for fill action."}
        return browser.fill(selector, value or "")

    elif act in ("eval", "evaluate"):
        if not value:
            return {"error": "Missing 'value' (script) parameter for eval action."}
        res = browser.evaluate(value)
        return {"result": res}

    elif act == "screenshot":
        b64 = browser.screenshot_base64()
        return {"screenshot_base64": b64}

    elif act == "close":
        browser.close()
        return {"closed": True}

    elif act in ("start_sniffing", "sniff_start", "sniff"):
        return browser.start_sniffing()

    elif act in ("stop_sniffing", "sniff_stop"):
        return browser.stop_sniffing()

    elif act in ("synthesize_api", "synthesize", "export_api"):
        service = selector or "web_service"
        action_name = value or "execute_action"
        return browser.synthesize_api(service_name=service, action_name=action_name)

    elif act in ("settle", "wait_for_settle", "wait_settle"):
        timeout = int(value) if value and str(value).isdigit() else 3000
        return browser.wait_for_settle(timeout_ms=timeout)

    else:
        return {
            "error": f"Unknown browser action: '{action}'. Supported: navigate, content, click, fill, eval, screenshot, settle, start_sniffing, stop_sniffing, synthesize_api, close."
        }
