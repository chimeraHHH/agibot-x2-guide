"""Loopback-only simulation console. No network or robot clients."""

from __future__ import annotations

import json
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

from . import asr
from .data import ROOT
from .engine import Engine, dump


class Console(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, port, engine):
        self.engine = engine
        super().__init__(("127.0.0.1", port), Handler)


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def reply(self, obj, status=200, mime="application/json", name=None):
        payload = obj if isinstance(obj, bytes) else dump(obj).encode()
        self.send_response(status)
        self.send_header("Content-Type", mime + "; charset=utf-8")
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; style-src 'self' 'unsafe-inline'; frame-ancestors 'none'; object-src 'none'; base-uri 'none'",
        )
        if name:
            self.send_header("Content-Disposition", 'attachment; filename="' + name + '"')
        self.end_headers()
        self.wfile.write(payload)

    def allowed(self):
        port = self.server.server_address[1]
        host = self.headers.get("Host")
        return host in (f"127.0.0.1:{port}", f"localhost:{port}") and self.headers.get(
            "Origin"
        ) in (None, "http://" + host)

    def do_GET(self):
        if not self.allowed():
            return self.reply({"error": "仅限本机同源访问"}, 403)
        path = urlsplit(self.path).path
        engine = self.server.engine
        if path == "/api/health":
            return self.reply({"name": "anna-x2-sim", "pid": os.getpid(), "simulation": True})
        if path == "/api/asr":
            return self.reply({"installed": asr.PYTHON.is_file(), "max_bytes": asr.LIMIT})
        if path == "/api/model":
            return self.reply(
                engine.interpreter.health()
                if engine.interpreter
                else {"provider": "rules", "ready": False}
            )
        if path == "/api/state":
            return self.reply(engine.snapshot())
        if path == "/api/export":
            return self.reply(engine.export(), name="x2-simulation.json")
        if path == "/api/scenarios":
            paths = sorted((ROOT / "scenarios").glob("*.json"))
            if engine.interpreter:
                paths.append(ROOT / "config_tests" / "stylist.json")
            return self.reply({p.stem: json.loads(p.read_text(encoding="utf8")) for p in paths})
        if path == "/api/demo":
            from .data import load_demo

            return self.reply(load_demo())
        assets = {
            "/": ("index.html", "text/html"),
            "/app.js": ("app.js", "text/javascript"),
            "/showroom.js": ("showroom.js", "text/javascript"),
            "/three.bundle.js": ("three.bundle.js", "text/javascript"),
            "/style.css": ("style.css", "text/css"),
            "/icon.svg": ("icon.svg", "image/svg+xml"),
        }
        if path in assets:
            file, mime = assets[path]
            return self.reply((ROOT / "web" / file).read_bytes(), mime=mime)
        self.reply({"error": "资源不存在"}, 404)

    def do_POST(self):
        if not self.allowed():
            return self.reply({"error": "仅限本机同源访问"}, 403)
        if self.path == "/api/asr":
            if self.headers.get_content_type() != "application/octet-stream":
                return self.reply({"error": "请以原始字节发送音频"}, 415)
            try:
                n = int(self.headers.get("Content-Length", "0"))
                if not 0 < n <= asr.LIMIT:
                    return self.reply({"error": "音频须在 4 MiB 以内"}, 413)
                data = self.rfile.read(n)
                if len(data) != n:
                    raise ValueError("音频不完整")
                return self.reply({"text": asr.recognize(data)})
            except ValueError as exc:
                return self.reply({"error": str(exc)}, 400)
        if self.path != "/api/event":
            return self.reply({"error": "未知接口"}, 404)
        if self.headers.get_content_type() != "application/json":
            return self.reply({"error": "需要 JSON"}, 415)
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= 300000:
                raise ValueError("请求长度无效")
            event = json.loads(self.rfile.read(length))
            engine = self.server.engine
            result = engine.dispatch(event)
            payload = {"result": result, **engine.snapshot()}
            self.reply(payload)
        except (ValueError, OverflowError, RecursionError) as exc:
            self.reply({"error": str(exc)}, 400)


def serve(port, file, interpreter=None):
    # Bind before opening persistent state. A second server must never put
    # the active session into restart recovery when its port is occupied.
    with Console(port, None) as server:
        engine = server.engine = Engine(file, interpreter=interpreter)
        print(f"本地模拟台 http://127.0.0.1:{server.server_port}/", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            engine.close()
