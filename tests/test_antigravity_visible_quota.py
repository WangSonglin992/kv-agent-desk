import json
import unittest
from datetime import datetime, timedelta

from agent_dashboard.adapters.antigravity_visible_quota import (
    _parse_probe_payload,
    read_visible_quota,
)


NOW = datetime(2026, 11, 30, 12, 0).astimezone()


def visible_window(
    weekly: float = 82,
    five_hour: float = 67,
    weekly_reset: tuple[int, int] | None = (2, 3),
    five_hour_reset: tuple[int, int] | None = (1, 25),
) -> list[dict]:
    tokens = [
        {"kind": "gemini_group"},
        {"kind": "weekly_label"},
    ]
    if weekly_reset is not None:
        tokens.append({"kind": "reset_weekly", "days": weekly_reset[0], "hours": weekly_reset[1]})
    tokens.extend([
        {"kind": "percent", "value": weekly},
        {"kind": "five_hour_label"},
    ])
    if five_hour_reset is not None:
        tokens.append({
            "kind": "reset_five_hour",
            "hours": five_hour_reset[0],
            "minutes": five_hour_reset[1],
        })
    tokens.append({"kind": "percent", "value": five_hour})
    tokens.append({"kind": "claude_group"})
    tokens.extend([
        {"kind": "weekly_label"},
        {"kind": "percent", "value": 1},
        {"kind": "five_hour_label"},
        {"kind": "percent", "value": 2},
    ])
    return tokens


class AntigravityVisibleQuotaTests(unittest.TestCase):
    def test_pairs_gemini_windows_and_approximates_relative_resets(self):
        result = _parse_probe_payload({"windows": [visible_window()]}, NOW)

        self.assertIsNotNone(result)
        assert result is not None
        self.assertEqual(result["weekly"]["remaining_percent"], 82.0)
        self.assertEqual(result["five_hour"]["remaining_percent"], 67.0)
        self.assertTrue(result["weekly"]["known"])
        self.assertTrue(result["five_hour"]["known"])
        self.assertEqual(
            result["weekly"]["reset_at"],
            (NOW + timedelta(days=2, hours=3)).isoformat(timespec="seconds"),
        )
        self.assertEqual(
            result["five_hour"]["reset_at"],
            (NOW + timedelta(hours=1, minutes=25)).isoformat(timespec="seconds"),
        )
        self.assertEqual(result["updated_at"], NOW.isoformat(timespec="seconds"))
        self.assertIn("visible desktop quota", result["source"])
        self.assertNotIn("Claude", json.dumps(result))

    def test_ignores_claude_rows_after_the_group_boundary(self):
        tokens = [
            {"kind": "gemini_group"},
            {"kind": "weekly_label"},
            {"kind": "percent", "value": 80},
            {"kind": "five_hour_label"},
            {"kind": "percent", "value": 60},
            {"kind": "claude_group"},
            {"kind": "weekly_label"},
            {"kind": "percent", "value": 10},
            {"kind": "five_hour_label"},
            {"kind": "percent", "value": 5},
        ]
        result = _parse_probe_payload({"windows": [tokens]}, NOW)

        self.assertIsNotNone(result)
        assert result is not None
        self.assertEqual(result["weekly"]["remaining_percent"], 80)
        self.assertEqual(result["five_hour"]["remaining_percent"], 60)

    def test_rejects_missing_or_ambiguous_structure(self):
        malformed_cases = (
            [{"kind": "weekly_label"}, {"kind": "percent", "value": 1}],
            [
                {"kind": "gemini_group"},
                {"kind": "weekly_label"},
                {"kind": "percent", "value": 80},
                {"kind": "claude_group"},
                {"kind": "five_hour_label"},
                {"kind": "percent", "value": 60},
            ],
            visible_window() + [{"kind": "gemini_group"}],
        )
        for tokens in malformed_cases:
            with self.subTest(tokens=tokens):
                self.assertIsNone(_parse_probe_payload({"windows": [tokens]}, NOW))

    def test_rejects_extra_percentages_and_out_of_range_values(self):
        extra = visible_window()
        extra.insert(1, {"kind": "percent", "value": 99})
        out_of_range = visible_window(weekly=101)

        self.assertIsNone(_parse_probe_payload({"windows": [extra]}, NOW))
        self.assertIsNone(_parse_probe_payload({"windows": [out_of_range]}, NOW))

    def test_unparseable_reset_stays_unknown_without_guessing_quota(self):
        result = _parse_probe_payload(
            {"windows": [visible_window(weekly_reset=(9, 0), five_hour_reset=(6, 0))]},
            NOW,
        )

        self.assertIsNotNone(result)
        assert result is not None
        self.assertEqual(result["weekly"]["remaining_percent"], 82.0)
        self.assertEqual(result["five_hour"]["remaining_percent"], 67.0)
        self.assertIsNone(result["weekly"]["reset_at"])
        self.assertIsNone(result["five_hour"]["reset_at"])

    def test_rejects_conflicting_visible_antigravity_windows(self):
        first = visible_window(weekly=80, five_hour=60)
        second = visible_window(weekly=79, five_hour=60)

        self.assertIsNone(_parse_probe_payload({"windows": [first, second]}, NOW))

    def test_accepts_duplicate_visible_windows_only_when_values_match(self):
        result = _parse_probe_payload(
            {"windows": [visible_window(), visible_window()]},
            NOW,
        )

        self.assertIsNotNone(result)
        assert result is not None
        self.assertEqual(result["weekly"]["remaining_percent"], 82.0)

    def test_non_windows_reader_returns_unknown_without_launching_probe(self):
        import os

        if os.name == "nt":
            self.skipTest("platform-specific no-launch check")
        self.assertIsNone(read_visible_quota("Antigravity.exe"))


if __name__ == "__main__":
    unittest.main()
