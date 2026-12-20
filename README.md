# TokenEconomizer + SSSM for Antigravity CLI

Full implementation of two papers for `agy` (Antigravity CLI), black-box,
no spending, stdlib Python only:

- **TokenEconomizer** (arXiv 2610.22732): experience-driven cost control.
  Micro-skills learned from task digests with detector evidence
  (gamma 0.8 decay, lambda 5 contradiction weight, 3 non-overlapping
  confirmations, need rate >= 0.4, human review before activation),
  MCP tool pruning (never mask ever-called, re-audit every 5th task),
  failure-loop guard (redirect once into a fresh invocation, abort on
  recurrence or strict stall at 2.5x the 1.25xP90 turn budget).
- **You don't need long context** (arXiv 2611.05306): semantic state
  `.sssm/state.md` (<=800 tokens), EoCC fresh-session epochs at 24k-token
  threshold by default, SAC one-action-batch-per-context regime optional.

## Install
See [INSTALL.md](INSTALL.md). One command:
`./install.sh /path/to/repo` (Linux/macOS) or
`.\install.ps1 C:\path\to\repo` (Windows).
Paste this repo into Antigravity CLI / Gemini chat and say "install this";
AGENTS.md + INSTALL.md are written for the agent.

## Pieces
- Telemetry hooks (`PostToolUse`/`PreToolUse`/`PreInvocation`/`Stop`,
  heartbeats because hooks fail open, hashed args, redacted signatures)
- Manual renderer (always-on rule, 2,000-byte cap, 20k-token rules audit)
- Guard rule-v1 + optional LLM judge (rare, cooldown, overhead charged)
- Micro-skill proposer (offline heuristic or cheap aux model, e.g.
  `gemini-helium-low`) with human review queue
- MCP census (servers/tools/eager) + built-in catalog census from
  stream-json `init.tools` (60 tools observed on agy 1.6.1) + pruning
- Runner: fresh `agy -p --output-format stream-json --no-server` epochs,
  usage/turns/tools parsed, check-command success, digests on disk
- Eval A/B: cost (cache-aware weights, raw classes kept) vs success,
  controller overhead charged, cumulative-by-position; under 20 tasks
  per arm is a smoke test, no percentage claims
- Smoke checklist + `smoke` command; uninstall/rollback

Realistic expectation: paper reports 18.4-30.9% on Claude Code/Codex/
Copilot; for agy, MCP lazy loading and unprunable built-ins shrink the
pruning lever. Do not quote 30%. Measure with `eval`.

## Verify
```sh
python3 -m unittest discover -s tests
python3 te.py --repo /path/to/repo smoke
```
