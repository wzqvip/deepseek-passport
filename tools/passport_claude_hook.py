#!/usr/bin/env python3
"""Answer Claude Code from the Passport: a command hook that puts its questions on the device.

Claude Code runs this as a command hook. It reads the hook's JSON from stdin, publishes a question to the
Passport bridge, waits for the button press, and prints the decision JSON that Claude Code reads:

    PermissionRequest  "允许 <Tool>?" with a one-line preview of the call, options 允许 (allow) and 拒绝 (deny).
                       allow/deny becomes hookSpecificOutput.decision.behavior.
    PreToolUse         the same question, answered with hookSpecificOutput.permissionDecision. This event fires
                       for every tool call, so give it a narrow matcher; PermissionRequest is the better fit.
    Stop               "Claude 这一轮做完了" with the remote's default actions. continue and retry block the
                       stop ({"decision": "block", "reason": ...}) so Claude keeps going; stop, open or no
                       answer let it stop.
    Notification       a waiting status, no question, no waiting (see NOTIFY_TYPES).

Contract read on 2026-11-27 from https://code.claude.com/docs/en/hooks (sections "Hook input and output",
"PermissionRequest", "PreToolUse decision control", "Stop", "Notification", "Timeouts").

The rule this hook keeps: it never takes the decision away from the human. When the bridge is unreachable,
the question expires, the answer is unrecognised or the wait runs out, it prints nothing and exits 0, which
Claude Code reads as "no decision", so its own prompt stays in charge. It never allows anything on an error.

Environment:

    PASSPORT_BRIDGE_URL     default http://127.0.0.1:8080
    PASSPORT_BRIDGE_TOKEN   the bridge token (never printed)
    PASSPORT_HOOK_TIMEOUT   seconds to wait for a press, default 120. Keep the hook's own `timeout` in
                            settings.json above it, or Claude Code cancels the hook first.

Example settings.json: see docs/assets/deepseek-passport/bridge-protocol.md, "Claude Code hook".
"""
from __future__ import annotations

import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

DEFAULT_BRIDGE = "http://127.0.0.1:8080"
DEFAULT_TIMEOUT_S = 120.0
POLL_S = 0.5
REQUEST_TIMEOUT_S = 5.0
MAX_POLL_FAILURES = 3

PERMISSION_OPTIONS = (("允许", "allow"), ("拒绝", "deny"))
DENY_MESSAGE = "主人在 Passport 上拒绝了这个操作"
STOP_QUESTION = "Claude 这一轮做完了"
STOP_REASONS = {
    "continue": "继续",
    "retry": "主人在 Passport 上选了重试：请把刚才最后一步重新做一遍。",
}
# These two are already on the device as questions (PermissionRequest and Stop). A status for the same
# session would replace the live question, because the bridge keeps one document per session.
NOTIFY_SKIP = {"permission_prompt", "idle_prompt"}
NOTIFY_TYPES = {"elicitation_dialog", "elicitation_url_dialog", "agent_needs_input"}
# allow alone is not enough for these: they need updatedInput carrying the human's answer. Left alone.
INTERACTIVE_TOOLS = {"AskUserQuestion", "ExitPlanMode"}


def cut(text, limit: int) -> str:
    """One line within a UTF-8 byte budget, never splitting a character."""
    line = " ".join(str(text or "").split())
    return line.encode("utf-8")[:limit].decode("utf-8", errors="ignore")


def session_for(payload: dict) -> str:
    """cc:<8 of the session id>, plus the subagent, so two agents in one session do not replace each other."""
    session = "cc:" + cut(payload.get("session_id") or "local", 8)
    if payload.get("agent_id"):
        session += "/" + cut(payload["agent_id"], 8)
    return cut(session, 31)


def task_for(payload: dict) -> str:
    cwd = str(payload.get("cwd") or "").replace("\\", "/").rstrip("/")
    return cut(cwd.rsplit("/", 1)[-1] or "Claude Code", 63)


def tool_summary(tool_name: str, tool_input) -> str:
    """The one thing a person needs to see to decide: the command, the path, the URL."""
    if not isinstance(tool_input, dict):
        return cut(tool_input, 95)
    for key in ("command", "file_path", "notebook_path", "url", "query", "pattern", "path", "description",
                "prompt"):
        value = tool_input.get(key)
        if isinstance(value, str) and value.strip():
            return cut(value, 95)
    try:
        return cut(json.dumps(tool_input, ensure_ascii=False, sort_keys=True), 95)
    except (TypeError, ValueError):
        return ""


def permission_document(payload: dict) -> dict:
    tool = str(payload.get("tool_name") or "tool")
    document = {
        "session": session_for(payload),
        "task": task_for(payload),
        "state": "waiting",
        "question": cut("允许 " + tool + "?", 95),
        "preview": tool_summary(tool, payload.get("tool_input")),
        "selected": 0,
    }
    for index, (label, action) in enumerate(PERMISSION_OPTIONS):
        document["option" + str(index)] = label
        document["action" + str(index)] = action
    return document


def stop_document(payload: dict) -> dict:
    # No options: the bridge adds continue/stop/retry/open, with continue selected.
    return {
        "session": session_for(payload),
        "task": task_for(payload),
        "state": "waiting",
        "question": STOP_QUESTION,
        "preview": cut(payload.get("last_assistant_message") or "", 95),
    }


def notification_document(payload: dict) -> dict | None:
    kind = payload.get("notification_type") or ""
    if kind in NOTIFY_SKIP or kind not in NOTIFY_TYPES:
        return None
    return {"session": session_for(payload), "task": task_for(payload), "state": "waiting",
            "preview": cut(payload.get("message") or payload.get("title") or "", 95)}


