import json
import hashlib
import subprocess
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from agent_dashboard.adapters.antigravity_hooks import (
    HOOK_GROUP_NAME,
    HOOK_TIMEOUT_SECONDS,
    _ACTIVITY_DIRECTORY,
    _EVENT_TTL,
    install_hooks,
    read_activity,
    record_event,
)


class AntigravityHooksTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.app_home = self.root / "synthetic-home"
        self.app_dir = self.app_home / ".gemini" / "antigravity"
        self.state_dir = self.root / "synthetic-state"
        self.now = datetime(2035, 2, 7, 12, 0, tzinfo=timezone.utc)

    def tearDown(self):
        self.temporary.cleanup()

    def test_install_uses_official_schema_and_preserves_unrelated_groups(self):
        hooks_path = self.app_home / ".gemini" / "config" / "hooks.json"
        hooks_path.parent.mkdir(parents=True)
        existing = {
            "user-maintained": {"enabled": False, "SessionStart": [{"type": "command", "command": "keep-me"}]},
            "other-plugin": {"PreToolUse": [{"matcher": "read_file", "hooks": [{"command": "keep-this-too"}]}]},
        }
        hooks_path.write_text(json.dumps(existing), encoding="utf-8")
        executable = self.root / "Program Files" / "KV Agent Desk" / "KV-Agent-Desk.exe"
        state_dir = self.root / "User State" / "KV Agent Desk"

        result = install_hooks(executable, state_dir, self.app_dir)

        self.assertEqual(result, hooks_path)
        saved = json.loads(hooks_path.read_text(encoding="utf-8"))
        self.assertEqual(saved["user-maintained"], existing["user-maintained"])
        self.assertEqual(saved["other-plugin"], existing["other-plugin"])
        group = saved[HOOK_GROUP_NAME]
        self.assertEqual(set(group), {"PreInvocation", "Stop"})
        for event, action in (("PreInvocation", "start"), ("Stop", "stop")):
            handler = group[event][0]
            expected = subprocess.list2cmdline(
                [str(executable.absolute()), "--antigravity-hook", action,
                 "--state-dir", str(state_dir.absolute())]
            )
            self.assertEqual(handler, {"type": "command", "command": expected,
                                       "timeout": HOOK_TIMEOUT_SECONDS})
            self.assertIn(str(executable.absolute()), handler["command"])
            self.assertIn(str(state_dir.absolute()), handler["command"])
            self.assertTrue(handler["command"].startswith('"'))

    def test_install_is_idempotent_and_refuses_same_name_conflict(self):
        executable = self.root / "KV Agent Desk.exe"
        first = install_hooks(executable, self.state_dir, self.app_dir)
        original_text = first.read_text(encoding="utf-8")
        self.assertEqual(install_hooks(executable, self.state_dir, self.app_dir), first)
        self.assertEqual(first.read_text(encoding="utf-8"), original_text)

        data = json.loads(original_text)
        data[HOOK_GROUP_NAME] = None
        first.write_text(json.dumps(data), encoding="utf-8")
        before = first.read_text(encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "refusing to replace"):
            install_hooks(executable, self.state_dir, self.app_dir)
        self.assertEqual(first.read_text(encoding="utf-8"), before)

    def test_start_stop_and_payload_allowlist(self):
        conversation_id = str(uuid4())
        payload = self._payload(conversation_id)
        payload.update({
            "lastUserInput": "synthetic private prompt text",
            "workspacePaths": [str(self.root / "synthetic workspace")],
            "transcriptPath": self._transcript(conversation_id),
            "credential": "synthetic-secret-value",
        })

        with self._home():
            record_event("start", payload, self.state_dir, self.now)
            active = read_activity(self.state_dir, self.now)
            self.assertEqual(active["active_tasks"], 1)
            self.assertTrue(active["active_tasks_known"])
            self.assertEqual(active["state"], "working")

            record_event("stop", {**payload, "fullyIdle": False}, self.state_dir,
                         self.now + timedelta(seconds=1))
            still_active = read_activity(self.state_dir, self.now + timedelta(seconds=1))
            self.assertEqual(still_active["active_tasks"], 1)

            record_event("stop", {**payload, "fullyIdle": True}, self.state_dir,
                         self.now + timedelta(seconds=2))
            idle = read_activity(self.state_dir, self.now + timedelta(seconds=2))
        self.assertEqual(idle["active_tasks"], 0)
        self.assertTrue(idle["active_tasks_known"])
        self.assertEqual(idle["state"], "idle")

        activity_dir = self.state_dir / _ACTIVITY_DIRECTORY
        files = [path for path in activity_dir.glob("*.json")]
        self.assertEqual(len(files), 1)
        persisted = files[0].read_text(encoding="utf-8")
        for private_value in (
            conversation_id,
            "synthetic private prompt text",
            "synthetic workspace",
            "transcriptPath",
            "synthetic-secret-value",
        ):
            self.assertNotIn(private_value, persisted)

    def test_concurrent_conversations_are_counted_independently(self):
        conversation_ids = [str(uuid4()), str(uuid4())]
        payloads = [self._payload(value) for value in conversation_ids]
        with self._home(), ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(record_event, "start", payload, self.state_dir, self.now)
                       for payload in payloads]
            for future in futures:
                future.result()
            result = read_activity(self.state_dir, self.now)
        self.assertEqual(result["active_tasks"], 2)
        self.assertTrue(result["active_tasks_known"])
        self.assertEqual(result["state"], "working")

    def test_unknown_aging_future_malformed_and_not_before(self):
        conversation_id = str(uuid4())
        with self._home():
            self.assertIsNone(read_activity(self.state_dir, self.now))
            record_event("start", self._payload(conversation_id), self.state_dir, self.now)
            self.assertIsNone(read_activity(self.state_dir, self.now + _EVENT_TTL + timedelta(seconds=1)))
            self.assertIsNone(read_activity(self.state_dir, self.now,
                                            not_before=self.now + timedelta(seconds=1)))

        # A fresh idle event cannot turn an expired active conversation into a
        # false zero: its activity count remains unknown until evidence ages out.
        second_id = str(uuid4())
        second_time = self.now + _EVENT_TTL - timedelta(minutes=1)
        with self._home():
            record_event("stop", {**self._payload(second_id), "fullyIdle": True},
                         self.state_dir, second_time)
            mixed = read_activity(self.state_dir, self.now + _EVENT_TTL + timedelta(seconds=1))
        self.assertIsNone(mixed["active_tasks"])
        self.assertFalse(mixed["active_tasks_known"])
        self.assertEqual(mixed["state"], "unknown")

        malformed_state_dir = self.root / "malformed-state"
        activity_dir = malformed_state_dir / _ACTIVITY_DIRECTORY
        activity_dir.mkdir(parents=True)
        malformed_id = str(uuid4())
        malformed_name = hashlib.sha256(malformed_id.encode("ascii")).hexdigest() + ".json"
        (activity_dir / malformed_name).write_text("not-json", encoding="utf-8")
        with self._home():
            malformed = read_activity(malformed_state_dir, self.now + _EVENT_TTL + timedelta(seconds=1))
        self.assertIsNone(malformed)

    def test_lost_active_evidence_cannot_age_into_a_false_zero(self):
        state_dir = self.root / "bounded-state"
        first_id, second_id, third_id = (str(uuid4()) for _ in range(3))
        with self._home():
            record_event("start", self._payload(first_id), state_dir, self.now)
            record_event("stop", {**self._payload(second_id), "fullyIdle": True}, state_dir,
                         self.now + _EVENT_TTL + timedelta(seconds=1))
            latest = self.now + 2 * _EVENT_TTL + timedelta(seconds=3)
            record_event("stop", {**self._payload(third_id), "fullyIdle": True}, state_dir, latest)
            result = read_activity(state_dir, latest)
        self.assertIsNone(result["active_tasks"])
        self.assertFalse(result["active_tasks_known"])
        self.assertEqual(result["state"], "unknown")

    def test_rejects_non_desktop_transcript_paths_and_noncanonical_ids(self):
        conversation_id = str(uuid4())
        payload = self._payload(conversation_id)
        payload["transcriptPath"] = str(
            self.app_home / ".gemini" / "antigravity-cli" / "brain" / conversation_id
            / ".system_generated" / "logs" / "transcript.jsonl"
        )
        with self._home(), self.assertRaisesRegex(ValueError, "transcriptPath"):
            record_event("start", payload, self.state_dir, self.now)
        payload = self._payload("../not-a-uuid")
        with self._home(), self.assertRaisesRegex(ValueError, "conversationId"):
            record_event("start", payload, self.state_dir, self.now)

    def _payload(self, conversation_id):
        return {
            "conversationId": conversation_id,
            "transcriptPath": self._transcript(conversation_id),
        }

    def _transcript(self, conversation_id):
        return "~/.gemini/antigravity/brain/" + conversation_id + "/.system_generated/logs/transcript.jsonl"

    def _home(self):
        return patch("agent_dashboard.adapters.antigravity_hooks.Path.home", return_value=self.app_home)


if __name__ == "__main__":
    unittest.main()
