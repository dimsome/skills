#!/usr/bin/env python3
"""Guard one burn against quota renewal. Only an open check exits zero."""

import argparse
import json
import os
import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from time import monotonic, sleep, time
from uuid import UUID, uuid4

STARTUP_SECONDS = 8.0
MAX_SNAPSHOT_AGE = 300


class NoSnapshotYet(ValueError):
    """The worker has no usage event at all, as distinct from invalid limits."""


def codex_home():
    return Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")


def reverse_lines(path):
    """Read from the end of a long session. Only the last line can be incomplete."""
    with path.open("rb") as stream:
        end = stream.seek(0, 2)
        rest = b""
        tail = True
        while end:
            start = max(0, end - 65536)
            stream.seek(start)
            lines = (stream.read(end - start) + rest).split(b"\n")
            end = start
            rest = lines[0] if start else b""
            for line in reversed(lines[1:] if start else lines):
                yield line, tail
                tail = False


def latest_snapshot():
    thread = str(UUID(os.environ["CODEX_THREAD_ID"]))
    paths = (codex_home() / "sessions").rglob(f"rollout-*-{thread}.jsonl")
    path = max(paths, key=lambda p: p.stat().st_mtime, default=None)
    if path is None:
        raise NoSnapshotYet("session file not visible")
    for line, tail in reverse_lines(path):
        if b'"token_count"' not in line:
            continue
        try:
            event = json.loads(line)
        except ValueError:
            if tail:
                continue  # The runtime may still be appending this line.
            raise
        payload = event.get("payload") or {}
        if event.get("type") == "event_msg" and payload.get("type") == "token_count":
            if not payload.get("rate_limits"):
                raise ValueError("Latest usage event lacks quota information")
            return event["timestamp"], payload["rate_limits"]
    raise NoSnapshotYet("first usage event not visible")


def stop(reason):
    return {"state": "stop", "reason": reason}


def status(now, deadline, prior=None):
    if prior:
        if prior["state"] != "open":
            return prior
        fixed = prior["cutoff_epoch"]
        deadline = min(fixed, deadline) if deadline is not None else fixed
    if deadline is not None and now >= deadline:
        return stop("deadline reached")

    timestamp, limits = latest_snapshot()
    observed = datetime.fromisoformat(timestamp.replace("Z", "+00:00")).timestamp()
    if limits.get("spend_control_reached") or limits.get("rate_limit_reached_type"):
        return stop("provider limit reported")
    if abs(now - observed) > MAX_SNAPSHOT_AGE:
        return stop("stale quota snapshot or clock mismatch")
    pool = limits.get("limit_id")
    if not isinstance(pool, str) or not pool.strip():
        return stop("missing quota pool")
    windows = {}
    for key in ("primary", "secondary"):
        w = limits.get(key)
        if w is None:
            continue
        reset, minutes, used = w["resets_at"], w["window_minutes"], w["used_percent"]
        if (
            type(reset) is not int
            or type(minutes) is not int
            or minutes <= 0
            or type(used) not in (int, float)
            or not 0 <= used <= 100
        ):
            return stop("invalid quota window")
        if used >= 100 or reset <= now:
            return stop(f"{key} exhausted or expired")
        windows[key] = {"resets_at": reset, "window_minutes": minutes, "used_percent": used}
    if not windows:
        return stop("missing quota windows")

    # A user deadline can precede both resets. Compare the actual windows,
    # even when the effective cutoff would be identical before and after.
    if prior:
        if pool != prior["limit_id"] or windows.keys() != prior["windows"].keys():
            return stop("quota pool or set of windows changed")
        for key, w in windows.items():
            old = prior["windows"][key]
            if w["resets_at"] != old["resets_at"] or w["window_minutes"] != old["window_minutes"]:
                return stop(
                    f"{key} quota window changed: reset {old['resets_at']} -> {w['resets_at']}"
                )
            # Concurrent responses can arrive out of order. Allow one point
            # of rounding jitter, but never lower the high-water mark.
            if observed >= prior["observed_epoch"] and old["peak"] - w["used_percent"] > 1:
                return stop(f"{key} usage fell unexpectedly")
            w["peak"] = max(old["peak"], w["used_percent"])
    else:
        for w in windows.values():
            w["peak"] = w["used_percent"]

    reset = min(w["resets_at"] for w in windows.values())
    cutoff = min(reset, deadline) if deadline is not None else reset
    return {
        "state": "open",
        "observed_at": timestamp,
        "observed_epoch": max(observed, prior["observed_epoch"] if prior else observed),
        "limit_id": pool,
        "windows": windows,
        "cutoff_epoch": cutoff,
        "seconds_left": cutoff - now,
        "cutoff_utc": datetime.fromtimestamp(cutoff, timezone.utc).isoformat(),
    }


