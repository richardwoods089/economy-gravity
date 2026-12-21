#!/usr/bin/env python3
"""Antigravity plugin hook wrapper for Lowgrav (te.py).

Problem:
  Plugin hooks in hooks.json run with the plugin directory as cwd and cannot
  hardcode per-repo --repo / --state-dir flags the way `te.py install` does.

Solution:
  Import the bundled te.py from the parent directory of scripts/ (no duplicate
  copy of te.py), resolve the target repo dynamically from the hook payload
  or environment, resolve the state directory from TE_STATE_DIR or
  te.state_dir(repo), and delegate to te.hook_main(te.Store(repo, state_dir), payload).

Fail-open contract:
  Always prints valid JSON to stdout and exits 0, even on empty/malformed stdin,
  missing paths, or unexpected exceptions. When TE_AUX=1, prints {} and exits 0.
"""
import json
import os
import sys
from pathlib import Path


def _existing_dir(candidate):
    if not candidate or not isinstance(candidate, str):
        return None
    try:
        p = Path(candidate).expanduser()
        if p.exists():
            return str(p.resolve() if p.is_dir() else p.parent.resolve())
    except Exception:
        return None
    return None


def _resolve_repo(payload):
    if isinstance(payload, dict):
        for key in ("repo", "repoPath", "workspace", "workspacePath", "cwd"):
            found = _existing_dir(payload.get(key))
            if found:
                return found
        ws_paths = payload.get("workspacePaths")
        if isinstance(ws_paths, list):
            for entry in ws_paths:
                found = _existing_dir(entry)
                if found:
                    return found
    for env_key in ("LOWGRAV_REPO", "TE_REPO"):
        found = _existing_dir(os.environ.get(env_key))
        if found:
            return found
    return str(Path.cwd().resolve())


def main():
    try:
        if os.environ.get("TE_AUX") == "1":
            print("{}")
            return 0

        raw = sys.stdin.read()
        try:
            payload = json.loads(raw) if raw and raw.strip() else {}
            if not isinstance(payload, dict):
                payload = {}
        except Exception:
            payload = {}

        plugin_root = Path(__file__).resolve().parent.parent
        if str(plugin_root) not in sys.path:
            sys.path.insert(0, str(plugin_root))

        import te

        repo = _resolve_repo(payload)
        state_override = os.environ.get("TE_STATE_DIR") or None
        state_dir = state_override if state_override else te.state_dir(repo)
        store = te.Store(repo, state_dir)
        result = te.hook_main(store, payload)
        if not isinstance(result, dict):
            result = {}
        print(json.dumps(result))
    except Exception:
        print("{}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
