"""The Claude Code hook: payload to device document, press to hook output, and a real bridge on loopback."""
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import time
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import passport_bridge as bridge
import passport_claude_hook as hook

HOOK = Path(__file__).resolve().parents[1] / "tools" / "passport_claude_hook.py"
TOKEN = "bridge-test"

PERMISSION = {
    "session_id": "0123456789abcdef", "cwd": "/home/me/projects/passport", "permission_mode": "default",
    "hook_event_name": "PermissionRequest", "tool_name": "Bash",
    "tool_input": {"command": "rm -rf build\n  && make", "description": "Clean and build"},
}
STOP = {
    "session_id": "0123456789abcdef", "cwd": "/home/me/projects/passport", "hook_event_name": "Stop",
    "stop_hook_active": False, "last_assistant_message": "Done.\nAll tests pass.",
}


class Provider:
    def transcribe(self, wav):
        return ""

    def speak(self, text):
        return b""


class MappingTests(unittest.TestCase):
    def test_permission_document(self):
        document = hook.permission_document(PERMISSION)
        self.assertEqual(document["session"], "cc:01234567")
        self.assertEqual(document["task"], "passport")
        self.assertEqual(document["question"], "允许 Bash?")
        self.assertEqual(document["preview"], "rm -rf build && make")
        self.assertEqual((document["option0"], document["action0"]), ("允许", "allow"))
        self.assertEqual((document["option1"], document["action1"]), ("拒绝", "deny"))
        bridge.validate_status(document)

    def test_previews_and_limits(self):
        self.assertEqual(hook.tool_summary("Edit", {"file_path": "/a/b.c", "old_string": "x"}), "/a/b.c")
        self.assertEqual(hook.tool_summary("WebFetch", {"url": "https://x.y", "prompt": "p"}), "https://x.y")
        self.assertEqual(hook.tool_summary("mcp__x__y", {"n": 1}), '{"n": 1}')
        long = dict(PERMISSION, tool_name="mcp__" + "长" * 60, cwd="C:\\work\\" + "项" * 40,
                    tool_input={"command": "中" * 200}, agent_id="agent-abcdefghijk")
        document = hook.permission_document(long)
        bridge.validate_status(document)   # every field within the firmware's UTF-8 budgets
        self.assertEqual(document["session"], "cc:01234567/agent-ab")
        self.assertTrue(document["task"].startswith("项"))
        stop = hook.stop_document(dict(STOP, last_assistant_message="完" * 100))
        self.assertNotIn("option0", stop)
        self.assertEqual(bridge.validate_status(stop)["action0"], "continue")
        self.assertEqual(hook.stop_document(STOP)["preview"], "Done. All tests pass.")

    def test_permission_answers(self):
        allow = hook.permission_output("PermissionRequest", {"answer": "允许", "action": "allow"})
        self.assertEqual(allow, {"hookSpecificOutput": {"hookEventName": "PermissionRequest",
                                                        "decision": {"behavior": "allow"}}})
        deny = hook.permission_output("PermissionRequest", {"answer": "拒绝", "action": ""})
        self.assertEqual(deny["hookSpecificOutput"]["decision"]["behavior"], "deny")
        self.assertTrue(deny["hookSpecificOutput"]["decision"]["message"])
        pre = hook.permission_output("PreToolUse", {"action": "deny"})["hookSpecificOutput"]
        self.assertEqual((pre["hookEventName"], pre["permissionDecision"]), ("PreToolUse", "deny"))
        self.assertTrue(pre["permissionDecisionReason"])
        self.assertEqual(hook.permission_output("PreToolUse", {"action": "allow"})["hookSpecificOutput"],
                         {"hookEventName": "PreToolUse", "permissionDecision": "allow"})
        # Anything that is not clearly allow or deny leaves the decision to Claude Code.
        self.assertIsNone(hook.permission_output("PermissionRequest", {"answer": "?", "action": "open"}))
        self.assertIsNone(hook.permission_output("PermissionRequest", {}))

    def test_stop_answers(self):
        self.assertEqual(hook.stop_output({"action": "continue"}), {"decision": "block", "reason": "继续"})
        retry = hook.stop_output({"answer": "重试", "action": ""})
        self.assertEqual(retry["decision"], "block")
        self.assertIn("重新", retry["reason"])
        for result in ({"action": "stop"}, {"action": "open"}, {}):
            self.assertIsNone(hook.stop_output(result))

    def test_notification_does_not_replace_questions(self):
        note = dict(STOP, hook_event_name="Notification", message="MCP wants input",
                    notification_type="elicitation_dialog")
        self.assertEqual(hook.notification_document(note)["state"], "waiting")
        bridge.validate_status(hook.notification_document(note))
        for kind in ("permission_prompt", "idle_prompt", "auth_success"):
            self.assertIsNone(hook.notification_document(dict(note, notification_type=kind)))

    def test_unreachable_bridge_and_bad_input_decide_nothing(self):
        out = io.StringIO()
        env = {"PASSPORT_BRIDGE_URL": "http://127.0.0.1:9", "PASSPORT_BRIDGE_TOKEN": "secret-token"}
        self.assertEqual(hook.main(io.StringIO(json.dumps(PERMISSION)), out, env), 0)
        self.assertEqual(out.getvalue(), "")
        self.assertEqual(hook.main(io.StringIO("not json"), out, env), 0)
        self.assertEqual(out.getvalue(), "")

    def test_interactive_tools_are_left_alone(self):
        class Never:
            def ask(self, *args):
                raise AssertionError("must not publish")
        payload = dict(PERMISSION, tool_name="AskUserQuestion")
        self.assertIsNone(hook.handle(payload, Never(), 1))


