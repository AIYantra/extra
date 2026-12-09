"""
SQLite WAL Workflow Cron Scheduler & Crash-Recovery Engine (`P3.3`, `T6`, `R6`, `R7`).

Stores schedule definitions inside the existing WAL-mode `memory.sqlite3` database
with `idx_schedules_due(enabled, next_run_ts)` so warm semantic recall stays
`< 20ms`, recovers `running -> interrupted` rows on startup, acquires `P1.2`
`WakeGuardController` leases while running, enforces unattended firewall /
`secret_input_required` fail-closed rules, and optionally pushes sanitized summary
notifications over the Messaging Bridge.
"""

from __future__ import annotations

import logging
import os
import re
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone, tzinfo
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Set, Tuple
from zoneinfo import ZoneInfo

from extra.core.memory.sqlite_store import (
    sqlite_claim_due_workflow_schedules,
    sqlite_delete_workflow_schedule,
    sqlite_finish_workflow_schedule,
    sqlite_list_workflow_schedules,
    sqlite_recover_interrupted_workflow_schedules,
    sqlite_upsert_workflow_schedule,
)
from extra.core.platform.power import get_wake_guard
from extra.core.workflows.models import validate_workflow_slug
from extra.core.workflows.runner import WorkflowRunner

logger = logging.getLogger("extra.workflows.scheduler")

_CRON_ALIASES: Dict[str, str] = {
    "@hourly": "0 * * * *",
    "@daily": "0 0 * * *",
    "@midnight": "0 0 * * *",
    "@weekly": "0 0 * * 0",
    "@monthly": "0 0 1 * *",
    "@yearly": "0 0 1 1 *",
    "@annually": "0 0 1 1 *",
}

_MONTH_NAMES = {
    "jan": 1,
    "feb": 2,
    "mar": 3,
    "apr": 4,
    "may": 5,
    "jun": 6,
    "jul": 7,
    "aug": 8,
    "sep": 9,
    "oct": 10,
    "nov": 11,
    "dec": 12,
}
_DOW_NAMES = {
    "sun": 0,
    "mon": 1,
    "tue": 2,
    "wed": 3,
    "thu": 4,
    "fri": 5,
    "sat": 6,
}


def _parse_cron_atom(token: str, min_val: int, max_val: int, names: Optional[Dict[str, int]] = None) -> int:
    clean = token.strip().lower()
    if names and clean in names:
        return names[clean]
    val = int(clean)
    if val < min_val or val > max_val:
        raise ValueError(f"Cron value {val} out of range [{min_val}, {max_val}]")
    return val


def _parse_cron_field(
    expr: str,
    min_val: int,
    max_val: int,
    names: Optional[Dict[str, int]] = None,
    map_seven_to_zero: bool = False,
) -> Tuple[Set[int], bool]:
    """Parses one 5-field cron token into `(allowed_values, is_wildcard)`."""
    raw = expr.strip().lower()
    if not raw:
        raise ValueError("Empty cron field")
    is_wildcard = raw == "*"
    values: Set[int] = set()

    for part in raw.split(","):
        part = part.strip()
        if not part:
            raise ValueError(f"Invalid empty list segment in cron field '{expr}'")
        step = 1
        if "/" in part:
            pieces = part.split("/")
            if len(pieces) != 2:
                raise ValueError(f"Invalid step syntax in cron field '{expr}'")
            base_part, step_str = pieces
            step = int(step_str.strip())
            if step <= 0:
                raise ValueError(f"Cron step must be > 0 in '{expr}'")
        else:
            base_part = part

        if base_part == "*":
            start, end = min_val, max_val
        elif "-" in base_part:
            bounds = base_part.split("-")
            if len(bounds) != 2:
                raise ValueError(f"Invalid range syntax in cron field '{expr}'")
            start = _parse_cron_atom(bounds[0], min_val, max_val, names)
            end = _parse_cron_atom(bounds[1], min_val, max_val, names)
            if start > end:
                raise ValueError(f"Cron range start > end in '{expr}'")
        else:
            val = _parse_cron_atom(base_part, min_val, max_val, names)
            if "/" in part:
                start, end = val, max_val
            else:
                values.add(0 if (map_seven_to_zero and val == 7) else val)
                continue

        for v in range(start, end + 1, step):
            values.add(0 if (map_seven_to_zero and v == 7) else v)

    if not values:
        raise ValueError(f"Cron field '{expr}' produced no valid values")
    return (values, is_wildcard)


