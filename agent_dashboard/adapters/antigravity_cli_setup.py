"""Register a read-only Status Line handler without starting Antigravity CLI."""

from __future__ import annotations

import json
from pathlib import Path
import subprocess

from .antigravity_hooks import _assert_no_link, _assert_no_link_components, _atomic_write_json, _file_lock


def _unique_fields(pairs: list[tuple[str, object]]) -> dict:
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError("CLI settings contains duplicate fields")
    return fields


def install_statusline(executable: Path, settings_path: Path | None = None) -> Path:
    """Add our handler only when the existing Status Line is absent or ours."""
    executable = Path(executable).absolute()
    if any(c in str(executable) for c in '"%&|<>^!\r\n'):
        raise ValueError("Installation path cannot be used as a Windows Status Line command")
    command = subprocess.list2cmdline([str(executable), "--antigravity-statusline"])
    entry = {"type": "command", "command": command, "enabled": True, "stack_with_default": True}

    path = settings_path or Path.home() / ".gemini" / "antigravity-cli" / "settings.json"
    _assert_no_link_components(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with _file_lock(path.parent / ".kv-agent-desk-statusline.lock"):
        _assert_no_link(path)
        content = None
        if path.exists():
            if not path.is_file() or path.stat().st_size > 4 * 1024 * 1024:
                raise ValueError("Unexpected CLI settings file")
            content = path.read_bytes()
            config = json.loads(content.decode("utf-8-sig"), object_pairs_hook=_unique_fields)
        else:
            config = {}
        if not isinstance(config, dict):
            raise ValueError("CLI settings must be a JSON object")
        if "statusLine" in config:
            if config["statusLine"] == entry:
                return path
            raise ValueError("Existing CLI Status Line configuration was preserved")
        config["statusLine"] = entry
        # The CLI doesn't use our lock. Avoid overwriting a concurrent save.
        if (path.read_bytes() if path.exists() else None) != content:
            raise OSError("CLI settings changed during registration")
        _atomic_write_json(path, config)
    return path
