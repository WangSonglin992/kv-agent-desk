import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from agent_dashboard.adapters.antigravity_daily import read_today_tokens


LOCAL = timezone(timedelta(hours=8))


def planner_event(created_at, step_index=0, input_tokens=10, output_tokens=3, cache_read_tokens=5):
    return {
        "type": "PLANNER_RESPONSE",
        "status": "DONE",
        "created_at": created_at,
        "step_index": step_index,
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "cache_read_tokens": cache_read_tokens,
    }


def write_transcript(brain: Path, identity: str, rows: list[dict]) -> Path:
    path = brain / identity / ".system_generated" / "logs" / "transcript.jsonl"
    path.parent.mkdir(parents=True)
    path.write_text(
        "".join(json.dumps(row, separators=(",", ":")) + "\n" for row in rows),
        encoding="utf-8",
    )
    return path


class AntigravityDailyTokenTests(unittest.TestCase):
    def test_counts_by_local_date_across_utc_midnight(self):
        with tempfile.TemporaryDirectory() as directory:
            brain = Path(directory)
            write_transcript(brain, "11111111-1111-4111-8111-111111111111", [
                planner_event("2026-11-29T15:59:59Z", step_index=0, input_tokens=100),
                planner_event("2026-11-29T16:00:00Z", step_index=1, input_tokens=11,
                              output_tokens=4, cache_read_tokens=7),
            ])

            result = read_today_tokens(
                brain, datetime(2026, 11, 30, 0, 30, tzinfo=LOCAL)
            )

        self.assertEqual(result, {
            "known": True,
            "scope": "today",
            "date": "2026-11-30",
            "input": 11,
            "output": 4,
            "cached": 7,
            "total": 15,
        })

    def test_prior_day_report_without_usage_does_not_poison_today(self):
        with tempfile.TemporaryDirectory() as directory:
            brain = Path(directory)
            old_report = {
                "type": "PLANNER_RESPONSE",
                "status": "DONE",
                "created_at": "2026-11-29T23:59:00+08:00",
            }
            write_transcript(brain, "11111111-1111-4111-8111-111111111111", [
                old_report,
                planner_event("2026-11-30T00:10:00+08:00", input_tokens=11,
                              output_tokens=4, cache_read_tokens=7),
            ])

            result = read_today_tokens(
                brain, datetime(2026, 11, 30, 1, 0, tzinfo=LOCAL)
            )

        self.assertTrue(result["known"])
        self.assertEqual(result["input"], 11)
        self.assertEqual(result["output"], 4)
        self.assertEqual(result["cached"], 7)

    def test_deduplicates_per_transcript_step_and_ignores_checkpoints(self):
        with tempfile.TemporaryDirectory() as directory:
            brain = Path(directory)
            repeated = planner_event("2026-11-30T00:10:00+08:00", step_index=2,
                                     input_tokens=11, output_tokens=4, cache_read_tokens=7)
            write_transcript(brain, "11111111-1111-4111-8111-111111111111", [
                repeated,
                dict(repeated),
                {
                    "type": "CHECKPOINT",
                    "status": "DONE",
                    "created_at": "2026-11-30T00:11:00+08:00",
                    "step_index": 3,
                    "input_tokens": 1000,
                    "output_tokens": 1000,
                    "cache_read_tokens": 1000,
                },
            ])
            write_transcript(brain, "22222222-2222-4222-8222-222222222222", [
                planner_event("2026-11-30T00:12:00+08:00", step_index=2,
                              input_tokens=13, output_tokens=6, cache_read_tokens=9),
            ])

            result = read_today_tokens(
                brain, datetime(2026, 11, 30, 1, 0, tzinfo=LOCAL)
            )

        self.assertEqual(result["input"], 24)
        self.assertEqual(result["output"], 10)
        self.assertEqual(result["cached"], 16)
        self.assertEqual(result["total"], 34)
        self.assertEqual(result["scope"], "today")
        self.assertNotIn("11111111", json.dumps(result))
        self.assertNotIn("22222222", json.dumps(result))

    def test_no_same_day_report_is_unknown_instead_of_zero(self):
        with tempfile.TemporaryDirectory() as directory:
            brain = Path(directory)
            write_transcript(brain, "11111111-1111-4111-8111-111111111111", [
                planner_event("2026-11-29T12:00:00+08:00"),
            ])

            result = read_today_tokens(
                brain, datetime(2026, 11, 30, 1, 0, tzinfo=LOCAL)
            )

        self.assertFalse(result["known"])
        self.assertEqual(result["scope"], "today")
        self.assertEqual(result["date"], "2026-11-30")
        self.assertIsNone(result["total"])

    def test_valid_zero_report_is_a_known_zero(self):
        with tempfile.TemporaryDirectory() as directory:
            brain = Path(directory)
            write_transcript(brain, "11111111-1111-4111-8111-111111111111", [
                planner_event("2026-11-30T00:10:00+08:00", input_tokens=0,
                              output_tokens=0, cache_read_tokens=0),
            ])

            result = read_today_tokens(
                brain, datetime(2026, 11, 30, 1, 0, tzinfo=LOCAL)
            )

        self.assertTrue(result["known"])
        self.assertEqual(result["total"], 0)

    def test_missing_timezone_future_timestamp_and_invalid_counter_fail_closed(self):
        cases = (
            planner_event("2026-11-30T00:10:00", input_tokens=5),
            planner_event("2026-11-30T02:00:00+08:00", input_tokens=5),
            planner_event("2026-11-30T00:10:00+08:00", input_tokens=-1),
            {
                "type": "PLANNER_RESPONSE",
                "status": "DONE",
                "created_at": "2026-11-30T00:10:00+08:00",
            },
        )
        for row in cases:
            with self.subTest(row=row), tempfile.TemporaryDirectory() as directory:
                brain = Path(directory)
                write_transcript(brain, "11111111-1111-4111-8111-111111111111", [row])

                result = read_today_tokens(
                    brain, datetime(2026, 11, 30, 1, 0, tzinfo=LOCAL)
                )

                self.assertFalse(result["known"])
                self.assertIsNone(result["total"])

    def test_conflicting_duplicate_step_is_unknown(self):
        with tempfile.TemporaryDirectory() as directory:
            brain = Path(directory)
            write_transcript(brain, "11111111-1111-4111-8111-111111111111", [
                planner_event("2026-11-30T00:10:00+08:00", step_index=2, input_tokens=5),
                planner_event("2026-11-30T00:10:01+08:00", step_index=2, input_tokens=6),
            ])

            result = read_today_tokens(
                brain, datetime(2026, 11, 30, 1, 0, tzinfo=LOCAL)
            )

        self.assertFalse(result["known"])

    def test_oversized_transcript_does_not_return_a_partial_total(self):
        with tempfile.TemporaryDirectory() as directory:
            brain = Path(directory)
            write_transcript(brain, "11111111-1111-4111-8111-111111111111", [
                planner_event("2026-11-30T00:10:00+08:00"),
            ])
            with patch("agent_dashboard.adapters.antigravity_daily._MAX_FILE_BYTES", 1):
                result = read_today_tokens(
                    brain, datetime(2026, 11, 30, 1, 0, tzinfo=LOCAL)
                )

        self.assertFalse(result["known"])
        self.assertIsNone(result["total"])

    def test_truncated_trailing_line_does_not_return_a_partial_total(self):
        with tempfile.TemporaryDirectory() as directory:
            brain = Path(directory)
            path = write_transcript(brain, "11111111-1111-4111-8111-111111111111", [
                planner_event("2026-11-30T00:10:00+08:00"),
            ])
            with path.open("ab") as stream:
                stream.write(b'{"type":"PLANNER_RESPONSE","status":"DONE"')

            result = read_today_tokens(
                brain, datetime(2026, 11, 30, 1, 0, tzinfo=LOCAL)
            )

        self.assertFalse(result["known"])
        self.assertIsNone(result["total"])


if __name__ == "__main__":
    unittest.main()
