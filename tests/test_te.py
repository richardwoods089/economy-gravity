import json, os, sys, tempfile, unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import te

class T(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.repo = Path(self.tmp.name) / "repo"; self.repo.mkdir()
        (self.repo / ".agents").mkdir()
        (self.repo / ".agents/mcp_config.json").write_text(json.dumps({"mcpServers": {
            "browser": {"command": "x", "enabledTools": ["open", "click"]},
            "fs": {"command": "y"}}}))
        self.store = te.Store(self.repo, str(Path(self.tmp.name) / "state"))
    def tearDown(self): self.tmp.cleanup()
    def seed_active(self):
        self.store.state["skills"].append({"id": "ms-1", "text": "Run make test, never pytest.",
            "status": "candidate", "evidence": [[i, "confirm"] for i in range(4)],
            "confirm_file_sets": [["a.py"], ["b.py"], ["c.py"], ["d.py"]],
            "exercised": 4, "needed": 4, "confirms": 4, "contradicts": 0,
            "detectors": {"scope": "make", "confirm": "passed", "contradict": "error", "need": "make"}})
    def test_manual_activation_and_cap(self):
        self.seed_active(); text, used, audit = te.render_manual(self.store)
        self.assertIn("ms-1", used); self.assertIn("trigger: always_on", text)
        self.assertLessEqual(audit["manual_bytes"], self.store.cfg["manual_byte_cap"])
    def test_pending_review_never_active(self):
        self.seed_active(); self.store.state["skills"][0]["status"] = "pending_review"
        self.assertNotIn("ms-1", te.render_manual(self.store)[1])
    def test_support_retirement(self):
        self.seed_active()
        te.learn(self.store, "t1", "make test error failed", ["e.py"])
        self.assertEqual(self.store.state["skills"][0]["status"], "retired")
    def test_guard_redirect_then_abort(self):
        g = te.Guard(self.store.cfg, budget=30)
        for _ in range(3): g.observe(error="ModuleNotFoundError: x 123")
        self.assertEqual(g.decide()["decision"], "redirect")
        self.assertEqual(g.decide()["decision"], "continue")  # clean epoch, sigs reset
        for _ in range(3): g.observe(error="ModuleNotFoundError: x 456")
        self.assertEqual(g.decide()["decision"], "abort")  # recurrence after redirect
    def test_guard_strict_stall(self):
        g = te.Guard(self.store.cfg, budget=10); g.turns = 25; g.observe(error="boom")
        self.assertEqual(g.decide()["decision"], "abort")
    def test_census_prune_never_called_only(self):
        found = te.census(self.store); self.assertTrue(any(f["unit"] == "mcp:browser:open" for f in found))
        for u in self.store.state["prunable_units"]: u["unused_streak"] = 9
        te.record_tool_use(self.store, ["open"])
        plan, reaudit = te.prune_plan(self.store)
        self.assertNotIn("mcp:browser:open", plan); self.assertIn("mcp:fs", plan)
        te.render_pruned_mcp(self.store, plan)
        cfg = json.loads((self.repo / ".agents/mcp_config.json").read_text())
        self.assertTrue(cfg["mcpServers"]["fs"]["disabled"])
        self.assertIn("click", cfg["mcpServers"]["browser"]["disabledTools"])
    def test_reaudit_masks_nothing(self):
        self.store.state["tasks_completed"] = 4
        for u in te.census(self.store): pass
        for u in self.store.state["prunable_units"]: u["unused_streak"] = 99
        self.assertEqual(te.prune_plan(self.store), ([], True))
    def test_hooks_heartbeat_redirect_terminate(self):
        for i in range(3):
            te.hook_main(self.store, {"hookEventName": "PostToolUse", "conversationId": "c1",
                                      "toolName": "run_command", "error": f"fail {i} /tmp/x"})
        out = te.hook_main(self.store, {"hookEventName": "PreInvocation", "conversationId": "c1"})
        self.assertIn("injectSteps", out)
        self.assertTrue(any(r["event"] == "heartbeat" for r in self.store.telemetry()))
    def test_parse_stream(self):
        s = "\n".join([json.dumps({"init": {"tools": ["run_command", "read_file"]}}),
                       json.dumps({"type": "tool_call", "tool": "run_command"}),
                       json.dumps({"conversation_id": "abc", "num_turns": 3,
                                   "usage": {"input_tokens": 100, "cache_read_tokens": 40,
                                             "output_tokens": 10, "total_tokens": 150},
                                   "response": "DONE"})])
        r = te.parse_stream(s)
        self.assertEqual(r["catalog_tools"], ["run_command", "read_file"])
        self.assertEqual(r["usage"]["input_tokens"], 100); self.assertEqual(r["turns"], 3)
    def test_install_finish_eval_propose(self):
        info = te.install(self.store)
        self.assertTrue(Path(info["hooks"]).exists()); self.assertTrue(Path(info["state"]).exists())
        for i in range(5):
            te.finish_task(self.store, f"t-{i}", True, 10, {"input_tokens": 1000, "output_tokens": 100},
                           {"run_command": 2}, [], "CMD: make test\nmake test passed", [f"f{i}.py"])
        rep = te.eval_report(self.store); self.assertEqual(rep["arms"]["te"]["tasks"], 5)
        te.propose(self.store, "manual", use_llm=False)  # auto-propose at task 5 may already add
        self.assertTrue(self.store.state["skills"])
        self.assertTrue(all(s["status"] == "pending_review" for s in self.store.state["skills"]))
    def test_state_compaction(self):
        p = te.ensure_state(self.repo, "goal")
        p.write_text("# Semantic state\nGoal: g\nDone: " + "x" * 8000 + "\nNext action: n\nBlockers: -\nKey facts: k\nFiles touched: f\n")
        text, changed = te.compact_state(self.repo, 800)
        self.assertTrue(changed); self.assertLessEqual(te.est_tokens(text), 900)
    def test_budget(self):
        self.assertEqual(te.turn_budget(self.store), 30)
        self.store.state["turns_successful"] = [10, 10, 10, 10, 20]
        self.assertEqual(te.turn_budget(self.store), 25)

if __name__ == "__main__": unittest.main()
