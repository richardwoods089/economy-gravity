import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


class TestLowgravPlugin(unittest.TestCase):
    def test_manifest_valid(self):
        manifest_path = ROOT / "plugin.json"
        self.assertTrue(manifest_path.is_file(), "plugin.json missing")
        data = json.loads(manifest_path.read_text(encoding="utf-8"))
        self.assertEqual(data.get("name"), "lowgrav")
        self.assertEqual(data.get("version"), "1.1.0")
        self.assertEqual(
            data.get("$schema"),
            "https://antigravity.google/schemas/v1/plugin.json",
        )
        logo = data.get("logo") or data.get("icon")
        self.assertTrue(logo, "logo field missing in plugin.json")
        logo_path = (ROOT / logo).resolve()
        self.assertTrue(logo_path.is_file(), f"logo path does not exist: {logo_path}")

    def test_plugin_files_exist(self):
        skill_path = ROOT / "skills" / "lowgrav" / "SKILL.md"
        rules_path = ROOT / "rules" / "AGENTS.md"
        hooks_path = ROOT / "hooks.json"
        wrapper_path = ROOT / "scripts" / "lowgrav-hook.py"

        for p in (skill_path, rules_path, hooks_path, wrapper_path):
            self.assertTrue(p.is_file(), f"missing plugin file: {p}")

        skill_text = skill_path.read_text(encoding="utf-8")
        self.assertIn("name: lowgrav", skill_text)
        self.assertIn("description:", skill_text)

        rules_bytes = len(rules_path.read_bytes())
        self.assertLessEqual(rules_bytes, 2000, f"rules/AGENTS.md too large: {rules_bytes} bytes")

    def test_hooks_json_wires_only_real_events(self):
        hooks_path = ROOT / "hooks.json"
        data = json.loads(hooks_path.read_text(encoding="utf-8"))
        self.assertEqual(set(data.keys()), {"te-telemetry", "te-guard"})

        telemetry = data["te-telemetry"]
        guard = data["te-guard"]
        self.assertEqual(set(telemetry.keys()), {"PostToolUse", "Stop"})
        self.assertEqual(set(guard.keys()), {"PreInvocation", "PreToolUse"})

        post_handlers = telemetry["PostToolUse"][0]["hooks"]
        self.assertEqual(telemetry["PostToolUse"][0]["matcher"], "*")
        self.assertEqual(post_handlers[0]["type"], "command")
        self.assertEqual(post_handlers[0]["timeout"], 5)
        self.assertIn("lowgrav-hook.py", post_handlers[0]["command"])

        stop_handlers = telemetry["Stop"]
        self.assertEqual(stop_handlers[0]["type"], "command")
        self.assertEqual(stop_handlers[0]["timeout"], 5)
        self.assertIn("lowgrav-hook.py", stop_handlers[0]["command"])

        pre_inv_handlers = guard["PreInvocation"]
        self.assertEqual(pre_inv_handlers[0]["type"], "command")
        self.assertEqual(pre_inv_handlers[0]["timeout"], 10)
        self.assertIn("lowgrav-hook.py", pre_inv_handlers[0]["command"])

        pre_tool_handlers = guard["PreToolUse"][0]["hooks"]
        self.assertEqual(guard["PreToolUse"][0]["matcher"], "*")
        self.assertEqual(pre_tool_handlers[0]["type"], "command")
        self.assertEqual(pre_tool_handlers[0]["timeout"], 5)
        self.assertIn("lowgrav-hook.py", pre_tool_handlers[0]["command"])

    def test_hook_wrapper_sample_payload(self):
        wrapper = ROOT / "scripts" / "lowgrav-hook.py"
        with tempfile.TemporaryDirectory() as tmp:
            repo_dir = Path(tmp) / "repo"
            state_dir = Path(tmp) / "state"
            repo_dir.mkdir()
            env = dict(os.environ)
            env["TE_STATE_DIR"] = str(state_dir)
            env.pop("TE_AUX", None)
            payload = {
                "hookEventName": "PostToolUse",
                "conversationId": "conv-plugin-test",
                "toolName": "run_command",
                "args": {"CommandLine": "echo hi"},
                "cwd": str(repo_dir),
            }
            proc = subprocess.run(
                [sys.executable, str(wrapper)],
                input=json.dumps(payload),
                text=True,
                capture_output=True,
                cwd=str(repo_dir),
                env=env,
                timeout=10,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            parsed = json.loads(proc.stdout.strip())
            self.assertIsInstance(parsed, dict)
            tele = state_dir / "telemetry.jsonl"
            self.assertTrue(tele.is_file(), "expected telemetry.jsonl to be written")

    def test_hook_wrapper_fails_open_on_garbage_stdin(self):
        wrapper = ROOT / "scripts" / "lowgrav-hook.py"
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp) / "state"
            env = dict(os.environ)
            env["TE_STATE_DIR"] = str(state_dir)
            env.pop("TE_AUX", None)
            proc = subprocess.run(
                [sys.executable, str(wrapper)],
                input="<<<not valid json at all>>>",
                text=True,
                capture_output=True,
                cwd=tmp,
                env=env,
                timeout=10,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertEqual(proc.stdout.strip(), "{}")

    def test_hook_wrapper_skips_when_te_aux_set(self):
        wrapper = ROOT / "scripts" / "lowgrav-hook.py"
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp) / "state"
            env = dict(os.environ)
            env["TE_STATE_DIR"] = str(state_dir)
            env["TE_AUX"] = "1"
            proc = subprocess.run(
                [sys.executable, str(wrapper)],
                input=json.dumps({"hookEventName": "PostToolUse", "conversationId": "aux"}),
                text=True,
                capture_output=True,
                cwd=tmp,
                env=env,
                timeout=10,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertEqual(proc.stdout.strip(), "{}")
            self.assertFalse((state_dir / "telemetry.jsonl").exists())


if __name__ == "__main__":
    unittest.main()
