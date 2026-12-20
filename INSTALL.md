# Install (agent-readable)

You are an AI agent (Antigravity CLI / Gemini) installing this for your user.
Follow exactly. No secrets are needed. Never paste tokens anywhere. Do not
publish, push, or send anything.

## What this is
TokenEconomizer (arXiv 2610.22732) + short-context SSSM (arXiv 2611.05306)
adapted to Antigravity CLI (`agy`). Stdlib Python 3.9+, no pip installs,
no spending. Learned state lives outside the repo
(`~/.local/state/token-economizer/<repo-id>/` on Linux/macOS,
same relative path under the user home on Windows).

## Prerequisites (verify, report gaps, do not guess)
1. `agy --version` works (verified against 1.6.1).
2. `python3 --version` (Linux/macOS) or `python --version` (Windows), 3.9+.
3. A target git repo path from the user. Ask if missing.

## One-command install
Linux / macOS:
```sh
./install.sh /path/to/target-repo
```
Windows PowerShell:
```powershell
.\install.ps1 C:\path\to\target-repo
```
This writes into the target repo: `.agents/rules/token-economizer.md`
(learned manual, byte-capped), `.agents/hooks.json` (te-telemetry + te-guard,
merged with existing hooks), `.agents/skills/te-*/SKILL.md`,
`.sssm/state.md`, and adds generated paths to `.git/info/exclude`.
It may write `.agents/mcp_config.json` only when MCP pruning applies;
review that file before committing anything.

## Verification (must pass before declaring success)
```sh
python3 te.py --repo /path/to/target-repo smoke          # Linux/macOS
python  te.py --repo C:\path\to\target-repo smoke        # Windows
python3 -m unittest discover -s tests                    # from this package
```
Optional live check (spends a tiny amount of agy quota, ask user first):
```sh
python3 te.py --repo /path/to/target-repo run "Reply DONE only. Do not use tools." \
  --model gemini-helium-low --effort low --mode plan
```
Success = JSON with `success: true` and real `usage` token fields.

## Daily use
```sh
# Run a task (EoCC default; --regime sac = one action batch per fresh context)
python3 te.py --repo <repo> run "<task>" --check-cmd "<test command>"
# Cheaper aux proposer/judge model (verified available 2026-12-19):
python3 te.py --repo <repo> config --set aux_llm=true aux_model=gemini-helium-low
# Human review of learned micro-skills (nothing activates without approval
# plus 3 non-overlapping confirmations, need rate >= 0.4, positive support)
python3 te.py --repo <repo> review list
python3 te.py --repo <repo> review approve ms-xxxxxxxx
python3 te.py --repo <repo> brief     # active skills, prune plan, budget
python3 te.py --repo <repo> census    # MCP + built-in tool catalog
python3 te.py --repo <repo> eval      # A/B cost vs success, overhead charged
```
Model notes (verified via `agy models`, 2026-12-19): `gemini-helium-low`
exists for cheap aux calls; `gemini-pro-orchestrator-neon` exists and
rejects `--effort` (do not pass it). Re-verify with `agy models` on the
user machine; never invent model names.

## Rollback / uninstall
```sh
python3 te.py --repo <repo> uninstall               # removes generated rules/hooks/skills
python3 te.py --repo <repo> uninstall --purge-state # also deletes learned state
```
Kept on purpose, delete manually if wanted: `.agents/mcp_config.json`
(review first, it may contain your servers), `.sssm/state.md`.

## Safety rules for the installing agent
- Headless `agy -p` auto-denies tool permissions it cannot prompt for.
  Empty output usually means that, not success. Pin `--mode` deliberately.
- Never use `--dangerously-skip-permissions` outside a trusted scratch repo.
- Micro-skill proposals stay `pending_review` until a human approves.
- Pruning never masks a tool that has ever been called; every 5th task is
  a full re-audit. Built-in agy tools are censused, not pruned (black-box).
- Guard redirects once into a fresh invocation, aborts on recurrence or
  strict stall at 2.5x turn budget.