def check(run, deadline=None, cancel=False):
    """Wait only for a new worker's first event. Never authorize work while waiting."""
    until = monotonic() + STARTUP_SECONDS
    while True:
        result = check_once(run, deadline, cancel, until)
        if result is not None:
            return result
        # Release the write lock so a supervisor can cancel or another worker
        # can report a limit. Re-read all shared state on every attempt.
        sleep(min(0.15, max(0, until - monotonic())))


def check_once(run, deadline, cancel, until):
    directory = codex_home() / "burn-runs"
    directory.mkdir(mode=0o700, exist_ok=True)
    with closing(sqlite3.connect(directory / "guards.sqlite")) as db, db:
        db.execute("BEGIN IMMEDIATE")
        db.execute(
            "CREATE TABLE IF NOT EXISTS guards (id TEXT PRIMARY KEY, snapshot TEXT NOT NULL)"
        )
        db.execute(
            "CREATE TABLE IF NOT EXISTS verified (run TEXT, worker TEXT, PRIMARY KEY(run,worker))"
        )
        worker = os.environ.get("CODEX_THREAD_ID")
        prior = None
        if run is None:
            run = str(uuid4())
        else:
            row = db.execute("SELECT snapshot FROM guards WHERE id=?", (run,)).fetchone()
            if row is None:
                return stop("unknown run, do not reinitialize")
            prior = json.loads(row[0])
            if not isinstance(prior, dict) or not prior or prior.get("run") != run:
                return stop("invalid saved guard")
            if prior.get("state") == "stop":
                return prior
            if prior.get("state") != "open":
                return stop("invalid saved state")
        try:
            result = stop("run ended") if cancel else status(int(time()), deadline, prior)
        except NoSnapshotYet as exc:
            seen = db.execute(
                "SELECT 1 FROM verified WHERE run=? AND worker=?", (run, worker)
            ).fetchone()
            if prior and not seen and monotonic() < until:
                if deadline is not None and deadline < prior["cutoff_epoch"]:
                    prior.update(
                        cutoff_epoch=deadline,
                        seconds_left=deadline - int(time()),
                        cutoff_utc=datetime.fromtimestamp(deadline, timezone.utc).isoformat(),
                    )
                    db.execute("UPDATE guards SET snapshot=? WHERE id=?", (json.dumps(prior), run))
                return None
            result = stop(f"quota telemetry unavailable: {exc}")
        except (OSError, OverflowError, KeyError, ValueError, TypeError, AttributeError):
            result = stop("current quota or saved window unavailable")
        if result["state"] == "open":
            if int(time()) >= result["cutoff_epoch"]:
                result = stop("deadline reached")
            else:
                db.execute("INSERT OR IGNORE INTO verified VALUES (?,?)", (run, worker))
        result["run"] = run
        db.execute("INSERT OR REPLACE INTO guards VALUES (?, ?)", (run, json.dumps(result)))
        return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        allow_abbrev=False,
        description=__doc__,
        epilog="New worker startup: let this help call finish. In a separate tool call, "
        "check --run ID before doing any work. Help does not check or authorize a run.",
    )
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--start", action="store_true", help="New user-authorized burn only")
    action.add_argument("--run", help="Check an existing shared run ID")
    parser.add_argument("--until", type=int, help="Shorten the cutoff to this Unix timestamp")
    parser.add_argument("--stop", action="store_true", help="Permanently close --run")
    args = parser.parse_args()
    if not args.run and (not args.start or args.stop):
        result = stop("existing checks require --run ID, never rebaseline an active burn")
    else:
        try:
            result = check(args.run, args.until, args.stop)
        except (OSError, sqlite3.Error, ValueError, TypeError):
            result = stop("shared quota guard unavailable")
    print(json.dumps(result))
    raise SystemExit(0 if result["state"] == "open" else 1)