def parse_cron_expr(cron_expr: str) -> Dict[str, Any]:
    """Validates and parses a standard 5-field cron expression."""
    raw = (cron_expr or "").strip()
    if raw.lower() in _CRON_ALIASES:
        raw = _CRON_ALIASES[raw.lower()]
    parts = re.split(r"\s+", raw)
    if len(parts) != 5:
        raise ValueError(f"Cron expression must have exactly 5 fields: '{cron_expr}'")

    minutes, _ = _parse_cron_field(parts[0], 0, 59)
    hours, hour_wild = _parse_cron_field(parts[1], 0, 23)
    doms, dom_wild = _parse_cron_field(parts[2], 1, 31)
    months, _ = _parse_cron_field(parts[3], 1, 12, names=_MONTH_NAMES)
    dows, dow_wild = _parse_cron_field(parts[4], 0, 7, names=_DOW_NAMES, map_seven_to_zero=True)
    return {
        "expr": " ".join(parts),
        "minutes": sorted(minutes),
        "hours": sorted(hours),
        "hour_wild": hour_wild,
        "doms": doms,
        "dom_wild": dom_wild,
        "months": months,
        "dows": dows,
        "dow_wild": dow_wild,
    }


class _DynamicLocalTimezone(tzinfo):
    """DST-aware stdlib fallback timezone using OS `time.localtime`."""

    def _local_tuple(self, dt: Optional[datetime]) -> time.struct_time:
        if dt is None:
            return time.localtime(time.time())
        try:
            epoch = dt.replace(tzinfo=timezone.utc).timestamp() if dt.tzinfo is None else dt.timestamp()
        except Exception:
            epoch = time.time()
        return time.localtime(epoch)

    def fromutc(self, dt: datetime) -> datetime:
        if dt.tzinfo is not self:
            raise ValueError("fromutc: dt.tzinfo is not self")
        utc_epoch = dt.replace(tzinfo=timezone.utc).timestamp()
        lt = time.localtime(utc_epoch)
        res = dt.replace(tzinfo=None) + timedelta(seconds=int(lt.tm_gmtoff))
        # Detect DST fall-back repeated local wall time (fold=1)
        lt_prev = time.localtime(utc_epoch - 3600)
        fold = 1 if (lt_prev.tm_gmtoff > lt.tm_gmtoff and lt_prev.tm_hour == lt.tm_hour) else 0
        return res.replace(tzinfo=self, fold=fold)

    def utcoffset(self, dt: Optional[datetime]) -> timedelta:
        return timedelta(seconds=int(self._local_tuple(dt).tm_gmtoff))

    def dst(self, dt: Optional[datetime]) -> timedelta:
        lt = self._local_tuple(dt)
        return timedelta(hours=1) if lt.tm_isdst > 0 else timedelta(0)

    def tzname(self, dt: Optional[datetime]) -> str:
        return str(self._local_tuple(dt).tm_zone or "LOCAL")


def _resolve_local_tzinfo() -> tzinfo:
    """Resolves dynamic local timezone (`TZ` ZoneInfo when available, else OS DST-aware fallback)."""
    tz_env = os.environ.get("TZ", "").strip()
    if tz_env:
        try:
            return ZoneInfo(tz_env)
        except Exception:
            pass
    try:
        import tzlocal  # type: ignore[import-not-found]

        z = tzlocal.get_localzone()
        if z is not None:
            return z
    except Exception:
        pass
    try:
        return ZoneInfo("localtime")
    except Exception:
        pass
    return _DynamicLocalTimezone()


