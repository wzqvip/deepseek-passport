<p align="right">
  <a href="bridge-protocol.zh_CN.md">简体中文</a> · <strong>English</strong>
</p>

# Passport Bridge Protocol

Current contract, updated 2026-10-31. Implemented by
[passport_bridge.py](../../../tools/passport_bridge.py) and the device work/speech clients.
The desktop [companion CLI](../../../tools/passport_work_companion.py) publishes real task
status and retrieves answers. It does **not** automatically mirror an existing DeepSeek Harness
Web session. No supported subscription/answer hook for that session has been verified.

## Authentication and deployment

Every endpoint requires `Authorization: Bearer <bridge_token>`. Configure the same secret in device
`bridge_token` and the process environment `PASSPORT_BRIDGE_TOKEN`; do not put it in source or logs.
The bridge defaults to `127.0.0.1`. To serve a physical device, explicitly bind `--host` to a reachable
trusted-LAN address and set device `bridge_url`. Plain HTTP exposes the token and task/audio contents
to network observers: use a trusted LAN or a properly configured HTTPS front end. Never expose the
agent Web server to the LAN just to connect this device.

`--insecure-local` disables authentication only on loopback, for local tests. `--fake` does not bypass
authentication. Provider credentials are separately supplied as `PASSPORT_BRIDGE_KEY`.
No permanent service is installed automatically.

## Work status and answers

`GET /work-status` returns a flat JSON document; `404` means no task has been published, not a
network failure. `POST /work-status` publishes a document from the companion:

```json
{"task":"deploy","state":"waiting","question":"Which branch?",
 "option0":"main","option1":"develop","selected":0}
```

Fields: `task`, `state` (`idle`, `running`, `waiting`, `done`, `failed`), optional `progress` (0–100),
`question`, contiguous `option0` through `option3`, and initial `selected`. Publishing a question
assigns an opaque `question_id`. The device retains that identity, selection and acknowledged state
across duplicate polls. Changed identity/question/options creates a new choice. Settings and setup
pages are not replaced by notifications; an active talk gesture is not interrupted.

Physical confirmation queues a worker request, never performs networking on the input task:

```json
{"question_id":"<opaque-id>","answer":"develop"}
```

`POST /answer` preserves the selected label using JSON escaping. Same question/same answer retries
are idempotent; a conflicting or stale answer returns `409`. On transport failure the device permits
retry for the same current question. Legacy file-backed documents without an ID accept label-only
answers, without the generation protection of published questions.

`GET /answers?question_id=<id>` returns `ready: 0` while waiting and `ready: 1` with `answer` when
available. Results are memory-only (last 64); restarting the bridge loses them. The bridge no longer
writes answers or transcripts to a persistent log by default.

Example companion commands (the token is read from the environment):

```text
python tools/passport_work_companion.py --help
python tools/passport_work_companion.py status --help
python tools/passport_work_companion.py ask --help
python tools/passport_work_companion.py answer --help
```

These interfaces support actual desktop applications that explicitly publish tasks. Automatic DSH
mirroring, durable delivery, free-text voice instructions into that session and remote relay remain
unfinished product requirements; the CLI is not a claim that those features exist.

## Remote defaults and sessions (2026-11-27)

A question published **without options** gets the remote's four defaults, with `selected` 0:

| `action` | Label (shown in Chinese) | Meaning for the receiver |
| --- | --- | --- |
| `continue` | Continue | carry on; the default, so "chime, OK" is the whole common case |
| `stop` | Stop | stop this turn. The device asks for a **second OK** before sending it |
| `retry` | Retry | run the last step again |
| `open` | Open on the computer | open the session on the computer; nothing is sent to the agent |

The device asks for the second press for any of `stop`, `cancel`, `abort`, `deny`, `reject` and
`revert`, whoever published them.

An optional `session` (at most 31 bytes) names the publisher. The bridge keeps one document per
session (eight at most) and serves the **oldest unanswered question** first, adding `pending` with the
number of other sessions waiting; with none waiting, the most recently published session is shown. An
answer may name any session's live `question_id`, and answering wakes held long-polls so the next
question appears at once. Publishers should read their `question_id` from the `POST /work-status`
response, not from `GET`, which may be showing someone else.

[`tools/passport_dsh.py`](../../../tools/passport_dsh.py) is the DeepSeek Harness adapter: it reads
DSH's pending questions and work status on loopback, publishes each pending call as its own session,
and posts the owner's choice back to DSH. Its endpoint shapes come from the `wzqvip/dsh-app` source and
are not yet verified against a running DSH.

## Claude Code hook (2026-11-27)

