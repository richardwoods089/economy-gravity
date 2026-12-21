#!/usr/bin/env python3
"""TokenEconomizer (arXiv 2610.22732) + short-context SSSM (arXiv 2611.05306)
for Antigravity CLI (agy). Stdlib only, no spending, agy unmodified.

State lives outside the repo: $TE_STATE_DIR or
~/.local/state/token-economizer/<repo-id>/  (state.json, telemetry.jsonl,
digests/, scratch/). Generated files inside repo: .agents/rules/token-economizer.md,
.agents/hooks.json (merged), .agents/mcp_config.json (pruned variant, optional),
.agents/skills/te-*/SKILL.md (multi-step procedures only), .sssm/state.md.
"""
import argparse, hashlib, html, json, math, os, re, shlex, shutil, subprocess, sys, tempfile, threading, time, urllib.parse, urllib.request, webbrowser
from collections import Counter
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

VERSION = "1.1.0"
DEFAULTS = {  # paper Appendix C/F defaults, pre-registered, do not tune per repo
    "gamma": 0.8, "lambda": 5.0, "need_rate_min": 0.4, "min_exercised": 4,
    "min_confirms": 3, "beta": 1.25, "budget_percentile": 0.90, "warmup_budget": 30,
    "kappa": 2.5, "reaudit_every": 5, "propose_every": 5, "propose_first_after": 4,
    "proposer_max_candidates": 4, "proposer_digest_tasks": 8,
    "manual_byte_cap": 2000, "rules_budget_tokens": 20000, "rule_file_cap_bytes": 24000,
    "eocc_threshold_tokens": 24000, "eocc_compact_to_tokens": 18000,
    "sac_max_iterations": 40, "state_token_cap": 800,
    "guard_repeat_signature": 3, "guard_dense_errors": 7, "judge_cooldown_turns": 5,
    "prune_unused_streak": 5, "aux_model": "gemini-helium-low", "aux_effort": "low", "aux_llm": False,
    "compaction": True, "epoch_resets": True, "micro_skills": True, "tool_pruning": True,
    "failure_loop_guard": True, "guard_redirects": True, "telemetry": True,
    "coin": True, "update_notifications": True,
    "cost_weights": {"input_tokens": 1.0, "cache_read_tokens": 0.1,
                     "output_tokens": 4.0, "thinking_tokens": 4.0},
}
BOOL_FALSE = {"0", "off", "false", "no"}
BOOL_TRUE = {"1", "on", "true", "yes"}
FEATURES = [
    {
        "key": "compaction",
        "label": "Semantic State Compaction",
        "description": "Compacts .sssm/state.md when it exceeds state_token_cap (800 tokens). State compaction only; the 2,000-byte always-on manual cap stays active.",
        "token_impact": "Saves tokens - keeps semantic state brief across epochs (exact savings vary by task length).",
    },
    {
        "key": "epoch_resets",
        "label": "Multi-Epoch Resets",
        "description": "Allows `te run` to run multiple fresh stateless sessions (EoCC/SAC). When off, `te run` runs a single invocation only.",
        "token_impact": "Saves tokens on long tasks by avoiding full-history carry; may add brief re-orientation on short tasks.",
    },
    {
        "key": "micro_skills",
        "label": "Learned Micro-Skills",
        "description": "Learns from digests, proposes candidate skills (pending human review), and injects approved skills into the manual. Base rules stay active when off.",
        "token_impact": "Saves tokens when approved skills avoid detours; adds small manual overhead (capped at 2,000 bytes).",
    },
    {
        "key": "tool_pruning",
        "label": "MCP Tool Pruning",
        "description": "Masks never-called MCP servers/tools in .agents/mcp_config.json with periodic re-audit. When off, install unmasks previously masked MCP tools.",
        "token_impact": "Saves tokens - removes unused MCP tool schemas from context (built-in tools are never pruned).",
    },
    {
        "key": "failure_loop_guard",
        "label": "Failure-Loop Guard",
        "description": "Detects repeated error signatures, over-budget error loops, and strict stalls in the runner and hooks.",
        "token_impact": "Saves tokens - stops runaway error loops from burning turn budget.",
    },
    {
        "key": "guard_redirects",
        "label": "Guard Redirects",
        "description": "When the failure-loop guard triggers, redirects once into a fresh context before aborting. When off (with guard on), stuck loops abort/terminate immediately and PreToolUse denies plainly at threshold+2.",
        "token_impact": "Neutral to saves tokens - redirecting once can recover without restarting from scratch, while immediate abort avoids a retry.",
    },
    {
        "key": "telemetry",
        "label": "Local Telemetry",
        "description": "Logs local task, hook heartbeat, tool call, and guard events to telemetry.jsonl. Turning off stops logging and disables local measurement/A/B tracking.",
        "token_impact": "Neutral - local disk logging only; no model tokens spent.",
    },
    {
        "key": "coin",
        "label": "Lowgrav Token Coin",
        "description": "Displays the Lowgrav pixel token coin with estimated savings in `te coin` and interactive `te run`/`te finish` stderr output.",
        "token_impact": "Neutral - terminal display only; no model tokens spent.",
    },
    {
        "key": "update_notifications",
        "label": "Update Notifications",
        "description": "Runs a daily cached GitHub check for newer Lowgrav releases, shows one notice per new version after interactive `te run`/`te finish`, and supports manual `te update-check`.",
        "token_impact": "Neutral - network only; one cached GitHub check per day at most (releases, plus raw fallback only if that fails); no model tokens spent.",
    },
    {
        "key": "aux_llm",
        "label": "Auxiliary Proposer LLM",
        "description": "Automatically invokes the auxiliary model during `finish` to propose micro-skills. Explicit CLI `--llm` / `--judge-llm` flags remain opt-in user actions.",
        "token_impact": "Costs tokens - runs aux_model in the background and charges its token cost to the triggering task.",
    },
]
FEATURE_KEYS = tuple(f["key"] for f in FEATURES)
FEATURES_BY_KEY = {f["key"]: f for f in FEATURES}

def parse_bool(val):
    if isinstance(val, bool): return val
    if isinstance(val, int) and val in (0, 1): return bool(val)
    if isinstance(val, str):
        s = val.strip().lower()
        if s in BOOL_TRUE: return True
        if s in BOOL_FALSE: return False
    raise ValueError(f"invalid boolean value: {val!r}")

def feature_enabled(cfg_or_store, key):
    env = os.environ.get(f"TE_{key.upper()}")
    if env is not None:
        s = env.strip().lower()
        if s in BOOL_FALSE: return False
        if s in BOOL_TRUE: return True
    cfg = cfg_or_store.cfg if hasattr(cfg_or_store, "cfg") else (cfg_or_store or {})
    val = cfg.get(key, DEFAULTS.get(key, True))
    if isinstance(val, str):
        s = val.strip().lower()
        if s in BOOL_FALSE: return False
        if s in BOOL_TRUE: return True
        return bool(val)
    return bool(val)
SECRET_RE = re.compile(r"(?i)\b(api[_-]?key|access[_-]?token|auth[_-]?token|secret|password|authorization|bearer)\b\s*[:=]\s*\S+|\b(sk-[A-Za-z0-9_-]{16,}|ghp_[A-Za-z0-9]{20,}|AKIA[A-Z0-9]{16})\b")
def redact(s): return SECRET_RE.sub("<redacted>", str(s))
def now(): return time.strftime("%Y-%m-%dT%H:%M:%S%z")
def sha(s): return "sha256:" + hashlib.sha256(str(s).encode()).hexdigest()[:16]
def est_tokens(text): return max(1, len(str(text)) // 4)

def repo_id(repo): return hashlib.sha256(str(Path(repo).resolve()).encode()).hexdigest()[:12]
def state_dir(repo, override=None):
    if override: return Path(override)
    if os.environ.get("TE_STATE_DIR"): return Path(os.environ["TE_STATE_DIR"])
    return Path.home() / ".local/state/token-economizer" / repo_id(repo)

class Store:
    def __init__(self, repo, override=None):
        self.repo = Path(repo).resolve(); self.dir = state_dir(repo, override)
        self.dir.mkdir(parents=True, exist_ok=True)
        (self.dir / "digests").mkdir(exist_ok=True); (self.dir / "scratch").mkdir(exist_ok=True)
        self.cfg_path = self.dir / "config.json"; self.state_path = self.dir / "state.json"
        self.tele_path = self.dir / "telemetry.jsonl"
        self.cfg = dict(DEFAULTS)
        if self.cfg_path.exists(): self.cfg.update(json.loads(self.cfg_path.read_text()))
        self.state = {"version": 1, "repo": str(self.repo), "tasks_completed": 0,
                      "turns_successful": [], "skills": [], "prunable_units": [], "tasks": []}
        if self.state_path.exists(): self.state.update(json.loads(self.state_path.read_text()))
    def save_cfg_atomic(self):
        tmp = self.cfg_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.cfg, indent=1))
        tmp.replace(self.cfg_path)
    def save(self):
        self.save_cfg_atomic()
        tmp = self.state_path.with_suffix(".tmp"); tmp.write_text(json.dumps(self.state, indent=1)); tmp.replace(self.state_path)
    def log(self, event, **kw):
        row = {"ts": now(), "event": event, **kw}
        if not feature_enabled(self, "telemetry"): return row
        with open(self.tele_path, "a") as f: f.write(json.dumps(row) + "\n")
        return row
    def telemetry(self):
        if not self.tele_path.exists(): return []
        out = []
        for line in self.tele_path.read_text().splitlines():
            try: out.append(json.loads(line))
            except json.JSONDecodeError: pass
        return out

# ---------- micro-skills: evidence, support, activation ----------
def support(skill, now_idx, cfg):
    return sum((cfg["gamma"] ** max(0, now_idx - j)) * (1.0 if ev == "confirm" else -cfg["lambda"])
               for j, ev in skill.get("evidence", []))
def non_overlapping_confirms(skill):
    seen, count = set(), 0
    for files in skill.get("confirm_file_sets", []):
        fs = set(files)
        if fs and fs.isdisjoint(seen): count += 1; seen |= fs
    return count
def skill_active(skill, now_idx, cfg):
    if skill.get("status") in ("retired", "rejected", "pending_review"): return False
    ex = skill.get("exercised", 0)
    need = skill.get("needed", 0) / ex if ex else 0
    return (non_overlapping_confirms(skill) >= cfg["min_confirms"] and ex >= cfg["min_exercised"]
            and need >= cfg["need_rate_min"] and support(skill, now_idx, cfg) > 0)
def turn_budget(store):
    cfg, succ = store.cfg, sorted(store.state["turns_successful"])
    if len(succ) < 5: return cfg["warmup_budget"]
    p = succ[min(len(succ) - 1, math.ceil(cfg["budget_percentile"] * len(succ)) - 1)]
    return max(1, round(cfg["beta"] * p))
def reaudit_due(store):
    n = store.state["tasks_completed"]
    return n > 0 and (n + 1) % store.cfg["reaudit_every"] == 0

