"""Read-only, metadata-only model usage ingress. See docs/MODEL-USAGE.md."""
from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, replace
import json
import os
from pathlib import Path
import re
import stat

_LABEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/@+~-]{0,159}\Z")
_SOURCE = re.compile(r"[a-z0-9][a-z0-9._-]{0,63}\Z")
RESERVED = {"hermes", "z0live", "z0live-lane"}
MAX_LINE = 4096
MAX_FILE = 32 * 1024 * 1024
MAX_ROWS = 250_000
MAX_FILES = 256


@dataclass(frozen=True)
class Event:
    source: str
    id: str
    at: int
    model: str
    provider: str | None = None
    location: str | None = None
    local: bool | None = None
    tokens: int | None = None
    duration: float | None = None
    cost: float | None = None
    failed: bool | None = None


@dataclass(frozen=True)
class UsageData:
    events: tuple[Event, ...] = ()
    notices: tuple[str, ...] = ()


def label(value: object) -> str | None:
    return value if isinstance(value, str) and _LABEL.fullmatch(value) else None


def provider_label(value: object) -> str | None:
    return label(value) if isinstance(value, str) and value.casefold() != "unknown" else None


def number(value: object, upper: int) -> int | float | None:
    return value if isinstance(value, (int, float)) and not isinstance(value, bool) and 0 <= value <= upper else None


def _object(pairs: list[tuple]) -> dict:
    result: dict = {}
    for key, value in pairs:
        if key in result:
            raise ValueError
        result[key] = value
    return result


def _parse(line: bytes) -> Event:
    row = json.loads(line.decode("utf-8"), object_pairs_hook=_object)
    fields = {"version", "id", "source", "timestampMs", "model", "provider", "location",
              "localInference", "tokens", "durationMs", "cost", "failed"}
    if not isinstance(row, dict) or row.keys() - fields or type(row.get("version")) is not int or row["version"] != 1:
        raise ValueError
    source, at = row.get("source"), row.get("timestampMs")
    id_, model = label(row.get("id")), label(row.get("model"))
    if (not isinstance(source, str) or not _SOURCE.fullmatch(source) or source in RESERVED
            or id_ is None or model is None or type(at) is not int or not 0 < at <= 253402214400000):
        raise ValueError
    for key in ("provider", "location"):
        if row.get(key) is not None and not label(row[key]):
            raise ValueError
    for key in ("localInference", "failed"):
        if row.get(key) is not None and type(row[key]) is not bool:
            raise ValueError
    tokens, duration, cost = (row.get(k) for k in ("tokens", "durationMs", "cost"))
    if tokens is not None and (type(tokens) is not int or not 0 <= tokens <= 2**53-1):
        raise ValueError
    if duration is not None and number(duration, 86_400_000) is None:
        raise ValueError
    if cost is not None and number(cost, 1_000_000) is None:
        raise ValueError
    local = row.get("localInference")
    # Keep locality and raw cost independent while reconciling partial exports.
    return Event(source, id_, at, model, provider_label(row.get("provider")), row.get("location"),
                 local, tokens, duration, cost or None, row.get("failed"))


def reconcile(events: Iterable[Event]) -> UsageData:
    """Collapse explicit identities only. Merge absent fields; quarantine contradictory identities."""
    unique: dict[tuple[str, str], Event | None] = {}
    optional = ("provider", "location", "local", "tokens", "duration", "cost", "failed")
    for event in events:
        key = event.source, event.id
        if key not in unique:
            unique[key] = event
            continue
        old = unique[key]
        if old is None:
            continue
        if (old.at != event.at or old.model != event.model or any(
            getattr(old, k) is not None and getattr(event, k) is not None and getattr(old, k) != getattr(event, k)
            for k in optional
        )):
            unique[key] = None
        else:
            unique[key] = replace(old, **{k: getattr(event, k) for k in optional if getattr(old, k) is None})
    conflicts = sum(e is None for e in unique.values())
    kept = (e for e in unique.values() if e is not None)
    rows = tuple(sorted((replace(e, cost=0) if e.local is True and e.cost is None else e for e in kept),
                        key=lambda e: (e.at, e.source, e.id)))
    return UsageData(rows, (f"{conflicts} conflicting model usage identities skipped.",) if conflicts else ())


def _files(root: Path) -> list[Path]:
    if root.is_symlink():
        return []
    return sorted(path for path in root.glob("*.jsonl") if not path.name.startswith("."))


def files(root: Path | None) -> list[Path]:
    return _files(root)[:MAX_FILES+1] if root is not None else []


def _identity(info: os.stat_result) -> tuple:
    return info.st_dev, info.st_ino, info.st_mode, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def _read(directory: int, name: str, limit: int) -> tuple[list[Event], int, int]:
    """Pin a regular file, bound input, and discard files changed during the read."""
    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
    try:
        before = os.fstat(fd)
        if not stat.S_ISREG(before.st_mode) or before.st_size > MAX_FILE:
            raise OSError
        stream = os.fdopen(fd, "rb", closefd=False)
        with stream:
            events, bad, seen = _read_lines(stream, before.st_size, limit)
        if (_identity(before) != _identity(os.fstat(fd)) or
                _identity(before) != _identity(os.stat(name, dir_fd=directory, follow_symlinks=False))):
            raise OSError
        return events, bad, seen
    finally:
        os.close(fd)


def _read_lines(stream, remaining: int, limit: int) -> tuple[list[Event], int, int]:
    events, bad, seen = [], 0, 0
    while remaining:
        line = stream.readline(min(MAX_LINE + 1, remaining))
        if not line:
            raise OSError
        remaining -= len(line)
        seen += 1
        if seen > limit:
            raise OverflowError
        if not line.endswith(b"\n") or len(line) > MAX_LINE:
            while line and not line.endswith(b"\n") and remaining:
                line = stream.readline(min(MAX_LINE + 1, remaining))
                remaining -= len(line)
            bad += 1
        elif line.strip():
            try:
                events.append(_parse(line))
            except (ValueError, RecursionError):
                bad += 1
    return events, bad, seen


def load(root: Path | None) -> UsageData:
    if root is None:
        return UsageData()
    if not hasattr(os, "O_NOFOLLOW") or os.open not in os.supports_dir_fd:
        return UsageData(notices=("External model usage import is unsupported on this platform.",))
    try:
        directory = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    except OSError:
        return UsageData(notices=("External model usage directory unavailable.",))
    events, total, bad, unreadable = [], 0, 0, 0
    try:
        before = _identity(os.fstat(directory))
        names = sorted(name for name in os.listdir(directory) if name.endswith(".jsonl") and not name.startswith("."))
        if len(names) > MAX_FILES:
            return UsageData(notices=("External model usage import exceeds the file limit.",))
        for name in names:
            try:
                rows, rejected, seen = _read(directory, name, MAX_ROWS - total)
            except OSError:
                unreadable += 1
                continue
            except OverflowError:
                return UsageData(notices=("External model usage import exceeds the row limit.",))
            bad += rejected
            total += seen
            events.extend(rows)
        if before != _identity(os.fstat(directory)) or before != _identity(root.lstat()):
            raise OSError
    except OSError:
        return UsageData(notices=("External model usage directory unreadable or changed during import.",))
    finally:
        os.close(directory)
    notices = ()
    if unreadable:
        notices += (f"{unreadable} external model usage files unreadable, unstable or over the size limit; files skipped.",)
    if bad:
        notices += (f"{bad} invalid external model usage records skipped.",)
    merged = reconcile(events)
    return UsageData(merged.events, notices + merged.notices)