[`tools/passport_claude_hook.py`](../../../tools/passport_claude_hook.py) is a Claude Code command hook
that makes the device a remote for a Claude Code session. It reads the hook JSON on stdin, publishes
under session `cc:<first 8 characters of the session id>` with the working directory's name as `task`,
and waits for the press by polling `/answers` every 0.5 s:

| Hook event | On the device | Press and hook output |
| --- | --- | --- |
| `PermissionRequest` (or `PreToolUse`) | "Allow <tool>?" in Chinese, a one-line preview of the command, path or URL, options Allow / Deny with actions `allow` / `deny` (Deny needs the second press) | the documented `allow` or `deny` decision |
| `Stop` | "Claude finished this turn" in Chinese, last reply as preview, the four defaults | `continue` and `retry` block the stop so Claude keeps going; `stop`, `open` and no answer let it stop |
| `Notification` | a waiting status, no question, no wait; only for elicitation and `agent_needs_input` types | nothing |

When the bridge is unreachable, the question expires, the press is not recognised or
`PASSPORT_HOOK_TIMEOUT` (default 120 s) passes, the hook prints nothing and exits 0, so Claude Code's
own prompt decides. It never allows anything on an error. The question is taken off the device once
decided or timed out. `permission_prompt` and `idle_prompt` notifications are skipped on purpose: the
bridge keeps one document per session, so a status would replace the live question. The hook asks again
when `stop_hook_active` is set, because it only blocks after a fresh physical press.

Set `PASSPORT_BRIDGE_URL` and `PASSPORT_BRIDGE_TOKEN` in the environment Claude Code starts from, then
add to `.claude/settings.json` (keep each `timeout` above `PASSPORT_HOOK_TIMEOUT`, or Claude Code
cancels the hook first and its answer is lost):

```json
{
  "hooks": {
    "PermissionRequest": [
      {"hooks": [{"type": "command", "timeout": 150,
                  "command": "python3 \"$CLAUDE_PROJECT_DIR\"/tools/passport_claude_hook.py"}]}
    ],
    "Stop": [
      {"hooks": [{"type": "command", "timeout": 150,
                  "command": "python3 \"$CLAUDE_PROJECT_DIR\"/tools/passport_claude_hook.py"}]}
    ],
    "Notification": [
      {"hooks": [{"type": "command", "timeout": 10,
                  "command": "python3 \"$CLAUDE_PROJECT_DIR\"/tools/passport_claude_hook.py"}]}
    ]
  }
}
```

Prefer `PermissionRequest`: it fires only when Claude Code would ask. `PreToolUse` fires for every tool
call and needs a narrow `matcher`. `AskUserQuestion` and `ExitPlanMode` are left to the computer, since
answering them needs the answer text in `updatedInput`. The preview sends the command or path to the
device over the LAN; use a trusted network. Contract source: the
[hooks reference](https://code.claude.com/docs/en/hooks), read 2026-11-27. Verified with a real bridge
on loopback, not yet with a live Claude Code session or on the device.

## Voice uploads

`POST /voice` accepts bounded little-endian PCM16, mono, 16 kHz, including chunked uploads.
The device writes all framing bytes, checks HTTP `202`, parses the complete acceptance response,
and retains its 32-hex `turn_id`. Every upload owns a separate buffer/event/result; overlapping
uploads are rejected with `409` rather than mixing audio. The bridge retains at most 16 turns.
The maximum upload is 60 seconds / 1,920,000 bytes; malformed framing, excessive sizes and deadlines
are rejected. Local silence gating happens **after** bridge audio upload, not before transmission.

`GET /voice/transcript?turn_id=<id>` returns the matching `turn_id`, integer `ready` (0 or 1), and
`text` once ready. The device verifies the ID and polls with a bounded budget while showing a thinking
state. Empty text is not sent to the language model. Legacy no-ID reads are supported by the bridge,
but current firmware requires identified turns; update bridge and firmware together.

## Speech output

`GET /speak?text=<percent-encoded-UTF8>` returns PCM16 little-endian, mono, 16 kHz. Playback and
recording requests are serialized by the speech worker. Output is bounded, odd-byte PCM and transport
errors are failures, and a partially played response does not turn a failed request into success.
Device speech is a bounded prefix of the displayed response; it is not full-response streaming.
Submitting a speech request means **queued**, not audible playback verified.

Device-direct STT/TTS now use separately configured provider fields; see
[voice back ends](voice-backends.md). The bridge is still needed for desktop work integration, and
remains an optional voice transport. Loopback fake-provider integration tests establish protocol
behavior, not live providers, real microphone quality, LAN reachability, or on-device acceptance.
