"""Hard wall-clock HTTP guards, daemon worker pools, and lane cancellation isolation."""
from __future__ import annotations

import io
import os
import queue
import threading
import time
from collections.abc import Callable, Iterator, Sequence
from concurrent.futures import Future
from contextlib import contextmanager
from pathlib import Path
from typing import Any
from urllib.error import HTTPError

from apps_rg.runtime.section_model_limits import SectionModelSSOTError, runtime_limit_float

_LANE_CANCEL_TLS = threading.local()
_CANCELLED_DIRS_LOCK = threading.Lock()
_CANCELLED_ARTIFACT_DIRS: set[str] = set()


def current_cancel_event() -> threading.Event | None:
    """Return the active lane cancellation event bound to the current thread, if any."""
    ev = getattr(_LANE_CANCEL_TLS, "cancel_event", None)
    return ev if isinstance(ev, threading.Event) else None


def is_lane_cancelled() -> bool:
    """Return True when the current worker thread belongs to a timed-out/cancelled lane."""
    ev = current_cancel_event()
    return bool(ev is not None and ev.is_set())


_LANE_DEADLINE_ATTR = "apps_rg_lane_deadline_monotonic"


def bind_lane_deadline(cancel_event: threading.Event, deadline_monotonic: float) -> threading.Event:
    """Attach a lane's monotonic wall-clock deadline to its cancel event.

    The cancel event already follows a lane into every nested ``DaemonWorkerPool`` and judge pool,
    so carrying the deadline on it lets deep callers (e.g. a regen loop) budget without new plumbing.
    """
    setattr(cancel_event, _LANE_DEADLINE_ATTR, float(deadline_monotonic))
    return cancel_event


def remaining_lane_budget_s() -> float | None:
    """Seconds left before the current lane's dispatcher deadline (None outside a bounded lane)."""
    deadline = getattr(current_cancel_event(), _LANE_DEADLINE_ATTR, None)
    if not isinstance(deadline, (int, float)):
        return None
    return max(0.0, float(deadline) - time.monotonic())


REGEN_TURN_HEADROOM = 1.15
MIN_JUDGE_RESERVE_S = 240.0


def lane_budget_allows_regen(turn_seconds: Sequence[float], judge_seconds: Sequence[float] = ()) -> bool:
    """True when the current lane can afford another generate (+ judge) turn before its deadline.

    Deadline-aware regen: a third ~600s executive_summary turn started near the lane
    deadline turned two finished drafts into a LANE_TIMEOUT. Requires the remaining budget to cover
    the slowest turn so far (with headroom) plus a judge pass; unbounded lanes always allow.
    """
    remaining = remaining_lane_budget_s()
    if remaining is None or not turn_seconds:
        return True
    judge_reserve = max(MIN_JUDGE_RESERVE_S, max(judge_seconds, default=0.0))
    return remaining >= REGEN_TURN_HEADROOM * max(turn_seconds) + judge_reserve


class LaneRegenBudget:
    """Times a regen loop's generate/judge calls and decides whether another attempt fits.

    ``allows()`` latches ``exhausted`` when it says no, so the loop can record why it stopped.
    """

    def __init__(self) -> None:
        self.turn_seconds: list[float] = []
        self.judge_seconds: list[float] = []
        self.exhausted = False

    def _timed(self, bucket: list[float], fn: Callable[..., Any], /, **kwargs: Any) -> Any:
        started = time.monotonic()
        try:
            return fn(**kwargs)
        finally:
            bucket.append(time.monotonic() - started)

    def turn(self, fn: Callable[..., Any], /, **kwargs: Any) -> Any:
        return self._timed(self.turn_seconds, fn, **kwargs)

    def judge(self, fn: Callable[..., Any], /, **kwargs: Any) -> Any:
        return self._timed(self.judge_seconds, fn, **kwargs)

    def allows(self) -> bool:
        ok = lane_budget_allows_regen(self.turn_seconds, self.judge_seconds)
        self.exhausted = self.exhausted or not ok
        return ok

    def annotate(self, attempt_history: list[dict[str, Any]]) -> None:
        """Mark the final attempt record when the lane budget (not the attempt cap) ended the loop."""
        if self.exhausted and attempt_history:
            attempt_history[-1]["regen_budget_exhausted"] = True