def render_manual(store):
    """Manual renderer: one line per active skill, hard byte cap, rules-budget audit."""
    cfg, idx = store.cfg, store.state["tasks_completed"]
    active = [s for s in store.state["skills"] if skill_active(s, idx, cfg)] if feature_enabled(store, "micro_skills") else []
    lines = ["---", "trigger: always_on",
             "description: TokenEconomizer learned manual; read .sssm/state.md first, selective reading only.",
             "---", "# Token economy (learned, do not edit by hand)",
             "- Read .sssm/state.md before acting; it is the semantic state. Never re-read full history.",
             "- Selective reading only: grep/head/sed, never dump whole files or logs into context.",
             "- One bounded action batch, update .sssm/state.md (goal/done/next/blockers/key facts/files), hand off fresh.",
             "- Same error signature 3x: stop, note it in state.md, change approach or escalate."]
    used = []
    for s in sorted(active, key=lambda s: -support(s, idx, cfg)):
        line = "- " + " ".join(redact(s["text"]).split())[:220]
        if len(("\n".join(lines + [line])).encode()) > cfg["manual_byte_cap"]: break
        lines.append(line); used.append(s["id"])
    text = "\n".join(lines) + "\n"
    # audit other always-on rules load
    other = 0
    for p in list(store.repo.glob("GEMINI.md")) + list(store.repo.glob("AGENTS.md")) + \
             list((store.repo / ".agents/rules").glob("*.md")):
        if p.name != "token-economizer.md" and p.exists(): other += est_tokens(p.read_text(errors="ignore"))
    total = other + est_tokens(text)
    warn = total > cfg["rules_budget_tokens"]
    if warn: store.log("rules_budget_warning", total_tokens_est=total, budget=cfg["rules_budget_tokens"])
    return text, used, {"manual_bytes": len(text.encode()), "other_rules_tokens_est": other,
                        "total_rules_tokens_est": total, "demotion_risk": warn}

# ---------- detectors ----------
def safe_search(pattern, text):
    if not pattern: return False
    try: return re.search(pattern, text[:200000], re.I | re.M) is not None
    except re.error: return False
def run_detectors(skill, digest_text):
    d = skill.get("detectors", {})
    scope = safe_search(d.get("scope"), digest_text) if d.get("scope") else True
    if not scope: return {"scope": False, "confirm": False, "contradict": False, "need": False}
    return {"scope": True, "confirm": safe_search(d.get("confirm"), digest_text),
            "contradict": safe_search(d.get("contradict"), digest_text),
            "need": safe_search(d.get("need"), digest_text) if d.get("need") else True}

def learn(store, task_id, digest_text, edited_files):
    if not feature_enabled(store, "micro_skills"): return
    idx = store.state["tasks_completed"]
    for s in store.state["skills"]:
        if s.get("status") in ("retired", "rejected", "pending_review"): continue
        r = run_detectors(s, digest_text)
        if not r["scope"]: continue
        s["exercised"] = s.get("exercised", 0) + 1
        if r["need"]: s["needed"] = s.get("needed", 0) + 1
        if r["confirm"] and not r["contradict"]:
            s.setdefault("evidence", []).append([idx, "confirm"])
            s.setdefault("confirm_file_sets", []).append(list(edited_files))
            s["confirms"] = s.get("confirms", 0) + 1
        if r["contradict"]:
            s.setdefault("evidence", []).append([idx, "contradict"])
            s["contradicts"] = s.get("contradicts", 0) + 1
        sup = support(s, idx, store.cfg); action = "keep"
        if r["contradict"] and s.get("high_stakes"): s["status"] = "retired"; action = "retire_high_stakes"
        elif sup < 0: s["status"] = "retired"; action = "retire_negative_support"
        elif skill_active(s, idx, store.cfg): s["status"] = "confirmed"; action = "active"
        store.log("learn", task_id=task_id, skill=s["id"], support=round(sup, 3), action=action, **r)

# ---------- MCP census + pruning ----------
def mcp_configs(repo):
    paths = [Path(repo) / ".agents/mcp_config.json", Path.home() / ".gemini/config/mcp_config.json",
             Path.home() / ".gemini/antigravity-cli/mcp_config.json"]
    out = []
    for p in paths:
        if p.exists() and p.stat().st_size:
            try: out.append((str(p), json.loads(p.read_text())))
            except json.JSONDecodeError: out.append((str(p), {"_parse_error": True}))
    return out
def census(store, catalog_tools=None):
    units = {u["unit"]: u for u in store.state["prunable_units"]}
    found = []
    for path, cfg in mcp_configs(store.repo):
        for server, scfg in (cfg.get("mcpServers") or {}).items():
            tools = scfg.get("enabledTools") or scfg.get("tools") or [None]
            if isinstance(tools, dict): tools = list(tools)
            for t in tools:
                unit = f"mcp:{server}" + (f":{t}" if t else "")
                found.append({"unit": unit, "kind": "mcp_tool" if t else "mcp_server",
                              "source": path, "eager": bool((scfg.get("tools") or {}).get(t, {}).get("eager")) if t and isinstance(scfg.get("tools"), dict) else False})
    for t in catalog_tools or []:
        found.append({"unit": f"builtin:{t}", "kind": "builtin_tool", "source": "init.tools", "eager": True})
    for f in found:
        u = units.setdefault(f["unit"], {"unit": f["unit"], "kind": f["kind"], "ever_called": False,
                                         "unused_streak": 0, "last_used_task": None, "masked": False})
        u.update({k: f[k] for k in ("kind", "source", "eager")})
    store.state["prunable_units"] = list(units.values()); store.save()
    return found
def prune_plan(store):
    """Never mask ever-called units; re-audit task masks nothing."""
    if not feature_enabled(store, "tool_pruning"): return [], False
    if reaudit_due(store): return [], True
    plan = [u["unit"] for u in store.state["prunable_units"]
            if not u.get("ever_called") and u.get("unused_streak", 0) >= store.cfg["prune_unused_streak"]
            and u["kind"].startswith("mcp")]
    return plan, False
def render_pruned_mcp(store, plan):
    """Write workspace .agents/mcp_config.json variant with disabledTools/disabled.
    Built-in tools cannot be pruned black-box; they are reported, never masked."""
    base = {"mcpServers": {}}
    ws = store.repo / ".agents/mcp_config.json"
    if ws.exists() and ws.stat().st_size:
        try: base = json.loads(ws.read_text())
        except json.JSONDecodeError: base = {"mcpServers": {}}
    masked_servers = {u.split(":")[1] for u in plan if u.count(":") == 1}
    masked_tools = {}
    for u in plan:
        parts = u.split(":")
        if len(parts) == 3: masked_tools.setdefault(parts[1], []).append(parts[2])
    for server, scfg in (base.get("mcpServers") or {}).items():
        if server in masked_servers: scfg["disabled"] = True
        elif scfg.get("disabled") and server not in masked_servers: scfg.pop("disabled", None)
        if server in masked_tools:
            scfg["disabledTools"] = sorted(set(scfg.get("disabledTools", [])) | set(masked_tools[server]))
        elif scfg.get("disabledTools"):
            scfg.pop("disabledTools", None)  # re-audit / unmask
    dest = store.repo / ".agents/mcp_config.json"; dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(json.dumps(base, indent=1))
    for u in store.state["prunable_units"]: u["masked"] = u["unit"] in plan
    store.log("prune", masked=plan, reaudit=reaudit_due(store)); store.save()
    return str(dest)
def record_tool_use(store, tools_used, catalog_tools=None):
    idx = store.state["tasks_completed"]
    census(store, catalog_tools)
    for u in store.state["prunable_units"]:
        names = {u["unit"], u["unit"].split(":")[-1]}
        if names & set(tools_used or []):
            u["ever_called"] = True; u["unused_streak"] = 0; u["last_used_task"] = idx; u["masked"] = False
        else:
            u["unused_streak"] = u.get("unused_streak", 0) + 1

# ---------- guard: failure loops ----------
def error_signature(text):
    s = re.sub(r"\d+", "#", redact(str(text or "")))
    s = re.sub(r"/[\w./-]+", "<path>", s)
    return s.strip()[:160]
class Guard:
    """Rule-v1 guard. Redirect once (fresh invocation in headless), abort only on
    recurrence or kappa*budget strict stall. Judge hook is optional and rare."""
    def __init__(self, cfg, budget):
        self.cfg, self.budget = cfg, budget
        self.sigs, self.errors, self.turns, self.edits = Counter(), 0, 0, 0
        self.redirected, self.last_judge_turn = False, -999
    def observe(self, tool=None, error=None, edited=False):
        if error: self.sigs[error_signature(error)] += 1; self.errors += 1
        if edited: self.edits += 1
    def trigger(self):
        repeated = [s for s, n in self.sigs.items() if n >= self.cfg["guard_repeat_signature"]]
        if repeated: return "repeat_signature", repeated[0]
        if self.errors >= self.cfg["guard_dense_errors"] and self.turns >= self.budget:
            return "dense_errors_over_budget", None
        if self.turns >= self.budget and self.errors: return "over_budget", None
        return None, None
    def strict_stall(self):
        return self.turns >= self.cfg["kappa"] * self.budget and self.edits == 0 and self.errors > 0
    def decide(self, judge=None):
        self.turns += 1
        if not feature_enabled(self.cfg, "failure_loop_guard"): return {"decision": "continue"}
        if self.strict_stall(): return {"decision": "abort", "trigger": "strict_stall_kappa_budget"}
        trig, sig = self.trigger()
        if not trig: return {"decision": "continue"}
        verdict = "stuck"
        if judge and self.turns - self.last_judge_turn >= self.cfg["judge_cooldown_turns"]:
            self.last_judge_turn = self.turns
            verdict = judge({"trigger": trig, "signature": sig, "turns": self.turns,
                             "budget": self.budget, "errors": self.errors, "edits": self.edits})
        if verdict != "stuck": return {"decision": "continue", "trigger": trig, "judge": verdict}
        if not self.redirected and feature_enabled(self.cfg, "guard_redirects"):
            self.redirected = True; self.sigs.clear(); self.errors = 0
            return {"decision": "redirect", "trigger": trig, "signature": sig}
        return {"decision": "abort", "trigger": trig, "signature": sig}

# ---------- agy invocation (runner, proposer, judge) ----------
def agy_bin():
    found = shutil.which("agy") or shutil.which("agy.exe")
    if found: return found
    for cand in (Path.home() / ".local/bin/agy", Path.home() / ".local/bin/agy.exe"):
        if cand.exists(): return str(cand)
    return "agy"
def run_agy(prompt, repo, model=None, effort=None, mode=None, timeout_s=600, extra=None, env_guard=False):
    """Fresh stateless print-mode session. Never -c/--conversation: context reset."""
    cmd = [agy_bin(), "-p", prompt, "--output-format", "stream-json", "--no-server",
           "--print-timeout", f"{timeout_s}s"]
    if model: cmd += ["--model", model]
    if effort: cmd += ["--effort", effort]
    if mode: cmd += ["--mode", mode]
    cmd += extra or []
    env = dict(os.environ); env["TE_AUX"] = "1" if env_guard else env.get("TE_AUX", "")
    tmpdir = tempfile.mkdtemp(prefix="te-aux-") if env_guard else None
    cwd = tmpdir or str(repo)
    t0 = time.time()
    try:
        p = subprocess.run(cmd, cwd=cwd, env=env, capture_output=True, text=True, timeout=timeout_s + 30)
        out, code = p.stdout, p.returncode
    except subprocess.TimeoutExpired as e:
        out, code = (e.stdout or b"").decode() if isinstance(e.stdout, bytes) else (e.stdout or ""), 124
    if tmpdir: shutil.rmtree(tmpdir, ignore_errors=True)
    return parse_stream(out), code, round(time.time() - t0, 1)
