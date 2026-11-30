"""Install Antigravity lifecycle hooks and read bounded local activity state.

The hook input is treated as untrusted data. Only a canonical conversation UUID
and the Stop event's boolean ``fullyIdle`` value are read; payload text, paths,
and credentials are never copied to disk.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import tempfile
import time
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterator
from uuid import UUID


HOOK_GROUP_NAME = "kv-agent-desk-activity"
HOOK_TIMEOUT_SECONDS = 6

_ACTIVITY_DIRECTORY = "antigravity_hook_activity"
_RECORD_VERSION = 1
_EVENT_TTL = timedelta(minutes=10)
_MAX_CONVERSATIONS = 256
_MAX_RECORD_BYTES = 512
_MAX_CONFIG_BYTES = 4 * 1024 * 1024
_MAX_LOCK_WAIT_SECONDS = 1.5
_HASH_NAME = re.compile(r"^[0-9a-f]{64}\.json$")
_STATE_LABELS = {"working": "工作中", "idle": "空闲", "unknown": "数据待更新"}


def install_hooks(
    executable: Path,
    state_dir: Path,
    app_dir: Path | None = None,
) -> Path:
    """Merge KV Agent Desk's named PreInvocation/Stop group into App config.

    ``app_dir`` is the Antigravity App data directory (normally
    ``~/.gemini/antigravity``); its sibling ``config/hooks.json`` is the
    documented global hooks file. The default uses the same location below the
    current user's home directory. Existing hook groups are preserved. A group
    with our name is accepted only when it exactly matches this installation,
    making repeated installs safe without overwriting a user's edits.

    Returns the hooks.json path. Invalid/unreadable configs and name conflicts
    raise instead of changing the file.
    """

    exe_path = _absolute_command_path(executable, "executable")
    state_path = _absolute_command_path(state_dir, "state_dir")
    hooks_path = _hooks_file_path(app_dir)
    hooks_dir = hooks_path.parent
    _assert_no_link_components(hooks_dir)
    hooks_dir.mkdir(parents=True, exist_ok=True)
    _assert_real_directory(hooks_dir)
    _assert_no_link(hooks_path)

    group = _hook_group(exe_path, state_path)
    lock_path = hooks_dir / ".hooks.json.kv-agent-desk.lock"
    with _file_lock(lock_path):
        _assert_no_link(hooks_path)
        settings: dict[str, Any] = {}
        if hooks_path.exists():
            if not hooks_path.is_file():
                raise ValueError("hooks.json is not a regular file")
            if hooks_path.stat().st_size > _MAX_CONFIG_BYTES:
                raise ValueError("hooks.json exceeds the size limit")
            try:
                settings = json.loads(hooks_path.read_text(encoding="utf-8-sig"))
            except (OSError, UnicodeError, json.JSONDecodeError) as exc:
                raise ValueError("hooks.json is not valid JSON") from exc
            if not isinstance(settings, dict):
                raise ValueError("hooks.json must contain a JSON object")

        if HOOK_GROUP_NAME in settings:
            previous = settings[HOOK_GROUP_NAME]
            if previous != group:
                raise ValueError(f"refusing to replace existing {HOOK_GROUP_NAME!r} hook group")
            return hooks_path

        settings[HOOK_GROUP_NAME] = group
        _atomic_write_json(hooks_path, settings)
    return hooks_path


def record_event(event: str, payload: dict[str, Any], state_dir: Path, now: datetime | None = None) -> None:
    """Record one allowlisted lifecycle event in a per-conversation file.

    ``start`` is emitted for PreInvocation and marks the conversation active.
    ``stop`` with ``fullyIdle is True`` marks it idle; ``False`` marks it active
    because background work remains. Unknown events and malformed identities are
    rejected. A capacity or lock limit fails closed without a partial write.
    """

    if event not in {"start", "stop"}:
        raise ValueError("unsupported Antigravity hook event")
    if not isinstance(payload, dict):
        raise ValueError("hook payload must be a JSON object")
    conversation_id = _canonical_conversation_id(payload.get("conversationId"))
    _validate_desktop_transcript_path(payload.get("transcriptPath"), conversation_id)
    if event == "stop":
        fully_idle = payload.get("fullyIdle")
        if type(fully_idle) is not bool:
            raise ValueError("Stop payload must contain a boolean fullyIdle field")
        state = "idle" if fully_idle else "active"
    else:
        state = "active"

    observed_at = _utc_datetime(now)
    state_root = _activity_directory(state_dir, create=True)
    digest = hashlib.sha256(conversation_id.encode("ascii")).hexdigest()
    record_path = state_root / f"{digest}.json"
    lock_path = state_root / ".lock"

    with _file_lock(lock_path):
        _assert_no_link(record_path)
        # A delayed callback must not roll back a newer state written by another
        # concurrent Antigravity process for the same conversation.
        previous = _load_record(record_path)
        if previous is not None and observed_at < previous["updated_at"]:
            return

        incomplete = _prune_expired_records(state_root, observed_at, keep=record_path)
        if not record_path.exists() and _conversation_count(state_root) >= _MAX_CONVERSATIONS:
            incomplete = True
            _write_incomplete_marker(state_root, observed_at)
            return

        if incomplete:
            _write_incomplete_marker(state_root, observed_at)
        _atomic_write_json(
            record_path,
            {
                "version": _RECORD_VERSION,
                "state": state,
                "updated_at": _format_timestamp(observed_at),
            },
        )


def read_activity(
    state_dir: Path,
    now: datetime | None = None,
    *,
    not_before: datetime | None = None,
) -> dict[str, Any] | None:
    """Read fresh activity from conversations observed by this Hook integration.

    Only records younger than the ten-minute TTL and not older than
    ``not_before`` are eligible. The tracked scope is precisely the set of
    conversation IDs observed in this state directory. A known zero is emitted
    only when eligible evidence is complete and every watched conversation's
    last state is idle. No files, only stale files, or only malformed/future
    files return ``None``. Incomplete evidence alongside fresh events returns an
    explicit unknown snapshot instead of a misleading count.
    """

    current_time = _utc_datetime(now)
    threshold = _utc_datetime(not_before) if not_before is not None else None
    try:
        state_root = _activity_directory(state_dir, create=False)
    except (OSError, ValueError):
        return None
    if not state_root.exists():
        return None

    try:
        _assert_real_directory(state_root)
        entries: list[os.DirEntry[str]] = []
        with os.scandir(state_root) as scanner:
            for entry in scanner:
                entries.append(entry)
                if len(entries) > _MAX_CONVERSATIONS + 4:
                    return None
    except OSError:
        return None

    events: list[tuple[str, datetime]] = []
    uncertain = False
    marker_fresh, marker_invalid = _incomplete_marker_status(state_root, current_time, threshold)
    if marker_fresh or marker_invalid:
        uncertain = True

    record_entries = [entry for entry in entries if _HASH_NAME.fullmatch(entry.name)]
    if len(record_entries) > _MAX_CONVERSATIONS:
        uncertain = True

    for entry in record_entries[:_MAX_CONVERSATIONS]:
        path = state_root / entry.name
        try:
            if entry.is_symlink() or not entry.is_file(follow_symlinks=False):
                uncertain = True
                continue
            record = _load_record(path)
        except (OSError, ValueError):
            uncertain = True
            continue
        if record is None:
            uncertain = True
            continue

        updated_at = record["updated_at"]
        if updated_at > current_time or (threshold is not None and updated_at < threshold):
            uncertain = True if updated_at > current_time else uncertain
            continue
        age = current_time - updated_at
        if age > _EVENT_TTL:
            if record["state"] == "active":
                uncertain = True
            continue
        events.append((record["state"], updated_at))

    if not events:
        return None

    newest = max(updated_at for _, updated_at in events)
    if uncertain:
        return _activity_snapshot(None, False, "unknown", newest)

    active_count = sum(state == "active" for state, _ in events)
    observed_state = "working" if active_count else "idle"
    return _activity_snapshot(active_count, True, observed_state, newest)


def _hooks_file_path(app_dir: Path | None) -> Path:
    if app_dir is None:
        app_data_dir = Path.home() / ".gemini" / "antigravity"
    else:
        app_data_dir = Path(app_dir).expanduser()
    _reject_control_path(app_data_dir, "app_dir")
    if app_data_dir.name.casefold() != "antigravity":
        raise ValueError("app_dir must be the Antigravity App data directory")
    _assert_no_link_components(app_data_dir.absolute())
    # The official App customization file is a sibling of App data:
    # ~/.gemini/config/hooks.json.
    return app_data_dir.absolute().parent / "config" / "hooks.json"


def _hook_group(executable: Path, state_dir: Path) -> dict[str, Any]:
    def command(event: str) -> str:
        return subprocess.list2cmdline(
            [
                str(executable),
                "--antigravity-hook",
                event,
                "--state-dir",
                str(state_dir),
            ]
        )

    return {
        "PreInvocation": [
            {"type": "command", "command": command("start"), "timeout": HOOK_TIMEOUT_SECONDS}
        ],
        "Stop": [
            {"type": "command", "command": command("stop"), "timeout": HOOK_TIMEOUT_SECONDS}
        ],
    }


def _absolute_command_path(value: Path, label: str) -> Path:
    path = Path(value).expanduser()
    _reject_control_path(path, label)
    return path.absolute()


def _reject_control_path(path: Path, label: str) -> None:
    value = str(path)
    if not value or any(ord(character) < 32 for character in value):
        raise ValueError(f"{label} contains an invalid path")


def _canonical_conversation_id(value: Any) -> str:
    if not isinstance(value, str) or len(value) != 36:
        raise ValueError("conversationId must be a canonical UUID")
    try:
        parsed = UUID(value)
    except (ValueError, AttributeError) as exc:
        raise ValueError("conversationId must be a canonical UUID") from exc
    canonical = str(parsed)
    if value.casefold() != canonical:
        raise ValueError("conversationId must be a canonical UUID")
    return canonical


def _validate_desktop_transcript_path(value: Any, conversation_id: str) -> None:
    """Accept only the documented desktop transcript path, without opening it."""

    if not isinstance(value, str) or not value or len(value) > 32768:
        raise ValueError("transcriptPath must identify an Antigravity App transcript")
    raw = value.strip()
    if not raw or re.search(r"(^|[\\/])\.\.?([\\/]|$)", raw):
        raise ValueError("transcriptPath is not a canonical App transcript path")
    if raw.startswith("~"):
        if len(raw) == 1 or raw[1] not in {"/", "\\"}:
            raise ValueError("transcriptPath is not a canonical App transcript path")
        candidate = Path.home() / raw[2:]
    else:
        candidate = Path(raw)
    if not candidate.is_absolute():
        raise ValueError("transcriptPath must be absolute")

    expected = (
        Path.home()
        / ".gemini"
        / "antigravity"
        / "brain"
        / conversation_id
        / ".system_generated"
        / "logs"
        / "transcript.jsonl"
    )
    actual_lexical = os.path.normcase(os.path.normpath(os.path.abspath(str(candidate))))
    expected_lexical = os.path.normcase(os.path.normpath(os.path.abspath(str(expected))))
    if actual_lexical != expected_lexical:
        raise ValueError("transcriptPath is not the current desktop conversation transcript")


def _activity_directory(state_dir: Path, *, create: bool) -> Path:
    state_path = Path(state_dir).expanduser().absolute()
    _reject_control_path(state_path, "state_dir")
    if not state_path.parts or state_path == Path(state_path.anchor):
        raise ValueError("state_dir must be a dedicated directory")
    _assert_no_link_components(state_path)
    if create:
        state_path.mkdir(parents=True, exist_ok=True)
    if state_path.exists():
        _assert_real_directory(state_path)
    state_root = state_path / _ACTIVITY_DIRECTORY
    _assert_no_link(state_root)
    if create:
        state_root.mkdir(exist_ok=True)
    if state_root.exists():
        _assert_real_directory(state_root)
    return state_root


def _assert_no_link_components(path: Path) -> None:
    absolute = path.absolute()
    for candidate in reversed((absolute, *absolute.parents)):
        _assert_no_link(candidate)


def _assert_no_link(path: Path) -> None:
    try:
        is_link = path.is_symlink()
        is_junction = path.is_junction() if hasattr(path, "is_junction") else False
    except OSError as exc:
        raise ValueError("unable to validate local path") from exc
    if is_link or is_junction:
        raise ValueError("symbolic links and junctions are not allowed")


def _assert_real_directory(path: Path) -> None:
    _assert_no_link(path)
    if not path.is_dir():
        raise ValueError("expected a regular directory")


@contextmanager
def _file_lock(path: Path) -> Iterator[None]:
    _assert_no_link(path)
    flags = os.O_CREAT | os.O_RDWR
    if hasattr(os, "O_BINARY"):
        flags |= os.O_BINARY
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    try:
        descriptor = os.open(path, flags, 0o600)
    except OSError as exc:
        raise ValueError("unable to open local lock file") from exc

    acquired = False
    try:
        if os.name == "nt":
            import msvcrt

            if os.fstat(descriptor).st_size == 0:
                os.write(descriptor, b"\0")
            deadline = time.monotonic() + _MAX_LOCK_WAIT_SECONDS
            while True:
                try:
                    os.lseek(descriptor, 0, os.SEEK_SET)
                    msvcrt.locking(descriptor, msvcrt.LK_NBLCK, 1)
                    acquired = True
                    break
                except OSError:
                    if time.monotonic() >= deadline:
                        raise TimeoutError("timed out waiting for local activity lock")
                    time.sleep(0.02)
        else:
            import fcntl

            deadline = time.monotonic() + _MAX_LOCK_WAIT_SECONDS
            while True:
                try:
                    fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    acquired = True
                    break
                except BlockingIOError:
                    if time.monotonic() >= deadline:
                        raise TimeoutError("timed out waiting for local activity lock")
                    time.sleep(0.02)
        yield
    finally:
        if acquired:
            if os.name == "nt":
                import msvcrt

                os.lseek(descriptor, 0, os.SEEK_SET)
                msvcrt.locking(descriptor, msvcrt.LK_UNLCK, 1)
            else:
                import fcntl

                fcntl.flock(descriptor, fcntl.LOCK_UN)
        os.close(descriptor)


def _atomic_write_json(path: Path, value: dict[str, Any]) -> None:
    _assert_no_link(path)
    parent = path.parent
    _assert_real_directory(parent)
    encoded = json.dumps(value, ensure_ascii=False, separators=(",", ":")) + "\n"
    descriptor, temporary_name = tempfile.mkstemp(prefix=".kv-agent-", suffix=".tmp", dir=parent)
    temporary_path = Path(temporary_name)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as stream:
            stream.write(encoded)
            stream.flush()
            os.fsync(stream.fileno())
        _assert_no_link(path)
        os.replace(temporary_path, path)
    except BaseException:
        try:
            temporary_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def _load_record(path: Path) -> dict[str, Any] | None:
    _assert_no_link(path)
    if not path.exists() or not path.is_file():
        return None
    if path.stat().st_size > _MAX_RECORD_BYTES:
        return None
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict) or set(value) != {"version", "state", "updated_at"}:
        return None
    if type(value.get("version")) is not int or value["version"] != _RECORD_VERSION:
        return None
    if value.get("state") not in {"active", "idle"}:
        return None
    updated_at = _parse_timestamp(value.get("updated_at"))
    if updated_at is None:
        return None
    return {"state": value["state"], "updated_at": updated_at}


def _parse_timestamp(value: Any) -> datetime | None:
    if not isinstance(value, str) or len(value) > 40:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        return None
    return parsed.astimezone(timezone.utc)


def _prune_expired_records(state_root: Path, now: datetime, *, keep: Path) -> bool:
    """Remove expired files; return whether expired active evidence was lost."""

    incomplete = False
    try:
        entries: list[os.DirEntry[str]] = []
        with os.scandir(state_root) as scanner:
            for entry in scanner:
                if _HASH_NAME.fullmatch(entry.name):
                    entries.append(entry)
                    if len(entries) > _MAX_CONVERSATIONS:
                        return True
    except OSError:
        return True

    for entry in entries:
        path = state_root / entry.name
        if path == keep:
            continue
        try:
            if entry.is_symlink() or not entry.is_file(follow_symlinks=False):
                incomplete = True
                continue
            record = _load_record(path)
            if record is None:
                incomplete = True
                continue
            age = now - record["updated_at"]
            if record["updated_at"] > now:
                incomplete = True
            elif age > _EVENT_TTL:
                if record["state"] == "active":
                    incomplete = True
                path.unlink(missing_ok=True)
        except (OSError, ValueError, json.JSONDecodeError):
            incomplete = True
    return incomplete


def _conversation_count(state_root: Path) -> int:
    count = 0
    try:
        with os.scandir(state_root) as scanner:
            for entry in scanner:
                if _HASH_NAME.fullmatch(entry.name):
                    count += 1
                    if count > _MAX_CONVERSATIONS:
                        return count
    except OSError:
        return _MAX_CONVERSATIONS + 1
    return count


def _write_incomplete_marker(state_root: Path, now: datetime) -> None:
    _atomic_write_json(
        state_root / ".incomplete.json",
        {"version": _RECORD_VERSION, "updated_at": _format_timestamp(now)},
    )


def _incomplete_marker_status(
    state_root: Path,
    now: datetime,
    threshold: datetime | None,
) -> tuple[bool, bool]:
    marker = state_root / ".incomplete.json"
    try:
        _assert_no_link(marker)
    except ValueError:
        return False, True
    if not marker.exists():
        return False, False
    try:
        if not marker.is_file() or marker.stat().st_size > _MAX_RECORD_BYTES:
            return False, True
        value = json.loads(marker.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        return False, True
    if not isinstance(value, dict) or set(value) != {"version", "updated_at"}:
        return False, True
    if type(value.get("version")) is not int or value["version"] != _RECORD_VERSION:
        return False, True
    updated_at = _parse_timestamp(value.get("updated_at"))
    if updated_at is None or updated_at > now:
        return False, True
    if threshold is not None and updated_at < threshold:
        return False, False
    # Once the bounded store has lost a conversation's last active state, a
    # later event from another conversation cannot prove that missing one has
    # stopped. Keep that scope incomplete until a caller explicitly starts a
    # newer observation window with ``not_before``.
    return True, False


def _utc_datetime(value: datetime | None) -> datetime:
    if value is None:
        return datetime.now(timezone.utc)
    if not isinstance(value, datetime):
        raise TypeError("timestamps must be datetime values")
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("timestamps must be timezone-aware")
    return value.astimezone(timezone.utc)


def _format_timestamp(value: datetime) -> str:
    return value.astimezone(timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z")


def _activity_snapshot(
    active_tasks: int | None,
    active_tasks_known: bool,
    state: str,
    updated_at: datetime,
) -> dict[str, Any]:
    observed_state = state if state in {"working", "idle"} else "unknown"
    return {
        "active_tasks": active_tasks,
        "active_tasks_known": active_tasks_known,
        "state": state,
        "observed_state": observed_state,
        "state_label": _STATE_LABELS[state],
        "updated_at": _format_timestamp(updated_at),
    }