class EndToEndTests(unittest.TestCase):
    def setUp(self):
        self.server = bridge.BridgeServer(("127.0.0.1", 0), Provider(), TOKEN, status_file=None)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = "http://127.0.0.1:%d" % self.server.server_address[1]
        self.device = hook.Bridge(self.url, TOKEN)

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()

    def run_hook(self, payload, press=None, timeout="10"):
        """Run the hook as Claude Code does; `press` is posted from the device side once the question shows."""
        pressed = []

        def device():
            deadline = time.monotonic() + 8
            while time.monotonic() < deadline:
                try:
                    shown = self.device.call("GET", "/work-status")
                except Exception:   # noqa: BLE001 - 404 until the hook publishes
                    shown = {}
                if shown.get("question_id") and shown.get("state") == "waiting":
                    pressed.append(shown)
                    self.device.call("POST", "/answer", dict(press, question_id=shown["question_id"]))
                    return
                time.sleep(0.05)

        if press is not None:
            threading.Thread(target=device, daemon=True).start()
        env = dict(os.environ, PASSPORT_BRIDGE_URL=self.url, PASSPORT_BRIDGE_TOKEN=TOKEN,
                   PASSPORT_HOOK_TIMEOUT=timeout)
        done = subprocess.run([sys.executable, str(HOOK)], input=json.dumps(payload), env=env,
                              capture_output=True, text=True, timeout=30)
        self.assertEqual(done.returncode, 0)
        self.assertNotIn(TOKEN, done.stdout + done.stderr)
        return (json.loads(done.stdout) if done.stdout.strip() else None), pressed

    def test_permission_allow_and_deny(self):
        output, pressed = self.run_hook(PERMISSION, {"answer": "允许", "action": "allow"})
        self.assertEqual(pressed[0]["question"], "允许 Bash?")
        self.assertEqual(pressed[0]["session"], "cc:01234567")
        self.assertEqual(output["hookSpecificOutput"]["decision"], {"behavior": "allow"})
        # The decided question leaves the device, so a late press cannot answer it.
        self.assertNotIn("question", self.device.call("GET", "/work-status"))
        output, _ = self.run_hook(dict(PERMISSION, hook_event_name="PreToolUse"),
                                  {"answer": "拒绝", "action": "deny"})
        self.assertEqual(output["hookSpecificOutput"]["permissionDecision"], "deny")

    def test_stop_continue_retry_and_stop(self):
        output, pressed = self.run_hook(STOP, {"answer": "继续", "action": "continue"})
        self.assertEqual(pressed[0]["question"], hook.STOP_QUESTION)
        self.assertEqual(pressed[0]["action0"], "continue")
        self.assertEqual(output, {"decision": "block", "reason": "继续"})
        output, _ = self.run_hook(dict(STOP, stop_hook_active=True), {"answer": "重试", "action": "retry"})
        self.assertEqual(output["decision"], "block")
        output, _ = self.run_hook(STOP, {"answer": "停止", "action": "stop"})
        self.assertIsNone(output)
        self.assertEqual(self.device.call("GET", "/work-status")["state"], "done")

    def test_timeout_emits_no_decision(self):
        started = time.monotonic()
        output, _ = self.run_hook(PERMISSION, timeout="0.6")
        self.assertIsNone(output)
        self.assertLess(time.monotonic() - started, 10)
        self.assertNotIn("question", self.device.call("GET", "/work-status"))
        output, _ = self.run_hook(STOP, timeout="0.6")
        self.assertIsNone(output)

    def test_notification_publishes_without_waiting(self):
        note = dict(STOP, hook_event_name="Notification", message="MCP wants input",
                    notification_type="elicitation_dialog")
        output, _ = self.run_hook(note)
        self.assertIsNone(output)
        shown = self.device.call("GET", "/work-status")
        self.assertEqual((shown["state"], shown["preview"]), ("waiting", "MCP wants input"))


if __name__ == "__main__":
    unittest.main()