def parse_stream(text):
    """Tolerant stream-json / json parser: usage, turns, tools, errors, catalog."""
    r = {"usage": {}, "turns": 0, "tools_used": Counter(), "errors": [], "catalog_tools": [],
         "conversation_id": None, "response": "", "events": 0, "permission_denied": False}
    def absorb(obj):
        if not isinstance(obj, dict): return
        r["events"] += 1
        u = obj.get("usage") or (obj.get("result") or {}).get("usage") if isinstance(obj.get("result"), dict) else obj.get("usage")
        if isinstance(u, dict):
            for k, v in u.items():
                if isinstance(v, (int, float)): r["usage"][k] = max(r["usage"].get(k, 0), v)
        r["conversation_id"] = obj.get("conversation_id") or obj.get("conversationId") or r["conversation_id"]
        if isinstance(obj.get("num_turns"), int): r["turns"] = max(r["turns"], obj["num_turns"])
        init = obj.get("init") if isinstance(obj.get("init"), dict) else {}
        tools = init.get("tools") or obj.get("tools")
        if isinstance(tools, list) and tools and isinstance(tools[0], (str, dict)):
            r["catalog_tools"] = [t if isinstance(t, str) else t.get("name", "") for t in tools]
        for key in ("tool", "tool_name", "name"):
            if obj.get("type") in ("tool_call", "step_update", "tool_use") and obj.get(key):
                r["tools_used"][str(obj[key])] += 1; break
        err = obj.get("error") or obj.get("errorMessage")
        if err: r["errors"].append(str(err)[:500])
        if "permission" in str(err).lower() and "denied" in str(err).lower(): r["permission_denied"] = True
        resp = obj.get("response") or obj.get("result") if isinstance(obj.get("result"), str) else obj.get("response")
        if isinstance(resp, str) and resp: r["response"] = resp
        for v in obj.values():
            if isinstance(v, dict): absorb(v)
    for line in str(text).splitlines():
        line = line.strip()
        if not line: continue
        try: absorb(json.loads(line))
        except json.JSONDecodeError:
            if line: r["response"] = (r["response"] + "\n" + line).strip()
    if not r["turns"]: r["turns"] = max(1, sum(r["tools_used"].values()))
    r["tools_used"] = dict(r["tools_used"])
    return r
def weighted_cost(usage, cfg):
    c = sum(usage.get(k, 0) * w for k, w in cfg["cost_weights"].items())
    if not c and usage.get("total_tokens"): c = usage["total_tokens"]
    return round(c, 1)

def aux_call(store, prompt, purpose, task_id):
    """Proposer/judge cheap-model call, isolated cwd, overhead charged to task."""
    if os.environ.get("TE_AUX") == "1": return None, {}
    r, code, wall = run_agy(prompt, store.repo, model=store.cfg.get("aux_model"),
                            effort=store.cfg.get("aux_effort", "low"), mode="plan",
                            timeout_s=180, env_guard=True)
    store.log("aux_call", task_id=task_id, purpose=purpose, usage=r["usage"],
              cost=weighted_cost(r["usage"], store.cfg), wall_s=wall, exit_code=code)
    return r["response"], r["usage"]

def judge_fn(store, task_id, use_llm=False):
    def judge(ctx):
        if not use_llm: return "stuck"  # rule-v1
        resp, _ = aux_call(store, "Coding agent trace summary: " + json.dumps(ctx) +
                           "\nReply exactly STUCK or PROGRESSING. Repetition is common in successes; "
                           "uncertain means PROGRESSING.", "judge", task_id)
        return "stuck" if resp and resp.strip().upper().startswith("STUCK") else "progressing"
    return judge

# ---------- proposer + human review ----------
def propose(store, task_id, use_llm=False):
    if not feature_enabled(store, "micro_skills"): return []
    digests = sorted((store.dir / "digests").glob("*.txt"))[-store.cfg["proposer_digest_tasks"]:]
    text = "\n".join(redact(p.read_text(errors="ignore"))[:4000] for p in digests)
    candidates = []
    if use_llm and text:
        resp, _ = aux_call(store,
            "From these coding-task digests, propose at most %d repo-specific micro-skills. "
            "JSON list only: [{\"text\":\"one line instruction\",\"scope\":\"regex\",\"confirm\":\"regex matching a SUCCESS marker, never mere attempt\",\"contradict\":\"regex\",\"need\":\"regex\",\"high_stakes\":false}]. "
            "Each needs evidence in 2+ digests. No URLs, no secrets.\n" % store.cfg["proposer_max_candidates"] + text,
            "proposer", task_id)
        m = re.search(r"\[.*\]", resp or "", re.S)
        if m:
            try: candidates = json.loads(m.group(0))
            except json.JSONDecodeError: candidates = []
    else:  # offline heuristic proposer: repeated successful command templates
        cmds = Counter(re.findall(r"(?m)^CMD:\s*(.+)$", text))
        for cmd, n in cmds.most_common(store.cfg["proposer_max_candidates"]):
            if n >= 2:
                base = cmd.split()[0]
                candidates.append({"text": f"Use `{cmd[:120]}` in this repo; it succeeded repeatedly.",
                                   "scope": re.escape(base), "confirm": re.escape(cmd[:60]) + r".*(passed|ok|success)",
                                   "contradict": r"(error|failed|not found)", "need": re.escape(base),
                                   "high_stakes": False})
    added = []
    for c in candidates[:store.cfg["proposer_max_candidates"]]:
        if not c.get("text") or len(c["text"]) > 240: continue
        sid = "ms-" + hashlib.sha256(c["text"].encode()).hexdigest()[:8]
        if any(s["id"] == sid for s in store.state["skills"]): continue  # never reactivate same id
        store.state["skills"].append({"id": sid, "text": redact(c["text"]), "status": "pending_review",
            "high_stakes": bool(c.get("high_stakes")), "evidence": [], "confirm_file_sets": [],
            "exercised": 0, "needed": 0, "confirms": 0, "contradicts": 0,
            "detectors": {k: c.get(k, "") for k in ("scope", "confirm", "contradict", "need")}})
        added.append(sid); store.log("propose", task_id=task_id, skill=sid, status="pending_review")
    store.save(); return added

# ---------- semantic state (SSSM) ----------
STATE_TEMPLATE = "# Semantic state\nGoal: {goal}\nDone: -\nNext action: -\nBlockers: -\nKey facts: -\nFiles touched: -\n"
def state_path(repo): return Path(repo) / ".sssm/state.md"
def ensure_state(repo, goal=""):
    p = state_path(repo); p.parent.mkdir(parents=True, exist_ok=True)
    if not p.exists(): p.write_text(STATE_TEMPLATE.format(goal=goal or "(fill)"))
    elif goal:
        text = p.read_text()
        text = re.sub(r"(?m)^Goal:.*$", "Goal: " + " ".join(goal.split())[:200], text, count=1) \
            if re.search(r"(?m)^Goal:", text) else STATE_TEMPLATE.format(goal=goal[:200])
        p.write_text(text)
    return p
def compact_state(repo, cap_tokens=800, cfg=None):
    p = ensure_state(repo); text = p.read_text()
    if not feature_enabled(cfg, "compaction"): return text, False
    if est_tokens(text) <= cap_tokens: return text, False
    keep, seen = [], set()
    for line in text.splitlines():
        k = line.split(":")[0].strip().lower()
        if k in ("goal", "next action", "blockers") or line.startswith("#"):
            keep.append(line[:300])
        elif k in ("done", "key facts", "files touched") and k not in seen:
            keep.append(line[:300]); seen.add(k)
    out = "\n".join(keep) + "\n"
    while est_tokens(out) > cap_tokens and len(out) > 200: out = out[:int(len(out) * 0.9)]
    p.write_text(out); return out, True

# ---------- hooks ----------
def hook_main(store, payload):
    """Deterministic, fast, no model call. Heartbeat every event (hooks fail open)."""
    event = payload.get("hookEventName") or payload.get("event") or "unknown"
    conv = payload.get("conversationId") or payload.get("conversation_id") or "unknown"
    scratch = store.dir / "scratch" / (re.sub(r"[^\w-]", "_", str(conv)) + ".json")
    counters = {"invocations": 0, "tools": 0, "errors": 0, "sigs": {}, "redirected": False, "edits": 0}
    if scratch.exists():
        try: counters.update(json.loads(scratch.read_text()))
        except json.JSONDecodeError: pass
    store.log("heartbeat", hook_event=event, conversation_id=conv)
    out = {}
    tool = payload.get("toolName") or payload.get("tool") or ""
    if event == "PostToolUse":
        counters["tools"] += 1
        err = payload.get("error")
        if err:
            counters["errors"] += 1
            sig = error_signature(err); counters["sigs"][sig] = counters["sigs"].get(sig, 0) + 1
        args = json.dumps(payload.get("args") or payload.get("toolInput") or {})
        if re.search(r"(edit|write|create|patch)", str(tool), re.I): counters["edits"] += 1
        store.log("tool_call", conversation_id=conv, tool=tool, args_hash=sha(args),
                  error=bool(err), failure_signature=error_signature(err) if err else None)
    elif event == "PreToolUse":
        if feature_enabled(store, "failure_loop_guard"):
            sig_counts = counters.get("sigs", {})
            if any(n >= store.cfg["guard_repeat_signature"] + 2 for n in sig_counts.values()):
                if counters.get("redirected"):
                    out = {"decision": "deny", "reason": "TokenEconomizer: repeated failing loop after redirect; change approach."}
                elif not feature_enabled(store, "guard_redirects"):
                    out = {"decision": "deny", "reason": "TokenEconomizer: repeated failing loop (redirects disabled); stopping."}
    elif event == "PreInvocation":
        counters["invocations"] += 1
        if feature_enabled(store, "failure_loop_guard"):
            budget = turn_budget(store)
            repeated = [s for s, n in counters["sigs"].items() if n >= store.cfg["guard_repeat_signature"]]
            strict = counters["invocations"] >= store.cfg["kappa"] * budget and counters["edits"] == 0 and counters["errors"] > 0
            if strict:
                out = {"terminationBehavior": "terminate",
                       "errorMessage": "TokenEconomizer strict stall: kappa*budget, no edits, repeated errors."}
                store.log("guard", conversation_id=conv, decision="abort", trigger="strict_stall")
            elif repeated and not feature_enabled(store, "guard_redirects"):
                out = {"terminationBehavior": "terminate",
                       "errorMessage": "TokenEconomizer: repeated failure loop (redirects disabled)."}
                store.log("guard", conversation_id=conv, decision="abort", trigger="repeat_signature_no_redirect")
            elif repeated and not counters["redirected"]:
                counters["redirected"] = True
                out = {"injectSteps": [{"systemMessage": {"text":
                       "TokenEconomizer redirect: same failure repeated. Stop that approach, "
                       "re-read .sssm/state.md, try a different route or escalate."}}]}
                store.log("guard", conversation_id=conv, decision="redirect", trigger="repeat_signature")
            elif repeated and counters["redirected"] and counters["invocations"] >= budget:
                out = {"terminationBehavior": "terminate",
                       "errorMessage": "TokenEconomizer: failure loop recurred after redirect."}
                store.log("guard", conversation_id=conv, decision="abort", trigger="recurred_after_redirect")
    elif event == "Stop":
        store.log("task_stop", conversation_id=conv, counters={k: counters[k] for k in
                  ("invocations", "tools", "errors", "edits") if k in counters})
    scratch.write_text(json.dumps(counters))
    return out