def compute_next_run_ts(
    cron_expr: str,
    after_ts: Optional[float] = None,
    tz: Optional[Any] = None,
    utc: bool = False,
) -> float:
    """
    Computes the next UNIX timestamp strictly after `after_ts` matching `cron_expr`.
    Steps strictly forward on the UTC timeline with month/day/hour jumps so DST
    spring-forward gaps are skipped, fall-back repeated hours do not double-fire
    hourly/fixed-hour schedules, and `result > base_ts` holds unconditionally.
    """
    parsed = parse_cron_expr(cron_expr)
    base_ts = time.time() if after_ts is None else float(after_ts)
    if utc:
        target_tz: Any = timezone.utc
    elif tz is not None:
        target_tz = tz
    else:
        target_tz = _resolve_local_tzinfo()

    minutes_set = set(parsed["minutes"])
    hours_set = set(parsed["hours"])
    months_set = parsed["months"]
    doms_set = parsed["doms"]
    dows_set = parsed["dows"]
    dom_wild = parsed["dom_wild"]
    dow_wild = parsed["dow_wild"]
    hour_wild = bool(parsed.get("hour_wild", False))
    skip_repeat_hour = (not hour_wild) or (len(minutes_set) <= 1)

    def _day_matches(dt_val: datetime) -> bool:
        cron_dow = (dt_val.weekday() + 1) % 7
        dom_hit = dt_val.day in doms_set
        dow_hit = cron_dow in dows_set
        if not dom_wild and not dow_wild:
            return dom_hit or dow_hit
        if not dom_wild:
            return dom_hit
        if not dow_wild:
            return dow_hit
        return True

    cand_utc = datetime.fromtimestamp(base_ts, tz=timezone.utc).replace(second=0, microsecond=0) + timedelta(
        minutes=1
    )
    max_utc = cand_utc + timedelta(days=366 * 4 + 2)

    while cand_utc < max_utc:
        local = cand_utc.astimezone(target_tz)

        # Round-trip sanity check if custom tzinfo returns a synthetic wall hour
        rt = datetime.fromtimestamp(cand_utc.timestamp(), tz=target_tz)
        if (rt.year, rt.month, rt.day, rt.hour, rt.minute) != (
            local.year,
            local.month,
            local.day,
            local.hour,
            local.minute,
        ):
            cand_utc += timedelta(minutes=1)
            continue

        if local.month not in months_set:
            year = local.year + (1 if local.month == 12 else 0)
            month = 1 if local.month == 12 else local.month + 1
            approx_next_month_utc = datetime(year, month, 1, tzinfo=timezone.utc) - timedelta(hours=28)
            if approx_next_month_utc > cand_utc + timedelta(hours=1):
                cand_utc = approx_next_month_utc
            else:
                # Quarter-hour align cleanly when near month boundary
                rem15 = 15 - (local.minute % 15)
                cand_utc += timedelta(minutes=rem15 if rem15 > 0 else 15)
            continue

        if not _day_matches(local):
            if local.hour < 20:
                cand_utc += timedelta(hours=20 - local.hour)
            else:
                rem15 = 15 - (local.minute % 15)
                cand_utc += timedelta(minutes=rem15 if rem15 > 0 else 15)
            continue

        if skip_repeat_hour and getattr(local, "fold", 0) == 1:
            rem15 = 15 - (local.minute % 15)
            cand_utc += timedelta(minutes=rem15 if rem15 > 0 else 15)
            continue

        if local.hour not in hours_set:
            rem15 = 15 - (local.minute % 15)
            cand_utc += timedelta(minutes=rem15 if rem15 > 0 else 15)
            continue

        if local.minute not in minutes_set:
            cand_utc += timedelta(minutes=1)
            continue

        ts = cand_utc.timestamp()
        if ts > base_ts:
            return ts
        cand_utc += timedelta(minutes=1)

    raise ValueError(f"Cron expression '{cron_expr}' did not match any date within 4 years")


