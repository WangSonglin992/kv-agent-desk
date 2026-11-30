"""Read only quota values already visible in the Antigravity desktop UI."""

from __future__ import annotations

from datetime import datetime, timedelta
import json
import math
import os
from pathlib import Path
import subprocess
from typing import Any


_PROBE_TIMEOUT_SECONDS = 5.0
_MAX_STDOUT_BYTES = 32 * 1024
_SOURCE = "Antigravity visible desktop quota (Windows UI Automation)"

# PowerShell emits only typed, whitelisted labels and numeric values. It does
# not return arbitrary UIA names, window titles, paths, or process data.
_UIA_PROBE_SCRIPT = r"""
$ErrorActionPreference = 'Stop'
try {
    Add-Type -AssemblyName UIAutomationClient
    Add-Type -AssemblyName UIAutomationTypes

    $expected = [IO.Path]::GetFullPath($env:AGENT_DASHBOARD_ANTIGRAVITY_EXE)
    $processName = [IO.Path]::GetFileNameWithoutExtension($expected)
    $windows = New-Object System.Collections.Generic.List[object]
    foreach ($process in [Diagnostics.Process]::GetProcessesByName($processName)) {
        try {
            $actual = [IO.Path]::GetFullPath($process.MainModule.FileName)
            if ($actual -ine $expected) { continue }
            $handle = $process.MainWindowHandle
            if ($handle -eq [IntPtr]::Zero) { continue }

            $root = [System.Windows.Automation.AutomationElement]::FromHandle($handle)
            if ($root.Current.IsOffscreen) { continue }

            $tokens = New-Object System.Collections.Generic.List[object]
            $stack = New-Object System.Collections.Stack
            $stack.Push([object[]]@($root, 0))
            $visited = 0
            while ($stack.Count -gt 0 -and $visited -lt 1200) {
                $entry = $stack.Pop()
                $element = $entry[0]
                $depth = [int]$entry[1]
                $visited++
                try {
                    $current = $element.Current
                    $name = [string]$current.Name
                    $offscreen = [bool]$current.IsOffscreen
                } catch {
                    $current = $null
                    $name = ''
                    $offscreen = $true
                }

                if ($null -ne $current -and -not $offscreen -and
                    -not [string]::IsNullOrWhiteSpace($name)) {
                    $label = [regex]::Replace($name.Trim(), '\s+', ' ')
                    $kind = $null
                    $token = $null

                    if ($label -match '^(?i:Gemini)\s+[\u4e00-\u9fff]{0,8}模型[\u4e00-\u9fff]{0,8}(?:\s*[(（][\u4e00-\u9fff]{1,8}[)）])?$' -or
                        $label -match '^(?i:Gemini)\s+Models?$') {
                        $kind = 'gemini_group'
                    } elseif ($label -match '^Claude\s+[\u4e00-\u9fff]{0,8}(?:和|与)\s*GPT\s+[\u4e00-\u9fff]{0,8}模型[\u4e00-\u9fff]{0,8}$' -or
                        $label -match '^(?i:Claude)\s+and\s+GPT\s+Models?$') {
                        $kind = 'claude_group'
                    } elseif ($label -match '^(?:每周剩余额度|每周额度剩余|(?i:Weekly)\s+remaining\s+quota|(?i:Weekly)\s+quota\s+remaining|(?i:Weekly)\s+Limit\s+Remaining)$') {
                        $kind = 'weekly_label'
                    } elseif ($label -match '^(?:5\s*小时剩余额度|五小时剩余额度|(?i:5\s*[- ]?hour)\s+(?:remaining\s+quota|quota\s+remaining)|(?i:5h)\s+remaining\s+quota|(?i:Five\s+Hour\s+Limit\s+Remaining))$') {
                        $kind = 'five_hour_label'
                    } elseif ($label -match '^[\p{IsCJKUnifiedIdeographs}]{0,12}每周(?:额度|配额)[，,]\s*将在\s*(?<days>\d+)\s*天\s*(?<hours>\d+)\s*小时\s*后[\p{IsCJKUnifiedIdeographs}]{0,4}重置[。.]?$' -or
                        $label -match '^每周.*?额度将在\s*(?<days>\d+)\s*天\s*(?<hours>\d+)\s*小时后重置$') {
                        $kind = 'reset_weekly'
                        $token = [ordered]@{
                            kind = $kind
                            days = [int]$Matches.days
                            hours = [int]$Matches.hours
                        }
                    } elseif ($label -match '^[\p{IsCJKUnifiedIdeographs}]{0,12}5\s*小时(?:额度|配额)[，,]\s*将在\s*(?<hours>\d+)\s*小时\s*(?<minutes>\d+)\s*分钟\s*后[\p{IsCJKUnifiedIdeographs}]{0,4}重置[。.]?$' -or
                        $label -match '^5\s*小时.*?额度将在\s*(?<hours>\d+)\s*小时\s*(?<minutes>\d+)\s*分钟后重置$') {
                        $kind = 'reset_five_hour'
                        $token = [ordered]@{
                            kind = $kind
                            hours = [int]$Matches.hours
                            minutes = [int]$Matches.minutes
                        }
                    } elseif ($label -match '^(?i:Weekly).*?quota.*?resets?\s+(?:in|after)\s+(?:(?<days>\d+)\s+days?\s*)?(?<hours>\d+)\s+hours?$') {
                        $kind = 'reset_weekly'
                        $token = [ordered]@{
                            kind = $kind
                            days = if ($Matches.days) { [int]$Matches.days } else { 0 }
                            hours = [int]$Matches.hours
                        }
                    } elseif ($label -match '^(?i:5\s*[- ]?hour).*?quota.*?resets?\s+(?:in|after)\s+(?<hours>\d+)\s+hours?\s*(?<minutes>\d+)\s+minutes?$') {
                        $kind = 'reset_five_hour'
                        $token = [ordered]@{
                            kind = $kind
                            hours = [int]$Matches.hours
                            minutes = [int]$Matches.minutes
                        }
                    } elseif ($label -match '^(?<percent>\d{1,3}(?:[.,]\d+)?)\s*%$') {
                        $percent = 0.0
                        $number = $Matches.percent.Replace(',', '.')
                        if ([double]::TryParse(
                            $number,
                            [Globalization.NumberStyles]::Float,
                            [Globalization.CultureInfo]::InvariantCulture,
                            [ref]$percent
                        ) -and $percent -ge 0 -and $percent -le 100) {
                            $kind = 'percent'
                            $token = [ordered]@{ kind = $kind; value = $percent }
                        }
                    }

                    if ($kind -and $null -eq $token) {
                        $token = [ordered]@{ kind = $kind }
                    }
                    if ($null -ne $token) { $tokens.Add($token) | Out-Null }
                }

                if ($depth -lt 14) {
                    try {
                        $children = $element.FindAll(
                            [System.Windows.Automation.TreeScope]::Children,
                            [System.Windows.Automation.Condition]::TrueCondition
                        )
                        for ($index = $children.Count - 1; $index -ge 0; $index--) {
                            $stack.Push([object[]]@($children.Item($index), $depth + 1))
                        }
                    } catch {}
                }
            }
            $windows.Add([object]@($tokens.ToArray())) | Out-Null
        } catch {
            continue
        } finally {
            $process.Dispose()
        }
    }
    [ordered]@{ windows = @($windows.ToArray()) } | ConvertTo-Json -Depth 6 -Compress
} catch {
    [ordered]@{ windows = @() } | ConvertTo-Json -Depth 3 -Compress
}
"""


