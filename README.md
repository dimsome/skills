# Codex skills

## [Burn](burn/SKILL.md)

Give Codex a backlog and a time limit. Burn splits the work across available agents and checks that they're still using the same allowance before they take on more.

```text
$burn Find edge cases in the CSV importer. Add regression tests and fix
any failures. Stop by 18:00 UTC today. Don't push anything.
```

The deadline is optional. Burn stops at the earliest known quota reset, an earlier deadline, a limit signal, or when there's no useful work left. It also stops if the usage data goes missing or the allowance changes unexpectedly.

**Burn checks usage between actions.** It can't cancel a request already in flight or guarantee a hard spending cap. Use it only when you're willing to spend the remaining allowance on the task.

### Install

From a checkout of this repository, copy the skill into your Codex skills directory. The command leaves an existing installation alone.

```sh
skills_dir="${CODEX_HOME:-$HOME/.codex}/skills"
mkdir -p "$skills_dir"
test -e "$skills_dir/burn" || cp -R burn "$skills_dir/burn"
```

Start a new Codex session and invoke `$burn` with a concrete objective. Parallel work requires a host that supports delegation.

### What the guard needs

- Python 3.10+ with SQLite. No third-party Python packages.
- A Codex session with `CODEX_THREAD_ID` and local `rollout-*-<thread-id>.jsonl` files in `$CODEX_HOME/sessions`. The default home is `~/.codex`. The guard reads the latest `token_count` event with its rate limits. Clients that omit those limits can't run Burn.
- A shared Codex home and quota pool for the coordinator and workers. The helper stores run IDs, worker IDs and quota state in `$CODEX_HOME/burn-runs/guards.sqlite`. It makes no network requests and saves no conversation text.

### Test offline

The tests use temporary directories, synthetic sessions and a separate guard database. They don't start agents or spend quota.

```sh
python3 -m unittest discover -s burn/scripts -v
```