# ---------- install / prepare / run / finish ----------
def install(store, with_mcp=True):
    repo = store.repo; agents = repo / ".agents"; (agents / "rules").mkdir(parents=True, exist_ok=True)
    text, used, audit = render_manual(store)
    (agents / "rules/token-economizer.md").write_text(text)
    ensure_state(repo)
    hook_cmd = " ".join(shlex.quote(x) for x in [sys.executable, str(Path(__file__).resolve()),
                        "hook", "--repo", str(repo), "--state-dir", str(store.dir)])
    hooks_path = agents / "hooks.json"; hooks = {}
    if hooks_path.exists():
        try: hooks = json.loads(hooks_path.read_text())
        except json.JSONDecodeError: hooks = {}
    hooks["te-telemetry"] = {
        "PostToolUse": [{"matcher": "*", "hooks": [{"type": "command", "command": hook_cmd, "timeout": 5}]}],
        "Stop": [{"type": "command", "command": hook_cmd, "timeout": 5}]}
    hooks["te-guard"] = {
        "PreInvocation": [{"type": "command", "command": hook_cmd, "timeout": 10}],
        "PreToolUse": [{"matcher": "*", "hooks": [{"type": "command", "command": hook_cmd, "timeout": 5}]}]}
    hooks_path.write_text(json.dumps(hooks, indent=1))
    for name, desc, body in [
        ("te-semantic-state", "Short-context compaction / SSSM handoff for long tasks.",
         "Maintain .sssm/state.md bounded (~800 tokens): Goal/Done/Next/Blockers/Key facts/Files. "
         "Compact at ~24k context tokens or ~15 tool calls: rewrite state, fresh session with task+state only."),
        ("te-token-economizer", "Experience-driven cost control at task start/end and when stuck.",
         "Manual in .agents/rules/token-economizer.md is learned; follow it. Same error 3x: change approach.")]:
        d = agents / "skills" / name; d.mkdir(parents=True, exist_ok=True)
        (d / "SKILL.md").write_text(f"---\nname: {name}\ndescription: {desc}\n---\n{body}\n")
    census(store); plan, reaudit = prune_plan(store)
    ws_mcp = repo / ".agents/mcp_config.json"
    should_unmask = (not feature_enabled(store, "tool_pruning")) and ws_mcp.exists()
    mcp_path = render_pruned_mcp(store, plan) if with_mcp and (plan or reaudit or should_unmask) else None
    exclude = repo / ".git/info/exclude"
    if exclude.parent.exists():
        cur = exclude.read_text() if exclude.exists() else ""
        for pat in (".agents/rules/token-economizer.md", ".agents/hooks.json", ".agents/mcp_config.json", ".sssm/"):
            if pat not in cur: cur += pat + "\n"
        exclude.write_text(cur)
    store.save(); store.log("install", manual_skills=used, audit=audit, prune_plan=plan, reaudit=reaudit)
    return {"manual": str(agents / "rules/token-economizer.md"), "hooks": str(hooks_path),
            "state": str(state_path(repo)), "state_dir": str(store.dir), "manual_skills": used,
            "audit": audit, "prune_plan": plan, "reaudit": reaudit, "mcp_config": mcp_path,
            "budget_turns": turn_budget(store)}

def prepare(store):
    info = install(store)
    return {**info, "task_index": store.state["tasks_completed"] + 1}

def finish_task(store, task_id, success, turns, usage, tools_used, catalog, digest, edited_files,
                redirects=0, aborts=0, wall_s=0, exit_code=0, arm="te", check_cmd=None):
    idx = store.state["tasks_completed"] + 1
    (store.dir / "digests" / f"{task_id}.txt").write_text(redact(digest)[:20000])
    record_tool_use(store, tools_used, catalog)
    learn(store, task_id, digest, edited_files)
    store.state["tasks_completed"] = idx
    if success: store.state["turns_successful"].append(turns)
    aux_cost = sum(r.get("cost", 0) for r in store.telemetry()
                   if r.get("event") == "aux_call" and r.get("task_id") == task_id)
    rec = {"task_id": task_id, "index": idx, "ts": now(), "arm": arm, "success": bool(success), "turns": turns,
           "usage": usage, "cost": weighted_cost(usage, store.cfg), "aux_cost": aux_cost,
           "total_cost": round(weighted_cost(usage, store.cfg) + aux_cost, 1),
           "tools_used": tools_used, "redirects": redirects, "aborts": aborts,
           "wall_s": wall_s, "exit_code": exit_code, "check_cmd": check_cmd}
    store.state["tasks"].append(rec); store.save()
    store.log("task_end", **rec)
    proposed = []
    if idx >= store.cfg["propose_first_after"] and idx % store.cfg["propose_every"] == 0:
        proposed = propose(store, task_id, use_llm=feature_enabled(store, "aux_llm"))
        rec["aux_cost"] = sum(r.get("cost", 0) for r in store.telemetry()
                              if r.get("event") == "aux_call" and r.get("task_id") == task_id)
        rec["total_cost"] = round(rec["cost"] + rec["aux_cost"], 1)
        store.state["tasks"][-1] = rec; store.save()
    install(store)  # write next-task manual/hooks/prune
    return {**rec, "proposed_pending_review": proposed}

def run_task(store, task, task_id, model=None, effort=None, mode="accept-edits",
             regime="eocc", check_cmd=None, max_iterations=None, use_judge_llm=False, arm="te"):
    """SAC: one action batch per fresh context. EoCC: fresh session per epoch,
    compact state at threshold. Guard redirect = terminate + fresh invocation."""
    info = prepare(store) if arm == "te" else {"budget_turns": turn_budget(store)}
    budget = info["budget_turns"]; guard = Guard(store.cfg, budget)
    judge = judge_fn(store, task_id, use_judge_llm)
    ensure_state(store.repo, goal=task[:200])
    store.log("task_start", task_id=task_id, arm=arm, regime=regime, budget_turns=budget,
              manual_skills=info.get("manual_skills", []), reaudit=info.get("reaudit", False))
    total_usage, tools, errors_all, catalog = Counter(), Counter(), [], []
    redirects = aborts = turns = 0; wall = 0.0; code = 0; response = ""
    iters = max_iterations or (store.cfg["sac_max_iterations"] if regime == "sac" else 6)
    if not feature_enabled(store, "epoch_resets"): iters = 1
    epoch_tokens = 0
    for epoch in range(iters):
        state_text, _ = compact_state(store.repo, store.cfg["state_token_cap"], cfg=store.cfg)
        if regime == "sac":
            prompt = (f"Task: {task}\nSemantic state:\n{state_text}\nDo ONE bounded action batch only. "
                      "Update .sssm/state.md. End with exactly DONE if task complete, else NEXT: <next action>.")
        else:
            prompt = (f"Task: {task}\nSemantic state:\n{state_text}\nWork until done or blocked. "
                      "Update .sssm/state.md. End with exactly DONE if complete, else NEXT: <next action>.")
        if redirects: prompt += "\nRedirect: previous approach looped on failures. Use a different route."
        r, code, w = run_agy(prompt, store.repo, model=model, effort=effort, mode=mode)
        wall += w; response = r["response"]; catalog = r["catalog_tools"] or catalog
        for k, v in r["usage"].items(): total_usage[k] += v
        epoch_tokens += r["usage"].get("total_tokens", sum(r["usage"].values()))
        tools.update(r["tools_used"]); turns += r["turns"]
        for e in r["errors"]: guard.observe(error=e); errors_all.append(e)
        guard.turns = max(0, turns - 1)
        try:
            edited_now = subprocess.run(["git", "-C", str(store.repo), "status", "--porcelain"],
                                        capture_output=True, text=True, timeout=30).stdout.strip()
        except Exception: edited_now = ""
        if edited_now: guard.observe(edited=True)
        decision = guard.decide(judge) if arm == "te" else {"decision": "continue"}
        store.log("epoch", task_id=task_id, epoch=epoch, turns=r["turns"], usage=r["usage"],
                  decision=decision, permission_denied=r["permission_denied"])
        if decision["decision"] == "redirect":
            redirects += 1; epoch_tokens = 0; continue
        if decision["decision"] == "abort":
            aborts += 1; break
        if re.search(r"(?m)^DONE\s*$", response):
            break
        if regime == "eocc" and not re.search(r"(?m)^NEXT:", response):
            break
        if epoch_tokens >= store.cfg["eocc_threshold_tokens"]: epoch_tokens = 0  # EoCC reset next epoch
    success, check_out = False, ""
    if check_cmd:
        p = subprocess.run(check_cmd, shell=True, cwd=store.repo, capture_output=True, text=True, timeout=900)
        success, check_out = p.returncode == 0, (p.stdout + p.stderr)[-4000:]
    else:
        success = bool(re.search(r"(?m)^DONE\s*$", response)) and not aborts
    edited = []
    try:
        edited = subprocess.run(["git", "-C", str(store.repo), "diff", "--name-only"],
                                capture_output=True, text=True, timeout=30).stdout.split()
    except Exception: pass
    digest = "\n".join([f"TOOL: {t}" for t in tools] + ([f"CMD: {check_cmd}"] if check_cmd else []) + errors_all + [check_out, response[-2000:]])
    rec = finish_task(store, task_id, success, turns, dict(total_usage), dict(tools), catalog,
                      digest, edited, redirects, aborts, round(wall, 1), code, arm, check_cmd)
    return {**rec, "response_tail": response[-500:]}

# ---------- eval A/B ----------
def eval_report(store):
    arms = {}
    for t in store.state["tasks"]:
        a = arms.setdefault(t.get("arm", "te"), {"tasks": 0, "success": 0, "cost": 0.0, "turns": 0})
        a["tasks"] += 1; a["success"] += bool(t["success"]); a["cost"] += t.get("total_cost", 0); a["turns"] += t["turns"]
    out = {"arms": arms, "note": "Controller overhead charged in total_cost. <20 tasks/arm = smoke, no % claim."}
    if "default" in arms and "te" in arms and arms["default"]["cost"]:
        out["cost_change_pct"] = round(100 * ((arms["te"]["cost"]/max(1,arms["te"]["tasks"])) / (arms["default"]["cost"]/max(1,arms["default"]["tasks"])) - 1), 1)
        out["success_delta_pp"] = round(100 * (arms["te"]["success"] / max(1, arms["te"]["tasks"])
                                               - arms["default"]["success"] / max(1, arms["default"]["tasks"])), 1)
    # cumulative by position, paper Fig 5b style
    out["cumulative"] = [{"index": t["index"], "arm": t.get("arm"), "cum_cost": round(sum(
        x.get("total_cost", 0) for x in store.state["tasks"] if x.get("arm") == t.get("arm") and x["index"] <= t["index"]), 1)}
        for t in store.state["tasks"]]
    return out

