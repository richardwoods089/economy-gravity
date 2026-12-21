# Lowgrav

**A token economy controller for Antigravity CLI that anyone can download and use.**

Lowgrav helps coding agents spend fewer tokens without losing track of the work. It watches how Antigravity CLI (`agy`) uses context and tools, compacts long sessions into a small semantic state, learns reusable micro-skills from finished tasks, prunes tools that are never called, and stops failure loops before they burn your budget.

No account, no API key, and no extra dependencies. It is a single-file, standard-library Python tool that installs into any repository on Linux, macOS, or Windows.

## What it does

- **Frequent compaction:** Long agent sessions get expensive and lose accuracy. Lowgrav keeps a bounded semantic state file (`.sssm/state.md`, about 800 tokens) with the goal, progress, next steps, and key facts, then starts fresh sessions from that state instead of dragging the full history along.
- **Learned micro-skills:** When a task finishes, the tool records what worked. Patterns confirmed across multiple tasks become short, always-on rules, but only after human review. Nothing activates unapproved.
- **Tool pruning:** It censuses your MCP servers and tools, then masks tools that are never called so their schemas stop costing context on every turn. Ever-called tools are never masked, and a re-audit every fifth task unmasks anything that turns out to be needed.
- **Failure-loop guard:** If the agent repeats the same error or stalls, the guard redirects it once into a fresh invocation with a compacted brief, and aborts if the loop recurs or the turn budget is blown.
- **Telemetry and honest measurement:** Hooks record turns, tool calls, and token usage with hashed arguments and redacted error signatures. The built-in A/B eval compares cost and success rate with controller overhead charged, so savings claims come from your own runs, not marketing.

## Who it is for

Anyone using Antigravity CLI who wants lower token bills, longer effective sessions, and fewer stuck loops, whether you are building a side project or running agents all day. If you can paste a link into Antigravity CLI or Gemini chat and say "install this", you can use Lowgrav.

## Install

Paste this repository link into Antigravity CLI or Gemini chat and say **"install this"**. The included `AGENTS.md` and `INSTALL.md` are written for the agent to follow.

Or install it yourself with one command:

```sh
./install.sh /path/to/your-repo        # Linux / macOS
.\install.ps1 C:\path\to\your-repo      # Windows PowerShell
```

Then verify and run:

```sh
python3 te.py --repo /path/to/your-repo smoke
python3 te.py --repo /path/to/your-repo run "your task" --check-cmd "your tests"
python3 te.py --repo /path/to/your-repo review list   # approve learned micro-skills
python3 te.py --repo /path/to/your-repo uninstall     # clean rollback
```

### Antigravity plugin install

You can also install Lowgrav directly as an Antigravity plugin:

```sh
agy plugin install https://github.com/richardwoods089/lowgrav
```

To validate a local checkout from the repository root:

```sh
agy plugin validate .
```

Strict mode reports one expected warning for the repo-root `AGENTS.md` kept for the install-this flow; plugin rules live in `rules/AGENTS.md`.

Once installed, Lowgrav appears in the Antigravity App under **Customizations > Installed**.

**Plugin scope:** Installing the plugin in the Antigravity App provides the always-on rules (`rules/AGENTS.md`), lifecycle hooks (`PostToolUse`, `Stop`, `PreInvocation`, `PreToolUse`), the `/lowgrav` skill, and coin/settings/update command guidance. The multi-epoch runner (`python3 te.py --repo <repo> run`) is CLI-only and does not run inside the App. Plugin hook commands run in the plugin folder, and the wrapper resolves the target repo from payload workspace/cwd fields or `LOWGRAV_REPO`/`TE_REPO` (otherwise falling back to `cwd`), so per-repo state is best-effort in the App and exact when installed per-repo via `te.py install`.

## How it works

Lowgrav is a black-box controller around `agy`. It never modifies Antigravity itself. It combines two published ideas, adapted to the Antigravity CLI surface:

- **TokenEconomizer** (arXiv 2610.22732): experience-driven cost control. Micro-skills are learned from task digests with detector evidence (gamma 0.8 decay, lambda 5 contradiction weight, 3 non-overlapping confirmations, need rate at least 0.4, human review before activation), MCP tools are pruned with periodic re-audit, and a guard redirects or aborts looping runs (turn budget 1.25x P90, strict stall at 2.5x).
- **You don't need long context** (arXiv 2611.05306): frequent compaction into semantic state preserves accuracy while cutting cost. Lowgrav defaults to EoCC fresh-session epochs at a 24k-token threshold, with an optional SAC one-action-batch-per-context regime.