@contextmanager
def lane_cancellation_scope(cancel_event: threading.Event | None) -> Iterator[None]:
    """Bind a lane cancellation event to thread-local storage for the duration of a task."""
    prior = getattr(_LANE_CANCEL_TLS, "cancel_event", None)
    _LANE_CANCEL_TLS.cancel_event = cancel_event
    try:
        yield
    finally:
        _LANE_CANCEL_TLS.cancel_event = prior


def _norm_dir_key(path: Path | str) -> str:
    try:
        return str(Path(path).expanduser().resolve(strict=False))
    except OSError:
        return str(Path(path).absolute())


def mark_artifact_dir_cancelled(path: Path | str | None) -> None:
    """Quarantine an artifact directory after lane timeout so late workers cannot write to it."""
    if path is None or not str(path).strip():
        return
    key = _norm_dir_key(path)
    with _CANCELLED_DIRS_LOCK:
        _CANCELLED_ARTIFACT_DIRS.add(key)


def clear_cancelled_artifact_dirs() -> None:
    """Clear quarantined artifact directories (used by isolated unit tests)."""
    with _CANCELLED_DIRS_LOCK:
        _CANCELLED_ARTIFACT_DIRS.clear()


def is_lane_or_dir_cancelled(path: Path | str | None = None) -> bool:
    """Return True when the caller's lane is cancelled or ``path`` is under a cancelled dir."""
    if is_lane_cancelled():
        return True
    if path is None or not str(path).strip():
        return False
    target = _norm_dir_key(path)
    with _CANCELLED_DIRS_LOCK:
        if not _CANCELLED_ARTIFACT_DIRS:
            return False
        snapshot = tuple(_CANCELLED_ARTIFACT_DIRS)
    sep = os.sep
    for root in snapshot:
        if target == root or target.startswith(root + sep):
            return True
    return False


class DaemonWorkerPool:
    """Thread pool backed exclusively by daemon threads so abandoned calls never hang exit."""

    def __init__(self, max_workers: int = 1, *, thread_name_prefix: str = "apps-rg-daemon") -> None:
        self._max_workers = max(1, int(max_workers or 1))
        self._prefix = thread_name_prefix
        self._queue: queue.Queue[tuple[Future[Any], Callable[..., Any], tuple[Any, ...], dict[str, Any], threading.Event | None] | None] = queue.Queue()
        self._threads: list[threading.Thread] = []
        self._lock = threading.Lock()
        self._shutdown = False

    def _ensure_worker_capacity(self) -> None:
        with self._lock:
            if len(self._threads) >= self._max_workers:
                return
            idx = len(self._threads)
            worker = threading.Thread(
                target=self._worker_loop,
                name=f"{self._prefix}-{idx}",
                daemon=True,
            )
            self._threads.append(worker)
            worker.start()

    def _worker_loop(self) -> None:
        while True:
            item = self._queue.get()
            if item is None:
                return
            fut, fn, args, kwargs, cancel_ev = item
            if not fut.set_running_or_notify_cancel():
                continue
            if cancel_ev is not None and cancel_ev.is_set():
                fut.set_exception(TimeoutError("Lane worker cancelled before execution"))
                continue
            try:
                with lane_cancellation_scope(cancel_ev):
                    result = fn(*args, **kwargs)
            except BaseException as exc:  # guardian: allow-broad-exception -- propagate exact worker exception into Future
                fut.set_exception(exc)
            else:
                fut.set_result(result)

    def submit(
        self,
        fn: Callable[..., Any],
        /,
        *args: Any,
        cancel_event: threading.Event | None = None,
        **kwargs: Any,
    ) -> Future[Any]:
        with self._lock:
            if self._shutdown:
                raise RuntimeError("Cannot schedule new futures after DaemonWorkerPool shutdown")
        inherited = cancel_event if cancel_event is not None else current_cancel_event()
        fut: Future[Any] = Future()
        self._queue.put((fut, fn, args, kwargs, inherited))
        self._ensure_worker_capacity()
        return fut

    def shutdown(self, wait: bool = False, *, cancel_futures: bool = False) -> None:
        with self._lock:
            already_shutdown = self._shutdown
            self._shutdown = True
            threads = list(self._threads)
        if cancel_futures:
            while True:
                try:
                    queued = self._queue.get_nowait()
                except queue.Empty:
                    break
                if queued is not None:
                    queued[0].cancel()
        if not already_shutdown:
            for _ in threads:
                self._queue.put(None)
        if wait:
            for t in threads:
                t.join()

    def __enter__(self) -> DaemonWorkerPool:
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.shutdown(wait=False, cancel_futures=exc_type is not None)


