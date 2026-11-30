import json
import tempfile
import threading
import time
import unittest
from datetime import datetime, time as time_of_day
from pathlib import Path
from unittest.mock import patch

from agent_dashboard.adapters.antigravity import AntigravityAdapter
from agent_dashboard.adapters.antigravity_daily import read_today_tokens as read_daily_tokens
from agent_dashboard.render import _agent_metrics
from agent_dashboard.retention import LastGoodStore


SERVER = {"csrf": "synthetic-csrf", "ports": [61234]}
RESET = "2035-02-07T10:00:00Z"


def summary_payload():
    return {"groups": [{"displayName": "Gemini Models", "buckets": [
        {"bucketId": "gemini-5h", "window": "5h", "remainingFraction": .8, "resetTime": RESET},
        {"bucketId": "gemini-weekly", "window": "weekly", "remainingFraction": .6,
         "resetTime": "2035-02-14T10:00:00Z"},
    ]}]}


def activity_result(count):
    state = "working" if count else "idle"
    return {
        "state": state,
        "observed_state": state,
        "state_label": "工作中" if count else "空闲",
        "active_tasks": count,
        "active_tasks_known": True,
    }


def daily_usage(input_tokens=90, output_tokens=10, cached=70, date=None):
    day = date or datetime.now().astimezone().date().isoformat()
    return {
        "known": True,
        "scope": "today",
        "date": day,
        "input": input_tokens,
        "output": output_tokens,
        "cached": cached,
        "total": input_tokens + output_tokens,
    }


def write_transcript(brain: Path, identity: str, row: dict) -> None:
    path = brain / identity / ".system_generated" / "logs" / "transcript.jsonl"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps(row, separators=(",", ":")) + "\n", encoding="utf-8")


