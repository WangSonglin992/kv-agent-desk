from datetime import datetime, timezone
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from agent_dashboard.adapters.antigravity import AntigravityAdapter
from agent_dashboard.adapters.antigravity_cli_setup import install_statusline
from agent_dashboard.app import display_data
from agent_dashboard import render as renderer


def subscription(stamp, percent, *, source="Synthetic desktop"):
    return {"updated_at": stamp, "source": source,
            "weekly": {"known": True, "window": "weekly", "remaining_percent": percent},
            "five_hour": {"known": True, "window": "five_hour", "remaining_percent": 61}}


class PassiveStatusLineIntegrationTests(unittest.TestCase):
    def test_registration_preserves_other_settings_and_existing_custom_command(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            path = root / "settings.json"
            path.write_text('{"theme":"example"}', encoding="utf-8")
            exe = root / "Registered App" / "KV-Agent-Desk.exe"
            install_statusline(exe, path)
            saved = path.read_bytes()
            config = json.loads(saved)
            self.assertEqual(config["theme"], "example")
            self.assertTrue(config["statusLine"]["stack_with_default"])
            self.assertIn("--antigravity-statusline", config["statusLine"]["command"])
            install_statusline(exe, path)
            self.assertEqual(path.read_bytes(), saved)

            other = b'{"statusLine":{"command":"synthetic-existing-command"}}'
            path.write_bytes(other)
            with self.assertRaises(ValueError):
                install_statusline(exe, path)
            self.assertEqual(path.read_bytes(), other)

    def test_cli_quota_respects_desktop_timestamp_and_never_changes_task_or_tokens(self):
        desktop = subscription("2035-06-12T13:55:00Z", 71)
        task = {"active_tasks": 2, "active_tasks_known": True, "state": "working"}
        tokens = {"known": True, "scope": "today", "total": 42}
        adapter = AntigravityAdapter(state_dir=Path("unused"))
        result = {"provider": "antigravity", **task, "tokens": tokens.copy(), "subscription": desktop,
                  "stale": False, "detail": "Synthetic detail"}
        older = subscription("2035-06-12T13:50:00Z", 1, source="Synthetic CLI")
        with patch("agent_dashboard.adapters.antigravity.read_statusline", return_value={"subscription": older}):
            adapter._apply_cli_quota(result)
        self.assertEqual(result["subscription"]["weekly"]["remaining_percent"], 71)

        newer = subscription("2035-06-12T14:00:00Z", 53, source="Synthetic CLI")
        del newer["five_hour"]
        with patch("agent_dashboard.adapters.antigravity.read_statusline", return_value={"subscription": newer}):
            adapter._apply_cli_quota(result)
        self.assertEqual(result["subscription"]["weekly"]["remaining_percent"], 53)
        self.assertEqual(result["subscription"]["five_hour"]["remaining_percent"], 61)
        self.assertEqual(result["tokens"], tokens)
        self.assertEqual({key: result[key] for key in task}, task)

    def test_only_fresh_explicit_cli_auth_is_shown_below_card(self):
        adapter = AntigravityAdapter(state_dir=Path("unused"))
        start = {"provider": "antigravity", "name": "Antigravity", "state": "idle", "available": True,
                 "subscription": {}, "stale": True, "detail": "Synthetic detail"}
        now = datetime(2035, 6, 12, 14, tzinfo=timezone.utc)
        for feed, expected in ((None, "数据待检查更新"),
                               ({"authentication_required": True, "stale": True}, "数据待检查更新"),
                               ({"authentication_required": True, "stale": False}, "Antigravity CLI 请重新登录")):
            card = {**start, "subscription": {}}
            with patch("agent_dashboard.adapters.antigravity.read_statusline", return_value=feed):
                adapter._apply_cli_quota(card)
            labels = []
            add_text = renderer._text

            def track(draw, xy, value, element, **kwargs):
                if element == "stale_note" and kwargs.get("visible"):
                    labels.append(str(value))
                return add_text(draw, xy, value, element, **kwargs)

            with patch.object(renderer, "_text", side_effect=track):
                renderer.render({"agents": [display_data(card)]}, now)
            self.assertEqual(labels, [expected])
