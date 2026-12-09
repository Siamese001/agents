"""Auto-synced standalone atomic concurrency & JSONL tail-cache fallback."""
from __future__ import annotations

CORE_GOVERNANCE_BUNDLE_SHA256 = "f0f5c551bea5cc3ead2db73b61cff29df5e7098a6cfb97784f74655399f9f703"

from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager, suppress
import importlib, itertools, json, os, re, shutil, threading, time  # noqa: E401
from pathlib import Path
from typing import Any

def _opt_mod(name: str) -> Any:
    with suppress(ImportError):
        return importlib.import_module(name)
    return None

fcntl, msvcrt = _opt_mod("fcntl"), _opt_mod("msvcrt")
_COUNTER = itertools.count(1)
_GUARD_LOCK = threading.Lock()
_INPROC_LOCKS: dict[str, threading.RLock] = {}
_THREAD_HELD = threading.local()
_EXIT_CODE_RE = re.compile(r"Command exited with code (\d+)", re.IGNORECASE)
_BG_START_RE = re.compile(r"Tool is running as a background task with task id:\s*([^\s\n\"'<>]+)", re.IGNORECASE)
_BG_FINISH_RE = re.compile(r"Task id [\"']?([^\s\n\"'<>]+)[\"']?\s+finished with result:\s*([\s\S]*)", re.IGNORECASE)
_BG_ABORT_RE = re.compile(r"(?:Task id [\"']?([^\s\n\"'<>]+)[\"']?\s+(?:was\s+)?(?:cancelled|killed|stopped)|Killed task\s+[\"']?([^\s\n\"'<>]+)[\"']?)", re.IGNORECASE)


def _get_inproc_rlock(key: str) -> threading.RLock:
    with _GUARD_LOCK:
        lk = _INPROC_LOCKS.get(key)
        if lk is None:
            lk = _INPROC_LOCKS[key] = threading.RLock()
        return lk

def default_mutex_path(target: Path | str) -> Path:
    p = Path(target).expanduser().resolve()
    return p if p.suffix == ".mutex" else p.with_name(f"{p.name}.mutex")

@contextmanager
def exclusive_sentinel_lock(sentinel_path: Path | str, *, timeout_sec: float = 30.0, shared: bool = False, reentrant: bool = True) -> Iterator[Path]:
    """Acquire an in-process RLock + POSIX flock on `sentinel_path` without ever unlinking it. Per-thread reentrant (a 2nd fd would self-deadlock)."""
    p = Path(sentinel_path).expanduser().resolve()
    held = _THREAD_HELD.__dict__.setdefault("held", {})
    if str(p) in held:
        if not reentrant:
            raise BlockingIOError(f"Sentinel lock already held by this thread: {p}")
        if held[str(p)] and not shared:
            raise RuntimeError(f"Cannot upgrade shared sentinel lock to exclusive: {p}")
        yield p
        return
    p.parent.mkdir(parents=True, exist_ok=True)
    rlock = _get_inproc_rlock(str(p))
    non_blocking = timeout_sec <= 0.0
    deadline = time.monotonic() + max(0.0, float(timeout_sec))
    if non_blocking:
        if not rlock.acquire(blocking=False):
            raise BlockingIOError(f"In-process sentinel lock busy: {p}")
    elif not rlock.acquire(timeout=max(0.001, deadline - time.monotonic())):
        raise TimeoutError(f"Timed out after {timeout_sec:.2f}s waiting for thread lock {p}")
    fd: int | None = None
    locked_os = False
    try:
        fd, sleep_s = os.open(str(p), os.O_CREAT | os.O_RDWR, 0o644), 0.002
        while fcntl is not None or msvcrt is not None:
            try:
                if fcntl is not None:
                    fcntl.flock(fd, (fcntl.LOCK_SH if shared else fcntl.LOCK_EX) | fcntl.LOCK_NB)
                else:
                    msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
                locked_os = True
                break
            except (BlockingIOError, OSError):
                if non_blocking:
                    raise BlockingIOError(f"OS sentinel lock busy: {p}")
                if time.monotonic() >= deadline:
                    raise TimeoutError(f"Timed out after {timeout_sec:.2f}s waiting for flock {p}")
                time.sleep(min(sleep_s, max(0.001, deadline - time.monotonic())))
                sleep_s = min(0.025, sleep_s * 1.6)
        held[str(p)] = shared
        yield p
    finally:
        held.pop(str(p), None)
        if fd is not None:
            if locked_os:
                with suppress(OSError):
                    fcntl.flock(fd, fcntl.LOCK_UN) if fcntl is not None else msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
            with suppress(OSError):
                os.close(fd)
        rlock.release()