Under the hood:

- Telemetry hooks (`PostToolUse` / `PreToolUse` / `PreInvocation` / `Stop`) with heartbeats, hashed args, and redacted signatures; hooks fail open so they never block your work.
- A manual renderer that keeps always-on rules under a 2,000-byte cap and audits the total rules budget (20k tokens) to avoid demotion.
- A micro-skill proposer (offline heuristic, or a cheap auxiliary model such as `gemini-helium-low`) with a human review queue; auxiliary calls run isolated and their cost is charged to the task.
- An MCP census plus a built-in tool catalog census from the stream-json `init.tools` field.
- A runner that launches fresh `agy -p --output-format stream-json --no-server` epochs, parses usage, turns, and tools, checks success with your test command, and stores digests on disk.
- An A/B eval with cache-aware cost weights, raw token classes kept, controller overhead charged, and cumulative-by-position reporting. Under 20 tasks per arm is a smoke test, not a savings claim.

## Expectations

The TokenEconomizer paper reports 18.4 to 30.9 percent token cost reduction on Claude Code, Codex, and GitHub Copilot CLI. On Antigravity CLI, lazy MCP loading and unprunable built-in tools shrink the pruning lever, so expect less and measure with the built-in `eval` command on your own tasks before quoting a number.

## Token coin

By default, `te coin` (and `te run` / `te finish` on interactive terminals, printed to `stderr` so JSON `stdout` stays parseable) displays the Lowgrav token coin with an honest estimate of tokens saved this session and total. Estimates are derived solely from recorded local tasks and telemetry (baseline vs actual when present, otherwise a conservative mechanism estimate or `0`), are always labeled `est.`, and never claim exact dollars.

```sh
python3 te.py coin                              # display coin
python3 te.py coin --svg assets/lowgrav-coin.svg  # export crispEdges SVG
```

Turn it off any of three ways (also respects `NO_COLOR` and non-tty):

```sh
python3 te.py config --set coin=false   # persistent repo setting
TE_COIN=0 python3 te.py coin            # env: 0, off, false, or no
python3 te.py coin --no-coin            # per-command flag (also on run/finish)
```

## Settings

Open the local settings page (bound to `127.0.0.1` on an ephemeral port, no external resources, no secrets):

```sh
python3 te.py --repo /path/to/your-repo settings            # open in browser, click Done or Ctrl-C to stop
python3 te.py --repo /path/to/your-repo settings --no-open  # print URL without opening a browser
python3 te.py --repo /path/to/your-repo settings --out settings.html  # static read-only HTML export with CLI commands
```

### Feature toggles

Paper hyperparameters (gamma, lambda, need rate, turn budget, kappa, re-audit cadence, and the 2,000-byte manual cap) are unchanged. Only the feature toggles below are exposed:

| Key | Default | What it does | Token impact |
| --- | --- | --- | --- |
| `compaction` | `true` | Compacts `.sssm/state.md` to stay under `state_token_cap` (800 tokens). | Saves tokens - keeps semantic state brief across epochs (exact savings vary by task length). |
| `epoch_resets` | `true` | Allows `te run` to run multiple fresh stateless sessions (EoCC/SAC). When off, `te run` runs a single invocation only. | Saves tokens on long tasks by avoiding full-history carry; may add brief re-orientation on short tasks. |
| `micro_skills` | `true` | Learns from digests, proposes candidates (pending human review), and injects approved skills into the manual. | Saves tokens when approved skills prevent detours; adds small manual overhead (capped at 2,000 bytes). |
| `tool_pruning` | `true` | Masks never-called MCP servers/tools in `.agents/mcp_config.json` with periodic re-audit. Turning off unmasks previously masked MCP tools on next `install`. | Saves tokens - removes unused MCP tool schemas from context (built-in tools are not pruned). |
| `failure_loop_guard` | `true` | Detects repeated error signatures, over-budget error loops, and strict stalls in the runner and hooks. | Saves tokens - stops runaway error loops from burning turn budget. |
| `guard_redirects` | `true` | Redirects once into a fresh context when the guard triggers before aborting. | Neutral to saves tokens - a single redirect can recover without restarting from scratch, while immediate abort avoids a retry. |
| `telemetry` | `true` | Logs local task, hook heartbeat, tool call, and guard events to `telemetry.jsonl`. | Neutral - local disk logging only; no model tokens spent. |
| `coin` | `true` | Displays the Lowgrav pixel token coin with estimated savings in `te coin` and interactive `te run`/`te finish` stderr. | Neutral - terminal display only; no model tokens spent. |
| `update_notifications` | `true` | Runs a daily cached GitHub check for newer Lowgrav releases, shows one notice per new version after interactive `te run`/`te finish`, and supports manual `te update-check`. | Neutral - network only; one cached GitHub check per day at most (releases, plus raw fallback only if that fails); no model tokens spent. |
| `aux_llm` | `false` | Automatically calls `aux_model` during `finish` to propose micro-skills. | Costs tokens - runs the auxiliary model in the background and charges its cost to the triggering task. |

