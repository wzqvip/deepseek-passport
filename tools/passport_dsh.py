#!/usr/bin/env python3
"""Put DeepSeek Harness questions on the Passport, and send the owner's choice back.

This is the adapter between the Harness (DSH) and the Passport bridge. It runs on the same computer as DSH,
talks to DSH on loopback only, and talks to the bridge the way any other publisher does:

    DSH (127.0.0.1) <-- this adapter --> bridge (LAN, token) <-- device

Two DSH plugin endpoints from wzqvip/dsh-app are used, both read on 2026-11-27 from that repository's
source (packages/dsh-efficiency/src/host/index.js and the vendored dsh-pet runtime):

    GET  /dsh-efficiency/api/pending   {ok, count, items:[{callId, questions:[{id, question, detail,
                                        header, options:[{label, description}], multiSelect}]}]}
    POST /dsh-efficiency/api/answer    {callId, answers:[{id, selected:[label], custom?}]}
    GET  /dsh-pet-7340/work-status     {state, task, ts}; state is thinking, working, result, waiting,
                                        success, error or null

Each pending call becomes its own bridge session, so several questions queue on the device. Only the first
question of a call is shown (the panel holds one); the others are answered as skipped, which DSH accepts as
`selected: []`. A question with no options gets the remote's defaults; "continue", "stop" and "retry" are
sent to the agent as text, and "open" opens the DSH page on this computer and leaves the question waiting.

Usage:

    set DSH_TOKEN=<the token DSH printed at startup>
    set PASSPORT_BRIDGE_TOKEN=<the bridge token>
    python tools/passport_dsh.py --dsh http://127.0.0.1:3080 --bridge http://127.0.0.1:8080

Not yet verified against a running DSH: the shapes above come from its source, and the tests here use a
stand-in server with those shapes.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import webbrowser

# What a default action sends to the agent when the question had no options of its own.
DEFAULT_REPLIES = {"continue": "继续", "stop": "停止", "retry": "重试"}
STATE_MAP = {"thinking": "running", "working": "running", "result": "running", "waiting": "waiting",
             "success": "done", "error": "failed"}
WORK_SESSION = "dsh"


def cut(text, limit: int) -> str:
    """Trim to a UTF-8 byte budget without splitting a character."""
    data = str(text or "").replace("\n", " ").strip().encode("utf-8")[:limit]
    return data.decode("utf-8", errors="ignore")


def session_for(call_id: str) -> str:
    return "dsh:" + cut(call_id, 27)


def work_document(raw: dict) -> dict | None:
    """The DSH work-status as a bridge document, or None when there is nothing to show."""
    state = STATE_MAP.get(raw.get("state") or "", "idle")
    task = cut(raw.get("task") or "DeepSeek Harness", 63)
    return {"session": WORK_SESSION, "task": task, "state": state}


def question_document(item: dict) -> dict:
    """The first question of a pending call as a bridge document."""
    question = (item.get("questions") or [{}])[0]
    document = {
        "session": session_for(item.get("callId", "")),
        "task": cut(question.get("header") or "DeepSeek Harness", 63),
        "state": "waiting",
        "question": cut(question.get("question") or "需要你回答", 95),
        "preview": cut(question.get("detail") or "", 95),
    }
    labels = []
    for option in question.get("options") or []:
        label = option.get("label") if isinstance(option, dict) else option
        label = cut(label, 47)
        if label and label not in labels:
            labels.append(label)
    # Four rows fit. A longer list is cut rather than refused; the rest stay answerable on the computer.
    for index, label in enumerate(labels[:4]):
        document["option" + str(index)] = label
    return document


def dsh_answer(item: dict, result: dict) -> dict | None:
    """Translate the device's choice into DSH's answer body, or None when nothing should be sent."""
    questions = item.get("questions") or []
    if not questions:
        return None
    first = questions[0]
    action, label = result.get("action", ""), result.get("answer", "")
    has_options = bool(first.get("options"))
    entry = {"id": first.get("id")}
    if has_options and not action:
        entry["selected"] = [label]
    elif action == "open":
        return None
    elif action in DEFAULT_REPLIES:
        entry["selected"] = []
        entry["custom"] = DEFAULT_REPLIES[action]
    elif label:
        entry["selected"] = [label] if has_options else []
        if not has_options:
            entry["custom"] = label
    else:
        return None
    # DSH wants exactly one answer per question; the ones the panel could not show are skipped.
    answers = [entry] + [{"id": q.get("id"), "selected": []} for q in questions[1:]]
    return {"callId": item.get("callId"), "answers": answers}


class Http:
    def __init__(self, base: str, token: str):
        self.base, self.token = base.rstrip("/"), token

    def call(self, method: str, path: str, body: dict | None = None) -> dict:
        data = json.dumps(body).encode("utf-8") if body is not None else None
        request = urllib.request.Request(self.base + path, data=data, method=method)
        if self.token:
            request.add_header("Authorization", "Bearer " + self.token)
        if data is not None:
            request.add_header("Content-Type", "application/json")
        with urllib.request.urlopen(request, timeout=10) as response:
            return json.loads(response.read().decode("utf-8") or "{}")


class Adapter:
    def __init__(self, dsh: Http, bridge: Http, log=print, opener=webbrowser.open):
        self.dsh, self.bridge, self.log, self.opener = dsh, bridge, log, opener
        self.published: dict[str, tuple[str, dict]] = {}   # callId -> (question_id, item)
        self.last_work: dict | None = None

    def step(self) -> None:
        self._work_status()
        try:
            pending = self.dsh.call("GET", "/dsh-efficiency/api/pending")
        except (urllib.error.URLError, OSError, ValueError) as error:
            self.log(f"passport_dsh: DSH pending unavailable: {error}")
            return
        items = {i.get("callId"): i for i in pending.get("items") or [] if i.get("callId")}
        for call_id, item in items.items():
            if call_id not in self.published:
                document = question_document(item)
                question_id = self.bridge.call("POST", "/work-status", document).get("question_id", "")
                self.published[call_id] = (question_id, item)
                self.log(f"passport_dsh: on the device: {document['question']}")
        for call_id, (question_id, item) in list(self.published.items()):
            if call_id not in items:
                # Answered somewhere else, on the web page for instance: take it off the device.
                self._retire(call_id, item)
                continue
            try:
                result = self.bridge.call("GET", "/answers?question_id=" + urllib.parse.quote(question_id))
            except urllib.error.HTTPError as error:
                if error.code == 404:
                    self.published.pop(call_id)   # the bridge restarted; publish again next step
                continue
            if not result.get("ready"):
                continue
            body = dsh_answer(item, result)
            if body is None:
                self.opener(self.dsh.base + "/")
                self.published.pop(call_id)       # republished next step, still waiting
                self.log("passport_dsh: opened DSH on this computer; the question stays on the device")
                continue
            try:
                self.dsh.call("POST", "/dsh-efficiency/api/answer", body)
                self.log(f"passport_dsh: answered {call_id}: {result.get('action') or result.get('answer')}")
            except urllib.error.HTTPError as error:
                self.log(f"passport_dsh: DSH refused the answer ({error.code})")
            self._retire(call_id, item)

    def _retire(self, call_id: str, item: dict) -> None:
        self.published.pop(call_id, None)
        document = question_document(item)
        self.bridge.call("POST", "/work-status", {"session": document["session"],
                                                  "task": document["task"], "state": "running"})

    def _work_status(self) -> None:
        try:
            raw = self.dsh.call("GET", "/dsh-pet-7340/work-status")
        except (urllib.error.URLError, OSError, ValueError):
            return
        document = work_document(raw)
        if document != self.last_work:
            self.bridge.call("POST", "/work-status", document)
            self.last_work = document


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--dsh", default=os.environ.get("DSH_URL", "http://127.0.0.1:3080"))
    parser.add_argument("--bridge", default=os.environ.get("PASSPORT_BRIDGE_URL", "http://127.0.0.1:8080"))
    parser.add_argument("--interval", type=float, default=1.0)
    parser.add_argument("--once", action="store_true", help="one step, then exit")
    args = parser.parse_args(argv)
    host = urllib.parse.urlparse(args.dsh).hostname
    if host not in ("127.0.0.1", "localhost", "::1"):
        # DSH treats LAN exposure as remote-code-execution equivalent; this adapter will not help with that.
        parser.error("--dsh must be a loopback address")
    dsh = Http(args.dsh, os.environ.get("DSH_TOKEN", ""))
    bridge = Http(args.bridge, os.environ.get("PASSPORT_BRIDGE_TOKEN", ""))
    adapter = Adapter(dsh, bridge)
    while True:
        try:
            adapter.step()
        except (urllib.error.URLError, OSError) as error:
            print(f"passport_dsh: bridge unavailable: {error}", file=sys.stderr)
        if args.once:
            return 0
        time.sleep(args.interval)


if __name__ == "__main__":
    raise SystemExit(main())