class _BufferedHTTPResponse:
    """In-memory HTTP response returned after complete body read within wall-clock budget."""

    def __init__(
        self,
        body: Any,
        *,
        status: int = 200,
        headers: Any = None,
        url: str = "",
    ) -> None:
        self._raw_body = body
        self._stream = io.BytesIO(bytes(body)) if isinstance(body, (bytes, bytearray)) else None
        self._consumed = False
        self.status = int(status)
        self.code = int(status)
        self.headers = headers if headers is not None else {}
        self.url = url

    def read(self, amt: int | None = None) -> Any:
        if self._stream is not None:
            return self._stream.read() if amt is None else self._stream.read(amt)
        if self._consumed:
            return b""
        self._consumed = True
        return self._raw_body

    def getcode(self) -> int:
        return self.status

    def info(self) -> Any:
        return self.headers

    def geturl(self) -> str:
        return self.url

    def close(self) -> None:
        if self._stream is not None:
            self._stream.close()

    def __enter__(self) -> _BufferedHTTPResponse:
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()


def urlopen_with_wallclock_cap(
    request: Any,
    *,
    timeout: float,
    opener: Callable[..., Any],
) -> _BufferedHTTPResponse:
    """Execute ``opener(request, timeout=...)`` + ``.read()`` under a strict total wall-clock cap."""
    if is_lane_cancelled():
        raise TimeoutError("Provider HTTP aborted because owning lane was cancelled")
    budget = max(0.05, float(timeout))
    inherited_cancel = current_cancel_event()
    done_ev = threading.Event()
    result_box: list[tuple[str, Any]] = []
    active_resp: list[Any] = []

    def _runner() -> None:
        try:
            with lane_cancellation_scope(inherited_cancel):
                raw_resp = opener(request, timeout=budget)
                active_resp.append(raw_resp)
                if hasattr(raw_resp, "__enter__"):
                    with raw_resp as resp:
                        body = resp.read()
                        status = int(getattr(resp, "status", None) or getattr(resp, "code", None) or 200)
                        headers = getattr(resp, "headers", None)
                        url = str(getattr(resp, "url", "") or (resp.geturl() if hasattr(resp, "geturl") else ""))
                else:
                    try:
                        body = raw_resp.read()
                        status = int(getattr(raw_resp, "status", None) or getattr(raw_resp, "code", None) or 200)
                        headers = getattr(raw_resp, "headers", None)
                        url = str(getattr(raw_resp, "url", "") or "")
                    finally:
                        if hasattr(raw_resp, "close"):
                            raw_resp.close()
                result_box.append(("ok", _BufferedHTTPResponse(body, status=status, headers=headers, url=url)))
        except HTTPError as exc:
            try:
                err_bytes = exc.read()
                buf = io.BytesIO(err_bytes if isinstance(err_bytes, (bytes, bytearray)) else str(err_bytes).encode("utf-8"))
                exc.fp = buf
                exc.file = buf
            except OSError:
                pass
            result_box.append(("error", exc))
        except BaseException as exc:  # guardian: allow-broad-exception -- capture transport failure for caller thread
            result_box.append(("error", exc))
        finally:
            done_ev.set()

    worker = threading.Thread(target=_runner, name="apps-rg-http-wallclock", daemon=True)
    deadline = time.monotonic() + budget
    worker.start()
    while not done_ev.is_set():
        if inherited_cancel is not None and inherited_cancel.is_set():
            for resp_obj in active_resp:
                try:
                    resp_obj.close()
                except Exception:  # guardian: allow-broad-exception -- best-effort socket close on cancellation
                    pass
            raise TimeoutError("Provider HTTP cancelled after lane timeout")
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            for resp_obj in active_resp:
                try:
                    resp_obj.close()
                except Exception:  # guardian: allow-broad-exception -- best-effort socket close on wall-clock cutoff
                    pass
            raise TimeoutError(f"Provider HTTP wall-clock timeout after {budget:.2f}s")
        done_ev.wait(timeout=min(0.05, remaining))

    if not result_box:
        raise TimeoutError("Provider HTTP worker exited without result")
    kind, payload = result_box[0]
    if kind == "error":
        raise payload
    return payload