SMOKE_CHECKLIST = [
    "1 stream-json run: usage fields + overlap semantics (input vs cache_read, output vs thinking), init.tools catalog size, conversation_id, subagent roll-up",
    "Rules frontmatter trigger:always_on actually inlines; missing trigger discard; demotion under 20k-token budget",
    "Custom agent tools: narrowing with/without excludeDefaultComponents (built-in pruning candidate)",
    "MCP per-tool disabledTools/eager + lazy loading + workspace .agents/mcp_config.json honoured",
    "Hook run: heartbeats present, PostToolUse error field, PreInvocation injectSteps persistence, transcript flush timing",
    "Headless permission auto-deny signal visible (empty output trap); allow-rule or mode pinned",
    "Fresh -p session = context reset (no -c); redirect epoch discards failed history",
    "Manual byte cap + total rules audit; state.md stays <=800 tokens after compaction",
    "Guard: repeat signature redirects once, recurrence aborts, strict stall at 2.5x budget",
    "Eval arms pinned model/effort/mode, --no-server, check command success, overhead charged",
]
def smoke(store, live=False):
    checks = []
    def add(name, ok, detail=""): checks.append({"check": name, "ok": bool(ok), "detail": detail})
    add("agy on PATH", bool(shutil.which("agy") or Path(agy_bin()).exists()), agy_bin())
    if Path(agy_bin()).exists():
        v = subprocess.run([agy_bin(), "--version"], capture_output=True, text=True, timeout=30)
        add("agy version", v.returncode == 0, (v.stdout + v.stderr).strip()[:80])
        h = subprocess.run([agy_bin(), "--help"], capture_output=True, text=True, timeout=30)
        for flag in ("--output-format", "--effort", "--mode", "--no-server", "--print-timeout"):
            add(f"flag {flag}", flag in (h.stdout + h.stderr))
    info = install(store)
    add("manual rendered under cap", info["audit"]["manual_bytes"] <= store.cfg["manual_byte_cap"], str(info["audit"]))
    add("hooks.json valid", bool(json.loads(Path(info["hooks"]).read_text())))
    out = hook_main(store, {"hookEventName": "PostToolUse", "conversationId": "smoke", "toolName": "run_command", "error": "boom 123"})
    add("hook heartbeat + telemetry", any(r.get("event") == "heartbeat" for r in store.telemetry()))
    found = census(store); add("mcp census ran", True, f"{len(found)} units")
    if live:
        r, code, wall = run_agy("Reply exactly OK. Do not use tools.", store.repo, effort="low", mode="plan", timeout_s=120)
        add("live stream-json usage", bool(r["usage"]) or "OK" in r["response"], json.dumps(r["usage"]))
        add("live catalog init.tools", bool(r["catalog_tools"]), f"{len(r['catalog_tools'])} tools")
    return {"checks": checks, "checklist": SMOKE_CHECKLIST,
            "passed": sum(c["ok"] for c in checks), "total": len(checks)}

def uninstall(store, purge_state=False):
    repo = store.repo; removed = []
    for rel in (".agents/rules/token-economizer.md", ".agents/skills/te-semantic-state/SKILL.md",
                ".agents/skills/te-token-economizer/SKILL.md"):
        f = repo / rel
        if f.exists(): f.unlink(); removed.append(rel)
    hooks_path = repo / ".agents/hooks.json"
    if hooks_path.exists():
        try:
            hooks = json.loads(hooks_path.read_text())
            for k in ("te-telemetry", "te-guard"): hooks.pop(k, None)
            if hooks: hooks_path.write_text(json.dumps(hooks, indent=1))
            else: hooks_path.unlink(); removed.append(".agents/hooks.json")
        except json.JSONDecodeError: pass
    # .agents/mcp_config.json and .sssm/state.md are user-visible data: keep, report only
    if purge_state and store.dir.exists():
        shutil.rmtree(store.dir); removed.append(str(store.dir))
    return {"removed": removed, "kept": [".agents/mcp_config.json (review manually)",
            ".sssm/state.md (your semantic state)", str(store.dir) + " (learned state, unless --purge-state)"]}

# ---------- Lowgrav token coin ----------
COIN_OFF_VALUES = {"0", "off", "false", "no"}
# 14x14 chunky round pixel gold coin, smaller uppercase T centered, gold breathing room.
COIN_GRID = (
    "....GGGGGG....",
    "..GGGGGGGGGG..",
    ".GGGGGGGGGGGG.",
    ".GGGGGGGGGGGG.",
    "GGGGTTTTTTGGGG",
    "GGGGTTTTTTGGGG",
    "GGGGGGTTGGGGGG",
    "GGGGGGTTGGGGGG",
    "GGGGGGTTGGGGGG",
    "GGGGGGTTGGGGGG",
    ".GGGGGGGGGGGG.",
    ".GGGGGGGGGGGG.",
    "..GGGGGGGGGG..",
    "....GGGGGG....",
)

def coin_enabled(store, no_coin=False):
    """Return True if Lowgrav token coin display is enabled.
    Disabled by CLI --no-coin, env TE_COIN=0/off/false/no, or config coin=false."""
    if no_coin: return False
    return feature_enabled(store, "coin")

def _task_tokens(task):
    usage = task.get("usage") or {}
    if isinstance(usage, dict):
        if usage.get("total_tokens"): return int(round(usage["total_tokens"]))
        total = sum(v for k, v in usage.items()
                    if k in ("input_tokens", "cache_read_tokens", "output_tokens", "thinking_tokens")
                    and isinstance(v, (int, float)))
        if total: return int(round(total))
    if task.get("actual_tokens") is not None: return int(round(task["actual_tokens"]))
    if task.get("tokens") is not None: return int(round(task["tokens"]))
    return int(round(task.get("total_cost", 0) or 0))

def _task_date(task, tele_ts):
    raw = task.get("ts") or task.get("date") or tele_ts.get(task.get("task_id"), "")
    s = str(raw)[:10]
    return s if len(s) == 10 and s[4] == "-" and s[7] == "-" else ""

def coin_savings(store):
    """Honest, deterministic token savings estimate from recorded store.state tasks/telemetry.

    Rules:
    - Session scope: today's tasks if any task has a recorded date, else the last recorded task.
    - Total scope: all recorded tasks.
    - Method 1 (per-task baseline): if tasks record baseline_tokens/baseline_cost, sum max(0, baseline - actual).
    - Method 2 (A/B arms): if both 'default' and 'te' arms exist, compare default-arm mean tokens vs each 'te' task:
      sum max(0, mean_baseline - actual).
    - Method 3 (conservative mechanism estimate): when no baseline is present, sum conservative floors from
      recorded guard redirects/aborts (500 tok/event), masked MCP tools (120 tok/tool/turn), and EoCC/SAC
      multi-epoch resets (1000 tok/reset). Otherwise 0 with an explicit basis note.
    Never reports exact dollars; always labeled as an estimate.
    """
    tasks = list(store.state.get("tasks", []))
    if not tasks:
        return {"session_est": 0, "total_est": 0, "basis": "no tasks recorded yet (0)"}
    telemetry = store.telemetry()
    tele_ts = {}
    epoch_counts = Counter()
    for row in telemetry:
        tid = row.get("task_id")
        if row.get("event") == "task_end" and tid and row.get("ts"):
            tele_ts[tid] = row["ts"]
        elif row.get("event") == "epoch" and tid:
            epoch_counts[tid] += 1
    today = time.strftime("%Y-%m-%d")
    dates = [_task_date(t, tele_ts) for t in tasks]
    has_dates = any(dates)
    if has_dates:
        session_indices = {i for i, d in enumerate(dates) if d == today}
    else:
        session_indices = {len(tasks) - 1}

    # Method 1: explicit per-task baseline vs actual
    if any(t.get("baseline_tokens") is not None or t.get("baseline_cost") is not None for t in tasks):
        def _per_task_saved(t):
            base = t.get("baseline_tokens")
            if base is None: base = t.get("baseline_cost")
            if base is None: return 0
            return max(0, int(round(float(base) - _task_tokens(t))))
        total_est = sum(_per_task_saved(t) for t in tasks)
        session_est = sum(_per_task_saved(tasks[i]) for i in session_indices)
        return {"session_est": session_est, "total_est": total_est,
                "basis": "baseline_vs_actual (recorded task baseline minus actual)"}

    # Method 2: A/B arms (default baseline vs te actual)
    default_tasks = [t for t in tasks if t.get("arm") == "default"]
    te_indices = [i for i, t in enumerate(tasks) if t.get("arm", "te") == "te"]
    if default_tasks and te_indices:
        mean_base = sum(_task_tokens(t) for t in default_tasks) / len(default_tasks)
        def _arm_saved(t): return max(0, int(round(mean_base - _task_tokens(t))))
        total_est = sum(_arm_saved(tasks[i]) for i in te_indices)
        session_est = sum(_arm_saved(tasks[i]) for i in te_indices if i in session_indices)
        return {"session_est": session_est, "total_est": total_est,
                "basis": "baseline_vs_actual (default arm mean minus te actual)"}

    # Method 3: conservative mechanism estimate from recorded state/telemetry
    masked_units = sum(1 for u in store.state.get("prunable_units", []) if u.get("masked"))
    def _mech_saved(t):
        if t.get("arm", "te") != "te": return 0
        saved = 0
        loops = int(t.get("redirects", 0) or 0) + int(t.get("aborts", 0) or 0)
        if loops > 0: saved += loops * 500
        turns = int(t.get("turns", 0) or 0)
        pruned = int(t.get("pruned_tools", masked_units) or 0)
        if pruned > 0 and turns > 0: saved += pruned * turns * 120
        epochs = epoch_counts.get(t.get("task_id"), 0)
        if epochs > 1: saved += (epochs - 1) * 1000
        return max(0, int(saved))
    total_est = sum(_mech_saved(t) for t in tasks)
    session_est = sum(_mech_saved(tasks[i]) for i in session_indices)
    if total_est > 0:
        basis = "conservative mechanism estimate (guard/prune/compaction; no baseline recorded)"
    else:
        basis = "no baseline or recorded savings mechanisms yet (0)"
    return {"session_est": session_est, "total_est": total_est, "basis": basis}

def render_coin(session_est, total_est, color=True):
    """Render chunky round pixel gold coin with centered uppercase T and savings summary."""
    gold = "\033[38;5;220m"
    bold_gold = "\033[1;38;5;220m"
    engraved = "\033[38;5;94m"
    reset = "\033[0m"
    rows = []
    for y in range(0, len(COIN_GRID), 2):
        top_row, bot_row = COIN_GRID[y], COIN_GRID[y + 1]
        chars = []
        for top, bot in zip(top_row, bot_row):
            if color:
                if top == "G" and bot == "G": chars.append(f"{gold}\u2588{reset}")
                elif top == "T" and bot == "T": chars.append(f"{engraved}\u2588{reset}")
                elif top == "." and bot == "G": chars.append(f"{gold}\u2584{reset}")
                elif top == "G" and bot == ".": chars.append(f"{gold}\u2580{reset}")
                elif top == "G" and bot == "T": chars.append(f"{gold}\u2580{reset}")
                elif top == "T" and bot == "G": chars.append(f"{gold}\u2584{reset}")
                else: chars.append(" ")
            else:
                t_on, b_on = (top == "G"), (bot == "G")
                if t_on and b_on: chars.append("\u2588")
                elif t_on and not b_on: chars.append("\u2580")
                elif not t_on and b_on: chars.append("\u2584")
                else: chars.append(" ")
        rows.append("".join(chars))
    s_txt = f"{int(session_est):,}"
    t_txt = f"{int(total_est):,}"
    header = f"{bold_gold}LOWGRAV SAVED{reset}" if color else "LOWGRAV SAVED"
    labels = {
        2: header,
        3: f"est. {s_txt} tokens this session",
        4: f"est. {t_txt} tokens total",
    }
    out = []
    for idx, r in enumerate(rows):
        out.append(f"{r}   {labels[idx]}" if idx in labels else r)
    return "\n".join(out)