def _local_time(value: datetime | None) -> datetime:
    current = value if value is not None else datetime.now().astimezone()
    return current.astimezone()


def _parse_reset(tokens: list[dict[str, Any]], window: str, now: datetime) -> str | None:
    expected_kind = "reset_weekly" if window == "weekly" else "reset_five_hour"
    resets = [token for token in tokens if token.get("kind", "").startswith("reset_")]
    if not resets:
        return None
    if len(resets) != 1 or resets[0].get("kind") != expected_kind:
        return None

    token = resets[0]
    if window == "weekly":
        days = token.get("days")
        hours = token.get("hours")
        if (not isinstance(days, int) or isinstance(days, bool) or
                not isinstance(hours, int) or isinstance(hours, bool) or
                not 0 <= days <= 7 or not 0 <= hours < 24 or
                days * 24 + hours > 7 * 24):
            return None
        duration = timedelta(days=days, hours=hours)
    else:
        hours = token.get("hours")
        minutes = token.get("minutes")
        if (not isinstance(hours, int) or isinstance(hours, bool) or
                not isinstance(minutes, int) or isinstance(minutes, bool) or
                not 0 <= hours <= 5 or not 0 <= minutes < 60 or
                hours * 60 + minutes > 5 * 60):
            return None
        duration = timedelta(hours=hours, minutes=minutes)
    return (now + duration).isoformat(timespec="seconds")


