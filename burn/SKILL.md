---
name: burn
description: "Use when the user invokes $burn or explicitly asks to spend expiring Codex quota on sustained parallel work before a reset. Skip ordinary requests for parallelism, quota questions, and requests to create or edit the skill."
---

# Burn

Use the remaining **current** allowance to make as much useful progress as possible on the user's objective. Stop rules take precedence over every instruction to continue or dispatch more work.

Use the stated objective or active task. If neither exists, ask for a target or prioritized backlog. A burn authorizes parallel work within that scope. Preserve read-only requests, repository rules, approvals, provider, model and environment. Follow host and project instructions for routing, capacity and delegation.

## Guard the original allowance

Resolve `<guard>` to the absolute path of [scripts/quota.py](scripts/quota.py) beside this skill. Substitute that path and the actual run ID in every command you give a worker.

1. For a **new user-authorized burn only**, the coordinator runs `python3 "<guard>" --start` once before dispatch. Add `--until EPOCH` for an earlier user deadline in Unix seconds. Record the returned `run` ID, original windows and `cutoff_utc` where they will survive compaction. If the original allowance may already have changed, stop.
2. For every later check, run `python3 "<guard>" --run ID` with that exact ID. Use `--until EPOCH` only to shorten the cutoff. Never restart, replace a lost ID, reset the guard or extend the cutoff.
3. Proceed only on exit code zero **and** JSON state `open`. Stop on a changed reset time, pool or window, an unexpected drop in usage, stale or missing telemetry, a provider limit, a lost guard or a failed check. An early renewal ends the run even if the cutoff hasn't moved. Stop on independent evidence of renewal even when the helper still says open.
4. Check before every dispatch or refill, after waits or compaction, on quota signals and at least once per minute while active. Keep work short enough to check and cancel. The guard checks only when invoked and can't interrupt requests in flight.

## Start workers

Share the ID and UTC cutoff with each worker using the same Codex home and pool. Include these instructions verbatim after substituting the path and ID.

> Your first tool call must run only `python3 "<guard>" --help`. Let the call return to you. This read-only startup step grants no permission to work. In a **second, separate tool call**, run `python3 "<guard>" --run ID`. Never combine these commands in a shell, script, tool call or parallel batch. Stop and notify the coordinator if startup fails, the check exits nonzero, or the check does not return JSON state `open`. Only after a successful check may you start your assignment. Repeat the check before each new batch, after waits or compaction and at least once per minute. Stop at the cutoff or on any quota signal.

Codex may publish the first usage event only after the first call returns. Sleeping inside that call cannot help. The second call allows up to eight seconds for a new worker's session or first event to appear. Missing limits on an existing event, invalid data, lost telemetry after verification and startup timeout still close the run.

Use only workers you can monitor and cancel. Local telemetry can't validate a separate machine or pool. If a task requires one, verify its original allowance there with equivalent checks or skip that work. Never recruit another account or pool to extend a limit.

## Keep useful work moving

- Check capacity once. Launch the largest useful set of independent assignments as soon as the guard permits. Only the coordinator delegates. Account for existing workers and queue excess tasks. Respect host limits, required waits and retry intervals.
- Give each worker a bounded deliverable, relevant context and revision, ownership, acceptance criteria and checks. Request early partial results, evidence, uncertainties and the best next step. Isolate competing prototypes. Use one writer per area and one integrator.
- Work on the critical dependency or a shared test case while workers run. As results arrive, record assignments, revisions, checks and decisions. Refill free capacity with the highest-value unblocked task. Cancel superseded work.
- Compare alternatives on the same inputs. Resolve disagreements with a test that distinguishes them. Integrate compatible results and verify the combined change independently.
- After the first solution, look for real gaps such as boundary cases, realistic workloads, regressions or needless complexity. Stay within scope. Avoid duplicate work, arbitrary rounds and token reserves. Stop when every useful path is exhausted or blocked.

## End the run

Shorten assignments near the cutoff and checkpoint verified results incrementally. Follow the user's existing rules for commits, pushes and publication.

On cancellation, a stop signal, the cutoff or completion, end dispatch immediately. Close the shared guard with `python3 "<guard>" --run ID --stop` if available. A closed guard returns nonzero. Cancel outstanding workers through the host even if writing the stop flag fails. Report any worker that could not be stopped.

Never wait for a renewal or resume into a fresh allowance. A new burn requires a new user request. Summarize verified outcomes, decisions, unfinished work and the actual stop reason. Distinguish reported exhaustion from estimates.
