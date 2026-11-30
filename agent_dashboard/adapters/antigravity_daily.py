"""Read reliable daily token totals from Antigravity's local transcript logs."""

from __future__ import annotations

from datetime import date, datetime
import json
import os
from pathlib import Path
import re
import stat
import time
from typing import Any


_UUID_DIRECTORY = re.compile(
    r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$"
)
_MAX_BRAIN_ENTRIES = 4096
_MAX_TRANSCRIPTS = 256
_MAX_FILE_BYTES = 8 * 1024 * 1024
_MAX_TOTAL_BYTES = 64 * 1024 * 1024
_MAX_LINE_BYTES = 1024 * 1024
_MAX_SCAN_SECONDS = 3.0
_MAX_COUNTER = 2**64 - 1
_REPARSE_POINT = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)


class _Unavailable(Exception):
    """The bounded scan could not establish a complete trustworthy total."""


def _is_reparse_point(info: os.stat_result) -> bool:
    return stat.S_ISLNK(info.st_mode) or bool(
        getattr(info, "st_file_attributes", 0) & _REPARSE_POINT
    )


def _safe_directory(path: Path, *, optional: bool = False) -> bool:
    try:
        info = path.lstat()
    except FileNotFoundError:
        if optional:
            return False
        raise _Unavailable from None
    except OSError:
        raise _Unavailable from None
    if _is_reparse_point(info):
        raise _Unavailable
    if not stat.S_ISDIR(info.st_mode):
        if optional:
            raise _Unavailable
        raise _Unavailable
    return True


def _candidate_files(brain: Path, deadline: float) -> list[tuple[str, Path, os.stat_result]]:
    _safe_directory(brain)
    candidates: list[tuple[str, Path, os.stat_result]] = []
    entries_seen = 0
    try:
        with os.scandir(brain) as entries:
            for entry in entries:
                if time.monotonic() > deadline:
                    raise _Unavailable
                entries_seen += 1
                if entries_seen > _MAX_BRAIN_ENTRIES:
                    raise _Unavailable
                if not _UUID_DIRECTORY.fullmatch(entry.name):
                    continue
                try:
                    directory_info = entry.stat(follow_symlinks=False)
                except OSError:
                    raise _Unavailable from None
                if _is_reparse_point(directory_info):
                    raise _Unavailable
                if not stat.S_ISDIR(directory_info.st_mode):
                    continue

                transcript_dir = brain / entry.name / ".system_generated" / "logs"
                if not _safe_directory(brain / entry.name / ".system_generated", optional=True):
                    continue
                if not _safe_directory(transcript_dir, optional=True):
                    continue
                path = transcript_dir / "transcript.jsonl"
                try:
                    info = path.lstat()
                except FileNotFoundError:
                    continue
                except OSError:
                    raise _Unavailable from None
                if _is_reparse_point(info) or not stat.S_ISREG(info.st_mode):
                    raise _Unavailable
                if info.st_size < 0 or info.st_size > _MAX_FILE_BYTES:
                    raise _Unavailable
                candidates.append((entry.name, path, info))
                if len(candidates) > _MAX_TRANSCRIPTS:
                    raise _Unavailable
    except OSError:
        raise _Unavailable from None
    return candidates


def _aware_timestamp(value: object) -> datetime:
    if not isinstance(value, str) or not value:
        raise _Unavailable
    text = value[:-1] + "+00:00" if value.endswith("Z") else value
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        raise _Unavailable from None
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise _Unavailable
    return parsed


def _counter(value: object) -> int:
    if type(value) is not int or value < 0 or value > _MAX_COUNTER:
        raise _Unavailable
    return value