def _parse_window_tokens(tokens: object, now: datetime) -> dict[str, Any] | None:
    if not isinstance(tokens, list):
        return None
    known_kinds = {
        "gemini_group", "claude_group", "weekly_label", "five_hour_label",
        "percent", "reset_weekly", "reset_five_hour",
    }
    clean: list[dict[str, Any]] = []
    for token in tokens:
        if not isinstance(token, dict) or token.get("kind") not in known_kinds:
            return None
        clean.append(token)

    gemini_indices = [i for i, token in enumerate(clean) if token["kind"] == "gemini_group"]
    if len(gemini_indices) != 1:
        return None
    group_index = gemini_indices[0]
    first_claude = next(
        (i for i, token in enumerate(clean) if token["kind"] == "claude_group"),
        len(clean),
    )
    if first_claude < group_index:
        return None
    segment = clean[group_index + 1:first_claude]

    label_positions: dict[str, list[int]] = {"weekly": [], "five_hour": []}
    for index, token in enumerate(segment):
        if token["kind"] == "weekly_label":
            label_positions["weekly"].append(index)
        elif token["kind"] == "five_hour_label":
            label_positions["five_hour"].append(index)
    if any(len(positions) != 1 for positions in label_positions.values()):
        return None

    ordered_labels = sorted(
        ((positions[0], window) for window, positions in label_positions.items())
    )
    values: dict[str, dict[str, Any]] = {}
    used_percent_positions: set[int] = set()
    used_reset_positions: set[int] = set()
    for position_index, (position, window) in enumerate(ordered_labels):
        end = ordered_labels[position_index + 1][0] if position_index + 1 < len(ordered_labels) else len(segment)
        following = segment[position + 1:end]
        percentages = [
            (position + 1 + offset, token)
            for offset, token in enumerate(following)
            if token["kind"] == "percent"
        ]
        if len(percentages) != 1:
            return None
        percent_position, percent_token = percentages[0]
        percent = percent_token.get("value")
        if (isinstance(percent, bool) or not isinstance(percent, (int, float)) or
                not math.isfinite(float(percent)) or not 0 <= float(percent) <= 100):
            return None
        used_percent_positions.add(percent_position)

        reset_positions = [
            position + 1 + offset
            for offset, token in enumerate(following)
            if token["kind"].startswith("reset_")
        ]
        if len(reset_positions) > 1:
            return None
        used_reset_positions.update(reset_positions)
        values[window] = {
            "remaining_percent": float(percent),
            "reset_at": _parse_reset(following, window, now),
            "known": True,
        }

    all_percent_positions = {
        index for index, token in enumerate(segment) if token["kind"] == "percent"
    }
    all_reset_positions = {
        index for index, token in enumerate(segment) if token["kind"].startswith("reset_")
    }
    if all_percent_positions != used_percent_positions or all_reset_positions != used_reset_positions:
        return None

    return values


def _parse_probe_payload(payload: object, now: datetime | None = None) -> dict[str, Any] | None:
    if not isinstance(payload, dict) or not isinstance(payload.get("windows"), list):
        return None
    current = _local_time(now)
    parsed: list[dict[str, Any]] = []
    for window_tokens in payload["windows"]:
        has_gemini = (
            isinstance(window_tokens, list) and
            any(isinstance(token, dict) and token.get("kind") == "gemini_group"
                for token in window_tokens)
        )
        result = _parse_window_tokens(window_tokens, current) if has_gemini else None
        if has_gemini and result is None:
            return None
        if result is not None:
            parsed.append(result)
    if not parsed:
        return None

    selected = parsed[0]
    for other in parsed[1:]:
        for window_name in ("weekly", "five_hour"):
            left = selected[window_name]
            right = other[window_name]
            if (left["remaining_percent"] != right["remaining_percent"] or
                    left["reset_at"] != right["reset_at"] or
                    left["known"] != right["known"]):
                return None

    return {
        "weekly": selected["weekly"],
        "five_hour": selected["five_hour"],
        "updated_at": current.isoformat(timespec="seconds"),
        "source": _SOURCE,
    }


def read_visible_quota(
    executable: Path,
    *,
    now: datetime | None = None,
) -> dict[str, Any] | None:
    """Read quota already visible in an exact Antigravity main window."""
    if os.name != "nt":
        return None
    try:
        target = Path(executable).expanduser().resolve(strict=True)
        if not target.is_file() or target.name.casefold() != "antigravity.exe":
            return None
    except (OSError, RuntimeError, TypeError, ValueError):
        return None

    system_root = os.environ.get("SystemRoot")
    if not system_root:
        return None
    powershell = Path(system_root) / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
    if not powershell.is_file():
        return None

    environment = {
        "SystemRoot": system_root,
        "WINDIR": system_root,
        "SystemDrive": Path(system_root).drive,
        "PATH": str(Path(system_root) / "System32"),
        "PSModulePath": str(powershell.parent / "Modules"),
        "AGENT_DASHBOARD_ANTIGRAVITY_EXE": str(target),
    }
    try:
        result = subprocess.run(
            [
                str(powershell),
                "-NoLogo",
                "-NoProfile",
                "-NonInteractive",
                "-WindowStyle",
                "Hidden",
                "-Command",
                _UIA_PROBE_SCRIPT,
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=_PROBE_TIMEOUT_SECONDS,
            check=False,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            env=environment,
        )
    except (OSError, subprocess.SubprocessError):
        return None

    if (result.returncode != 0 or
            len(result.stdout.encode("utf-8", errors="replace")) > _MAX_STDOUT_BYTES):
        return None
    try:
        payload = json.loads(result.stdout)
    except (json.JSONDecodeError, TypeError):
        return None
    return _parse_probe_payload(payload, now)
