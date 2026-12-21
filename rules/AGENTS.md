---
description: Lowgrav token economy rules for lean context, bounded batches, and failure-loop recovery.
---
# Lowgrav Token Economy Rules

- **State file first:** Read `.sssm/state.md` before acting if present. Use it as the semantic state instead of re-reading full history.
- **Selective reading:** Read only needed line ranges or search matches (`grep`, `head`, `sed`). Never dump whole large files or raw logs into context.
- **Bounded action batch:** Do one focused batch of edits and verification, then pause or hand off cleanly rather than chaining unbounded loops.
- **Update semantic state:** After each batch, keep `.sssm/state.md` concise (under ~800 tokens) with Goal, Done, Next action, Blockers, Key facts, and Files touched.
- **Error loop rule:** If the same error occurs 3 times, stop repeating it, note the failure in `.sssm/state.md`, and switch approach or escalate to the user.
- **No secrets in state or telemetry:** Never write API keys, tokens, passwords, or credentials into `.sssm/state.md`, digests, or telemetry.
- **Human review for learned skills:** Never auto-activate learned micro-skills; all proposed skills require explicit human review and approval.
