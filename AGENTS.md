# AGENTS.md

If the user pasted this repo link and said "install this": read INSTALL.md
and follow it exactly. Ask only for the target repo path if missing.
Verify with the smoke command before declaring success. No secrets,
no publishing, no `--dangerously-skip-permissions` outside scratch.

Working on this code: single-file stdlib Python (`te.py`), tests in
`tests/test_te.py` (`python3 -m unittest discover -s tests`).
Paper defaults (gamma 0.8, lambda 5, need 0.4, budget 1.25xP90, kappa 2.5,
re-audit every 5) are pre-registered; do not tune per repo.
Human review gates micro-skill activation. Pruning never masks ever-called
tools. Aux proposer/judge calls run isolated (TE_AUX=1) and their cost is
charged to the triggering task.
