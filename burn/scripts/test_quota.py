"""Offline regression tests. All usage events and guard files are temporary."""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

import quota


class QuotaTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        home = Path(tmp.name)
        env = patch.dict(os.environ, CODEX_HOME=str(home), CODEX_THREAD_ID=str(uuid4()))
        env.start()
        self.addCleanup(env.stop)
        self.sessions = home / "sessions"
        self.sessions.mkdir()
        self.now = int(quota.time())
        self.reset = self.now + 3600

    def snapshot(self, used=48, reset=None, minutes=10080, secondary=None, pool="codex", **extra):
        primary = {
            "used_percent": used,
            "window_minutes": minutes,
            "resets_at": self.reset if reset is None else reset,
        }
        limits = dict(limit_id=pool, primary=primary, secondary=secondary, **extra)
        event = {
            "timestamp": datetime.fromtimestamp(self.now, timezone.utc).isoformat(),
            "type": "event_msg",
            "payload": {"type": "token_count", "rate_limits": limits},
        }
        path = self.sessions / f"rollout-test-{os.environ['CODEX_THREAD_ID']}.jsonl"
        with path.open("a") as out:
            print(json.dumps(event), file=out)

    def cli(self, *args, expected=0):
        proc = subprocess.run(
            [sys.executable, quota.__file__, *args], check=False, capture_output=True, text=True
        )
        self.assertEqual(proc.returncode, expected, proc.stderr or proc.stdout)
        data = json.loads(proc.stdout)
        self.assertEqual(data["state"], "stop" if expected else "open")
        return data

    def test_early_reset_even_when_user_deadline_is_unchanged(self):
        deadline = self.now + 600
        self.snapshot(75)
        with patch.object(quota, "time", lambda: self.now):
            guard = quota.check(None, deadline)
            self.assertEqual(guard["cutoff_epoch"], deadline)
            self.now += 60
            self.snapshot(0, self.reset + 86400)
            closed = quota.check(guard["run"], deadline)
            self.assertEqual(closed["state"], "stop")
            self.assertIn("window changed", closed["reason"])

    def test_worker_closes_coordinator_even_if_usage_increases(self):
        self.snapshot()
        run = self.cli("--start")["run"]
        with patch.dict(os.environ, CODEX_THREAD_ID=str(uuid4())):
            self.snapshot(49)
            self.cli("--run", run)
            self.snapshot(50, self.reset + 1)
            self.cli("--run", run, expected=1)
        self.cli("--run", run, expected=1)

    def test_deadline_only_shortens(self):
        self.snapshot()
        run = self.cli("--start")["run"]
        cutoff = self.now + 120
        self.cli("--run", run, "--until", str(cutoff))
        later = self.cli("--run", run, "--until", str(self.reset))
        self.assertEqual(later["cutoff_epoch"], cutoff)
        with patch.object(quota, "time", lambda: cutoff):
            self.assertEqual(quota.check(run)["state"], "stop")

    def test_secondary_window_and_pool(self):
        window = {"resets_at": self.reset + 100, "window_minutes": 10080, "used_percent": 10}
        for change in [
            {"secondary": None},
            {"secondary": dict(window, resets_at=self.reset + 101)},
            {"secondary": dict(window, used_percent=100)},
            {"pool": "other"},
            {"minutes": 300},
            {"used": 12},
            {"spend_control_reached": True},
            {"rate_limit_reached_type": "quota"},
            {"used": None},
        ]:
            with self.subTest(change=change):
                self.snapshot(secondary=window)
                run = quota.check(None)["run"]
                self.snapshot(**{"secondary": window, **change})
                self.assertEqual(quota.check(run)["state"], "stop")

    def test_percent_jitter_and_stop(self):
        self.snapshot()
        run = self.cli("--start")["run"]
        self.snapshot(47)
        self.cli("--run", run)
        self.snapshot(49)
        self.cli("--run", run)
        self.cli("--run", run, "--stop", expected=1)
        self.cli("--run", run, expected=1)

    def test_no_silent_rebaseline(self):
        self.snapshot()
        self.cli(expected=1)
        self.cli("--until", str(self.reset), expected=1)
        self.cli("--run", str(uuid4()), expected=1)

    def test_missing_stale_and_exhausted(self):
        self.cli("--start", expected=1)
        self.snapshot()
        run = self.cli("--start")["run"]
        self.now -= 600
        self.snapshot()
        self.cli("--run", run, expected=1)
        self.now += 600
        self.snapshot()
        self.cli("--run", run, expected=1)
        self.snapshot(100)
        self.cli("--start", expected=1)
        self.snapshot(reset=self.now)
        self.cli("--start", expected=1)

    def test_missing_limits_never_reuse_an_old_reading(self):
        self.snapshot()
        run = self.cli("--start")["run"]
        with next(self.sessions.glob("*.jsonl")).open("a") as out:
            print(
                json.dumps(
                    {"type": "event_msg", "payload": {"type": "token_count", "rate_limits": None}}
                ),
                file=out,
            )
        self.cli("--run", run, expected=1)
        self.snapshot()
        self.cli("--run", run, expected=1)

    def test_corrupt_usage_record_closes_the_run(self):
        self.snapshot()
        run = self.cli("--start")["run"]
        path = next(self.sessions.glob("*.jsonl"))
        with path.open("a") as out:
            out.write('{"type":"event_msg","payload":{"type":"token_count",\n')
        self.cli("--run", run, expected=1)
        self.snapshot()
        self.cli("--run", run, expected=1)

    def test_partial_tail_and_large_records(self):
        self.snapshot()
        run = self.cli("--start")["run"]
        self.snapshot(60, padding="x" * 80000)
        path = next(self.sessions.glob("*.jsonl"))
        with path.open("a") as out:
            out.write('{"type":"event_msg","payload":{"type":"token_count",')
        current = self.cli("--run", run)
        self.assertEqual(current["windows"]["primary"]["used_percent"], 60)

    def test_new_allowance_with_unchanged_reset_closes_run(self):
        self.snapshot(90)
        run = self.cli("--start")["run"]
        self.snapshot(89)
        self.cli("--run", run)
        self.snapshot(88)
        closed = self.cli("--run", run, expected=1)
        self.assertIn("usage fell", closed["reason"])

    def test_worker_session_and_event_arrive_late(self):
        self.snapshot()
        original = quota.check(None)
        with patch.dict(os.environ, CODEX_THREAD_ID=str(uuid4())):
            path = self.sessions / f"rollout-test-{os.environ['CODEX_THREAD_ID']}.jsonl"

            def advance(_):
                if not path.exists():
                    path.write_text('{"type":"session_meta"}\n')
                else:
                    self.snapshot(49)

            with patch.object(quota, "sleep", side_effect=advance) as waiting:
                result = quota.check(original["run"])
            self.assertEqual(waiting.call_count, 2)
            self.assertEqual(result["state"], "open")
            self.assertEqual(result["windows"]["primary"]["peak"], 49)
            self.assertEqual(result["cutoff_epoch"], original["cutoff_epoch"])
            path.unlink()
            with patch.object(quota, "sleep", side_effect=AssertionError):
                self.assertEqual(quota.check(original["run"])["state"], "stop")

    def test_new_worker_does_not_ignore_missing_limits(self):
        self.snapshot()
        run = quota.check(None)["run"]
        with patch.dict(os.environ, CODEX_THREAD_ID=str(uuid4())):
            path = self.sessions / f"rollout-test-{os.environ['CODEX_THREAD_ID']}.jsonl"
            path.write_text(
                '{"type":"event_msg","payload":{"type":"token_count","rate_limits":null}}\n'
            )
            with patch.object(quota, "sleep", side_effect=AssertionError):
                self.assertEqual(quota.check(run)["state"], "stop")

    def test_timeout_remains_closed(self):
        self.snapshot()
        run = quota.check(None)["run"]
        with (
            patch.dict(os.environ, CODEX_THREAD_ID=str(uuid4())),
            patch.object(quota, "STARTUP_SECONDS", 0),
        ):
            self.assertIn("session file", quota.check(run)["reason"])
            self.snapshot()
            self.assertEqual(quota.check(run)["state"], "stop")

    def test_worker_sees_cancellation_while_waiting(self):
        self.snapshot()
        run = quota.check(None)["run"]
        with (
            patch.dict(os.environ, CODEX_THREAD_ID=str(uuid4())),
            patch.object(quota, "sleep", side_effect=lambda _: quota.check(run, cancel=True)),
        ):
            self.assertEqual(quota.check(run)["reason"], "run ended")

    def test_delayed_first_event_cannot_change_window(self):
        self.snapshot()
        run = quota.check(None)["run"]
        with (
            patch.dict(os.environ, CODEX_THREAD_ID=str(uuid4())),
            patch.object(quota, "sleep", side_effect=lambda _: self.snapshot(reset=self.reset + 1)),
        ):
            self.assertIn("window changed", quota.check(run)["reason"])

    def test_deadline_during_wait(self):
        self.snapshot()
        run = quota.check(None)["run"]
        with (
            patch.dict(os.environ, CODEX_THREAD_ID=str(uuid4())),
            patch.object(quota, "time", lambda: self.now),
        ):

            def tick(_):
                self.now += 2
                self.snapshot()

            with patch.object(quota, "sleep", side_effect=tick):
                self.assertEqual(quota.check(run, self.now + 1)["reason"], "deadline reached")

    def test_worker_first_event_only_after_first_call_returns(self):
        self.snapshot()
        original = self.cli("--start")
        with patch.dict(os.environ, CODEX_THREAD_ID=str(uuid4())):
            path = self.sessions / f"rollout-test-{os.environ['CODEX_THREAD_ID']}.jsonl"
            path.touch()
            db = self.sessions.parent / "burn-runs" / "guards.sqlite"
            before = db.read_bytes()
            first = subprocess.run(
                [sys.executable, quota.__file__, "--help"],
                capture_output=True,
                text=True,
                check=True,
            )
            self.assertIn("separate tool call", first.stdout)
            self.assertEqual(before, db.read_bytes())
            # Simulate the runtime flush after completion of the first call.
            self.snapshot(49)
            second = self.cli("--run", original["run"])
            self.assertEqual(second["cutoff_epoch"], original["cutoff_epoch"])
            self.assertEqual(second["windows"]["primary"]["used_percent"], 49)

    def test_worker_startup_cannot_reopen_stopped_run(self):
        self.snapshot()
        run = self.cli("--start")["run"]
        self.cli("--run", run, "--stop", expected=1)
        with patch.dict(os.environ, CODEX_THREAD_ID=str(uuid4())):
            subprocess.run(
                [sys.executable, quota.__file__, "--help"], capture_output=True, check=True
            )
            self.snapshot()
            self.assertEqual(self.cli("--run", run, expected=1)["reason"], "run ended")


if __name__ == "__main__":
    unittest.main()