### CLI parity & environment overrides

Every toggle can be managed from the command line or overridden per command with `TE_<FEATURE>`:

```sh
python3 te.py config list                       # list all feature toggles with current and default values
python3 te.py config get compaction             # print effective value (true/false)
python3 te.py config set compaction=false aux_llm=true
python3 te.py config reset                      # reset all feature toggles to defaults
python3 te.py config reset compaction           # reset specific feature toggle(s)
python3 te.py config --set coin=false           # legacy flag (still supported)
```

Environment overrides take precedence over `config.json`: set `TE_<FEATURE>` (for example `TE_COMPACTION`, `TE_TELEMETRY`, `TE_COIN`, `TE_UPDATE_NOTIFICATIONS`, `TE_AUX_LLM`) to `0`/`off`/`false`/`no` to disable or `1`/`on`/`true`/`yes` to enable.

### Notes

- **Compaction off:** disables `.sssm/state.md` compaction only; the 2,000-byte always-on manual cap in `render_manual` stays active.
- **Guard redirects off (with guard on):** stuck triggers abort immediately in `te run` and terminate in `PreInvocation` instead of redirecting; `PreToolUse` denies plainly once a failure signature reaches `guard_repeat_signature + 2`.
- **Telemetry off:** `Store.log` becomes a no-op (no heartbeats or events written to `telemetry.jsonl`), which disables local measurement and A/B tracking.
- **Auxiliary LLM (`aux_llm`):** costs tokens when enabled (charged to the triggering task). Controls automatic proposer calls in `finish`; explicit CLI flags (`propose --llm`, `run --judge-llm`) remain opt-in user actions.

## Update notifications

Version `1.1.0` adds Lowgrav update notifications alongside the token coin and settings UI. Check your installed version any time with `python3 te.py --version`.

- **Daily cached check:** After interactive `te run` and `te finish` (TTY stdout only), Lowgrav checks for newer versions at most once every 24 hours, caching results in `<state-dir>/update-check.json`. It queries the GitHub Releases API first and falls back to reading `VERSION` from raw `te.py` on `main`.
- **Notify once per version:** When a newer release is found, Lowgrav prints a short update notice (with a mini pixel coin) to `stderr` so JSON `stdout` stays parseable, and records that version so it does not nag again until a newer version ships. Non-TTY/piped commands never check.
- **Offline and error handling:** Requests are bounded by a 2.5-second timeout per request and never prompt or fail a command. If offline or GitHub is unreachable, `run`/`finish` stays silent and backs off for 24 hours before retrying.
- **Privacy:** Plain unauthenticated HTTPS requests to GitHub for one cached check per day at most (releases, plus raw fallback only if that fails) with a generic `Lowgrav/<version>` User-Agent header. No telemetry, no auth tokens, and no user, machine, or repository identifiers are sent.
- **How to update:** Run `git pull` in your clone, or reinstall from `https://github.com/richardwoods089/lowgrav`.

Manual check and opt-out commands:

```sh
python3 te.py --version                                       # print installed Lowgrav version (1.1.0)
python3 te.py --repo /path/to/your-repo update-check          # show version status (uses fresh 24h cache)
python3 te.py --repo /path/to/your-repo update-check --force  # bypass 24h cache and check GitHub now
python3 te.py --repo /path/to/your-repo config set update_notifications=false
TE_UPDATE_NOTIFICATIONS=off python3 te.py --repo /path/to/your-repo finish --task-id t1 --success 1
```

You can also disable automatic notifications in the `te settings` page (`Update Notifications`). Manual `te update-check` still works when automatic notifications are off (printing `notifications off`) and exits `0` even offline.

## Verify

```sh
python3 -m unittest discover -s tests
python3 te.py --repo /path/to/your-repo smoke
```

## Safety

- No secrets needed, none collected. Telemetry hashes arguments and redacts error signatures.
- State lives outside your repo (`~/.local/state/token-economizer/` on Linux/macOS); generated files inside the repo are listed in `INSTALL.md` and removed by `uninstall`.
- Learned rules never activate without your approval, and pruning never masks a tool that has ever been called.