def _notify_bridge_schedule_result(schedule: Dict[str, Any], outcome: Dict[str, Any]) -> None:
    """Dispatches sanitized cron `bridge.workflow_result` summary over active Messaging Bridge."""
    try:
        from extra.relay.manager import RelayManager

        mgr = RelayManager.get_instance()
        client = getattr(mgr, "_client", None) or getattr(mgr, "client", None)
        trigger_id = str(outcome.get("trigger_id") or f"cron_{schedule.get('id', '')}_{int(time.time())}")
        slug = str(schedule.get("slug") or "")
        payload = {
            "action": "bridge.workflow_result",
            "trigger_id": trigger_id,
            "slug": slug,
            "source": "cron",
            "schedule_id": str(schedule.get("id") or ""),
            "result": {
                "success": bool(outcome.get("success")),
                "trigger_id": trigger_id,
                "slug": slug,
                "status": str(outcome.get("status") or ""),
                "steps_executed": int(outcome.get("steps_executed") or 0),
                "source": "cron",
                "error": str(outcome.get("error") or "")[:300],
            },
        }
        mgr_send = getattr(mgr, "send_json_nonblocking", None)
        if callable(mgr_send) and mgr_send(payload):
            return
        send_fn = getattr(client, "send_json_nonblocking", None) if client is not None else None
        if callable(send_fn):
            send_fn(payload)
    except Exception as exc:
        logger.debug("Bridge cron notification skipped: %s", exc)