def _env_or_ssot_seconds(env_key: str, ssot_path: str, fallback: float) -> float:
    from apps_rg.config.runtime_env import get_runtime_env_str

    raw = (get_runtime_env_str(env_key, "") or "").strip()
    if raw:
        try:
            val = float(raw)
            if val > 0:
                return val
        except ValueError:
            pass
    try:
        return max(0.05, runtime_limit_float(ssot_path))
    except Exception:  # guardian: allow-broad-exception -- emergency fallback if SSOT unavailable in thin unit test
        return fallback


WHOLE_RUN_DEADLINE_ENV = "APPS_RG_WHOLE_RUN_DEADLINE_MONOTONIC"
SECTION_RUN_BUDGET_ENV = "APPS_RG_SECTION_RUN_BUDGET_SECONDS"
DEFAULT_WHOLE_RESUME_TIMEOUT_SECONDS = 1500.0  # ssot: exempt(HARDCODED_TIMEOUT)
PATCH_RUN_DEADLINE_HEADROOM_SECONDS = 15.0  # ssot: exempt(HARDCODED_TIMEOUT)


def resolve_section_run_budget_s(override: float | None = None) -> float:
    """Resolve section-dispatch wall-clock duration (seconds) without clamping to an expired deadline."""
    from apps_rg.runtime.env_bootstrap import get_env_str

    if override is not None and float(override) > 0:
        return float(override)
    raw = get_env_str(SECTION_RUN_BUDGET_ENV, "").strip()
    if raw:
        try:
            val = float(raw)
            if val > 0:
                return max(5.0, val)
        except ValueError:
            pass
    return _env_or_ssot_seconds(
        "APPS_RG_SECTION_RUN_TIMEOUT_SECONDS",
        "section_dispatch.run_timeout_seconds",
        DEFAULT_WHOLE_RESUME_TIMEOUT_SECONDS,  # ssot: exempt(HARDCODED_TIMEOUT)
    )


def start_post_research_section_deadline_env(budget_s: float | None = None) -> dict[str, str]:
    """Start the section-generation monotonic deadline after apps_research completes.

    Returns an env-override mapping for `temporary_env_override`. Preserves any
    outer `WHOLE_RUN_DEADLINE_ENV` already pinned by the caller.
    """
    from apps_rg.runtime.env_bootstrap import get_env_str

    if get_env_str(WHOLE_RUN_DEADLINE_ENV, "").strip():
        return {}
    effective_budget = resolve_section_run_budget_s(budget_s)
    return {WHOLE_RUN_DEADLINE_ENV: f"{time.monotonic() + effective_budget:.6f}"}


def resolve_reserved_patch_budget_s(override: float | None = None) -> float:
    """Resolve dedicated post-Phase-1 repair wall-clock budget for automatic patch_run."""
    from apps_rg.runtime.env_bootstrap import get_env_str

    if override is not None and float(override) > 0:
        return float(override)
    raw = get_env_str("APPS_RG_PATCH_RUN_TIMEOUT_SECONDS", "").strip()
    if raw:
        try:
            val = float(raw)
            if val > 0:
                return max(5.0, val)
        except ValueError:
            pass
    return _env_or_ssot_seconds(
        "APPS_RG_PATCH_RUN_TIMEOUT_SECONDS",
        "section_dispatch.patch_run_timeout_seconds",
        1800.0,  # ssot: exempt(HARDCODED_TIMEOUT)
    )


def start_reserved_patch_deadline_env(budget_s: float | None = None) -> dict[str, str]:
    """Build a fresh reserved repair deadline env override for automatic patch_run."""
    reserved = resolve_reserved_patch_budget_s(budget_s)
    return {
        WHOLE_RUN_DEADLINE_ENV: f"{time.monotonic() + reserved + PATCH_RUN_DEADLINE_HEADROOM_SECONDS:.6f}"
    }


def remaining_whole_run_budget_s() -> float | None:
    """Return remaining seconds against an active whole-resume monotonic deadline, if set."""
    from apps_rg.runtime.env_bootstrap import get_env_str

    raw = get_env_str(WHOLE_RUN_DEADLINE_ENV, "").strip()
    if not raw:
        return None
    try:
        deadline = float(raw)
    except ValueError:
        return None
    return max(0.0, deadline - time.monotonic())


def section_lane_timeout_override_s(mapping_path: str, lane: str | None) -> float | None:
    """Return the SSOT per-lane timeout override under ``mapping_path`` for ``lane``, if any."""
    if not lane:
        return None
    from apps_rg.runtime.section_model_limits import runtime_limit_mapping

    try:
        raw = runtime_limit_mapping(mapping_path).get(str(lane).strip())
    except Exception:  # guardian: allow-broad-exception -- optional per-lane override; absent/invalid SSOT keeps the base timeout
        return None
    try:
        val = float(raw) if raw is not None else 0.0
    except (TypeError, ValueError):
        return None
    return val if val > 0 else None