def render_coin_svg(pixel_size=16):
    """Render standalone crispEdges pixel SVG of the Lowgrav gold coin with centered uppercase T."""
    h = len(COIN_GRID)
    w = len(COIN_GRID[0])
    pw, ph = w * pixel_size, h * pixel_size
    colors = {"G": "#F4C430", "T": "#8A5A00"}
    rects = []
    for y, row in enumerate(COIN_GRID):
        x = 0
        while x < w:
            ch = row[x]
            if ch not in colors:
                x += 1
                continue
            x2 = x + 1
            while x2 < w and row[x2] == ch:
                x2 += 1
            rects.append(
                f'  <rect x="{x * pixel_size}" y="{y * pixel_size}" '
                f'width="{(x2 - x) * pixel_size}" height="{pixel_size}" fill="{colors[ch]}"/>'
            )
            x = x2
    lines = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {pw} {ph}" '
        f'width="{pw}" height="{ph}" shape-rendering="crispEdges" role="img" aria-label="Lowgrav token coin">',
        *rects,
        "</svg>",
    ]
    return "\n".join(lines) + "\n"

def _use_color(stream):
    return bool(getattr(stream, "isatty", lambda: False)()) and not os.environ.get("NO_COLOR")

def maybe_show_coin(store, no_coin=False):
    """Print Lowgrav token coin to stderr after run/finish when enabled and stdout is a tty."""
    if not coin_enabled(store, no_coin=no_coin): return
    if not getattr(sys.stdout, "isatty", lambda: False)(): return
    s = coin_savings(store)
    print(render_coin(s["session_est"], s["total_est"], color=_use_color(sys.stderr)), file=sys.stderr)

# ---------- Lowgrav update notifications ----------
UPDATE_REPO_URL = "https://github.com/richardwoods089/lowgrav"
UPDATE_RELEASES_API_URL = "https://api.github.com/repos/richardwoods089/lowgrav/releases/latest"
UPDATE_RAW_TE_URL = "https://raw.githubusercontent.com/richardwoods089/lowgrav/main/te.py"
UPDATE_CHECK_INTERVAL_S = 86400
UPDATE_TIMEOUT_S = 2.5

def parse_version(v):
    """Parse a SemVer-ish version string into a comparable tuple, or None if invalid.
    Strips leading v/V, ignores +build metadata, treats missing numeric parts as 0,
    and orders prereleases below final releases."""
    if not isinstance(v, str):
        return None
    s = v.strip()
    if not s:
        return None
    if s[0] in ("v", "V"):
        s = s[1:]
    if not s:
        return None
    s = s.split("+", 1)[0]
    if not s:
        return None
    core, sep, pre = s.partition("-")
    if sep and not pre:
        return None
    core_parts = core.split(".")
    if not core_parts or any(not re.fullmatch(r"[0-9]+", p) for p in core_parts):
        return None
    nums = [int(p) for p in core_parts]
    while len(nums) < 3:
        nums.append(0)
    while len(nums) > 3 and nums[-1] == 0:
        nums.pop()
    if not sep:
        return (tuple(nums), 1, ())
    pre_parts = pre.split(".")
    pre_tokens = []
    for ident in pre_parts:
        if not ident or not re.fullmatch(r"[0-9A-Za-z-]+", ident):
            return None
        if re.fullmatch(r"[0-9]+", ident):
            pre_tokens.append((0, int(ident)))
        else:
            pre_tokens.append((1, ident))
    return (tuple(nums), 0, tuple(pre_tokens))

def compare_versions(a, b):
    """Compare two version strings: -1 if a < b, 0 if equal or invalid, 1 if a > b."""
    pa, pb = parse_version(a), parse_version(b)
    if pa is None or pb is None:
        return 0
    if pa < pb:
        return -1
    if pa > pb:
        return 1
    return 0

def _http_get_text(url, timeout=UPDATE_TIMEOUT_S):
    """Plain unauthenticated GET with generic Lowgrav/<version> User-Agent."""
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": f"Lowgrav/{VERSION}",
            "Accept": "application/vnd.github+json",
        },
        method="GET",
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read().decode("utf-8", errors="replace")

def fetch_latest_update():
    """Fetch latest Lowgrav version from GitHub Releases API, falling back to raw te.py."""
    release_err = None
    try:
        data = json.loads(_http_get_text(UPDATE_RELEASES_API_URL))
        if not isinstance(data, dict):
            raise ValueError("release payload is not a JSON object")
        tag = data.get("tag_name")
        if not isinstance(tag, str):
            raise ValueError("release payload missing tag_name")
        ver = tag.strip()
        if ver.startswith(("v", "V")):
            ver = ver[1:]
        if parse_version(ver) is None:
            raise ValueError(f"invalid release tag_name: {tag!r}")
        html_url = data.get("html_url")
        url = (html_url.strip() if isinstance(html_url, str) and html_url.strip().startswith("https://")
               else UPDATE_REPO_URL)
        return {"latest_version": ver, "latest_sha": None, "source": "release", "url": url}
    except Exception as e:
        release_err = e

    try:
        src = _http_get_text(UPDATE_RAW_TE_URL)
        m = re.search(r'^VERSION\s*=\s*(["\'])([^"\']+)\1', src, re.MULTILINE)
        if not m:
            raise ValueError("VERSION assignment not found in raw te.py")
        ver = m.group(2).strip()
        if ver.startswith(("v", "V")):
            ver = ver[1:]
        if parse_version(ver) is None:
            raise ValueError(f"invalid VERSION in raw te.py: {m.group(2)!r}")
        return {"latest_version": ver, "latest_sha": None, "source": "raw", "url": UPDATE_REPO_URL}
    except Exception as raw_err:
        raise RuntimeError(f"release check failed ({release_err}); raw fallback failed ({raw_err})") from raw_err

def update_cache_path(store):
    return store.dir / "update-check.json"

def load_update_cache(store):
    path = update_cache_path(store)
    try:
        if not path.exists():
            return {}
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError, ValueError):
        return {}

def save_update_cache(store, cache):
    path = update_cache_path(store)
    tmp = path.with_suffix(".tmp")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp.write_text(json.dumps(cache, indent=1), encoding="utf-8")
        tmp.replace(path)
    except OSError:
        try:
            if tmp.exists():
                tmp.unlink()
        except OSError:
            pass

def check_for_update(store, force=False, manual=False, now_ts=None, fetcher=None):
    """Check for a newer Lowgrav version using a 24-hour cache in store.dir/update-check.json.
    Never raises; on failure writes last_check for 24-hour backoff and returns error."""
    now_val = float(time.time() if now_ts is None else now_ts)
    enabled = feature_enabled(store, "update_notifications")
    current = VERSION
    cache = load_update_cache(store)

    def _is_newer(ver):
        return bool(ver and parse_version(ver) is not None and compare_versions(ver, current) > 0)

    if not manual and not enabled:
        return {
            "current": current,
            "latest_version": cache.get("latest_version"),
            "update_available": False,
            "from_cache": False,
            "checked": False,
            "error": None,
            "notifications_enabled": False,
            "status": "disabled",
        }

    last_check = cache.get("last_check")
    cache_fresh = False
    if (
        isinstance(last_check, (int, float))
        and not isinstance(last_check, bool)
        and math.isfinite(last_check)
    ):
        age = now_val - float(last_check)
        cache_fresh = 0 <= age < UPDATE_CHECK_INTERVAL_S
    if cache_fresh and not force:
        latest = cache.get("latest_version")
        avail = _is_newer(latest)
        return {
            "current": current,
            "latest_version": latest,
            "update_available": avail,
            "from_cache": True,
            "checked": False,
            "error": None,
            "notifications_enabled": enabled,
            "status": "update_available" if avail else ("up_to_date" if latest else "unknown"),
        }

    fn = fetcher if fetcher is not None else fetch_latest_update
    try:
        info = fn()
        if not isinstance(info, dict):
            raise ValueError("update fetcher did not return a dict")
        raw_ver = info.get("latest_version")
        if not isinstance(raw_ver, str):
            raise ValueError("update fetcher missing latest_version")
        latest_ver = raw_ver.strip()
        if latest_ver.startswith(("v", "V")):
            latest_ver = latest_ver[1:]
        if parse_version(latest_ver) is None:
            raise ValueError(f"invalid latest_version: {raw_ver!r}")
        new_cache = {
            "last_check": now_val,
            "latest_version": latest_ver,
            "latest_sha": info.get("latest_sha"),
            "notified_for": cache.get("notified_for"),
        }
        if info.get("source"):
            new_cache["source"] = info["source"]
        if info.get("url"):
            new_cache["url"] = info["url"]
        save_update_cache(store, new_cache)
        avail = _is_newer(latest_ver)
        return {
            "current": current,
            "latest_version": latest_ver,
            "update_available": avail,
            "from_cache": False,
            "checked": True,
            "error": None,
            "notifications_enabled": enabled,
            "status": "update_available" if avail else "up_to_date",
        }
    except Exception as e:
        prev_latest = cache.get("latest_version")
        new_cache = {
            "last_check": now_val,
            "latest_version": prev_latest,
            "latest_sha": cache.get("latest_sha"),
            "notified_for": cache.get("notified_for"),
        }
        if cache.get("source"):
            new_cache["source"] = cache["source"]
        if cache.get("url"):
            new_cache["url"] = cache["url"]
        save_update_cache(store, new_cache)
        return {
            "current": current,
            "latest_version": prev_latest,
            "update_available": False,
            "from_cache": False,
            "checked": True,
            "error": str(e),
            "notifications_enabled": enabled,
            "status": "check_failed",
        }

def render_update_notice(current, latest, color=False):
    """Render compact 3-line update notice with mini pixel coin and upgrade hint."""
    if color:
        gold = "\033[38;5;220m"
        bold_gold = "\033[1;38;5;220m"
        reset = "\033[0m"
        coin_lines = [
            f"{gold}\u2584\u2588\u2588\u2588\u2588\u2588\u2584{reset}",
            f"{gold}\u2588\u2588{reset} {bold_gold}T{reset} {gold}\u2588\u2588{reset}",
            f"{gold}\u2580\u2588\u2588\u2588\u2588\u2588\u2580{reset}",
        ]
        header = f"{bold_gold}LOWGRAV UPDATE AVAILABLE{reset}"
    else:
        coin_lines = [
            "\u2584\u2588\u2588\u2588\u2588\u2588\u2584",
            "\u2588\u2588 T \u2588\u2588",
            "\u2580\u2588\u2588\u2588\u2588\u2588\u2580",
        ]
        header = "LOWGRAV UPDATE AVAILABLE"
    lines = [
        f"{coin_lines[0]}   {header}",
        f"{coin_lines[1]}   {current} -> {latest}",
        f"{coin_lines[2]}   Update: git pull, or reinstall from {UPDATE_REPO_URL}",
    ]
    return "\n".join(lines)

