"""Store sanitized Antigravity CLI status-line events for the dashboard."""

from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timedelta, timezone
import json
import math
import os
from pathlib import Path
import stat
import tempfile
from typing import Any


_FILE_NAME = "antigravity_cli_statusline.json"
_SCHEMA_VERSION = 1
_MAX_BYTES = 16 * 1024
_MAX_AGE = timedelta(minutes=10)
_MAX_RESET = timedelta(days=31)
_REPARSE_POINT = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
_AGENT_STATES = {
    "idle", "working", "tool_use", "reviewing", "authenticating",
    "initializing", "error",
}
_QUOTA_WINDOWS = {
    "gemini-weekly": "weekly",
    "gemini-5h": "five_hour",
    "gemini-five-hour": "five_hour",
    "gemini-5-hour": "five_hour",
}


def record_statusline(
    payload: dict[str, Any], state_dir: Path, now: datetime | None = None
) -> dict[str, Any] | None:
    """Keep only explicit agent state and recognized Gemini quota buckets."""
    if not isinstance(payload, dict):
        return None
    product = payload.get("product")
    if product is not None and product != "antigravity":
        return None
    state = payload.get("agent_state")
    if not isinstance(state, str) or state not in _AGENT_STATES:
        return None

    observed = _utc_time(now)
    path = _status_path(state_dir)
    if path is None:
        return None
    previous = _read_saved(path)
    old_subscription = (previous or {}).get("subscription")

    subscription = None
    if state != "authenticating":
        subscription = _parse_quota(payload.get("quota"), observed)
    if subscription is None:
        subscription = deepcopy(old_subscription)

    saved = {
        "version": _SCHEMA_VERSION,
        "observed_at": _iso(observed),
        "authentication_required": state == "authenticating",
        "subscription": subscription,
    }
    if not _atomic_save(path, saved):
        return None
    return _public_snapshot(saved, observed)


def read_statusline(state_dir: Path, now: datetime | None = None) -> dict[str, Any] | None:
    """Read the latest local statusline summary, marking old heartbeats stale."""
    path = _status_path(state_dir)
    if path is None:
        return None
    saved = _read_saved(path)
    if saved is None:
        return None
    current = _utc_time(now)
    return _public_snapshot(saved, current)


def _utc_time(value: datetime | None) -> datetime:
    current = value or datetime.now(timezone.utc)
    if current.tzinfo is None or current.utcoffset() is None:
        current = current.astimezone()
    return current.astimezone(timezone.utc)


def _iso(value: datetime) -> str:
    return value.isoformat(timespec="seconds").replace("+00:00", "Z")


def _aware_time(value: object) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        return None
    return parsed.astimezone(timezone.utc)


def _reparse(info: os.stat_result) -> bool:
    return stat.S_ISLNK(info.st_mode) or bool(
        getattr(info, "st_file_attributes", 0) & _REPARSE_POINT
    )


