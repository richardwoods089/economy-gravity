---
name: lowgrav
description: >-
  Token economy workflow and Lowgrav CLI reference for Antigravity. Use when
  starting or checkpointing long tasks, checking token savings, managing
  Lowgrav settings or updates, or recovering from repeated tool failures.
---

# Lowgrav Token Economy

Use this skill to keep Antigravity sessions lean, track local token savings,
and manage Lowgrav settings and updates.

## Token Economy Workflow

1. **Read semantic state first:** Before exploring or editing, read
   `.sssm/state.md` if it exists. Do not re-read full conversation history.
2. **Selective reading only:** Use targeted searches, line ranges, `head`, or
   `sed`. Never dump entire large files or verbose logs into context.
3. **Bounded action batches:** Complete one focused batch of edits and checks,
   then update `.sssm/state.md` (Goal, Done, Next action, Blockers, Key facts,
   Files touched) so a fresh session can continue cleanly.
4. **Error loop rule (3x):** If the same error signature appears 3 times, stop
   repeating the attempt, record the blocker in `.sssm/state.md`, and change
   approach or escalate.
5. **Human review for micro-skills:** Learned micro-skills start as
   `pending_review` and never activate until a human approves them via
   `python3 te.py --repo <repo> review list` and `review approve <id>`.

## CLI Commands

Run these from the Lowgrav directory (or point to `te.py` in the plugin
directory). Global flags `--repo <repo>` and `--state-dir <dir>` go **before**
the subcommand.

### Token coin

```sh
python3 te.py coin
python3 te.py --repo <repo> coin --no-coin
```

Displays the Lowgrav token coin with an honest local estimate (`est.`) of
tokens saved. Estimates come only from local recorded tasks and telemetry.

### Local settings UI and feature toggles

```sh
python3 te.py --repo <repo> settings
python3 te.py --repo <repo> settings --no-open
python3 te.py --repo <repo> config list
python3 te.py --repo <repo> config get compaction
python3 te.py --repo <repo> config set compaction=false coin=false
python3 te.py --repo <repo> config reset
```

Feature toggles can also be overridden per command with `TE_<FEATURE>`
(for example `TE_COIN=0`, `TE_COMPACTION=off`, `TE_TELEMETRY=0`,
`TE_UPDATE_NOTIFICATIONS=off`).

### Update checks

```sh
python3 te.py --version
python3 te.py --repo <repo> update-check
python3 te.py --repo <repo> update-check --force
```

## Honest Scope and Limits

- **App / plugin vs. CLI:** Installing Lowgrav as an Antigravity plugin gives
  you the always-on rules, lifecycle hooks (`PostToolUse`, `Stop`,
  `PreInvocation`, `PreToolUse`), this `/lowgrav` skill, and coin/settings/update
  command guidance. The multi-epoch runner (`python3 te.py --repo <repo> run`)
  is CLI-only and does not run inside the Antigravity App.
- **Savings are measured, not guaranteed:** Token savings depend on workload
  and tool usage. Measure on your own tasks with `python3 te.py --repo <repo> eval`.
- **Fail-open hooks:** Lifecycle hooks always fail open and return `{}` on
  error so they never block your session.
- **Per-repo hook state:** Plugin hook commands run in the plugin folder; the
  wrapper resolves the repo from payload workspace/cwd fields or
  `LOWGRAV_REPO`/`TE_REPO` (otherwise falling back to `cwd`), so per-repo state
  is best-effort in the App and exact when installed per-repo via `te.py install`.
- **Local telemetry only:** Telemetry is written locally under
  `$TE_STATE_DIR` or `~/.local/state/token-economizer/<repo-id>/` with hashed
  arguments and redacted error signatures. No secrets or telemetry leave your
  machine.