def maybe_show_update_notice(store, now_ts=None, fetcher=None):
    """Print one-time Lowgrav update notice to stderr after interactive run/finish.
    Silent when disabled, non-tty stdout, offline, up to date, or already notified for this version.
    Never prompts, blocks, or raises."""
    try:
        if not feature_enabled(store, "update_notifications"):
            return False
        if not getattr(sys.stdout, "isatty", lambda: False)():
            return False
        res = check_for_update(store, force=False, manual=False, now_ts=now_ts, fetcher=fetcher)
        if res.get("error") or not res.get("update_available"):
            return False
        latest = res.get("latest_version")
        if not latest:
            return False
        cache = load_update_cache(store)
        if cache.get("notified_for") == latest:
            return False
        print(render_update_notice(res["current"], latest, color=_use_color(sys.stderr)), file=sys.stderr)
        cache["notified_for"] = latest
        save_update_cache(store, cache)
        return True
    except Exception:
        return False

# ---------- Lowgrav settings UI & helpers ----------
def apply_settings(store, mapping):
    """Validate known feature keys, update store.cfg, save atomically, preserve other keys."""
    if not isinstance(mapping, dict):
        raise ValueError("settings mapping must be a dict")
    unknown = [k for k in mapping if k not in FEATURES_BY_KEY]
    if unknown:
        raise ValueError(f"unknown feature key(s): {', '.join(str(k) for k in unknown)}")
    parsed = {k: parse_bool(v) for k, v in mapping.items()}
    store.cfg.update(parsed)
    store.save_cfg_atomic()
    return dict(store.cfg)

def reset_settings(store, keys=None):
    """Reset feature keys (all features if keys is None) to DEFAULTS, preserving other keys."""
    target = FEATURE_KEYS if keys is None else list(keys)
    unknown = [k for k in target if k not in FEATURES_BY_KEY]
    if unknown:
        raise ValueError(f"unknown feature key(s): {', '.join(str(k) for k in unknown)}")
    for k in target:
        store.cfg[k] = DEFAULTS[k]
    store.save_cfg_atomic()
    return dict(store.cfg)

def render_settings_html(store, static=False, message=""):
    """Render self-contained localhost/static HTML settings page. No external resources, no secrets."""
    coin_svg = render_coin_svg(pixel_size=4).strip()
    repo_label = html.escape(store.repo.name or "repo", quote=True)
    msg_html = f'<div class="banner">{html.escape(message, quote=True)}</div>' if message else ""
    static_banner = (
        '<div class="banner warn"><strong>Static export (read-only):</strong> '
        'This file cannot write <code>config.json</code> directly. '
        'Use the <code>te config set</code> commands below to apply changes.</div>'
    ) if static else ""
    rows = []
    for f in FEATURES:
        k = f["key"]
        esc_k = html.escape(k, quote=True)
        esc_label = html.escape(f["label"], quote=True)
        esc_desc = html.escape(f["description"], quote=True)
        esc_impact = html.escape(f["token_impact"], quote=True)
        default_on = bool(DEFAULTS[k])
        current_on = feature_enabled(store, k)
        env_name = f"TE_{k.upper()}"
        env_val = os.environ.get(env_name)
        env_active = env_val is not None and env_val.strip().lower() in (BOOL_TRUE | BOOL_FALSE)
        env_badge = (
            f' <span class="badge env">env {html.escape(env_name, quote=True)}={html.escape(env_val.strip(), quote=True)}</span>'
            if env_active else ""
        )
        checked = " checked" if current_on else ""
        disabled = " disabled" if static else ""
        cli_hint = (
            f'<div class="cli">Apply via CLI: '
            f'<code>te config set {esc_k}=true</code> / '
            f'<code>te config set {esc_k}=false</code></div>'
        ) if static else ""
        rows.append(
            f'<div class="card">'
            f'<label class="row">'
            f'<input type="checkbox" name="{esc_k}" value="true"{checked}{disabled}>'
            f'<span class="meta">'
            f'<span class="title">{esc_label} <code>{esc_k}</code></span>'
            f'<span class="desc">{esc_desc}</span>'
            f'<span class="impact"><strong>Token impact:</strong> {esc_impact}</span>'
            f'<span class="state">Default: <code>{"true" if default_on else "false"}</code> · '
            f'Current: <code>{"true" if current_on else "false"}</code>{env_badge}</span>'
            f'</span>'
            f'</label>'
            f'{cli_hint}'
            f'</div>'
        )
    cards_html = "\n".join(rows)
    if static:
        body_inner = (
            f'{cards_html}'
            f'<div class="footer-cli">Reset all toggles to defaults: <code>te config reset</code></div>'
        )
    else:
        body_inner = (
            f'<form method="post" action="/save">'
            f'{cards_html}'
            f'<div class="actions">'
            f'<button type="submit" class="primary">Save</button>'
            f'</div>'
            f'</form>'
            f'<div class="actions secondary-actions">'
            f'<form method="post" action="/reset"><button type="submit">Reset defaults</button></form>'
            f'<form method="post" action="/shutdown"><button type="submit">Done</button></form>'
            f'</div>'
        )
    return (
        "<!doctype html>\n"
        '<html lang="en">\n'
        "<head>\n"
        '<meta charset="utf-8">\n'
        '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
        f"<title>Lowgrav Settings - {repo_label}</title>\n"
        "<style>\n"
        ":root { color-scheme: light dark; }\n"
        "body { font-family: system-ui, -apple-system, sans-serif; max-width: 780px; margin: 2rem auto; padding: 0 1rem; line-height: 1.45; }\n"
        "header { display: flex; align-items: center; gap: 1rem; margin-bottom: 1.25rem; }\n"
        "header svg { width: 48px; height: 48px; flex: 0 0 auto; }\n"
        "h1 { margin: 0; font-size: 1.4rem; }\n"
        ".sub { margin: 0.2rem 0 0; opacity: 0.75; font-size: 0.9rem; }\n"
        ".banner { padding: 0.75rem 1rem; border-radius: 8px; margin-bottom: 1rem; border: 1px solid #8884; background: #2a7f6222; }\n"
        ".banner.warn { background: #d4a01722; border-color: #d4a01788; }\n"
        ".card { border: 1px solid #8884; border-radius: 8px; padding: 0.85rem 1rem; margin-bottom: 0.75rem; }\n"
        ".row { display: flex; align-items: flex-start; gap: 0.75rem; cursor: pointer; }\n"
        ".row input[type=checkbox] { margin-top: 0.25rem; width: 1.1rem; height: 1.1rem; }\n"
        ".meta { display: flex; flex-direction: column; gap: 0.25rem; }\n"
        ".title { font-weight: 600; }\n"
        ".desc, .impact, .state, .cli { font-size: 0.9rem; }\n"
        ".state { opacity: 0.8; }\n"
        ".badge.env { padding: 0.1rem 0.35rem; border-radius: 4px; background: #d4a01733; font-size: 0.8rem; }\n"
        ".cli, .footer-cli { margin-top: 0.45rem; font-size: 0.85rem; opacity: 0.9; }\n"
        "code { font-family: ui-monospace, SFMono-Regular, Menlo, monospace; font-size: 0.88em; }\n"
        ".actions { display: flex; gap: 0.6rem; margin-top: 1rem; }\n"
        ".secondary-actions { margin-top: 0.6rem; }\n"
        "button { padding: 0.5rem 1rem; border-radius: 6px; border: 1px solid #8886; cursor: pointer; font-size: 0.95rem; }\n"
        "button.primary { font-weight: 600; }\n"
        "</style>\n"
        "</head>\n"
        "<body>\n"
        "<header>\n"
        f"{coin_svg}\n"
        "<div>\n"
        f"<h1>Lowgrav Settings ({repo_label})</h1>\n"
        '<p class="sub">Toggle Economy Gravity features for this repository. Localhost only; paper defaults are unchanged.</p>\n'
        "</div>\n"
        "</header>\n"
        f"{static_banner}\n"
        f"{msg_html}\n"
        f"{body_inner}\n"
        "</body>\n"
        "</html>\n"
    )

def make_settings_server(store, port=0):
    """Create a localhost-only ThreadingHTTPServer serving the Lowgrav settings page."""
    class SettingsHandler(BaseHTTPRequestHandler):
        def log_message(self, fmt, *args): pass
        def _send_html(self, body, status=200):
            data = body.encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)
        def do_GET(self):
            path = urllib.parse.urlsplit(self.path).path
            if path in ("/", "/index.html"):
                self._send_html(render_settings_html(store, static=False))
            else:
                self._send_html("<h1>404 Not Found</h1>", status=404)
        def do_POST(self):
            path = urllib.parse.urlsplit(self.path).path
            try:
                length = int(self.headers.get("Content-Length") or "0")
            except ValueError:
                length = 0
            length = max(0, min(length, 65536))
            raw = self.rfile.read(length).decode("utf-8", errors="replace") if length else ""
            if path in ("/", "/save"):
                form = urllib.parse.parse_qs(raw, keep_blank_values=True)
                updates = {}
                try:
                    for k in FEATURE_KEYS:
                        if k in form:
                            val = form[k][-1]
                            updates[k] = parse_bool(val) if val else True
                        else:
                            updates[k] = False
                    apply_settings(store, updates)
                except ValueError as e:
                    self._send_html(render_settings_html(store, static=False, message=f"Error: {e}"), status=400)
                    return
                self._send_html(render_settings_html(store, static=False, message="Settings saved."))
            elif path == "/reset":
                reset_settings(store)
                self._send_html(render_settings_html(store, static=False, message="Feature toggles reset to defaults."))
            elif path == "/shutdown":
                self._send_html(
                    "<!doctype html><html><head><meta charset='utf-8'><title>Lowgrav Settings</title></head>"
                    "<body style='font-family:system-ui,sans-serif;max-width:600px;margin:2rem auto;'>"
                    "<h1>Settings server stopped</h1><p>You may close this tab.</p></body></html>"
                )
                threading.Thread(target=self.server.shutdown, daemon=True).start()
            else:
                self._send_html("<h1>404 Not Found</h1>", status=404)

    class LocalSettingsServer(ThreadingHTTPServer):
        daemon_threads = True
        allow_reuse_address = True

    return LocalSettingsServer(("127.0.0.1", port), SettingsHandler)

