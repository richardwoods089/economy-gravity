import contextlib, io, json, os, re, sys, tempfile, threading, time, unittest, urllib.error, urllib.parse, urllib.request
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
        with mock.patch.dict(os.environ, {"TE_UPDATE_NOTIFICATIONS": "off"}):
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

    def test_feature_defaults_and_env_overrides(self):
        expected_keys = (
            "compaction", "epoch_resets", "micro_skills", "tool_pruning",
            "failure_loop_guard", "guard_redirects", "telemetry", "coin",
            "update_notifications", "aux_llm",
        )
        self.assertEqual(te.FEATURE_KEYS, expected_keys)
        for k in expected_keys:
            self.assertIn(k, te.DEFAULTS)
            self.assertEqual(te.DEFAULTS[k], k != "aux_llm")
        # Env disable overrides config true
        for val in ("0", "off", "false", "no", "FALSE"):
            with mock.patch.dict(os.environ, {"TE_COMPACTION": val}):
                self.assertFalse(te.feature_enabled(self.store, "compaction"))
        # Env enable overrides config false
        self.store.cfg["compaction"] = False
        self.store.cfg["coin"] = False
        for val in ("1", "on", "true", "yes", "YES"):
            with mock.patch.dict(os.environ, {"TE_COMPACTION": val, "TE_COIN": val}):
                self.assertTrue(te.feature_enabled(self.store, "compaction"))
                self.assertTrue(te.coin_enabled(self.store))

    def test_compaction_off_preserves_state_and_manual_cap_stays(self):
        p = te.ensure_state(self.repo, "goal")
        big = "# Semantic state\nGoal: g\nDone: " + "x" * 8000 + "\nNext action: n\n"
        p.write_text(big)
        self.store.cfg["compaction"] = False
        text, changed = te.compact_state(self.repo, 800, cfg=self.store.cfg)
        self.assertFalse(changed)
        self.assertEqual(text, big)
        self.assertEqual(p.read_text(), big)
        # Manual byte cap still enforced when compaction is off
        for i in range(25):
            self.store.state["skills"].append({
                "id": f"ms-{i}", "text": f"Rule {i}: " + "z" * 180,
                "status": "candidate", "evidence": [[j, "confirm"] for j in range(4)],
                "confirm_file_sets": [[f"a{i}_{j}.py"] for j in range(4)],
                "exercised": 4, "needed": 4, "confirms": 4, "contradicts": 0,
            })
        _, _, audit = te.render_manual(self.store)
        self.assertLessEqual(audit["manual_bytes"], self.store.cfg["manual_byte_cap"])

    def test_epoch_resets_off_single_invocation(self):
        calls = []
        def fake_run_agy(*args, **kwargs):
            calls.append(args[0])
            return ({"usage": {"input_tokens": 100, "output_tokens": 20, "total_tokens": 120},
                     "turns": 1, "tools_used": {}, "errors": [], "catalog_tools": [],
                     "conversation_id": "c", "response": "NEXT: keep going", "events": 1,
                     "permission_denied": False}, 0, 0.1)
        self.store.cfg["epoch_resets"] = False
        with mock.patch.object(te, "run_agy", side_effect=fake_run_agy):
            te.run_task(self.store, "do work", "t-epoch-off", regime="sac", max_iterations=4)
        self.assertEqual(len(calls), 1)
        # With epoch_resets on, runs multiple epochs up to max_iterations
        calls.clear()
        self.store.cfg["epoch_resets"] = True
        with mock.patch.object(te, "run_agy", side_effect=fake_run_agy):
            te.run_task(self.store, "do work", "t-epoch-on", regime="sac", max_iterations=3)
        self.assertEqual(len(calls), 3)

    def test_micro_skills_off_disables_learn_propose_manual(self):
        self.seed_active()
        (self.store.dir / "digests" / "t1.txt").write_text("CMD: make test\nCMD: make test\n")
        self.store.cfg["micro_skills"] = False
        # learn is no-op (would otherwise retire on contradiction)
        te.learn(self.store, "t1", "make test error failed", ["e.py"])
        self.assertEqual(self.store.state["skills"][0]["status"], "candidate")
        self.assertEqual(self.store.state["skills"][0]["exercised"], 4)
        # propose returns []
        self.assertEqual(te.propose(self.store, "manual", use_llm=False), [])
        # render_manual includes no learned skills, keeps base rules
        text, used, _ = te.render_manual(self.store)
        self.assertEqual(used, [])
        self.assertNotIn("Run make test, never pytest.", text)
        self.assertIn("Read .sssm/state.md before acting", text)

    def test_tool_pruning_off_unmasks_on_install(self):
        te.census(self.store)
        for u in self.store.state["prunable_units"]:
            u["unused_streak"] = 9
        plan, _ = te.prune_plan(self.store)
        self.assertTrue(plan)
        te.render_pruned_mcp(self.store, plan)
        cfg_masked = json.loads((self.repo / ".agents/mcp_config.json").read_text())
        self.assertTrue(cfg_masked["mcpServers"]["fs"].get("disabled"))
        # Turn tool_pruning off
        self.store.cfg["tool_pruning"] = False
        self.assertEqual(te.prune_plan(self.store), ([], False))
        info = te.install(self.store)
        self.assertEqual(info["prune_plan"], [])
        cfg_unmasked = json.loads((self.repo / ".agents/mcp_config.json").read_text())
        self.assertNotIn("disabled", cfg_unmasked["mcpServers"]["fs"])
        self.assertNotIn("disabledTools", cfg_unmasked["mcpServers"]["browser"])
        self.assertTrue(all(not u["masked"] for u in self.store.state["prunable_units"]))

    def test_failure_loop_guard_off(self):
        self.store.cfg["failure_loop_guard"] = False
        g = te.Guard(self.store.cfg, budget=10)
        g.turns = 30
        for _ in range(5):
            g.observe(error="BoomError 123")
        self.assertEqual(g.decide()["decision"], "continue")
        # Hook produces no deny/terminate/injectSteps, heartbeat still logged
        for i in range(6):
            te.hook_main(self.store, {"hookEventName": "PostToolUse", "conversationId": "g-off",
                                      "toolName": "run_command", "error": f"fail {i}"})
        pre_inv = te.hook_main(self.store, {"hookEventName": "PreInvocation", "conversationId": "g-off"})
        pre_tool = te.hook_main(self.store, {"hookEventName": "PreToolUse", "conversationId": "g-off", "toolName": "run_command"})
        self.assertEqual(pre_inv, {})
        self.assertEqual(pre_tool, {})
        self.assertTrue(any(r["event"] == "heartbeat" for r in self.store.telemetry()))

    def test_guard_redirects_off_aborts_and_terminates(self):
        self.store.cfg["guard_redirects"] = False
        g = te.Guard(self.store.cfg, budget=30)
        for _ in range(3):
            g.observe(error="ModuleNotFoundError: x 1")
        dec = g.decide()
        self.assertEqual(dec["decision"], "abort")
        # Hook PreInvocation terminates instead of injectSteps
        for i in range(3):
            te.hook_main(self.store, {"hookEventName": "PostToolUse", "conversationId": "no-redir",
                                      "toolName": "run_command", "error": f"err {i}"})
        pre_inv = te.hook_main(self.store, {"hookEventName": "PreInvocation", "conversationId": "no-redir"})
        self.assertEqual(pre_inv.get("terminationBehavior"), "terminate")
        self.assertNotIn("injectSteps", pre_inv)
        # PreToolUse denies plainly at guard_repeat_signature + 2 even without prior redirect
        for i in range(2):
            te.hook_main(self.store, {"hookEventName": "PostToolUse", "conversationId": "no-redir",
                                      "toolName": "run_command", "error": f"err {i}"})
        pre_tool = te.hook_main(self.store, {"hookEventName": "PreToolUse", "conversationId": "no-redir", "toolName": "run_command"})
        self.assertEqual(pre_tool.get("decision"), "deny")

    def test_telemetry_off_writes_nothing(self):
        self.store.cfg["telemetry"] = False
        row = self.store.log("custom_event", foo="bar")
        self.assertEqual(row["event"], "custom_event")
        self.assertFalse(self.store.tele_path.exists())
        te.hook_main(self.store, {"hookEventName": "PostToolUse", "conversationId": "tel-off", "toolName": "read_file"})
        self.assertEqual(self.store.telemetry(), [])

    def test_aux_llm_off_disables_automatic_aux_call(self):
        self.store.cfg["aux_llm"] = False
        with mock.patch.object(te, "aux_call") as m_aux:
            for i in range(5):
                te.finish_task(self.store, f"t-aux-{i}", True, 5, {"total_tokens": 500},
                               {"run_command": 1}, [], "CMD: make test\nmake test passed", [f"f{i}.py"])
        m_aux.assert_not_called()

    def test_settings_html_and_static_export_no_secrets_or_external(self):
        self.store.cfg["secret_token"] = "sk-SUPERSECRETVALUE123456789"
        self.store.save_cfg_atomic()
        html_live = te.render_settings_html(self.store, static=False)
        for f in te.FEATURES:
            self.assertIn(f["key"], html_live)
            self.assertIn(f["label"], html_live)
        self.assertIn('shape-rendering="crispEdges"', html_live)
        self.assertNotIn("sk-SUPERSECRETVALUE123456789", html_live)
        self.assertNotIn("secret_token", html_live)
        # No external http/https resources (allow standard SVG xmlns only)
        stripped = html_live.replace('xmlns="http://www.w3.org/2000/svg"', "")
        self.assertNotRegex(stripped, r"https?://")
        # Static export via CLI
        out_html = Path(self.tmp.name) / "settings.html"
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = te.main(["--repo", str(self.repo), "--state-dir", str(self.store.dir),
                          "settings", "--out", str(out_html)])
        self.assertEqual(rc, 0)
        static_txt = out_html.read_text(encoding="utf-8")
        self.assertIn("cannot write", static_txt.lower())
        self.assertIn("te config set compaction=false", static_txt)
        self.assertIn(" disabled", static_txt)
        self.assertNotIn("sk-SUPERSECRETVALUE123456789", static_txt)
        self.assertNotIn("secret_token", static_txt)
        self.assertNotRegex(static_txt.replace('xmlns="http://www.w3.org/2000/svg"', ""), r"https?://")

    def test_apply_and_reset_settings(self):
        self.store.cfg["custom_keep"] = "preserve-me"
        self.store.save_cfg_atomic()
        te.apply_settings(self.store, {"compaction": False, "aux_llm": "yes"})
        reloaded = te.Store(self.repo, str(self.store.dir))
        self.assertFalse(reloaded.cfg["compaction"])
        self.assertTrue(reloaded.cfg["aux_llm"])
        self.assertEqual(reloaded.cfg["custom_keep"], "preserve-me")
        # Unknown key rejected
        with self.assertRaises(ValueError):
            te.apply_settings(reloaded, {"not_a_real_feature": True})
        # Reset restores defaults and preserves custom_keep
        te.reset_settings(reloaded)
        reloaded2 = te.Store(self.repo, str(self.store.dir))
        self.assertTrue(reloaded2.cfg["compaction"])
        self.assertFalse(reloaded2.cfg["aux_llm"])
        self.assertEqual(reloaded2.cfg["custom_keep"], "preserve-me")

    def test_settings_http_server_roundtrip(self):
        self.store.cfg["custom_keep"] = 42
        self.store.save_cfg_atomic()
        srv = te.make_settings_server(self.store, port=0)
        host, port = srv.server_address
        self.assertEqual(host, "127.0.0.1")
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        try:
            base = f"http://{host}:{port}"
            with urllib.request.urlopen(base + "/", timeout=5) as resp:
                self.assertEqual(resp.status, 200)
                body = resp.read().decode("utf-8")
                self.assertIn("Lowgrav Settings", body)
            # POST /save with only telemetry and aux_llm checked -> others become False; unknown ignored
            data = urllib.parse.urlencode({"telemetry": "true", "aux_llm": "on", "evil_key": "1"}).encode()
            req = urllib.request.Request(base + "/save", data=data, method="POST")
            with urllib.request.urlopen(req, timeout=5) as resp:
                self.assertEqual(resp.status, 200)
                self.assertIn("Settings saved.", resp.read().decode("utf-8"))
            reloaded = te.Store(self.repo, str(self.store.dir))
            self.assertTrue(reloaded.cfg["telemetry"])
            self.assertTrue(reloaded.cfg["aux_llm"])
            self.assertFalse(reloaded.cfg["compaction"])
            self.assertFalse(reloaded.cfg["coin"])
            self.assertFalse(reloaded.cfg["update_notifications"])
            self.assertEqual(reloaded.cfg["custom_keep"], 42)
            self.assertNotIn("evil_key", reloaded.cfg)
            # POST /reset restores defaults
            req_reset = urllib.request.Request(base + "/reset", data=b"", method="POST")
            with urllib.request.urlopen(req_reset, timeout=5) as resp:
                self.assertEqual(resp.status, 200)
            reloaded2 = te.Store(self.repo, str(self.store.dir))
            self.assertTrue(reloaded2.cfg["compaction"])
            self.assertTrue(reloaded2.cfg["update_notifications"])
            self.assertFalse(reloaded2.cfg["aux_llm"])
            self.assertEqual(reloaded2.cfg["custom_keep"], 42)
            # POST /shutdown stops server cleanly
            req_done = urllib.request.Request(base + "/shutdown", data=b"", method="POST")
            with urllib.request.urlopen(req_done, timeout=5) as resp:
                self.assertEqual(resp.status, 200)
            t.join(timeout=5)
            self.assertFalse(t.is_alive())
        finally:
            srv.shutdown()
            srv.server_close()

    def test_config_cli_parity(self):
        base_args = ["--repo", str(self.repo), "--state-dir", str(self.store.dir), "config"]
        # Bare config prints JSON
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = te.main(base_args)
        self.assertEqual(rc, 0)
        self.assertIn("compaction", json.loads(out.getvalue()))
        # config list
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = te.main(base_args + ["list"])
        self.assertEqual(rc, 0)
        self.assertIn("compaction=true (default: true)", out.getvalue())
        self.assertIn("aux_llm=false (default: false)", out.getvalue())
        # config set + get
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = te.main(base_args + ["set", "compaction=off", "aux_llm=yes"])
        self.assertEqual(rc, 0)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = te.main(base_args + ["get", "compaction"])
        self.assertEqual(rc, 0)
        self.assertEqual(out.getvalue().strip(), "false")
        # config reset single key
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = te.main(base_args + ["reset", "compaction"])
        self.assertEqual(rc, 0)
        reloaded = te.Store(self.repo, str(self.store.dir))
        self.assertTrue(reloaded.cfg["compaction"])
        self.assertTrue(reloaded.cfg["aux_llm"])
        # config reset all
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = te.main(base_args + ["reset"])
        self.assertEqual(rc, 0)
        reloaded2 = te.Store(self.repo, str(self.store.dir))
        self.assertFalse(reloaded2.cfg["aux_llm"])
        # Unknown key returns exit 2
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            rc = te.main(base_args + ["reset", "bogus_key"])
        self.assertEqual(rc, 2)
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            rc = te.main(base_args + ["get", "bogus_key"])
        self.assertEqual(rc, 2)

    def test_version_parse_and_compare(self):
        # v prefix, numeric compare, missing patch, build metadata, prerelease ordering
        self.assertEqual(te.compare_versions("v1.2.3", "1.2.3"), 0)
        self.assertEqual(te.compare_versions("V1.2.3", "1.2.3"), 0)
        self.assertEqual(te.compare_versions("1.10", "1.9"), 1)
        self.assertEqual(te.compare_versions("1.9", "1.10"), -1)
        self.assertEqual(te.compare_versions("1.1", "1.1.0"), 0)
        self.assertEqual(te.compare_versions("1", "1.0.0"), 0)
        self.assertEqual(te.compare_versions("1.1.0-alpha", "1.1.0"), -1)
        self.assertEqual(te.compare_versions("1.1.0", "1.1.0-alpha"), 1)
        self.assertEqual(te.compare_versions("1.1.0-1", "1.1.0-alpha"), -1)
        self.assertEqual(te.compare_versions("1.1.0-alpha.2", "1.1.0-alpha.10"), -1)
        self.assertEqual(te.compare_versions("1.1.0-alpha", "1.1.0-alpha.1"), -1)
        self.assertEqual(te.compare_versions("1.1.0-alpha", "1.1.0-beta"), -1)
        self.assertEqual(te.compare_versions("1.1.0+build.123", "1.1.0"), 0)
        self.assertEqual(te.compare_versions("v1.1.0-rc.1+sha.abc", "1.1.0-rc.1"), 0)
        # Invalid inputs handled safely without raising
        for bad in (None, 42, "", "   ", "v", "not-a-version", "1.2.x", "1..2", "1.2.3-", "1.2.3-bad..id"):
            self.assertIsNone(te.parse_version(bad), f"expected None for {bad!r}")
            self.assertEqual(te.compare_versions(bad, "1.1.0"), 0)
            self.assertEqual(te.compare_versions("1.1.0", bad), 0)
            self.assertEqual(te.compare_versions(bad, bad), 0)

    def test_fetch_latest_update_release_fallback_and_http_headers(self):
        # 1) Releases JSON success
        release_payload = json.dumps({
            "tag_name": "v1.2.0",
            "html_url": "https://github.com/richardwoods089/lowgrav/releases/tag/v1.2.0",
        })
        with mock.patch.object(te, "_http_get_text", return_value=release_payload) as m_get:
            info = te.fetch_latest_update()
        self.assertEqual(info["latest_version"], "1.2.0")
        self.assertIsNone(info["latest_sha"])
        self.assertEqual(info["source"], "release")
        self.assertEqual(info["url"], "https://github.com/richardwoods089/lowgrav/releases/tag/v1.2.0")
        m_get.assert_called_once_with(te.UPDATE_RELEASES_API_URL)

        # 2) Fallback to raw te.py when releases API raises
        raw_src = '#!/usr/bin/env python3\nVERSION = "1.3.0"\nDEFAULTS = {}\n'
        def _side_effect(url):
            if url == te.UPDATE_RELEASES_API_URL:
                raise urllib.error.URLError("404 no release")
            return raw_src
        with mock.patch.object(te, "_http_get_text", side_effect=_side_effect):
            info_raw = te.fetch_latest_update()
        self.assertEqual(info_raw["latest_version"], "1.3.0")
        self.assertIsNone(info_raw["latest_sha"])
        self.assertEqual(info_raw["source"], "raw")
        self.assertEqual(info_raw["url"], te.UPDATE_REPO_URL)

        # 3) Both fail -> raises
        with mock.patch.object(te, "_http_get_text", side_effect=OSError("offline")):
            with self.assertRaises(RuntimeError):
                te.fetch_latest_update()

        # 4) Verify User-Agent, Accept, GET method, no Authorization, and timeout via urlopen
        captured = {}
        class _FakeResp:
            def __enter__(self): return self
            def __exit__(self, *a): return False
            def read(self): return b'{"tag_name":"v1.4.0"}'
        def _fake_urlopen(req, timeout=None):
            captured["req"] = req
            captured["timeout"] = timeout
            return _FakeResp()
        with mock.patch.object(urllib.request, "urlopen", side_effect=_fake_urlopen):
            text = te._http_get_text(te.UPDATE_RELEASES_API_URL)
        self.assertIn("v1.4.0", text)
        self.assertEqual(captured["timeout"], te.UPDATE_TIMEOUT_S)
        req = captured["req"]
        self.assertEqual(req.get_method(), "GET")
        self.assertEqual(req.get_header("User-agent"), f"Lowgrav/{te.VERSION}")
        self.assertEqual(req.get_header("Accept"), "application/vnd.github+json")
        self.assertIsNone(req.get_header("Authorization"))

    def test_update_cache_freshness_stale_and_force(self):
        # Missing or corrupt cache returns {}
        self.assertEqual(te.load_update_cache(self.store), {})
        te.update_cache_path(self.store).write_text("{corrupt json", encoding="utf-8")
        self.assertEqual(te.load_update_cache(self.store), {})

        calls = []
        def _fetcher():
            calls.append(1)
            return {"latest_version": "1.2.0", "latest_sha": None, "source": "release", "url": te.UPDATE_REPO_URL}

        t0 = 1_700_000_000.0
        r1 = te.check_for_update(self.store, now_ts=t0, fetcher=_fetcher)
        self.assertEqual(len(calls), 1)
        self.assertTrue(r1["checked"])
        self.assertFalse(r1["from_cache"])
        self.assertTrue(r1["update_available"])
        self.assertEqual(r1["latest_version"], "1.2.0")

        # Fresh cache (< 86400s): zero fetcher calls
        r2 = te.check_for_update(self.store, now_ts=t0 + 3600, fetcher=_fetcher)
        self.assertEqual(len(calls), 1)
        self.assertTrue(r2["from_cache"])
        self.assertFalse(r2["checked"])
        self.assertTrue(r2["update_available"])

        # Force bypasses fresh cache
        r3 = te.check_for_update(self.store, force=True, now_ts=t0 + 3605, fetcher=_fetcher)
        self.assertEqual(len(calls), 2)
        self.assertFalse(r3["from_cache"])
        self.assertTrue(r3["checked"])

        # Stale cache (>= 86400s): calls fetcher again
        r4 = te.check_for_update(self.store, now_ts=t0 + 3605 + 86400, fetcher=_fetcher)
        self.assertEqual(len(calls), 3)
        self.assertFalse(r4["from_cache"])
        self.assertTrue(r4["checked"])

        # Future last_check (clock skew, negative age): must not count as fresh
        t_skew = t0 + 3605 + 86400 + 100
        te.save_update_cache(self.store, {
            "last_check": t_skew + 3600.0,
            "latest_version": "1.2.0",
            "latest_sha": None,
            "notified_for": None,
        })
        r5 = te.check_for_update(self.store, now_ts=t_skew, fetcher=_fetcher)
        self.assertEqual(len(calls), 4)
        self.assertFalse(r5["from_cache"])
        self.assertTrue(r5["checked"])

    def test_update_notify_once_per_version_and_renotify_on_newer(self):
        class TtyStringIO(io.StringIO):
            def isatty(self): return True

        version_box = {"ver": "1.2.0"}
        calls = []
        def _fetcher():
            calls.append(version_box["ver"])
            return {"latest_version": version_box["ver"], "latest_sha": None, "source": "release", "url": te.UPDATE_REPO_URL}

        t0 = 1_700_000_000.0
        # Non-tty stdout: silent and zero fetcher calls
        out_plain, err_plain = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out_plain), contextlib.redirect_stderr(err_plain):
            te.maybe_show_update_notice(self.store, now_ts=t0, fetcher=_fetcher)
        self.assertEqual(err_plain.getvalue(), "")
        self.assertEqual(len(calls), 0)

        # First TTY call: notifies once for 1.2.0
        out1, err1 = TtyStringIO(), TtyStringIO()
        with mock.patch.dict(os.environ, {"NO_COLOR": "1"}), \
             contextlib.redirect_stdout(out1), contextlib.redirect_stderr(err1):
            te.maybe_show_update_notice(self.store, now_ts=t0, fetcher=_fetcher)
        self.assertIn("LOWGRAV UPDATE AVAILABLE", err1.getvalue())
        self.assertIn(f"{te.VERSION} -> 1.2.0", err1.getvalue())
        self.assertEqual(te.load_update_cache(self.store).get("notified_for"), "1.2.0")

        # Second TTY call (cached) and third TTY call (stale, still 1.2.0): silent
        out2, err2 = TtyStringIO(), TtyStringIO()
        with contextlib.redirect_stdout(out2), contextlib.redirect_stderr(err2):
            te.maybe_show_update_notice(self.store, now_ts=t0 + 100, fetcher=_fetcher)
        self.assertEqual(err2.getvalue(), "")
        out3, err3 = TtyStringIO(), TtyStringIO()
        with contextlib.redirect_stdout(out3), contextlib.redirect_stderr(err3):
            te.maybe_show_update_notice(self.store, now_ts=t0 + 90000, fetcher=_fetcher)
        self.assertEqual(err3.getvalue(), "")
        self.assertEqual(len(calls), 2)

        # Newer version 1.3.0 after cache expires: notifies again
        version_box["ver"] = "1.3.0"
        out4, err4 = TtyStringIO(), TtyStringIO()
        with mock.patch.dict(os.environ, {"NO_COLOR": "1"}), \
             contextlib.redirect_stdout(out4), contextlib.redirect_stderr(err4):
            te.maybe_show_update_notice(self.store, now_ts=t0 + 180000, fetcher=_fetcher)
        self.assertIn("LOWGRAV UPDATE AVAILABLE", err4.getvalue())
        self.assertIn(f"{te.VERSION} -> 1.3.0", err4.getvalue())
        self.assertEqual(te.load_update_cache(self.store).get("notified_for"), "1.3.0")

    def test_update_toggle_off_makes_zero_network_calls(self):
        class TtyStringIO(io.StringIO):
            def isatty(self): return True

        fetcher = mock.Mock(side_effect=AssertionError("fetcher must not be called when disabled"))
        # Disabled via env
        out, err = TtyStringIO(), TtyStringIO()
        with mock.patch.dict(os.environ, {"TE_UPDATE_NOTIFICATIONS": "off"}), \
             contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            res = te.check_for_update(self.store, manual=False, fetcher=fetcher)
            te.maybe_show_update_notice(self.store, fetcher=fetcher)
        self.assertFalse(res["notifications_enabled"])
        self.assertFalse(res["checked"])
        self.assertIsNone(res["error"])
        self.assertEqual(err.getvalue(), "")
        fetcher.assert_not_called()

        # Disabled via config
        self.store.cfg["update_notifications"] = False
        self.store.save_cfg_atomic()
        out2, err2 = TtyStringIO(), TtyStringIO()
        with contextlib.redirect_stdout(out2), contextlib.redirect_stderr(err2):
            res2 = te.check_for_update(self.store, manual=False, fetcher=fetcher)
            te.maybe_show_update_notice(self.store, fetcher=fetcher)
        self.assertFalse(res2["notifications_enabled"])
        self.assertFalse(res2["checked"])
        self.assertEqual(err2.getvalue(), "")
        fetcher.assert_not_called()

    def test_update_offline_silent_and_backoff_cache(self):
        class TtyStringIO(io.StringIO):
            def isatty(self): return True

        # Seed prior cached state to verify preservation on failure
        te.save_update_cache(self.store, {
            "last_check": 100.0,
            "latest_version": "1.1.0",
            "latest_sha": None,
            "notified_for": "1.1.0",
        })
        fetcher = mock.Mock(side_effect=urllib.error.URLError("offline"))
        t_fail = 100.0 + 90000.0
        out, err = TtyStringIO(), TtyStringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            te.maybe_show_update_notice(self.store, now_ts=t_fail, fetcher=fetcher)
        self.assertEqual(err.getvalue(), "")
        self.assertEqual(fetcher.call_count, 1)
        cached = te.load_update_cache(self.store)
        self.assertEqual(cached["last_check"], t_fail)
        self.assertEqual(cached["latest_version"], "1.1.0")
        self.assertEqual(cached["notified_for"], "1.1.0")
        # Subsequent call within 24h backs off (no second fetcher call)
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            te.maybe_show_update_notice(self.store, now_ts=t_fail + 60.0, fetcher=fetcher)
        self.assertEqual(fetcher.call_count, 1)

    def test_render_update_notice_plain_and_color(self):
        plain = te.render_update_notice("1.1.0", "1.2.0", color=False)
        lines = plain.splitlines()
        self.assertEqual(len(lines), 3)
        self.assertIn("\u2588", plain)
        self.assertIn("T", lines[1])
        self.assertIn("LOWGRAV UPDATE AVAILABLE", plain)
        self.assertIn("1.1.0 -> 1.2.0", plain)
        self.assertIn("git pull", plain)
        self.assertIn(te.UPDATE_REPO_URL, plain)
        self.assertNotIn("\033[", plain)

        colored = te.render_update_notice("1.1.0", "1.2.0", color=True)
        self.assertIn("\033[38;5;220m", colored)
        self.assertIn("\033[0m", colored)
        self.assertIn("LOWGRAV UPDATE AVAILABLE", colored)
        self.assertIn("1.1.0 -> 1.2.0", colored)

    def test_manual_update_check_cli_force_toggle_off_and_offline(self):
        base = ["--repo", str(self.repo), "--state-dir", str(self.store.dir), "update-check"]
        newer = {"latest_version": "1.2.0", "latest_sha": None, "source": "release", "url": te.UPDATE_REPO_URL}
        with mock.patch.object(te, "fetch_latest_update", return_value=newer) as m_fetch:
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                rc = te.main(base + ["--force"])
        self.assertEqual(rc, 0)
        txt = out.getvalue()
        self.assertIn(f"current: {te.VERSION}", txt)
        self.assertIn("latest: 1.2.0", txt)
        self.assertIn("update available", txt)
        self.assertIn("notifications: on", txt)
        self.assertIn("git pull", txt)
        self.assertIn(te.UPDATE_REPO_URL, txt)
        self.assertEqual(m_fetch.call_count, 1)

        # Without --force, uses fresh cache (no network call)
        with mock.patch.object(te, "fetch_latest_update", side_effect=AssertionError("should use cache")):
            out_cached = io.StringIO()
            with contextlib.redirect_stdout(out_cached):
                rc = te.main(base)
        self.assertEqual(rc, 0)
        self.assertIn("latest: 1.2.0", out_cached.getvalue())

        # Toggle off via env still runs manual update-check and prints explicit notifications off
        same = {"latest_version": te.VERSION, "latest_sha": None, "source": "release", "url": te.UPDATE_REPO_URL}
        with mock.patch.dict(os.environ, {"TE_UPDATE_NOTIFICATIONS": "off"}), \
             mock.patch.object(te, "fetch_latest_update", return_value=same) as m_fetch2:
            out_off = io.StringIO()
            with contextlib.redirect_stdout(out_off):
                rc = te.main(base + ["--force"])
        self.assertEqual(rc, 0)
        self.assertEqual(m_fetch2.call_count, 1)
        self.assertIn("up to date", out_off.getvalue())
        self.assertIn("notifications off", out_off.getvalue().lower())

        # Offline manual check exits 0 and reports check failed
        fresh_state = Path(self.tmp.name) / "state_offline"
        with mock.patch.object(te, "fetch_latest_update", side_effect=OSError("no route")):
            out_err = io.StringIO()
            with contextlib.redirect_stdout(out_err):
                rc = te.main(["--repo", str(self.repo), "--state-dir", str(fresh_state), "update-check", "--force"])
        self.assertEqual(rc, 0)
        self.assertIn("latest: unknown", out_err.getvalue())
        self.assertIn("check failed", out_err.getvalue())

    def test_update_notifications_settings_registry_and_config_list(self):
        self.assertIn("update_notifications", te.FEATURES_BY_KEY)
        self.assertTrue(te.DEFAULTS["update_notifications"])
        self.assertEqual(te.FEATURES_BY_KEY["update_notifications"]["label"], "Update Notifications")
        html_page = te.render_settings_html(self.store)
        self.assertIn("update_notifications", html_page)
        self.assertIn("Update Notifications", html_page)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = te.main(["--repo", str(self.repo), "--state-dir", str(self.store.dir), "config", "list"])
        self.assertEqual(rc, 0)
        self.assertIn("update_notifications=true (default: true)", out.getvalue())

    def test_update_notice_after_finish_tty_integration(self):
        class TtyStringIO(io.StringIO):
            def isatty(self): return True

        newer = {"latest_version": "1.2.5", "latest_sha": None, "source": "release", "url": te.UPDATE_REPO_URL}
        out, err = TtyStringIO(), TtyStringIO()
        with mock.patch.dict(os.environ, {"NO_COLOR": "1"}), \
             mock.patch.object(te, "fetch_latest_update", return_value=newer), \
             contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = te.main(["--repo", str(self.repo), "--state-dir", str(self.store.dir),
                          "finish", "--task-id", "t-upd-1", "--success", "1", "--turns", "2", "--tokens", "400"])
        self.assertEqual(rc, 0)
        self.assertEqual(json.loads(out.getvalue())["task_id"], "t-upd-1")
        self.assertIn("LOWGRAV UPDATE AVAILABLE", err.getvalue())
        self.assertIn(f"{te.VERSION} -> 1.2.5", err.getvalue())
        self.assertIn(te.UPDATE_REPO_URL, err.getvalue())

        # Second interactive finish for same version does not nag again
        out2, err2 = TtyStringIO(), TtyStringIO()
        with mock.patch.dict(os.environ, {"NO_COLOR": "1"}), \
             mock.patch.object(te, "fetch_latest_update", side_effect=AssertionError("cached")), \
             contextlib.redirect_stdout(out2), contextlib.redirect_stderr(err2):
            rc2 = te.main(["--repo", str(self.repo), "--state-dir", str(self.store.dir),
                           "finish", "--task-id", "t-upd-2", "--success", "1", "--turns", "2", "--tokens", "400"])
        self.assertEqual(rc2, 0)
        self.assertEqual(json.loads(out2.getvalue())["task_id"], "t-upd-2")
        self.assertNotIn("LOWGRAV UPDATE AVAILABLE", err2.getvalue())

    def test_cli_version_flag(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            with self.assertRaises(SystemExit) as cm:
                te.main(["--version"])
        self.assertEqual(cm.exception.code, 0)
        self.assertIn("1.1.0", out.getvalue())
        self.assertIn("Lowgrav", out.getvalue())

if __name__ == "__main__": unittest.main()