def resolve_section_lane_timeout_s(override: float | None = None, *, lane: str | None = None) -> float:
    """Resolve hard per-lane wall-clock deadline for Phase-1 section dispatch.

    Precedence: explicit ``override`` > ``APPS_RG_SECTION_LANE_TIMEOUT_SECONDS`` >
    ``section_dispatch.lane_timeout_seconds_by_section[lane]`` > ``lane_timeout_seconds``.
    """
    if override is not None and float(override) > 0:
        return float(override)
    from apps_rg.config.runtime_env import get_runtime_env_str

    per_lane = None
    if not (get_runtime_env_str("APPS_RG_SECTION_LANE_TIMEOUT_SECONDS", "") or "").strip():
        per_lane = section_lane_timeout_override_s("section_dispatch.lane_timeout_seconds_by_section", lane)
    base = per_lane if per_lane is not None else _env_or_ssot_seconds(
        "APPS_RG_SECTION_LANE_TIMEOUT_SECONDS",
        "section_dispatch.lane_timeout_seconds",
        600.0,  # ssot: exempt(HARDCODED_TIMEOUT)
    )
    rem = remaining_whole_run_budget_s()
    if rem is not None and rem > 0:
        return min(base, max(5.0, rem))
    return base


WHOLE_RUN_TIMEOUT_SSOT_PATH = "section_dispatch.run_timeout_seconds"


def configured_whole_run_timeout_s() -> float:
    """The whole-run wall-clock default a run uses when no ``--timeout`` or env override is set.

    Same source and fallback as ``resolve_section_run_timeout_s`` (the governed
    ``section_dispatch.run_timeout_seconds``, else ``DEFAULT_WHOLE_RESUME_TIMEOUT_SECONDS``), read without
    env overrides or a running deadline, so help text states the real default.
    """
    try:
        return max(0.05, runtime_limit_float(WHOLE_RUN_TIMEOUT_SSOT_PATH))
    except SectionModelSSOTError:
        return DEFAULT_WHOLE_RESUME_TIMEOUT_SECONDS


def resolve_section_run_timeout_s(override: float | None = None) -> float:
    """Resolve hard whole-run wall-clock deadline for Phase-1 section dispatch."""
    if override is not None and float(override) > 0:
        return float(override)
    base = _env_or_ssot_seconds(
        "APPS_RG_SECTION_RUN_TIMEOUT_SECONDS",
        "section_dispatch.run_timeout_seconds",
        DEFAULT_WHOLE_RESUME_TIMEOUT_SECONDS,  # ssot: exempt(HARDCODED_TIMEOUT)
    )
    rem = remaining_whole_run_budget_s()
    if rem is not None and rem > 0:
        return min(base, max(5.0, rem))
    return base


def resolve_judge_total_budget_s(override: float | None = None) -> float:
    """Resolve cumulative retry + backoff wall-clock ceiling for one judge evaluation.

    Inside a bounded section lane the ceiling is clipped to the lane's remaining budget (R-NEST), so a judge
    started late in a lane cannot plan retries past the lane deadline that will cancel it anyway.
    """
    if override is not None and float(override) > 0:
        return float(override)
    base = _env_or_ssot_seconds(
        "APPS_RG_JUDGE_TOTAL_BUDGET_SECONDS",
        "judge_http.total_budget_seconds",
        150.0,  # ssot: exempt(HARDCODED_TIMEOUT)
    )
    rem = remaining_lane_budget_s()
    if rem is not None and rem > 0:
        return min(base, max(5.0, rem))
    return base


from tools.unified_agent_architecture import AntigravityCancelledError


async def cancel_antigravity_response_async(response: Any) -> bool:
    """Cancel an in-flight Antigravity SDK response stream (`await response.cancel()`).

    Catches `AntigravityCancelledError` (a `BaseException` subclass) explicitly before `Exception`.
    """
    if hasattr(response, "cancel") and callable(response.cancel):
        try:
            await response.cancel()
            return True
        except AntigravityCancelledError:
            return True
        except Exception:  # guardian: allow-broad-exception -- best-effort stream cancel cleanup
            return False
    return False
