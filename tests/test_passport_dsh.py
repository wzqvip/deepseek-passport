"""The DSH adapter against a stand-in DSH and a real bridge, both on loopback."""
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import sys
import threading
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import passport_bridge as bridge
import passport_dsh as dsh


class FakeDsh(ThreadingHTTPServer):
    """The shapes read from wzqvip/dsh-app's host plugin, nothing more."""

    def __init__(self):
        self.items, self.answers, self.work = [], [], {"state": "working", "task": "refactor", "ts": 1}
        super().__init__(("127.0.0.1", 0), FakeDshHandler)


class FakeDshHandler(BaseHTTPRequestHandler):
    def _json(self, body, code=200):
        data = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):  # noqa: N802
        assert self.headers.get("Authorization") == "Bearer dsh-test"
        if self.path == "/dsh-efficiency/api/pending":
            self._json({"ok": True, "count": len(self.server.items), "items": self.server.items})
        elif self.path == "/dsh-pet-7340/work-status":
            self._json(self.server.work)
        else:
            self._json({"ok": False}, 404)

    def do_POST(self):  # noqa: N802
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.answers.append(body)
        self.server.items = [i for i in self.server.items if i["callId"] != body["callId"]]
        self._json({"ok": True})

    def log_message(self, *args):
        pass


class Provider:
    def transcribe(self, wav):
        return ""

    def speak(self, text):
        return b""


class PureTests(unittest.TestCase):
    ITEM = {"callId": "call-1", "questions": [
        {"id": "q1", "question": "Apply the patch?", "header": "refactor", "detail": "3 files",
         "options": [{"label": "Apply"}, {"label": "Skip"}]},
        {"id": "q2", "question": "Also run tests?", "options": [{"label": "Yes"}]}]}

    def test_first_question_becomes_one_session(self):
        document = dsh.question_document(self.ITEM)
        self.assertEqual(document["session"], "dsh:call-1")
        self.assertEqual((document["option0"], document["option1"]), ("Apply", "Skip"))
        self.assertEqual(document["preview"], "3 files")
        bridge.validate_status(document)

    def test_label_answer_skips_the_questions_not_shown(self):
        body = dsh.dsh_answer(self.ITEM, {"answer": "Skip", "action": ""})
        self.assertEqual(body["answers"], [{"id": "q1", "selected": ["Skip"]}, {"id": "q2", "selected": []}])

    def test_open_question_uses_defaults_and_sends_text(self):
        item = {"callId": "c", "questions": [{"id": "q", "question": "What next?"}]}
        self.assertNotIn("option0", dsh.question_document(item))
        self.assertEqual(dsh.dsh_answer(item, {"answer": "继续", "action": "continue"})["answers"],
                         [{"id": "q", "selected": [], "custom": "继续"}])
        self.assertIsNone(dsh.dsh_answer(item, {"answer": "在电脑上打开", "action": "open"}))

    def test_states_and_long_text(self):
        self.assertEqual(dsh.work_document({"state": "thinking", "task": "t"})["state"], "running")
        self.assertEqual(dsh.work_document({"state": None})["state"], "idle")
        self.assertEqual(dsh.work_document({"state": "error", "task": "t"})["state"], "failed")
        self.assertLessEqual(len(dsh.cut("中" * 80, 63).encode()), 63)

    def test_refuses_a_lan_dsh(self):
        with self.assertRaises(SystemExit):
            dsh.main(["--dsh", "http://192.168.1.5:3080", "--once"])


class EndToEndTests(unittest.TestCase):
    def setUp(self):
        self.fake = FakeDsh()
        self.bridge = bridge.BridgeServer(("127.0.0.1", 0), Provider(), "bridge-test", status_file=None)
        for server in (self.fake, self.bridge):
            threading.Thread(target=server.serve_forever, daemon=True).start()
        self.opened = []
        self.adapter = dsh.Adapter(
            dsh.Http("http://127.0.0.1:%d" % self.fake.server_address[1], "dsh-test"),
            dsh.Http("http://127.0.0.1:%d" % self.bridge.server_address[1], "bridge-test"),
            log=lambda *_: None, opener=self.opened.append)
        self.device = self.adapter.bridge

    def tearDown(self):
        for server in (self.fake, self.bridge):
            server.shutdown()
            server.server_close()

    def test_question_round_trip_and_queue(self):
        self.fake.items = [
            {"callId": "a", "questions": [{"id": "qa", "question": "Apply?", "options": [{"label": "Apply"}]}]},
            {"callId": "b", "questions": [{"id": "qb", "question": "What next?"}]}]
        self.adapter.step()
        shown = self.device.call("GET", "/work-status")
        self.assertEqual(shown["session"], "dsh:a")
        self.assertEqual(shown["pending"], 1)
        self.device.call("POST", "/answer", {"question_id": shown["question_id"], "answer": "Apply"})
        self.adapter.step()
        self.assertEqual(self.fake.answers[0], {"callId": "a", "answers": [{"id": "qa", "selected": ["Apply"]}]})
        shown = self.device.call("GET", "/work-status")
        self.assertEqual(shown["session"], "dsh:b")
        self.assertEqual(shown["action0"], "continue")
        # "open" does not answer: it opens DSH here and the question comes back.
        self.device.call("POST", "/answer", {"question_id": shown["question_id"], "action": "open"})
        self.adapter.step()
        self.assertEqual(len(self.opened), 1)
        self.assertEqual(len(self.fake.answers), 1)
        self.adapter.step()
        shown = self.device.call("GET", "/work-status")
        self.assertEqual(shown["session"], "dsh:b")
        self.device.call("POST", "/answer", {"question_id": shown["question_id"], "action": "continue"})
        self.adapter.step()
        self.assertEqual(self.fake.answers[1]["answers"], [{"id": "qb", "selected": [], "custom": "继续"}])

    def test_answered_elsewhere_leaves_the_device(self):
        self.fake.items = [{"callId": "a", "questions": [{"id": "qa", "question": "Apply?",
                                                          "options": [{"label": "Apply"}]}]}]
        self.adapter.step()
        self.fake.items = []
        self.adapter.step()
        shown = self.device.call("GET", "/work-status")
        self.assertNotEqual(shown.get("state"), "waiting")


if __name__ == "__main__":
    unittest.main()
