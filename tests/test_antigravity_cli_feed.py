from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import tempfile
import unittest

from agent_dashboard.adapters.antigravity_cli_feed import (
    read_statusline,
    record_statusline,
)


def statusline(state="idle", quota=None, **extra):
    return {
        "product": "antigravity",
        "agent_state": state,
        "quota": quota or {},
        "email": "synthetic@example.invalid",
        "conversation_id": "synthetic-private-id",
        "transcript_path": r"C:\synthetic\prompt.jsonl",
        **extra,
    }


def quota(weekly=.8, five_hour=.65):
    return {
        "gemini-weekly": {"remaining_fraction": weekly, "reset_in_seconds": 3600},
        "gemini-5h": {"remaining_fraction": five_hour, "reset_time": "2026-12-01T10:00:00Z"},
        "claude-weekly": {"remaining_fraction": .25, "reset_in_seconds": 3600},
        "gpt-weekly": {"remaining_fraction": .45, "reset_in_seconds": 3600},
    }


class AntigravityCliFeedTests(unittest.TestCase):
    def test_records_only_allowlisted_status_and_gemini_quota(self):
        with tempfile.TemporaryDirectory() as directory:
            now = datetime(2026, 11, 30, 9, tzinfo=timezone.utc)
            result = record_statusline(statusline("working", quota()), Path(directory), now)
            self.assertEqual(result["authentication_required"], False)
            self.assertFalse(result["stale"])
            self.assertEqual(result["subscription"]["weekly"]["remaining_percent"], 80)
            self.assertEqual(result["subscription"]["five_hour"]["remaining_percent"], 65)
            saved = json.loads((Path(directory) / "antigravity_cli_statusline.json").read_text())
            serialized = json.dumps(saved)
            for private in ("email", "conversation_id", "transcript_path", "synthetic-private-id"):
                self.assertNotIn(private, serialized)

    def test_authenticating_is_explicit_and_preserves_previous_quota(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            first = datetime(2026, 11, 30, 9, tzinfo=timezone.utc)
            later = first + timedelta(minutes=1)
            record_statusline(statusline("idle", quota()), root, first)
            auth = record_statusline(statusline("authenticating", quota(.1, .1)), root, later)
            self.assertTrue(auth["authentication_required"])
            self.assertEqual(auth["subscription"]["weekly"]["remaining_percent"], 80)
            self.assertEqual(auth["subscription"]["five_hour"]["remaining_percent"], 65)

            resumed = record_statusline(statusline("idle"), root, later + timedelta(seconds=3))
            self.assertFalse(resumed["authentication_required"])
            self.assertEqual(resumed["subscription"]["weekly"]["remaining_percent"], 80)

    def test_partial_and_unsupported_quota_preserve_known_windows(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            now = datetime(2026, 11, 30, 9, tzinfo=timezone.utc)
            record_statusline(statusline("idle", quota()), root, now)
            partial = record_statusline(statusline("idle", {
                "gemini-weekly": {"remaining_amount": 50},
                "gemini-unknown-window": {"remaining_fraction": .2},
            }), root, now + timedelta(minutes=1))
            self.assertEqual(partial["subscription"]["weekly"]["remaining_percent"], 80)
            self.assertEqual(partial["subscription"]["five_hour"]["remaining_percent"], 65)
            unsupported = record_statusline(statusline("idle", {
                "claude-weekly": {"remaining_fraction": .2},
            }), root, now + timedelta(minutes=2))
            self.assertEqual(unsupported["subscription"], partial["subscription"])

    def test_conflicting_aliases_and_oversized_numeric_values_are_ignored(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            duplicate = record_statusline(statusline("idle", {
                "gemini-5h": {"remaining_fraction": .75},
                "gemini-five-hour": {"remaining_fraction": .25},
            }), root)
            self.assertIsNone(duplicate["subscription"])
            huge = record_statusline(statusline("idle", {
                "gemini-weekly": {"remaining_fraction": 10**1000},
            }), root)
            self.assertIsNone(huge["subscription"])

    def test_invalid_or_non_antigravity_payload_does_not_write(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for payload in (
                {**statusline(), "product": "other"},
                {**statusline(), "agent_state": "requires_login"},
                {**statusline(), "agent_state": None},
                {**statusline(), "agent_state": []},
            ):
                self.assertIsNone(record_statusline(payload, root))
            self.assertIsNone(read_statusline(root))

    def test_read_marks_feed_and_quota_stale_after_ten_minutes(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            now = datetime(2026, 11, 30, 9, tzinfo=timezone.utc)
            record_statusline(statusline("idle", quota()), root, now)
            fresh = read_statusline(root, now + timedelta(minutes=9))
            stale = read_statusline(root, now + timedelta(minutes=11))
            self.assertFalse(fresh["stale"])
            self.assertTrue(stale["stale"])
            self.assertIsNotNone(stale["subscription"])

    def test_symlinked_destination_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            target = root / "outside.json"
            target.write_text("{}")
            destination = root / "antigravity_cli_statusline.json"
            try:
                destination.symlink_to(target)
            except (OSError, NotImplementedError):
                self.skipTest("symlink creation is not available")
            self.assertIsNone(record_statusline(statusline("idle", quota()), root))
            self.assertEqual(target.read_text(), "{}")


if __name__ == "__main__":
    unittest.main()