def _sibling_tmp_path(target: Path) -> Path:
    return target.with_name(f".{target.name}.{os.getpid()}.{threading.get_ident()}.{next(_COUNTER)}.tmp")

def atomic_write_bytes(path: Path | str, data: bytes) -> None:
    """Atomically write `data` to `path` via a unique sibling `.tmp` file and `os.replace`."""
    target = Path(path).expanduser().resolve()
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = _sibling_tmp_path(target)
    try:
        fd = os.open(str(tmp), os.O_CREAT | os.O_WRONLY | os.O_TRUNC, 0o644)
        try:
            view, written = memoryview(data), 0
            while written < len(view):
                written += os.write(fd, view[written:])
            os.fsync(fd)
        finally:
            os.close(fd)
        os.replace(str(tmp), str(target))
    except BaseException:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        raise

def atomic_write_text(path: Path | str, content: str, *, encoding: str = "utf-8") -> None:
    atomic_write_bytes(path, content.encode(encoding))

def atomic_write_json(path: Path | str, payload: Any, *, indent: int = 2, sort_keys: bool = False) -> None:
    atomic_write_text(path, json.dumps(payload, indent=indent, sort_keys=sort_keys) + "\n", encoding="utf-8")

def atomic_copy_file(src: Path | str, dst: Path | str) -> None:
    """Copy `src` to `dst` atomically via a sibling `.tmp` file."""
    src_p, dst_p = Path(src).expanduser().resolve(), Path(dst).expanduser().resolve()
    dst_p.parent.mkdir(parents=True, exist_ok=True)
    tmp = _sibling_tmp_path(dst_p)
    try:
        shutil.copy2(str(src_p), str(tmp))
        os.replace(str(tmp), str(dst_p))
    except BaseException:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def _read_json_dict_or_default(target: Path, default_factory: Callable[[], dict[str, Any]], allow_corrupt_reset: bool) -> dict[str, Any]:
    if not target.is_file():
        return default_factory()
    raw = target.read_text(encoding="utf-8")
    if not raw.strip():
        return default_factory()
    try:
        parsed = json.loads(raw)
    except ValueError:
        if not allow_corrupt_reset:
            raise
        return default_factory()
    return parsed if isinstance(parsed, dict) else default_factory()


def locked_read_modify_write_json(
    path: Path | str, mutator: Callable[[dict[str, Any]], tuple[dict[str, Any], bool] | dict[str, Any]], *,
    sentinel_path: Path | str | None = None, timeout_sec: float = 30.0,
    default_factory: Callable[[], dict[str, Any]] = dict, allow_corrupt_reset: bool = False,
    indent: int = 2, sort_keys: bool = False,
) -> tuple[dict[str, Any], bool]:
    """Serialize JSON read-modify-write under a permanent `.mutex` sentinel + atomic swap."""
    target = Path(path).expanduser().resolve()
    mutex = Path(sentinel_path).expanduser().resolve() if sentinel_path else default_mutex_path(target)
    with exclusive_sentinel_lock(mutex, timeout_sec=timeout_sec):
        current = _read_json_dict_or_default(target, default_factory, allow_corrupt_reset)
        res = mutator(current)
        updated, dirty = res if (isinstance(res, tuple) and len(res) == 2 and isinstance(res[1], bool)) else (res, True)  # type: ignore[assignment]
        if dirty:
            atomic_write_json(target, updated, indent=indent, sort_keys=sort_keys)
        return updated, dirty


def locked_append_jsonl(
    path: Path | str, record: Mapping[str, Any] | str, *, sentinel_path: Path | str | None = None, timeout_sec: float = 30.0,
) -> None:
    """Append a complete JSONL line under a permanent `.mutex` sentinel lock."""
    target = Path(path).expanduser().resolve()
    target.parent.mkdir(parents=True, exist_ok=True)
    mutex = Path(sentinel_path).expanduser().resolve() if sentinel_path else default_mutex_path(target)
    line = record if isinstance(record, str) else json.dumps(dict(record), separators=(",", ":"))
    raw = (line.rstrip("\r\n") + "\n").encode("utf-8")
    with exclusive_sentinel_lock(mutex, timeout_sec=timeout_sec):
        fd = os.open(str(target), os.O_CREAT | os.O_WRONLY | os.O_APPEND, 0o644)
        try:
            view, written = memoryview(raw), 0
            while written < len(view):
                written += os.write(fd, view[written:])
        finally:
            os.close(fd)