class AntigravityUsageTests(unittest.TestCase):
    def test_slow_daily_scan_does_not_block_collect_and_is_throttled_for_15_seconds(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "Antigravity.exe").write_bytes(b"installed")
            adapter = AntigravityAdapter(root)
            adapter.brain_dir = root / "brain"
            entered = threading.Event()
            release = threading.Event()
            seen_brain_dirs = []
            usage = daily_usage(10, 5, 1)

            def slow_reader(brain):
                seen_brain_dirs.append(brain)
                entered.set()
                release.wait(timeout=2)
                return usage

            with (
                patch.object(adapter, "_discover_runtime",
                             return_value={"app_running": True, "servers": [SERVER]}),
                patch.object(adapter, "_fetch_quota_summary", return_value=summary_payload()) as quota,
                patch.object(adapter, "_fetch_activity", return_value=activity_result(1)) as activity,
                patch("agent_dashboard.adapters.antigravity.read_today_tokens",
                      side_effect=slow_reader) as read_tokens,
                patch("agent_dashboard.adapters.antigravity.time.monotonic",
                      side_effect=[100.0, 102.0, 115.0, 117.0]),
            ):
                started = time.perf_counter()
                first = adapter.collect()
                elapsed = time.perf_counter() - started
                self.assertTrue(entered.wait(timeout=1))
                self.assertLess(elapsed, .5)
                self.assertFalse(first["tokens"]["known"])
                self.assertEqual(first["tokens"]["scope"], "today")

                release.set()
                adapter._usage_thread.join(timeout=1)
                second = adapter.collect()  # Two seconds: the reader remains throttled.
                self.assertTrue(second["tokens"]["known"])
                self.assertEqual(read_tokens.call_count, 1)

                adapter.collect()  # Fifteen seconds: a second read becomes eligible.
                adapter._usage_thread.join(timeout=1)
                final = adapter.collect()

        self.assertEqual(read_tokens.call_count, 2)
        self.assertEqual(seen_brain_dirs, [adapter.brain_dir, adapter.brain_dir])
        self.assertEqual(final["tokens"], usage)
        self.assertEqual(quota.call_count, 1)
        self.assertEqual(activity.call_count, 4)

    def test_collect_combines_real_daily_totals_with_tasks_and_shared_quotas(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "Antigravity.exe").write_bytes(b"installed")
            brain = root / "brain"
            adapter = AntigravityAdapter(root)
            adapter.brain_dir = brain
            local_now = datetime.now().astimezone()
            today = local_now.date()
            scan_now = datetime.combine(today, time_of_day(1, 0), tzinfo=local_now.tzinfo)
            report_time = scan_now.replace(hour=0, minute=10)
            write_transcript(brain, "11111111-1111-4111-8111-111111111111", {
                "type": "PLANNER_RESPONSE",
                "status": "DONE",
                "created_at": report_time.isoformat(),
                "step_index": 1,
                "input_tokens": 90,
                "output_tokens": 10,
                "cache_read_tokens": 70,
            })

            with (
                patch.object(adapter, "_discover_runtime",
                             return_value={"app_running": True, "servers": [SERVER]}),
                patch.object(adapter, "_fetch_quota_summary", return_value=summary_payload()) as quota,
                patch.object(adapter, "_fetch_activity", return_value=activity_result(2)) as activity,
                patch("agent_dashboard.adapters.antigravity.read_today_tokens",
                      side_effect=lambda path: read_daily_tokens(path, scan_now)),
            ):
                adapter.collect()
                adapter._usage_thread.join(timeout=2)
                adapter._last_attempt = None
                result = adapter.collect()

        self.assertEqual(result["active_tasks"], 2)
        self.assertTrue(result["subscription"]["five_hour"]["known"])
        self.assertEqual(result["subscription"]["five_hour"]["remaining_percent"], 80)
        self.assertTrue(result["subscription"]["weekly"]["known"])
        self.assertEqual(result["subscription"]["weekly"]["remaining_percent"], 60)
        self.assertEqual(result["tokens"], daily_usage(date=today.isoformat()))
        self.assertEqual(_agent_metrics(result, today.isoformat())["date_label"], "今日 TOKENS")
        self.assertEqual(quota.call_count, 1)
        self.assertEqual(activity.call_count, 2)

    def test_failed_daily_scan_retains_last_good_today_total_and_date(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "Antigravity.exe").write_bytes(b"installed")
            adapter = AntigravityAdapter(root)
            adapter.brain_dir = root / "brain"
            good_usage = daily_usage(90, 10, 70)
            with (
                patch.object(adapter, "_discover_runtime",
                             return_value={"app_running": True, "servers": [SERVER]}),
                patch.object(adapter, "_fetch_quota_summary", return_value=summary_payload()),
                patch.object(adapter, "_fetch_activity", return_value=activity_result(0)),
                patch("agent_dashboard.adapters.antigravity.read_today_tokens",
                      side_effect=[good_usage, RuntimeError("synthetic scan failure")]) as read_tokens,
                patch("agent_dashboard.adapters.antigravity.time.monotonic",
                      side_effect=[200.0, 203.0, 216.0, 219.0]),
            ):
                adapter.collect()
                adapter._usage_thread.join(timeout=1)
                adapter._last_attempt = None
                good_snapshot = adapter.collect()
                adapter._last_attempt = None
                adapter.collect()
                adapter._usage_thread.join(timeout=1)
                adapter._last_attempt = None
                failed_snapshot = adapter.collect()

        self.assertEqual(read_tokens.call_count, 2)
        self.assertTrue(good_snapshot["tokens"]["known"])
        self.assertEqual(good_snapshot["tokens"]["scope"], "today")
        self.assertFalse(failed_snapshot["tokens"]["known"])
        self.assertTrue(failed_snapshot["stale"])

        store = LastGoodStore()
        good_time = datetime.fromisoformat(good_snapshot["updated_at"].replace("Z", "+00:00"))
        store.merge(good_snapshot, good_time)
        failed_time = datetime.fromisoformat(failed_snapshot["updated_at"].replace("Z", "+00:00"))
        retained = store.merge(failed_snapshot, failed_time)
        self.assertEqual(retained["tokens"]["total"], 100)
        self.assertEqual(retained["tokens"]["scope"], "today")
        self.assertEqual(retained["tokens"]["date"], good_usage["date"])
        self.assertIn("tokens", retained["retained_fields"])


if __name__ == "__main__":
    unittest.main()
