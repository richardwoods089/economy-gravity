import contextlib, io, json, os, sys, tempfile, time, unittest
import xml.etree.ElementTree as ET
from pathlib import Path
from unittest import mock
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

    def test_coin_toggle_config_env_flag(self):
        self.assertTrue(te.DEFAULTS["coin"])
        self.assertTrue(te.coin_enabled(self.store))
        # Config toggle via CLI
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            te.main(["--repo", str(self.repo), "--state-dir", str(self.store.dir), "config", "--set", "coin=false"])
        reloaded = te.Store(self.repo, str(self.store.dir))
        self.assertFalse(reloaded.cfg["coin"])
        self.assertFalse(te.coin_enabled(reloaded))
        # Re-enable in config, then test TE_COIN env values
        reloaded.cfg["coin"] = True
        reloaded.save()
        for val in ("0", "off", "false", "no", "OFF", "False"):
            with mock.patch.dict(os.environ, {"TE_COIN": val}):
                self.assertFalse(te.coin_enabled(reloaded), f"TE_COIN={val} should disable coin")
        # CLI --no-coin flag
        self.assertFalse(te.coin_enabled(reloaded, no_coin=True))
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = te.main(["--repo", str(self.repo), "--state-dir", str(self.store.dir), "coin", "--no-coin"])
        self.assertEqual(rc, 0)
        self.assertIn("disabled", buf.getvalue().lower())
        self.assertNotIn("LOWGRAV SAVED", buf.getvalue())

    def test_coin_savings_seeded(self):
        # Empty store -> 0 with honest basis note
        empty = te.coin_savings(self.store)
        self.assertEqual(empty["session_est"], 0)
        self.assertEqual(empty["total_est"], 0)
        self.assertTrue(empty["basis"])

        # Per-task baseline vs actual with dates (today vs older) + clamping at 0
        today = time.strftime("%Y-%m-%d")
        self.store.state["tasks"] = [
            {"task_id": "t1", "arm": "te", "ts": "2025-01-01T10:00:00+0000",
             "baseline_tokens": 2000, "usage": {"total_tokens": 1200}},  # saved 800 (older)
            {"task_id": "t2", "arm": "te", "ts": f"{today}T11:00:00+0000",
             "baseline_tokens": 1500, "usage": {"total_tokens": 1000}},  # saved 500 (today)
            {"task_id": "t3", "arm": "te", "ts": f"{today}T12:00:00+0000",
             "baseline_tokens": 1000, "usage": {"total_tokens": 1400}},  # actual > baseline -> 0
        ]
        s = te.coin_savings(self.store)
        self.assertEqual(s["session_est"], 500)
        self.assertEqual(s["total_est"], 1300)
        self.assertIn("baseline_vs_actual", s["basis"])

        # A/B arms without dates -> session = last task, total = all
        self.store.state["tasks"] = [
            {"task_id": "d1", "arm": "default", "usage": {"total_tokens": 4000}},
            {"task_id": "t1", "arm": "te", "usage": {"total_tokens": 3000}},  # saved 1000
            {"task_id": "t2", "arm": "te", "usage": {"total_tokens": 3600}},  # saved 400 (last)
        ]
        s_ab = te.coin_savings(self.store)
        self.assertEqual(s_ab["session_est"], 400)
        self.assertEqual(s_ab["total_est"], 1400)
        self.assertIn("baseline_vs_actual", s_ab["basis"])

        # Conservative mechanism estimate (no baseline)
        self.store.state["tasks"] = [
            {"task_id": "m1", "arm": "te", "turns": 5, "redirects": 1, "aborts": 0, "usage": {"total_tokens": 2000}},
        ]
        s_mech = te.coin_savings(self.store)
        self.assertEqual(s_mech["session_est"], 500)
        self.assertEqual(s_mech["total_est"], 500)
        self.assertIn("conservative", s_mech["basis"].lower())

    def test_coin_estimate_labeling_and_snapshot_no_color(self):
        plain = te.render_coin(120, 4500, color=False)
        expected = "\n".join([
            "  \u2584\u2584\u2588\u2588\u2588\u2588\u2588\u2588\u2584\u2584  ",
            " \u2588\u2588\u2588\u2588\u2588\u2588\u2588\u2588\u2588\u2588\u2588\u2588 ",
            "\u2588\u2588\u2588\u2588      \u2588\u2588\u2588\u2588   LOWGRAV SAVED",
            "\u2588\u2588\u2588\u2588\u2588\u2588  \u2588\u2588\u2588\u2588\u2588\u2588   est. 120 tokens this session",
            "\u2588\u2588\u2588\u2588\u2588\u2588  \u2588\u2588\u2588\u2588\u2588\u2588   est. 4,500 tokens total",
            " \u2588\u2588\u2588\u2588\u2588\u2588\u2588\u2588\u2588\u2588\u2588\u2588 ",
            "  \u2580\u2580\u2588\u2588\u2588\u2588\u2588\u2588\u2580\u2580  ",
        ])
        self.assertEqual(plain, expected)
        self.assertNotIn("\033[", plain)
        self.assertNotIn("$", plain)
        colored = te.render_coin(120, 4500, color=True)
        self.assertIn("\033[38;5;220m", colored)
        self.assertIn("est. 120 tokens this session", colored)
        self.assertIn("est. 4,500 tokens total", colored)

    def test_coin_svg_t_and_crisp_edges(self):
        svg_path = Path(self.tmp.name) / "coin.svg"
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = te.main(["--repo", str(self.repo), "--state-dir", str(self.store.dir),
                          "coin", "--svg", str(svg_path)])
        self.assertEqual(rc, 0)
        text = svg_path.read_text()
        self.assertIn('shape-rendering="crispEdges"', text)
        root = ET.fromstring(text)
        rects = [el for el in root if el.tag.endswith("rect")]
        self.assertTrue(rects)
        t_rects = [el for el in rects if el.attrib.get("fill") == "#8A5A00"]
        # Uppercase T has wider top crossbar rects (width 96) above narrower centered stem rects (width 32)
        top_bars = [el for el in t_rects if int(el.attrib["width"]) == 96]
        stems = [el for el in t_rects if int(el.attrib["width"]) == 32]
        self.assertEqual(len(top_bars), 2)
        self.assertEqual(len(stems), 4)
        self.assertTrue(all(int(b.attrib["y"]) < int(s.attrib["y"]) for b in top_bars for s in stems))
        self.assertTrue(all(int(s.attrib["x"]) == 96 for s in stems))

    def test_coin_after_finish_stderr_and_tty(self):
        class TtyStringIO(io.StringIO):
            def isatty(self): return True
        # Non-tty stdout: JSON stdout only, no coin on stderr
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            te.main(["--repo", str(self.repo), "--state-dir", str(self.store.dir),
                     "finish", "--task-id", "t1", "--success", "1", "--turns", "3", "--tokens", "500"])
        self.assertEqual(json.loads(out.getvalue())["task_id"], "t1")
        self.assertEqual(err.getvalue(), "")
        # TTY stdout + NO_COLOR: JSON stdout parseable, coin on stderr without ANSI
        out_tty, err_tty = TtyStringIO(), TtyStringIO()
        with mock.patch.dict(os.environ, {"NO_COLOR": "1"}), \
             contextlib.redirect_stdout(out_tty), contextlib.redirect_stderr(err_tty):
            te.main(["--repo", str(self.repo), "--state-dir", str(self.store.dir),
                     "finish", "--task-id", "t2", "--success", "1", "--turns", "3", "--tokens", "500"])
        self.assertEqual(json.loads(out_tty.getvalue())["task_id"], "t2")
        self.assertIn("LOWGRAV SAVED", err_tty.getvalue())
        self.assertNotIn("\033[", err_tty.getvalue())
        # TTY stdout + --no-coin: suppressed
        out_off, err_off = TtyStringIO(), TtyStringIO()
        with contextlib.redirect_stdout(out_off), contextlib.redirect_stderr(err_off):
            te.main(["--repo", str(self.repo), "--state-dir", str(self.store.dir),
                     "finish", "--task-id", "t3", "--success", "1", "--turns", "3", "--tokens", "500", "--no-coin"])
        self.assertEqual(json.loads(out_off.getvalue())["task_id"], "t3")
        self.assertEqual(err_off.getvalue(), "")

if __name__ == "__main__": unittest.main()