def _step_overlay_keys(step: Mapping[str, Any]) -> tuple[tuple[Any, str], tuple[Any, str]]:
    idx = step.get("step_index")
    return (idx, str(step.get("created_at") or "").strip()), (idx, str(step.get("type") or "").strip().upper())


def _parse_complete_jsonl_chunk(raw_chunk: bytes) -> tuple[list[dict[str, Any]], int]:
    last_nl = raw_chunk.rfind(b"\n") if raw_chunk else -1
    if last_nl < 0:
        return [], 0
    items: list[dict[str, Any]] = []
    for raw_ln in raw_chunk[: last_nl + 1].splitlines():
        if not (s := raw_ln.strip()):
            continue
        try:
            obj = json.loads(s.decode("utf-8", errors="replace"))
        except ValueError:
            continue
        if isinstance(obj, dict):
            items.append(obj)
    return items, last_nl + 1


class _JsonlStreamState:
    __slots__ = ("inode", "mtime_ns", "offset", "records")

    def __init__(self, inode: int = -1) -> None:
        self.inode, self.offset, self.mtime_ns, self.records = inode, 0, -1, []


class IncrementalJsonlTailCache:
    """O(delta-bytes) incremental JSONL reader with `transcript_full.jsonl` overlay."""

    def __init__(self) -> None:
        self._lock, self._streams, self.last_bytes_read = threading.RLock(), {}, 0

    def clear(self) -> None:
        with self._lock:
            self._streams.clear()
            self.last_bytes_read = 0

    def _sync_stream(self, path: Path) -> tuple[list[dict[str, Any]], int]:
        try:
            st = path.stat()
        except OSError:
            self._streams.pop(str(path), None)
            return [], 0
        state = self._streams.get(str(path))
        if state is None or state.inode != st.st_ino or st.st_size < state.offset:
            state = self._streams[str(path)] = _JsonlStreamState(st.st_ino)
        if st.st_size == state.offset:
            state.mtime_ns = st.st_mtime_ns
            return state.records, 0
        try:
            with path.open("rb") as fh:
                fh.seek(state.offset)
                chunk = fh.read()
        except OSError:
            return state.records, 0
        new_items, consumed = _parse_complete_jsonl_chunk(chunk)
        if consumed > 0:
            state.records.extend(new_items)
            state.offset += consumed
        if state.offset == st.st_size:
            state.mtime_ns = st.st_mtime_ns
        return state.records, len(chunk)

    def read_jsonl(self, path: Path | str, *, overlay_full: bool = True) -> list[dict[str, Any]]:
        target = Path(path).expanduser().resolve()
        with self._lock:
            records, bytes_read = self._sync_stream(target)
            self.last_bytes_read = bytes_read
            if not records:
                return []
            needs_overlay = overlay_full and target.name == "transcript.jsonl" and any(
                bool(r.get("truncated_fields")) or "<truncated " in str(r.get("content") or "") for r in records
            )
            full_path = target.with_name("transcript_full.jsonl")
            if not needs_overlay or not full_path.is_file():
                return [dict(r) for r in records]
            full_records, full_bytes = self._sync_stream(full_path)
            self.last_bytes_read += full_bytes
            by_ts = {_step_overlay_keys(fr)[0]: fr for fr in full_records if _step_overlay_keys(fr)[0][0] is not None and _step_overlay_keys(fr)[0][1]}
            by_type = {_step_overlay_keys(fr)[1]: fr for fr in full_records if _step_overlay_keys(fr)[1][0] is not None}
            merged: list[dict[str, Any]] = []
            for rec in records:
                if not rec.get("truncated_fields") and "<truncated " not in str(rec.get("content") or ""):
                    merged.append(dict(rec))
                    continue
                k_ts, k_ty = _step_overlay_keys(rec)
                match = (by_ts.get(k_ts) if (k_ts[0] is not None and k_ts[1]) else None) or (by_type.get(k_ty) if k_ty[0] is not None else None)
                if match is not None:
                    combined = {**rec, **match}
                    combined.pop("truncated_fields", None)
                    merged.append(combined)
                else:
                    merged.append(dict(rec))
            return merged