def _finite_number(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        number = float(value)
    except (OverflowError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _status_path(state_dir: Path) -> Path | None:
    try:
        directory = Path(state_dir).absolute()
        info = directory.lstat()
    except (OSError, TypeError, ValueError):
        return None
    if _reparse(info) or not stat.S_ISDIR(info.st_mode):
        return None
    for parent in directory.parents:
        try:
            if _reparse(parent.lstat()):
                return None
        except OSError:
            return None
    path = directory / _FILE_NAME
    try:
        existing_info = path.lstat()
    except FileNotFoundError:
        existing_info = None
    except OSError:
        return None
    if existing_info is not None and _reparse(existing_info):
        return None
    return path


def _read_saved(path: Path) -> dict[str, Any] | None:
    try:
        info = path.lstat()
        if _reparse(info) or not stat.S_ISREG(info.st_mode) or info.st_size > _MAX_BYTES:
            return None
        raw = path.read_bytes()
        if len(raw) > _MAX_BYTES:
            return None
        value = json.loads(raw.decode("utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        return None
    if not isinstance(value, dict) or value.get("version") != _SCHEMA_VERSION:
        return None
    observed = _aware_time(value.get("observed_at"))
    if observed is None:
        return None
    auth = value.get("authentication_required")
    if type(auth) is not bool:
        return None
    subscription = _clean_saved_subscription(value.get("subscription"))
    if value.get("subscription") is not None and subscription is None:
        return None
    return {
        "version": _SCHEMA_VERSION,
        "observed_at": _iso(observed),
        "authentication_required": auth,
        "subscription": subscription,
    }


def _clean_saved_subscription(value: object) -> dict[str, Any] | None:
    if not isinstance(value, dict) or value.get("source") != "Antigravity CLI statusline":
        return None
    updated_at = _aware_time(value.get("updated_at"))
    if updated_at is None:
        return None
    clean: dict[str, Any] = {
        "updated_at": _iso(updated_at),
        "source": "Antigravity CLI statusline",
    }
    for window in ("weekly", "five_hour"):
        bucket = value.get(window)
        if bucket is None:
            continue
        if not isinstance(bucket, dict) or bucket.get("known") is not True:
            return None
        percent = _finite_number(bucket.get("remaining_percent"))
        if percent is None or not 0 <= percent <= 100:
            return None
        reset_at = bucket.get("reset_at")
        parsed_reset = _aware_time(reset_at) if reset_at is not None else None
        if reset_at is not None and parsed_reset is None:
            return None
        clean[window] = {
            "known": True,
            "remaining_percent": round(percent, 2),
            "reset_at": _iso(parsed_reset) if parsed_reset else None,
        }
    return clean if any(window in clean for window in ("weekly", "five_hour")) else None


def _parse_quota(payload: object, now: datetime) -> dict[str, Any] | None:
    if not isinstance(payload, dict) or len(payload) > 32:
        return None
    buckets: dict[str, list[dict[str, Any]]] = {"weekly": [], "five_hour": []}
    for bucket_id, bucket in payload.items():
        window = _QUOTA_WINDOWS.get(bucket_id) if isinstance(bucket_id, str) else None
        if window is None or not isinstance(bucket, dict) or bucket.get("disabled") is True:
            continue
        fraction = _finite_number(bucket.get("remaining_fraction"))
        if fraction is None or not 0 <= fraction <= 1:
            continue
        reset_at = _quota_reset(bucket, now)
        buckets[window].append({
            "known": True,
            "remaining_percent": round(fraction * 100, 2),
            "reset_at": reset_at,
        })
    result = {window: values[0] for window, values in buckets.items() if len(values) == 1}
    if not result:
        return None
    return {
        **result,
        "updated_at": _iso(now),
        "source": "Antigravity CLI statusline",
    }


def _quota_reset(bucket: dict[str, Any], now: datetime) -> str | None:
    reset_at = _aware_time(bucket.get("reset_time"))
    if reset_at is not None:
        return _iso(reset_at)
    seconds = _finite_number(bucket.get("reset_in_seconds"))
    if seconds is None or seconds < 0 or seconds > _MAX_RESET.total_seconds():
        return None
    return _iso(now + timedelta(seconds=seconds))


def _public_snapshot(saved: dict[str, Any], now: datetime) -> dict[str, Any]:
    observed = _aware_time(saved["observed_at"])
    stale = observed is None or observed > now or now - observed > _MAX_AGE
    subscription = deepcopy(saved["subscription"])
    if subscription is not None:
        quota_updated = _aware_time(subscription.get("updated_at"))
        stale = stale or quota_updated is None or quota_updated > now or now - quota_updated > _MAX_AGE
    return {
        "observed_at": saved["observed_at"],
        "authentication_required": saved["authentication_required"],
        "subscription": subscription,
        "stale": bool(stale),
    }


def _atomic_save(path: Path, value: dict[str, Any]) -> bool:
    payload = json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8")
    if len(payload) > _MAX_BYTES:
        return False
    temporary: str | None = None
    try:
        descriptor, temporary = tempfile.mkstemp(prefix=".antigravity-cli-status.", suffix=".tmp", dir=path.parent)
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        try:
            existing_info = path.lstat()
        except FileNotFoundError:
            existing_info = None
        if existing_info is not None and _reparse(existing_info):
            return False
        os.replace(temporary, path)
        temporary = None
        return True
    except (OSError, TypeError, ValueError):
        return False
    finally:
        if temporary is not None:
            try:
                os.unlink(temporary)
            except OSError:
                pass