class WorkflowScheduler:
    """
    Persistent SQLite WAL cron daemon for compiled workflows.
    Guarantees single-instance execution locks, startup crash recovery,
    Wake Guard integration, and fail-closed unattended secret gating (`R6`).
    """

    def __init__(
        self,
        db_path: Optional[Path] = None,
        skills_dir: Optional[Path] = None,
        poll_interval_sec: float = 15.0,
        utc: bool = False,
        bridge_notifier: Optional[Callable[[Dict[str, Any], Dict[str, Any]], None]] = None,
    ) -> None:
        self.db_path = db_path
        self.skills_dir = skills_dir
        self.poll_interval_sec = max(0.5, float(poll_interval_sec))
        self.utc = bool(utc)
        self._bridge_notifier = bridge_notifier or _notify_bridge_schedule_result
        self._stop_event = threading.Event()
        self._lock = threading.Lock()
        self._tick_lock = threading.Lock()
        self._thread: Optional[threading.Thread] = None

    def recover_interrupted(self) -> int:
        """Converts crashed `'running'` rows into `'interrupted'` before polling."""
        recovered = sqlite_recover_interrupted_workflow_schedules(custom_path=self.db_path)
        if recovered > 0:
            logger.warning(
                "Recovered %d interrupted workflow schedule(s) after unexpected shutdown.", recovered
            )
        return recovered

    def schedule_workflow(
        self,
        slug: str,
        cron_expr: str,
        schedule_id: Optional[str] = None,
        enabled: bool = True,
        notify_bridge: bool = False,
        after_ts: Optional[float] = None,
    ) -> Dict[str, Any]:
        clean_slug = validate_workflow_slug(slug)
        parsed = parse_cron_expr(cron_expr)
        next_ts = compute_next_run_ts(parsed["expr"], after_ts=after_ts, utc=self.utc)
        clean_id = (schedule_id or "").strip() or f"sched_{clean_slug}_{uuid.uuid4().hex[:6]}"
        return sqlite_upsert_workflow_schedule(
            schedule_id=clean_id,
            slug=clean_slug,
            cron_expr=parsed["expr"],
            next_run_ts=next_ts,
            enabled=enabled,
            notify_bridge=notify_bridge,
            last_status="scheduled",
            utc=self.utc,
            custom_path=self.db_path,
        )

    def unschedule_workflow(self, schedule_id: str) -> bool:
        return sqlite_delete_workflow_schedule(schedule_id, custom_path=self.db_path)

    def list_schedules(
        self,
        enabled_only: bool = False,
        slug: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        return sqlite_list_workflow_schedules(
            enabled_only=enabled_only,
            slug=slug,
            custom_path=self.db_path,
        )

    def run_due_once(
        self,
        now_ts: Optional[float] = None,
        runner: Optional[WorkflowRunner] = None,
        lease_id: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """Claims and executes all due workflow schedules once under a single-tick lock."""
        if not self._tick_lock.acquire(blocking=False):
            return []
        try:
            check_ts = time.time() if now_ts is None else float(now_ts)
            active_lease = lease_id or f"cron_{uuid.uuid4().hex[:10]}"
            due_items = sqlite_claim_due_workflow_schedules(
                now_ts=check_ts,
                lease_id=active_lease,
                custom_path=self.db_path,
            )
            if not due_items:
                return []

            active_runner = runner or WorkflowRunner(skills_dir=self.skills_dir)
            wake_guard = get_wake_guard()
            results: List[Dict[str, Any]] = []

            for sched in due_items:
                lease_key = f"workflow_cron_{sched['id']}"
                try:
                    wake_guard.acquire(lease_key)
                except Exception:
                    pass

                outcome: Dict[str, Any]
                try:
                    outcome = active_runner.run_slug(
                        sched["slug"],
                        trigger_id=f"cron:{sched['id']}",
                        unattended=True,
                    )
                except Exception as exc:
                    outcome = {
                        "success": False,
                        "status": "scheduler_error",
                        "slug": sched["slug"],
                        "error": str(exc),
                        "steps_executed": 0,
                    }
                finally:
                    try:
                        wake_guard.release(lease_key)
                    except Exception:
                        pass

                finish_ts = check_ts if now_ts is not None else time.time()
                sched_utc = bool(sched.get("utc", self.utc))
                try:
                    next_ts = compute_next_run_ts(
                        sched["cron_expr"],
                        after_ts=max(check_ts, finish_ts),
                        utc=sched_utc,
                    )
                except Exception:
                    next_ts = finish_ts + 60.0

                run_status = str(
                    outcome.get("status") or ("completed" if outcome.get("success") else "failed")
                )
                sqlite_finish_workflow_schedule(
                    schedule_id=sched["id"],
                    lease_id=active_lease,
                    status=run_status,
                    next_run_ts=next_ts,
                    last_run_ts=finish_ts,
                    custom_path=self.db_path,
                )

                if sched.get("notify_bridge"):
                    try:
                        self._bridge_notifier(sched, outcome)
                    except Exception:
                        pass

                results.append(
                    {
                        "schedule_id": sched["id"],
                        "slug": sched["slug"],
                        "status": run_status,
                        "next_run_ts": next_ts,
                        "outcome": outcome,
                    }
                )
            return results
        finally:
            self._tick_lock.release()

    def _loop(self) -> None:
        self.recover_interrupted()
        while not self._stop_event.is_set():
            try:
                self.run_due_once()
            except Exception as exc:
                logger.debug("Scheduler tick notice: %s", exc)
            self._stop_event.wait(timeout=self.poll_interval_sec)

    def start(self) -> None:
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._stop_event.clear()
            self._thread = threading.Thread(
                target=self._loop,
                daemon=True,
                name="ExtraWorkflowScheduler",
            )
            self._thread.start()

    def stop(self, timeout: float = 2.0) -> None:
        with self._lock:
            self._stop_event.set()
            thread = self._thread
            self._thread = None
        if thread is not None and thread.is_alive():
            thread.join(timeout=timeout)


_GLOBAL_SCHEDULER: Optional[WorkflowScheduler] = None
_GLOBAL_SCHEDULER_LOCK = threading.Lock()


def get_workflow_scheduler() -> WorkflowScheduler:
    """Returns process-wide `WorkflowScheduler` singleton."""
    global _GLOBAL_SCHEDULER
    with _GLOBAL_SCHEDULER_LOCK:
        if _GLOBAL_SCHEDULER is None:
            _GLOBAL_SCHEDULER = WorkflowScheduler()
        return _GLOBAL_SCHEDULER