def pair_transcript_tool_executions(steps: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Join `PLANNER_RESPONSE` tool calls with `GENERIC` outputs and async `<SYSTEM_MESSAGE>` completions."""
    bg_done: dict[str, tuple[str, int]] = {}
    for pos, st in enumerate(steps):
        cnt = str(st.get("content") or "")
        for m_fin in _BG_FINISH_RE.finditer(cnt):
            bg_done[m_fin.group(1)] = (m_fin.group(2), pos)
        for m_ab in _BG_ABORT_RE.finditer(cnt):
            tid = m_ab.group(1) or m_ab.group(2) or ""
            if tid and tid not in bg_done:
                bg_done[tid] = ("Command exited with code 130 (cancelled).", pos)
    paired: list[dict[str, Any]] = []
    pending_idx: list[int] = []
    for pos, st in enumerate(steps):
        st_type = str(st.get("type") or "").upper()
        tcs = list(st.get("tool_calls") or st.get("toolCalls") or ())
        if isinstance(st.get("toolCall"), Mapping):
            tcs.append(st["toolCall"])
        if tcs:
            pending_idx.clear()
            single_inline = len(tcs) == 1 and bool(st.get("toolResult") or st.get("output") or st.get("content") or st.get("error"))
            for tc in tcs:
                if not isinstance(tc, Mapping):
                    continue
                nm = str(tc.get("name") or tc.get("tool_name") or tc.get("tool") or "").split(":")[-1]
                raw_args = tc.get("args") if isinstance(tc.get("args"), Mapping) else tc.get("arguments")
                args = dict(raw_args) if isinstance(raw_args, Mapping) else {}
                inl_out = tc.get("output") or tc.get("result") or (st.get("toolResult") or st.get("output") or st.get("content") if single_inline else "")
                inl_err = tc.get("error") or (st.get("error") if single_inline else "")
                inl_rc = tc.get("exit_code")
                done_inl = bool(inl_out or inl_err or inl_rc is not None)
                rec = {
                    "planner_pos": pos, "planner_step_index": st.get("step_index", pos),
                    "output_pos": pos if done_inl else None, "output_step_index": st.get("step_index", pos) if done_inl else None,
                    "tool_name": nm, "args": args, "output": str(inl_out or ""), "error": str(inl_err or ""),
                    "status": str(tc.get("status") or (st.get("status") if single_inline else "") or "PENDING").upper(),
                    "exit_code": int(inl_rc) if isinstance(inl_rc, int) and not isinstance(inl_rc, bool) else None,
                    "background_task_id": "", "completed": done_inl,
                }
                paired.append(rec)
                if not done_inl:
                    pending_idx.append(len(paired) - 1)
        elif st_type in ("GENERIC", "TOOL_RESPONSE") and pending_idx:
            rec = paired[pending_idx.pop(0)]
            out_s, err_s = str(st.get("toolResult") or st.get("output") or st.get("content") or ""), str(st.get("error") or "")
            rec.update({"output_pos": pos, "output_step_index": st.get("step_index", pos), "output": out_s, "error": err_s, "status": str(st.get("status") or "DONE").upper(), "completed": True})
            if m_bg := _BG_START_RE.search(out_s):
                tid = m_bg.group(1)
                rec["background_task_id"] = tid
                if tid in bg_done:
                    rec["output"], rec["output_pos"] = bg_done[tid][0], bg_done[tid][1]
                else:
                    rec["completed"] = False
    for rec in paired:
        if rec["exit_code"] is None:
            m_rc = _EXIT_CODE_RE.search(f"{rec['output']}\n{rec['error']}")
            if m_rc:
                rec["exit_code"] = int(m_rc.group(1))
            elif rec["status"] == "ERROR":
                rec["exit_code"] = 1
    return paired


GLOBAL_JSONL_TAIL_CACHE = IncrementalJsonlTailCache()

__all__ = [
    "GLOBAL_JSONL_TAIL_CACHE", "IncrementalJsonlTailCache", "atomic_copy_file", "atomic_write_bytes",
    "atomic_write_json", "atomic_write_text", "default_mutex_path", "exclusive_sentinel_lock",
    "locked_append_jsonl", "locked_read_modify_write_json", "pair_transcript_tool_executions",
]