def _read_transcript(
    identity: str,
    path: Path,
    original_info: os.stat_result,
    current: datetime,
    today: date,
    totals: list[int],
    seen: dict[tuple[str, int], tuple[date, tuple[int, int, int]]],
    deadline: float,
    remaining_bytes: int,
) -> int:
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
    try:
        descriptor = os.open(path, flags)
    except OSError:
        raise _Unavailable from None
    with os.fdopen(descriptor, "rb") as stream:
        opened_info = os.fstat(stream.fileno())
        if (_is_reparse_point(opened_info) or not stat.S_ISREG(opened_info.st_mode)
                or opened_info.st_size != original_info.st_size
                or (original_info.st_ino and opened_info.st_ino != original_info.st_ino)
                or (original_info.st_dev and opened_info.st_dev != original_info.st_dev)):
            raise _Unavailable
        consumed = 0
        while True:
            if time.monotonic() > deadline:
                raise _Unavailable
            line = stream.readline(_MAX_LINE_BYTES + 1)
            if not line:
                break
            consumed += len(line)
            if (len(line) > _MAX_LINE_BYTES or consumed > remaining_bytes
                    or not line.endswith(b"\n")):
                raise _Unavailable
            try:
                decoded = line.decode("utf-8")
                if not decoded.strip():
                    continue
                row: Any = json.loads(decoded)
            except (UnicodeDecodeError, json.JSONDecodeError):
                raise _Unavailable from None
            if not isinstance(row, dict):
                raise _Unavailable
            if row.get("type") != "PLANNER_RESPONSE" or row.get("status") != "DONE":
                continue

            occurred = _aware_timestamp(row.get("created_at"))
            if occurred > current:
                raise _Unavailable
            occurred_day = occurred.astimezone(current.tzinfo).date()
            if occurred_day != today:
                continue
            step = row.get("step_index")
            if type(step) is not int or step < 0:
                raise _Unavailable
            counts = (
                _counter(row.get("input_tokens")),
                _counter(row.get("output_tokens")),
                _counter(row.get("cache_read_tokens")),
            )
            key = (identity, step)
            prior = seen.get(key)
            if prior is not None:
                if prior != (occurred_day, counts):
                    raise _Unavailable
                continue
            seen[key] = (occurred_day, counts)
            for index, count in enumerate(counts):
                totals[index] += count

        final_info = os.fstat(stream.fileno())
        if (final_info.st_size != original_info.st_size
                or final_info.st_mtime_ns != original_info.st_mtime_ns
                or consumed != original_info.st_size):
            raise _Unavailable
    return consumed


def _unknown(today: date) -> dict[str, Any]:
    return {
        "known": False,
        "scope": "today",
        "date": today.isoformat(),
        "input": None,
        "output": None,
        "cached": None,
        "total": None,
    }


def read_today_tokens(brain: Path, now: datetime | None = None) -> dict[str, Any]:
    """Return today's local Antigravity token totals, or an explicit unknown.

    Only complete PLANNER_RESPONSE/DONE records with aware timestamps and
    validated counters are used. Limits and malformed or changing files fail
    closed so a partial scan cannot be mistaken for a smaller daily total.
    """
    current = now or datetime.now().astimezone()
    if current.tzinfo is None or current.utcoffset() is None:
        current = current.astimezone()
    today = current.date()
    unknown = _unknown(today)
    deadline = time.monotonic() + _MAX_SCAN_SECONDS
    totals = [0, 0, 0]
    seen: dict[tuple[str, int], tuple[date, tuple[int, int, int]]] = {}
    try:
        candidates = _candidate_files(Path(brain), deadline)
        total_size = sum(info.st_size for _, _, info in candidates)
        if total_size > _MAX_TOTAL_BYTES:
            return unknown
        consumed = 0
        for identity, path, info in candidates:
            consumed += _read_transcript(
                identity, path, info, current, today, totals, seen, deadline,
                _MAX_TOTAL_BYTES - consumed,
            )
        if not seen:
            return unknown
    except _Unavailable:
        return unknown
    return {
        "known": True,
        "scope": "today",
        "date": today.isoformat(),
        "input": totals[0],
        "output": totals[1],
        "cached": totals[2],
        "total": totals[0] + totals[1],
    }
