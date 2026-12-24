"""店员手机台与运营看板的服务端。只用标准库，断外网也能用。

- 所有会影响机器人的操作都交给决策线程执行（Service.call），网页线程只读账本。
- PIN 登录；输错多次会锁一分钟。写操作要求自定义请求头，别的网站冒充不了。
- 资料更新先放暂存区检查，确认后才启用；旧版本自动留底，可以一键退回。
"""

from __future__ import annotations

import csv
import hashlib
import hmac
import io
import json
import secrets
import shutil
import threading
import time
from collections import deque
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, unquote, urlparse

from .. import kb as kbmod
from ..ledger import STATE_NAME, day_start
from .. import skills, tables
from ..ops import doctor, report, stats

HERE = Path(__file__).parent
STAFF = {"order", "ticket", "pause", "resume", "stop", "go", "quiet", "open", "say", "volume", "locate", "stand", "stock", "coupon", "note", "finish", "ask", "place_ok", "setup", "skill"}
PAGES = {"/": "app.html", "/board": "board.html", "/setup": "setup.html"}
PARTS = {"/base.css": "text/css; charset=utf-8", "/base.js": "text/javascript; charset=utf-8"}
TEMPLATE = HERE.parents[1] / "docs/机器人/店方资料模板.xlsx"
SHEETS = {"店方资料.xlsx", "商品.csv", "问答.csv", "设施.csv", "商户.csv", "活动.csv", "读法.csv", "库存.csv"}
MAX_BODY = 8 << 20


class Denied(Exception):
    def __init__(self, code, why):
        super().__init__(why)
        self.code, self.why = code, why