def chosen(result: dict, labels: dict) -> str:
    """The action the press picked: the machine name when sent, else the label it belongs to."""
    action = result.get("action") or ""
    if action:
        return action
    return labels.get(result.get("answer") or "", "")


def permission_output(event: str, result: dict) -> dict | None:
    """The documented decision JSON for allow/deny, or None to leave the decision to Claude Code."""
    action = chosen(result, dict(PERMISSION_OPTIONS))
    if action not in ("allow", "deny"):
        return None
    if event == "PermissionRequest":
        decision = {"behavior": action}
        if action == "deny":
            decision["message"] = DENY_MESSAGE
        return {"hookSpecificOutput": {"hookEventName": "PermissionRequest", "decision": decision}}
    output = {"hookEventName": "PreToolUse", "permissionDecision": action}
    if action == "deny":
        output["permissionDecisionReason"] = DENY_MESSAGE
    return {"hookSpecificOutput": output}


def stop_output(result: dict) -> dict | None:
    """continue/retry block the stop so Claude goes on; anything else lets it stop."""
    action = chosen(result, {"继续": "continue", "停止": "stop", "重试": "retry", "在电脑上打开": "open"})
    if action in STOP_REASONS:
        return {"decision": "block", "reason": STOP_REASONS[action]}
    return None


class Bridge:
    def __init__(self, base: str, token: str):
        self.base, self.token = base.rstrip("/"), token

    def call(self, method: str, path: str, body: dict | None = None) -> dict:
        data = json.dumps(body).encode("utf-8") if body is not None else None
        request = urllib.request.Request(self.base + path, data=data, method=method)
        if self.token:
            request.add_header("Authorization", "Bearer " + self.token)
        if data is not None:
            request.add_header("Content-Type", "application/json")
        with urllib.request.urlopen(request, timeout=REQUEST_TIMEOUT_S) as response:
            return json.loads(response.read().decode("utf-8") or "{}")

    def ask(self, document: dict, timeout_s: float, sleep=time.sleep, clock=time.monotonic) -> dict | None:
        """Publish a question and wait for the press. None on timeout, expiry or an unreachable bridge."""
        question_id = self.call("POST", "/work-status", document).get("question_id", "")
        if not question_id:
            return None
        deadline = clock() + timeout_s
        failures = 0
        path = "/answers?question_id=" + urllib.parse.quote(question_id)
        while clock() < deadline:
            try:
                result = self.call("GET", path)
                failures = 0
            except urllib.error.HTTPError as error:
                if error.code == 404:
                    return None   # replaced, expired, or the bridge restarted: the question is gone
                failures += 1
            except (urllib.error.URLError, OSError, ValueError):
                failures += 1
            else:
                if result.get("ready"):
                    return result
            if failures >= MAX_POLL_FAILURES:
                return None
            sleep(POLL_S)
        return None

    def retire(self, document: dict, state: str) -> None:
        """Take the question off the device so a late press cannot answer something already decided."""
        try:
            self.call("POST", "/work-status", {"session": document["session"], "task": document["task"],
                                               "state": state})
        except (urllib.error.URLError, OSError, ValueError):
            pass


def handle(payload: dict, bridge: Bridge, timeout_s: float, sleep=time.sleep, clock=time.monotonic) -> dict | None:
    """One hook event in, the JSON to print out (None prints nothing)."""
    event = payload.get("hook_event_name") or ""
    if event in ("PermissionRequest", "PreToolUse"):
        if payload.get("tool_name") in INTERACTIVE_TOOLS:
            return None
        document = permission_document(payload)
        result = bridge.ask(document, timeout_s, sleep, clock)
        output = permission_output(event, result) if result else None
        # Answered: Claude is working again. Not answered: the question moves to the computer's prompt.
        bridge.retire(document, "running" if output else "waiting")
        return output
    if event == "Stop":
        # stop_hook_active means Claude is already continuing because a Stop hook blocked. The docs guard
        # against a hook that blocks on a condition that never resolves; this one only blocks after a fresh
        # physical press, and stops on timeout or error, so asking again cannot loop without the human.
        # Claude Code's 8-consecutive-continuation cap applies on top.
        document = stop_document(payload)
        result = bridge.ask(document, timeout_s, sleep, clock)
        output = stop_output(result) if result else None
        bridge.retire(document, "running" if output else "done")
        return output
    if event == "Notification":
        document = notification_document(payload)
        if document:
            bridge.call("POST", "/work-status", document)
        return None
    return None


def timeout_from(env) -> float:
    try:
        value = float(env.get("PASSPORT_HOOK_TIMEOUT") or DEFAULT_TIMEOUT_S)
    except ValueError:
        return DEFAULT_TIMEOUT_S
    return max(0.0, value)


def main(stdin=None, stdout=None, env=None) -> int:
    stdin, stdout = stdin or sys.stdin, stdout or sys.stdout
    env = os.environ if env is None else env
    try:
        payload = json.loads(stdin.read() or "{}")
        if not isinstance(payload, dict):
            return 0
        bridge = Bridge(env.get("PASSPORT_BRIDGE_URL") or DEFAULT_BRIDGE, env.get("PASSPORT_BRIDGE_TOKEN", ""))
        output = handle(payload, bridge, timeout_from(env))
    except Exception as error:  # noqa: BLE001 - a broken hook must never decide anything
        # The type only: messages can carry URLs or request details, and never the token.
        print("passport_claude_hook: no decision (" + type(error).__name__ + ")", file=sys.stderr)
        return 0
    if output is not None:
        stdout.write(json.dumps(output, ensure_ascii=False))
        stdout.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
