import json
from http.client import HTTPConnection
from threading import Thread
from unittest.mock import patch

from guide.api import Console
from tests.support import SimCase


class TestApi(SimCase):
    def setUp(self):
        super().setUp()
        self.server = Console(0, self.engine)
        self.thread = Thread(target=self.server.serve_forever, args=(0.01,), daemon=True)
        self.thread.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.thread.join)
        self.addCleanup(self.server.shutdown)

    def request(self, method, path, body=None, **headers):
        c = HTTPConnection(*self.server.server_address, timeout=4)
        try:
            if isinstance(body, dict):
                body = json.dumps(body).encode()
                headers["Content-Type"] = "application/json"
            c.request(method, path, body, headers)
            r = c.getresponse()
            return r.status, r.getheader("Content-Type"), r.read()
        finally:
            c.close()

    def test_local_assets(self):
        self.assertEqual(self.server.server_address[0], "127.0.0.1")
        for path in [
            "/",
            "/app.js",
            "/style.css",
            "/icon.svg",
            "/api/health",
            "/api/state",
            "/api/scenarios",
            "/api/demo",
            "/api/model",
            "/api/asr",
            "/showroom.js",
            "/three.bundle.js",
        ]:
            status, _, content = self.request("GET", path)
            self.assertEqual(status, 200)
            self.assertTrue(content)

    def test_no_foreign_origin_or_unlisted_file(self):
        for headers in [{"Host": "other.invalid"}, {"Origin": "https://other.invalid"}]:
            self.assertEqual(self.request("POST", "/api/event", {"cmd": "end"}, **headers)[0], 403)
        self.assertEqual(self.request("GET", "/guide/engine.py")[0], 404)
        self.assertEqual(self.request("GET", "/.local/shop-8765.sqlite")[0], 404)
        self.assertEqual(self.state["serial"], 0)

    def test_audio_file_only_yields_a_draft(self):
        headers = {"Content-Type": "application/octet-stream"}
        with patch("guide.api.asr.recognize", return_value="确认") as transcribe:
            code, _, text = self.request("POST", "/api/asr", b"audio", **headers)
            self.assertEqual(code, 200)
            self.assertEqual(json.loads(text), {"text": "确认"})
            transcribe.assert_called_once_with(b"audio")
        self.assertEqual(self.state["serial"], 0)
        self.assertIsNone(self.state["nav"])

    def test_refuse_invalid_audio(self):
        headers = {"Content-Type": "application/octet-stream"}
        self.assertEqual(self.request("POST", "/api/asr", {})[0], 415)
        self.assertEqual(self.request("POST", "/api/asr", b"x" * 70, **headers)[0], 400)
        self.assertEqual(self.request("POST", "/api/asr", b"", **headers)[0], 413)
        headers["Origin"] = "https://other.invalid"
        self.assertEqual(self.request("POST", "/api/asr", b"data", **headers)[0], 403)
        self.assertEqual(self.state["serial"], 0)

    def test_refuse_invalid_commands(self):
        for body, status in [
            (b"oops", 415),
            ({"cmd": "move"}, 400),
            ({"cmd": "say", "text": None}, 400),
            ({"cmd": "publish", "base": 1}, 400),
        ]:
            self.assertEqual(self.request("POST", "/api/event", body)[0], status)
        self.assertEqual(
            self.request("POST", "/api/event", b"{", **{"Content-Type": "application/json"})[0], 400
        )
        self.assertEqual(self.state["serial"], 0)

    def test_T30_record_download(self):
        req = {"event_id": "demo", "cmd": "say", "text": "带我去服饰区"}
        r = self.request("POST", "/api/event", req)
        self.assertEqual(json.loads(r[2])["result"]["kind"], "proposal")
        r = self.request("GET", "/api/export")
        snapshot = json.loads(r[2])
        self.assertEqual(snapshot["events"][0]["input"]["text"], req["text"])
        self.assertEqual(snapshot["events"][0]["event_id"], "demo")
        self.assertEqual(snapshot["state"]["pending"], "S1")
        self.assertEqual(snapshot["mode"], "simulation")