class Web:
    def __init__(self, sv, home, port=8080, host="0.0.0.0", store=None):
        self.sv, self.home = sv, Path(home)
        self.store = Path(store) if store else self.home / "store"
        self.stage, self.old = self.home / "staging", self.home / "store_history"
        staff = sv.site.get("staff", {})
        self.pins = {str(staff["pin"]): "staff"} if staff.get("pin") else {}
        if staff.get("view_pin"):
            self.pins[str(staff["view_pin"])] = "view"
        self.tokens = {k: v for k, v in (sv.led.get("web_tokens") or {}).items() if v["until"] > time.time()}
        self.wrong: deque = deque(maxlen=200)
        self.lock = threading.Lock()
        self.local = threading.local()
        self.cache: dict = {}
        self.staged = None
        web = self

        class Handler(_Handler):
            pass

        Handler.web = web
        self.http = ThreadingHTTPServer((host, port), Handler)
        self.http.daemon_threads = True
        self.port = self.http.server_address[1]

    def start(self):
        threading.Thread(target=self.http.serve_forever, name="web", daemon=True).start()
        return self

    def close(self):
        self.http.shutdown()
        self.http.server_close()

    # ---- 登录 ----
    def login(self, pin, name, ip):
        now = time.time()
        recent = [t for t, who in self.wrong if now - t < 60]
        if sum(1 for t, who in self.wrong if who == ip and now - t < 60) >= 5 or len(recent) >= 30:
            raise Denied(429, "输错太多次，请一分钟后再试")
        role = next((r for p, r in self.pins.items() if hmac.compare_digest(p.encode(), str(pin).encode())), None)
        if not role:
            self.wrong.append((now, ip))
            raise Denied(403, "口令不对")
        token = secrets.token_urlsafe(24)
        self.tokens[_mark(token)] = {"role": role, "name": str(name or "店员")[:12], "until": now + 16 * 3600}
        self.sv.call("remember", tokens=self.tokens)
        return token, self.tokens[_mark(token)]

    def who(self, cookie):
        c = SimpleCookie()
        try:
            c.load(cookie or "")
        except Exception:
            return None
        t = self.tokens.get(_mark(c["x2shop"].value)) if "x2shop" in c else None
        return t if t and t["until"] > time.time() else None

    # ---- 读 ----
    def state(self, after=0):
        led = self.sv.led.reader()
        try:
            today = day_start(led.wall())
            tickets = led.tickets()
            orders = [o for o in led.orders(since=today - 86400) if o["state"] in ("confirmed", "paid") or (o["created"] >= today and o["updated"] > led.wall() - 1800)]
            talk = led.events(("heard", "said", "ignored", "ticket_open", "nav_start", "nav_end", "manual_on", "fault_on", "greet"), since=led.wall() - 7200, limit=40)
            return {**self.sv.snapshot, "tickets": tickets, "orders": [{**o, "state_name": STATE_NAME[o["state"]]} for o in orders][::-1], "talk": talk,
                    "points": [{"id": k, "name": p["name"], "kind": p.get("kind", ""), "marked": p.get("x") is not None} for k, p in self.sv.site["points"].items() if p.get("kind") != "way"], "now": led.wall()}
        finally:
            self._done(led)

    def _done(self, led):
        if led is not self.sv.led:
            led.db.close()

    def kpi(self, span):
        now = self.sv.led.wall()
        if span == "all":
            a, b = 0, now + 1
        elif span.endswith("d") and span[:-1].isdigit():
            a, b = day_start(now) - 86400 * (int(span[:-1]) - 1), now + 1
        else:
            a, b = stats.day_range(span) if len(span) == 10 else (day_start(now), now + 1)
        key, hit = (a, round(b, -1)), self.cache.get("kpi")
        if hit and hit[0] == key and time.time() - hit[1] < 5:
            return hit[2]
        led = self.sv.led.reader()
        try:
            k = stats.kpi(led, a, b, self.sv.site.get("cost"))
            k["segments"] = [[round(x, 1), round(y, 1), m] for x, y, m in stats.segments(led, a, b)]
            k["exceptions"] = stats.exceptions(led, a, b, report.points(self.sv.site))[-200:]
            k["days"], k["names"], k["demo"] = stats.days(led), {i.sku: i.name for i in self.sv.kb.items.values()}, self.sv.kb.demo
            k["modes"], k["rows"] = stats.MODES, report.rows(k)
            k["demo"] = k["demo"] or k["sim"]
        finally:
            self._done(led)
        self.cache["kpi"] = (key, time.time(), k)
        return k

    def items(self):
        led = self.sv.led.reader()
        try:
            return [{"sku": i.sku, "name": i.name, "category": i.category, "price": i.price, "sale": i.sale, "on": i.on, "spot": self.sv.site["points"].get(i.spot, {}).get("name", ""),
                     "sizes": {s: led.stock(i.sku, s) for s in i.sizes}} for i in self.sv.kb.items.values()]
        finally:
            self._done(led)

    def export(self, what, span):
        a, b = stats.day_range(span) if len(span) == 10 else (0, 1e18)
        led = self.sv.led.reader()
        try:
            if what == "report":
                return f"运营日报_{span}.html", "text/html; charset=utf-8", report.html(led, a, b, self.sv.site, self.sv.kb, span).encode()
            rows = report.table(led, what, a, b, self.sv.site)
            f = io.StringIO()
            csv.writer(f).writerows([[_plain(c) for c in r] for r in rows])
            return f"{what}_{span}.csv", "text/csv; charset=utf-8", b"\xef\xbb\xbf" + f.getvalue().encode()
        finally:
            self._done(led)

    # ---- 资料更新 ----
    def put_file(self, name, data):
        """文件叫什么都行，按内容认是哪张表，换成标准文件名存。"""
        name = str(name)
        if Path(name).suffix.lower() not in (".xlsx", ".xls", ".csv", ".txt") or name != Path(name).name or name.startswith("."):
            raise Denied(400, "只收 Excel（.xlsx）或 CSV 文件")
        with self.lock:
            inbox = self.home / "inbox"
            shutil.rmtree(inbox, ignore_errors=True)
            inbox.mkdir(parents=True)
            p = inbox / name
            p.write_bytes(data)
            try:
                want, rows = kbmod.sort_out(p)
            except Exception as e:
                shutil.rmtree(inbox, ignore_errors=True)
                raise Denied(400, f"“{name[:40]}”读不了：{e}"[:200]) from None
            self.stage.mkdir(parents=True, exist_ok=True)
            if rows is None:
                shutil.move(p, self.stage / want)
            else:
                tables.write_csv(self.stage / want, rows)
            shutil.rmtree(inbox, ignore_errors=True)
            return self.check()

    def check(self):
        """把暂存的表和现用的合在一起试读，告诉店员有哪些问题。"""
        names = sorted(p.name for p in self.stage.glob("*") if p.name in SHEETS) if self.stage.exists() else []
        if not names:
            self.staged = None
            return {"files": [], "ok": False}
        trial = self.home / "staging_trial"
        shutil.rmtree(trial, ignore_errors=True)
        trial.mkdir(parents=True)
        if "店方资料.xlsx" not in names:
            for p in self.store.glob("*"):
                if p.is_file():
                    shutil.copy2(p, trial / p.name)
            if "商品.csv" in names and "库存.csv" not in names and kbmod.has_stock(self.stage / "商品.csv"):
                (trial / "库存.csv").unlink(missing_ok=True)  # 新商品表自带件数，旧库存表作废
        for n in names:
            shutil.copy2(self.stage / n, trial / n)
        try:
            new = kbmod.load(trial, self.sv.site)
        except Exception as e:
            self.staged = None
            return {"files": names, "ok": False, "why": f"读不了：{e}"[:200]}
        now, old = {i.sku: i for i in new.on_sale()}, {i.sku: i for i in self.sv.kb.on_sale()}
        diff = {"新增": sorted(now.keys() - old.keys())[:50], "下架": sorted(old.keys() - now.keys())[:50],
                "改价": [f"{s} {old[s].now}→{now[s].now}" for s in sorted(now.keys() & old.keys()) if now[s].now != old[s].now][:50]}
        self.staged = trial if now else None  # 没有可卖的商品就不许启用
        return {"files": names, "ok": bool(now), "why": "" if now else "没有一件上架商品能读出来，请检查表头和内容", "summary": new.summary(), "issues": new.issues[:80], "diff": diff}

    def publish(self, who):
        with self.lock:
            if not self.staged:
                raise Denied(400, "没有检查通过的新资料")
            new = kbmod.load(self.staged, self.sv.site)
            if not new.on_sale():
                raise Denied(400, "新资料里没有上架商品，已保留旧资料")
            stamp = time.strftime("%Y%m%d-%H%M%S")
            self.old.mkdir(parents=True, exist_ok=True)
            if self.store.exists():
                shutil.copytree(self.store, self.old / stamp, dirs_exist_ok=True)
            fresh = bool({"店方资料.xlsx", "商品.csv", "库存.csv"} & {p.name for p in self.stage.glob("*")})
            self._swap(self.staged)
            got = self._reload(new, who, fresh)
            shutil.rmtree(self.stage, ignore_errors=True)
            self.staged = None
            for p in sorted(self.old.iterdir())[:-10]:
                shutil.rmtree(p, ignore_errors=True)
            return got

    def rollback(self, stamp, who):
        with self.lock:
            p = self.old / Path(str(stamp)).name
            if not p.is_dir():
                raise Denied(404, "没有这个旧版本")
            new = kbmod.load(p, self.sv.site)
            self._swap(p)
            return self._reload(new, who)

    def _swap(self, src):
        """整个目录一次换掉，中途断电也只会是新的或旧的，不会半新半旧。"""
        fresh, gone = self.home / "store_new", self.home / "store_gone"
        shutil.rmtree(fresh, ignore_errors=True)
        shutil.rmtree(gone, ignore_errors=True)
        shutil.copytree(src, fresh)
        if self.store.exists():
            self.store.rename(gone)
        fresh.rename(self.store)
        shutil.rmtree(gone, ignore_errors=True)

    def _reload(self, new, who, fresh=False):
        new.source = str(self.store)
        return self.sv.call("reload", kb=new, who=who, fresh=fresh)


