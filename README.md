# Economy Gravity

**A token economy controller for Antigravity CLI that anyone can download and use.**

Economy Gravity helps coding agents spend fewer tokens without losing track of the work. It watches how Antigravity CLI (`agy`) uses context and tools, compacts long sessions into a small semantic state, learns reusable micro-skills from finished tasks, prunes tools that are never called, and stops failure loops before they burn your budget.

No account, no API key, and no extra dependencies. It is a single-file, standard-library Python tool that installs into any repository on Linux, macOS, or Windows.

## What it does

- **Frequent compaction:** Long agent sessions get expensive and lose accuracy. Economy Gravity keeps a bounded semantic state file (`.sssm/state.md`, about 800 tokens) with the goal, progress, next steps, and key facts, then starts fresh sessions from that state instead of dragging the full history along.
- **Learned micro-skills:** When a task finishes, the tool records what worked. Patterns confirmed across multiple tasks become short, always-on rules, but only after human review. Nothing activates unapproved.
- **Tool pruning:** It censuses your MCP servers and tools, then masks tools that are never called so their schemas stop costing context on every turn. Ever-called tools are never masked, and a re-audit every fifth task unmasks anything that turns out to be needed.
- **Failure-loop guard:** If the agent repeats the same error or stalls, the guard redirects it once into a fresh invocation with a compacted brief, and aborts if the loop recurs or the turn budget is blown.
- **Telemetry and honest measurement:** Hooks record turns, tool calls, and token usage with hashed arguments and redacted error signatures. The built-in A/B eval compares cost and success rate with controller overhead charged, so savings claims come from your own runs, not marketing.

## Who it is for

Anyone using Antigravity CLI who wants lower token bills, longer effective sessions, and fewer stuck loops, whether you are building a side project or running agents all day. If you can paste a link into Antigravity CLI or Gemini chat and say "install this", you can use Economy Gravity.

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

## How it works

Economy Gravity is a black-box controller around `agy`. It never modifies Antigravity itself. It combines two published ideas, adapted to the Antigravity CLI surface:

- **TokenEconomizer** (arXiv 2610.22732): experience-driven cost control. Micro-skills are learned from task digests with detector evidence (gamma 0.8 decay, lambda 5 contradiction weight, 3 non-overlapping confirmations, need rate at least 0.4, human review before activation), MCP tools are pruned with periodic re-audit, and a guard redirects or aborts looping runs (turn budget 1.25x P90, strict stall at 2.5x).
- **You don't need long context** (arXiv 2611.05306): frequent compaction into semantic state preserves accuracy while cutting cost. Economy Gravity defaults to EoCC fresh-session epochs at a 24k-token threshold, with an optional SAC one-action-batch-per-context regime.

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

## Verify

```sh
python3 -m unittest discover -s tests
python3 te.py --repo /path/to/your-repo smoke
```

## Safety

- No secrets needed, none collected. Telemetry hashes arguments and redacts error signatures.
- State lives outside your repo (`~/.local/state/token-economizer/` on Linux/macOS); generated files inside the repo are listed in `INSTALL.md` and removed by `uninstall`.
- Learned rules never activate without your approval, and pruning never masks a tool that has ever been called.