def main(argv=None):
    p = argparse.ArgumentParser(prog="te", description=__doc__)
    p.add_argument("--version", action="version", version=f"Lowgrav {VERSION}")
    p.add_argument("--repo", default="."); p.add_argument("--state-dir")
    p.add_argument("--no-coin", action="store_true", help="Disable Lowgrav token coin display")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("install"); u=sub.add_parser("uninstall"); u.add_argument("--purge-state", action="store_true"); sub.add_parser("brief"); sub.add_parser("census")
    sub.add_parser("prune"); sub.add_parser("eval"); sub.add_parser("report")
    s = sub.add_parser("smoke"); s.add_argument("--live", action="store_true")
    s = sub.add_parser("hook")
    s = sub.add_parser("coin"); s.add_argument("--no-coin", dest="sub_no_coin", action="store_true"); s.add_argument("--svg", metavar="PATH")
    s = sub.add_parser("update-check"); s.add_argument("--force", action="store_true", help="Bypass 24-hour update check cache")
    s = sub.add_parser("run"); s.add_argument("task"); s.add_argument("--task-id", default=None)
    s.add_argument("--model"); s.add_argument("--effort"); s.add_argument("--mode", default="accept-edits")
    s.add_argument("--regime", choices=["sac", "eocc"], default="eocc"); s.add_argument("--check-cmd")
    s.add_argument("--arm", default="te"); s.add_argument("--judge-llm", action="store_true")
    s.add_argument("--max-iterations", type=int); s.add_argument("--no-coin", dest="sub_no_coin", action="store_true")
    s = sub.add_parser("finish"); s.add_argument("--task-id", required=True)
    s.add_argument("--success", type=int, required=True); s.add_argument("--turns", type=int, default=0)
    s.add_argument("--tokens", type=int, default=0); s.add_argument("--digest-file")
    s.add_argument("--tools-used", nargs="*", default=[]); s.add_argument("--edited-files", nargs="*", default=[])
    s.add_argument("--no-coin", dest="sub_no_coin", action="store_true")
    s = sub.add_parser("propose"); s.add_argument("--llm", action="store_true")
    s = sub.add_parser("review"); s.add_argument("action", choices=["list", "approve", "reject"])
    s.add_argument("skill_id", nargs="?")
    s = sub.add_parser("seed-skill"); s.add_argument("text"); s.add_argument("--scope", default="")
    s.add_argument("--confirm", default=""); s.add_argument("--contradict", default="error|failed")
    s.add_argument("--need", default=""); s.add_argument("--high-stakes", action="store_true")
    s = sub.add_parser("config"); s.add_argument("args", nargs="*"); s.add_argument("--set", nargs="*", default=[])
    s = sub.add_parser("settings"); s.add_argument("--no-open", action="store_true")
    s.add_argument("--out", metavar="PATH"); s.add_argument("--port", type=int, default=0)
    a = p.parse_args(argv)
    store = Store(a.repo, a.state_dir)
    if a.cmd == "install": print(json.dumps(install(store), indent=1))
    elif a.cmd == "uninstall": print(json.dumps(uninstall(store, a.purge_state), indent=1))
    elif a.cmd == "brief":
        text, used, audit = render_manual(store); plan, reaudit = prune_plan(store)
        print(json.dumps({"activate_micro_skills": used, "prune_mcp": plan, "reaudit_due": reaudit,
                          "turn_budget": turn_budget(store), "audit": audit,
                          "pending_review": [s["id"] for s in store.state["skills"] if s.get("status") == "pending_review"]}, indent=1))
    elif a.cmd == "census": print(json.dumps(census(store), indent=1))
    elif a.cmd == "prune":
        census(store); plan, reaudit = prune_plan(store)
        print(json.dumps({"masked": plan, "reaudit": reaudit, "mcp_config": render_pruned_mcp(store, plan)}, indent=1))
    elif a.cmd == "hook":
        try: payload = json.loads(sys.stdin.read() or "{}")
        except json.JSONDecodeError: payload = {}
        if not isinstance(payload, dict): payload = {}
        if os.environ.get("TE_AUX") == "1": print("{}"); return 0
        try: print(json.dumps(hook_main(store, payload)))
        except Exception: print("{}")  # hooks fail open
    elif a.cmd == "coin":
        no_coin = bool(getattr(a, "no_coin", False) or getattr(a, "sub_no_coin", False))
        if a.svg:
            out_path = Path(a.svg)
            out_path.parent.mkdir(parents=True, exist_ok=True)
            out_path.write_text(render_coin_svg())
        if not coin_enabled(store, no_coin=no_coin):
            print("Lowgrav token coin disabled (enable with coin=true / unset TE_COIN).")
        else:
            s = coin_savings(store)
            print(render_coin(s["session_est"], s["total_est"], color=_use_color(sys.stdout)))
    elif a.cmd == "update-check":
        res = check_for_update(store, force=a.force, manual=True)
        latest_txt = res["latest_version"] or "unknown"
        if res["error"]:
            status_txt = f"check failed ({res['error']})"
        elif not res["latest_version"]:
            status_txt = "check failed (cached; retry with --force)"
        elif res["update_available"]:
            status_txt = "update available (cached)" if res["from_cache"] else "update available"
        else:
            status_txt = "up to date (cached)" if res["from_cache"] else "up to date"
        notif_txt = ("on" if res["notifications_enabled"]
                     else "off (notifications off; enable via settings, te config set update_notifications=true, or unset TE_UPDATE_NOTIFICATIONS)")
        print(f"current: {res['current']}")
        print(f"latest: {latest_txt}")
        print(f"status: {status_txt}")
        print(f"notifications: {notif_txt}")
        if res["update_available"]:
            print(f"update: git pull, or reinstall from {UPDATE_REPO_URL}")
        return 0
    elif a.cmd == "run":
        no_coin = bool(getattr(a, "no_coin", False) or getattr(a, "sub_no_coin", False))
        tid = a.task_id or f"t-{store.state['tasks_completed'] + 1:04d}"
        print(json.dumps(run_task(store, a.task, tid, a.model, a.effort, a.mode, a.regime,
                                  a.check_cmd, a.max_iterations, a.judge_llm, a.arm), indent=1))
        maybe_show_coin(store, no_coin=no_coin)
        maybe_show_update_notice(store)
    elif a.cmd == "finish":
        no_coin = bool(getattr(a, "no_coin", False) or getattr(a, "sub_no_coin", False))
        digest = Path(a.digest_file).read_text(errors="ignore") if a.digest_file else ""
        print(json.dumps(finish_task(store, a.task_id, bool(a.success), a.turns,
                                     {"total_tokens": a.tokens}, {t: 1 for t in a.tools_used}, [],
                                     digest, a.edited_files), indent=1))
        maybe_show_coin(store, no_coin=no_coin)
        maybe_show_update_notice(store)
    elif a.cmd == "propose": print(json.dumps({"proposed_pending_review": propose(store, "manual", a.llm)}, indent=1))
    elif a.cmd == "review":
        if a.action == "list":
            print(json.dumps([s for s in store.state["skills"] if s.get("status") == "pending_review"], indent=1))
        else:
            if not any(s["id"] == a.skill_id for s in store.state["skills"]):
                print("unknown skill", a.skill_id); return 2
            for s in store.state["skills"]:
                if s["id"] == a.skill_id:
                    s["status"] = "candidate" if a.action == "approve" else "rejected"
                    store.log("review", skill=s["id"], action=a.action)
            store.save(); install(store); print(a.action, a.skill_id)
    elif a.cmd == "seed-skill":
        sid = "ms-" + hashlib.sha256(a.text.encode()).hexdigest()[:8]
        if not any(s["id"] == sid for s in store.state["skills"]):
            store.state["skills"].append({"id": sid, "text": a.text, "status": "candidate",
                "high_stakes": a.high_stakes, "evidence": [], "confirm_file_sets": [], "exercised": 0,
                "needed": 0, "confirms": 0, "contradicts": 0,
                "detectors": {"scope": a.scope, "confirm": a.confirm, "contradict": a.contradict, "need": a.need}})
            store.save()
        print(sid)
    elif a.cmd == "config":
        def _parse_cfg_val(k, v):
            if k in FEATURES_BY_KEY: return parse_bool(v)
            try: return json.loads(v)
            except json.JSONDecodeError: return v
        def _fmt_cfg_val(v):
            if isinstance(v, bool): return "true" if v else "false"
            if isinstance(v, (dict, list)): return json.dumps(v)
            return str(v)
        if a.set:
            for kv in a.set:
                if "=" not in kv:
                    print(f"expected KEY=VALUE, got: {kv}", file=sys.stderr); return 2
                k, _, v = kv.partition("=")
                try: store.cfg[k] = _parse_cfg_val(k, v)
                except ValueError as e: print(str(e), file=sys.stderr); return 2
            store.save_cfg_atomic()
            if not a.args:
                print(json.dumps(store.cfg, indent=1)); return 0
        if not a.args:
            print(json.dumps(store.cfg, indent=1)); return 0
        action, rest = a.args[0], a.args[1:]
        if action == "list":
            for f in FEATURES:
                k = f["key"]
                cur = "true" if feature_enabled(store, k) else "false"
                dflt = "true" if DEFAULTS[k] else "false"
                env_name = f"TE_{k.upper()}"
                env_val = os.environ.get(env_name)
                env_note = (f" [env {env_name}={env_val.strip()}]"
                            if env_val is not None and env_val.strip().lower() in (BOOL_TRUE | BOOL_FALSE) else "")
                print(f"{k}={cur} (default: {dflt}){env_note}")
        elif action == "get":
            if len(rest) != 1:
                print("usage: te config get KEY", file=sys.stderr); return 2
            k = rest[0]
            if k in FEATURES_BY_KEY:
                print("true" if feature_enabled(store, k) else "false")
            elif k in store.cfg:
                print(_fmt_cfg_val(store.cfg[k]))
            else:
                print(f"unknown config key: {k}", file=sys.stderr); return 2
        elif action == "set":
            if not rest:
                print("usage: te config set KEY=VALUE ...", file=sys.stderr); return 2
            updated = []
            for kv in rest:
                if "=" not in kv:
                    print(f"expected KEY=VALUE, got: {kv}", file=sys.stderr); return 2
                k, _, v = kv.partition("=")
                try: store.cfg[k] = _parse_cfg_val(k, v)
                except ValueError as e: print(str(e), file=sys.stderr); return 2
                updated.append(k)
            store.save_cfg_atomic()
            for k in updated: print(f"{k}={_fmt_cfg_val(store.cfg[k])}")
        elif action == "reset":
            try: reset_settings(store, keys=rest if rest else None)
            except ValueError as e: print(str(e), file=sys.stderr); return 2
            for k in (rest if rest else FEATURE_KEYS):
                print(f"{k}={_fmt_cfg_val(store.cfg[k])}")
        else:
            print(f"unknown config action: {action}", file=sys.stderr); return 2
    elif a.cmd == "settings":
        if a.out:
            out_path = Path(a.out)
            out_path.parent.mkdir(parents=True, exist_ok=True)
            out_path.write_text(render_settings_html(store, static=True), encoding="utf-8")
            print(str(out_path))
        else:
            srv = make_settings_server(store, port=a.port)
            host, port = srv.server_address
            url = f"http://{host}:{port}/"
            print(f"Lowgrav settings: {url}", flush=True)
            if not a.no_open:
                try: webbrowser.open(url)
                except Exception: pass
            try: srv.serve_forever()
            except KeyboardInterrupt: pass
            finally: srv.server_close()
    elif a.cmd in ("eval", "report"): print(json.dumps(eval_report(store), indent=1))
    elif a.cmd == "smoke": print(json.dumps(smoke(store, a.live), indent=1))
    return 0
if __name__ == "__main__": sys.exit(main())