def _mark(token):
    """账本里只存凭证的摘要，拿到账本文件也登录不了。"""
    return hashlib.sha256(token.encode()).hexdigest()


def _save_as(name):
    """中文文件名走 filename*；不认它的浏览器退回英文名，不至于存成没有后缀的文件。"""
    return "Content-Disposition", f"attachment; filename=\"shop{Path(name).suffix}\"; filename*=UTF-8''{quote(name)}"


def _plain(c):
    """表格软件会把 = + - @ 开头的内容当公式执行，前面加撇号。"""
    s = str(c)
    return "'" + s if s[:1] in "=+-@\t" and not s.replace(".", "", 1).lstrip("-").isdigit() else s


class _Handler(BaseHTTPRequestHandler):
    web: Web
    protocol_version = "HTTP/1.1"
    timeout = 20

    def log_message(self, *a):
        pass

    # ---- 应答 ----
    def _send(self, code, body, kind="application/json; charset=utf-8", head=()):
        if not isinstance(body, bytes):
            body = json.dumps(body, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        for k, v in head:
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _run(self, fn):
        try:
            fn()
        except Denied as e:
            self._send(e.code, {"ok": False, "why": e.why})
        except (BrokenPipeError, ConnectionResetError, TimeoutError):
            pass
        except Exception as e:
            self._send(500, {"ok": False, "why": f"{type(e).__name__}: {e}"[:200]})

    def _need(self, role=None):
        w = self.web.who(self.headers.get("Cookie"))
        if not w:
            raise Denied(401, "请先登录")
        if role and w["role"] != role:
            raise Denied(403, "这个口令只能查看")
        return w

    def _body(self):
        n = int(self.headers.get("Content-Length") or 0)
        if n > MAX_BODY:
            self.close_connection = True
            raise Denied(413, "文件太大，最多 8MB")
        return self.rfile.read(n)

    # ---- 路由 ----
    def do_GET(self):
        self._run(self._get)

    do_HEAD = do_GET

    def do_POST(self):
        self._run(self._post)

    def _get(self):
        u = urlparse(self.path)
        q = {k: v[0] for k, v in parse_qs(u.query).items()}
        if u.path in PAGES:
            self._send(200, (HERE / PAGES[u.path]).read_bytes(), "text/html; charset=utf-8")
        elif u.path in PARTS:
            self._send(200, (HERE / u.path[1:]).read_bytes(), PARTS[u.path])
        elif u.path == "/api/me":
            w = self.web.who(self.headers.get("Cookie"))
            self._send(200, {"in": bool(w), "role": w and w["role"], "name": w and w["name"], "store": self.web.sv.site.get("store", {}).get("name", "")})
        elif u.path == "/api/state":
            self._need()
            self._send(200, self.web.state())
        elif u.path == "/api/kpi":
            self._need()
            self._send(200, self.web.kpi(q.get("span", "today")))
        elif u.path == "/api/items":
            self._need()
            self._send(200, self.web.items())
        elif u.path == "/api/verify":
            self._need()
            led = self.web.sv.led.reader()
            try:
                ok, n, why = led.verify()
            finally:
                self.web._done(led)
            self._send(200, {"ok": ok, "count": n, "tail": why})
        elif u.path == "/api/store":
            self._need("staff")
            old = sorted((p.name for p in self.web.old.iterdir()), reverse=True) if self.web.old.exists() else []
            self._send(200, {"check": self.web.check(), "history": old[:10], "version": self.web.sv.kb.version, "demo": self.web.sv.kb.demo})
        elif u.path == "/api/template":
            self._need("staff")
            if not TEMPLATE.exists():
                raise Denied(404, "这个安装包里没有带模板")
            self._send(200, TEMPLATE.read_bytes(), "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", [_save_as("店方资料.xlsx")])
        elif u.path == "/api/setup":
            self._need("staff")
            if not self.web.sv.setup:
                raise Denied(404, "这台机器没有打开调试功能")
            self._send(200, self.web.sv.setup.look())
        elif u.path == "/api/doctor":
            self._need("staff")
            self._send(200, doctor.running(self.web.sv, self.web.home))
        elif u.path == "/api/skill":
            self._need("staff")
            runs = self.web.sv.skills.runs if self.web.sv.skills else {}
            self._send(200, runs.get(int(q["run"])) or {} if q.get("run", "").isdigit() else {"skills": skills.table(), "runs": list(runs.values())[::-1]})
        elif u.path == "/api/map.png":
            self._need("staff")
            png = self.web.home / "map.png"
            if not png.exists():
                raise Denied(404, "没有地图图片")
            self._send(200, png.read_bytes(), "image/png")
        elif u.path == "/api/export":
            self._need()
            what = q.get("what", "report")
            if what not in ("report", *report.TABLES):
                raise Denied(404, "没有这张表")
            name, kind, data = self.web.export(what, q.get("span", "all"))
            head = [] if what == "report" else [_save_as(name)]
            self._send(200, data, kind, head)
        else:
            raise Denied(404, "没有这个页面")

    def _post(self):
        path, body = urlparse(self.path), self._body()
        if self.headers.get("X-Shop") != "1":
            raise Denied(403, "请从店员台操作")
        q = {k: v[0] for k, v in parse_qs(path.query).items()}
        if path.path == "/api/file":
            w = self._need("staff")
            return self._send(200, self.web.put_file(unquote(q.get("name", "")), body))
        try:
            data = json.loads(body or b"{}")
        except ValueError:
            raise Denied(400, "内容看不懂") from None
        if path.path == "/api/login":
            token, w = self.web.login(data.get("pin", ""), data.get("name", ""), self.client_address[0])
            return self._send(200, {"ok": True, "role": w["role"], "name": w["name"]}, head=[("Set-Cookie", f"x2shop={token}; Path=/; Max-Age=57600; HttpOnly; SameSite=Strict")])
        w = self._need("staff")
        if path.path == "/api/do":
            name, args = data.get("name"), data.get("args") or {}
            if name not in STAFF or not isinstance(args, dict):
                raise Denied(400, "不支持的操作")
            args.pop("who", None)
            return self._send(200, self.web.sv.call(name, who=w["name"], **args))
        if path.path == "/api/publish":
            return self._send(200, self.web.publish(w["name"]))
        if path.path == "/api/rollback":
            return self._send(200, self.web.rollback(data.get("stamp", ""), w["name"]))
        if path.path == "/api/discard":
            shutil.rmtree(self.web.stage, ignore_errors=True)
            return self._send(200, {"ok": True})
        raise Denied(404, "没有这个接口")
