import argparse
import email.utils
import gzip
import json
import re
import mimetypes
import socket
import sys
import threading
import time
import traceback
from http import cookies
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import anilist
import config
import db
import kir_opencode as kir
import news

news.init(db.DATA_DIR)
anilist.init(db.DATA_DIR)

SITE_DIR = config.WEB_DIR
COOKIE = "anikir_session"
COOKIE_FLAGS = "HttpOnly; SameSite=Lax; Path=/" + ("; Secure" if config.SECURE_COOKIE else "")
MAX_BODY = 6_000_000
mimetypes.add_type("image/svg+xml", ".svg")
mimetypes.add_type("text/javascript", ".js")
mimetypes.add_type("image/webp", ".webp")
mimetypes.add_type("text/css", ".css")

HASHED = re.compile(r"^assets/.+-[\w-]{8}\.(js|css)$")
ZIPPABLE = ("text/", "application/json", "image/svg+xml")
_gz_cache = {}
_gz_lock = threading.Lock()
WELCOME = """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>ANIKIR server</title>
<link rel="icon" href="data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 64 64'%3E%3Crect width='64' height='64' rx='15' fill='%23FF5A3C'/%3E%3Cpath d='M17 49 L32 15 L47 49' fill='none' stroke='%23fff' stroke-width='7.5' stroke-linecap='round' stroke-linejoin='round'/%3E%3C/svg%3E">
<style>
:root{color-scheme:dark}*{box-sizing:border-box}
body{margin:0;min-height:100vh;display:grid;place-items:center;background:#0b0b0c;color:#ededef;
font:15px/1.5 "Segoe UI",system-ui,-apple-system,sans-serif;padding:24px}
.c{width:100%;max-width:420px;text-align:center;background:#151517;border:1px solid rgba(255,255,255,.08);
border-top:2px solid #FF5A3C;border-radius:16px;padding:36px 28px}
svg{width:64px;height:64px;display:block;margin:0 auto 18px}
h1{font-size:24px;font-weight:650;margin:0 0 6px;letter-spacing:-.01em}h1 b{color:#FF5A3C;font-weight:650}
p{margin:0;color:#9a9aa2}.st{display:inline-flex;align-items:center;gap:8px;margin:18px 0 22px;padding:6px 12px;
border-radius:999px;background:rgba(52,168,115,.12);color:#5ed39a;font-size:13px}
.st i{width:8px;height:8px;border-radius:50%;background:#34a873;box-shadow:0 0 0 3px rgba(52,168,115,.25)}
a{display:inline-block;background:#FF5A3C;color:#fff;text-decoration:none;font-weight:600;padding:10px 18px;border-radius:10px}
a:hover{background:#ff7458}small{display:block;margin-top:18px;color:#686870;font-size:12px}
</style></head><body><main class="c">
<svg viewBox="0 0 64 64" aria-hidden="true"><rect width="64" height="64" rx="15" fill="#FF5A3C"/><path d="M17 49 L32 15 L47 49" fill="none" stroke="#fff" stroke-width="7.5" stroke-linecap="round" stroke-linejoin="round"/><path d="M29.5 37.2 L29.5 46.3 L37.4 41.75 Z" fill="#fff" stroke="#fff" stroke-width="1.5" stroke-linejoin="round"/></svg>
<h1>Welcome to ANI<b>KIR</b></h1><p>The ANIKIR server is running.</p>
<div class="st"><i></i>Online</div><br>
__LINK__
<small>Up for __UP__</small>
</main></body></html>"""
STARTED = time.time()


def _uptime():
    s = int(time.time() - STARTED)
    d, s = divmod(s, 86400)
    h, s = divmod(s, 3600)
    m = s // 60
    return f"{d}d {h}h" if d else f"{h}h {m}m" if h else f"{m} min"


_fail_lock = threading.Lock()
_share_lock = threading.Lock()
_shares = {}
SHARE_PER_10MIN = 200
_login_fails = {}


def lan_addresses():
    ips = set()
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("10.255.255.255", 1))
        ips.add(s.getsockname()[0])
        s.close()
    except OSError:
        pass
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ips.add(info[4][0])
    except OSError:
        pass
    return sorted(ip for ip in ips if not ip.startswith(("127.", "169.254.")))


class Handler(BaseHTTPRequestHandler):
    server_version = "ANIKIR/1.0"
    timeout = 60
    log_fn = print

    def log_message(self, fmt, *args):
        Handler.log_fn(f"{self._ip()}  {fmt % args}")

    def log_request(self, code="-", size="-"):
        if str(code) == "200" and self.path.startswith("/api/anilist"):
            return
        super().log_request(code, size)

    def _send(self, code, body=b"", ctype="application/json; charset=utf-8", headers=None, gz_key=None):
        zipped = False
        if (len(body) > 1024 and ctype.startswith(ZIPPABLE)
                and "gzip" in (self.headers.get("Accept-Encoding") or "")):
            if gz_key:
                with _gz_lock:
                    hit = _gz_cache.get(gz_key)
                if hit is None:
                    hit = gzip.compress(body, 6)
                    with _gz_lock:
                        if len(_gz_cache) > 64:
                            _gz_cache.clear()
                        _gz_cache[gz_key] = hit
                body = hit
            else:
                body = gzip.compress(body, 5)
            zipped = True
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        if zipped:
            self.send_header("Content-Encoding", "gzip")
        if ctype.startswith(ZIPPABLE):
            self.send_header("Vary", "Accept-Encoding")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "same-origin")
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _json(self, code, obj, headers=None):
        self._send(code, json.dumps(obj).encode(), headers=headers)

    def _body(self):
        n = int(self.headers.get("Content-Length") or 0)
        if n > MAX_BODY:
            raise ValueError("Request too large")
        raw = self.rfile.read(n) if n else b"{}"
        body = json.loads(raw or b"{}")
        if not isinstance(body, dict):
            raise ValueError("Bad request")
        return body

    def _token(self):
        c = cookies.SimpleCookie(self.headers.get("Cookie") or "")
        return c[COOKIE].value if COOKIE in c else None

    def _user(self):
        return db.user_for_token(self._token())

    def _ip(self):
        n = config.TRUST_PROXY
        if n:
            hops = [h.strip() for h in (self.headers.get("X-Forwarded-For") or "").split(",") if h.strip()]
            if hops:
                return hops[-n] if len(hops) >= n else hops[0]
        return self.client_address[0]

    def _same_origin_write(self):
        return self.headers.get("X-ANIKIR") == "1"

    def do_HEAD(self):
        self.do_GET()

    def do_GET(self):
        path = urlparse(self.path).path
        if path.startswith("/api/"):
            return self._api("GET", path)
        return self._static(path)

    def do_POST(self):
        self._api("POST", urlparse(self.path).path)

    def do_PUT(self):
        self._api("PUT", urlparse(self.path).path)

    def _static(self, path):
        if SITE_DIR is None:
            if path in ("/", "/index.html"):
                link = (f'<a href="{config.SITE_URL}">Open ANIKIR</a>' if config.SITE_URL else "")
                html = WELCOME.replace("__LINK__", link).replace("__UP__", _uptime())
                return self._send(200, html.encode(), "text/html; charset=utf-8", {"Cache-Control": "no-store"})
            return self._send(404, b"ANIKIR server: the website is on its own address.", "text/plain; charset=utf-8")
        rel = path.lstrip("/") or "index.html"
        target = (SITE_DIR / rel).resolve()
        if SITE_DIR not in target.parents and target != SITE_DIR:
            return self._send(403, b"Forbidden", "text/plain")
        if target.is_dir():
            target = target / "index.html"
        if not target.is_file():
            if "." in Path(rel).name or not (SITE_DIR / "index.html").is_file():
                return self._send(404, b"Not found", "text/plain")
            target = SITE_DIR / "index.html"
        ctype = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
        if ctype.startswith("text/") or ctype in ("application/json", "image/svg+xml", "text/javascript"):
            ctype += "; charset=utf-8"
        code_file = target.suffix in (".html", ".js", ".css")
        mtime = int(target.stat().st_mtime)
        last_mod = email.utils.formatdate(mtime, usegmt=True)
        since = self.headers.get("If-Modified-Since")
        if code_file and since:
            try:
                if int(email.utils.parsedate_to_datetime(since).timestamp()) >= mtime:
                    return self._send(304, b"", ctype, {"Cache-Control": "no-cache", "Last-Modified": last_mod})
            except (TypeError, ValueError):
                pass
        if HASHED.match(target.relative_to(SITE_DIR).as_posix()):
            cache = "public, max-age=31536000, immutable"
        else:
            cache = "no-cache" if code_file else "public, max-age=3600"
        self._send(200, target.read_bytes(), ctype, {"Cache-Control": cache, "Last-Modified": last_mod},
                   gz_key=(str(target), mtime))

    def _api(self, method, path):
        try:
            if path == "/api/health" and method == "GET":
                return self._json(200, {"ok": True, "app": "ANIKIR", "server": True})

            if path == "/api/login" and method == "POST":
                if not self._same_origin_write():
                    return self._json(403, {"error": "Bad request"})
                ip = self._ip()
                now = time.time()
                with _fail_lock:
                    recent = [t for t in _login_fails.get(ip, []) if now - t < 300]
                    _login_fails[ip] = recent
                if len(recent) >= 8:
                    return self._json(429, {"error": "Too many attempts. Wait 5 minutes and try again."})
                b = self._body()
                token, user = db.login(str(b.get("username", "")), str(b.get("password", "")))
                if not token:
                    with _fail_lock:
                        _login_fails.setdefault(ip, []).append(now)
                    return self._json(401, {"error": "Wrong username or password."})
                ck = f"{COOKIE}={token}; {COOKIE_FLAGS}; Max-Age={db.SESSION_DAYS * 86400}"
                Handler.log_fn(f"{ip}  login: {user['username']}")
                return self._json(200, {"user": user}, {"Set-Cookie": ck})

            if path == "/api/logout" and method == "POST":
                if self._same_origin_write():
                    db.logout(self._token())
                return self._json(200, {"ok": True}, {"Set-Cookie": f"{COOKIE}=; {COOKIE_FLAGS}; Max-Age=0"})

            if path == "/api/news" and method == "GET":
                q = urlparse(self.path).query
                data = news.get_news(force="refresh=1" in q)
                return self._json(200, {"items": data["items"], "updated": data["t"], "errors": data["errors"],
                                        "sources": [f["name"] for f in news.FEEDS]})

            if path == "/api/news/img" and method == "GET":
                qs = parse_qs(urlparse(self.path).query)
                link = (qs.get("link") or [""])[0]
                pic = news.picture(link, small=(qs.get("s") or [""])[0] == "1")
                if not pic:
                    return self._send(404, b"No picture", "text/plain", {"Cache-Control": "private, max-age=600"})
                return self._send(200, pic[0], pic[1], {"Cache-Control": "private, max-age=86400"})

            user = self._user()

            if path == "/api/anilist" and method == "POST":
                if not self._same_origin_write():
                    return self._json(403, {"error": "Bad request"})
                b = self._body()
                try:
                    status, body = anilist.fetch(b.get("query"), b.get("variables"), bool(b.get("fresh")) and bool(user))
                except anilist.AniListError as e:
                    return self._json(e.status, {"errors": [{"message": str(e)}], "busy": e.busy})
                return self._send(status, body, headers={"Cache-Control": "no-store"})

            if path == "/api/anilist/share" and method == "POST":
                if not self._same_origin_write():
                    return self._json(403, {"error": "Bad request"})
                if not user:
                    return self._json(401, {"error": "Sign in first."})
                now = time.time()
                with _share_lock:
                    recent = [t for t in _shares.get(user["id"], []) if t > now - 600]
                    if len(recent) >= SHARE_PER_10MIN:
                        return self._json(429, {"error": "Too many"})
                    _shares[user["id"]] = recent + [now]
                b = self._body()
                try:
                    anilist.share(b.get("query"), b.get("variables"), b.get("answer"))
                except anilist.AniListError as e:
                    return self._json(e.status, {"error": str(e)})
                return self._json(200, {"ok": True})

            if not user:
                return self._json(401, {"error": "Sign in first."})

            if path == "/api/me" and method == "GET":
                return self._json(200, {"user": user})

            if path == "/api/profile" and method == "POST":
                if not self._same_origin_write():
                    return self._json(403, {"error": "Bad request"})
                b = self._body()
                return self._json(200, {"user": db.set_profile(user["id"], str(b.get("display_name", "")), b.get("avatar") or None)})

            if path == "/api/password" and method == "POST":
                if not self._same_origin_write():
                    return self._json(403, {"error": "Bad request"})
                fail_key = f"pw:{user['id']}"
                now = time.time()
                with _fail_lock:
                    recent = [t for t in _login_fails.get(fail_key, []) if now - t < 300]
                    _login_fails[fail_key] = recent
                if len(recent) >= 8:
                    return self._json(429, {"error": "Too many attempts. Wait 5 minutes and try again."})
                b = self._body()
                if not db.change_password(user["id"], str(b.get("old", "")), str(b.get("new", "")), self._token()):
                    with _fail_lock:
                        _login_fails.setdefault(fail_key, []).append(now)
                    return self._json(400, {"error": "Your current password isn't right."})
                Handler.log_fn(f"{self._ip()}  {user['username']} changed their password")
                return self._json(200, {"ok": True})

            if path == "/api/data" and method == "GET":
                doc, updated = db.get_data(user["id"])
                return self._json(200, {"data": doc, "updated": updated})

            if path == "/api/data" and method == "PUT":
                if not self._same_origin_write():
                    return self._json(403, {"error": "Bad request"})
                b = self._body()
                doc = b.get("data")
                if not isinstance(doc, dict) or not isinstance(doc.get("anime"), list):
                    return self._json(400, {"error": "Invalid library data."})
                updated = db.save_data(user["id"], doc, b.get("base"))
                if updated is None:
                    cur_doc, cur_upd = db.get_data(user["id"])
                    return self._json(409, {"error": "Your list changed somewhere else.", "data": cur_doc, "updated": cur_upd})
                return self._json(200, {"updated": updated})

            if path == "/api/kir" and method == "POST":
                if not self._same_origin_write():
                    return self._json(403, {"error": "Bad request"})
                b = self._body()
                return self._json(200, kir.chat(user, b))

            if path == "/api/kir/stop" and method == "POST":
                if not self._same_origin_write():
                    return self._json(403, {"error": "Bad request"})
                return self._json(200, kir.stop_turn(user, self._body().get("chat_id")))

            if path == "/api/kir/progress" and method == "GET":
                chat_id = (parse_qs(urlparse(self.path).query).get("chat_id") or [""])[0]
                return self._json(200, kir.progress(user, chat_id), {"Cache-Control": "no-store"})

            if path == "/api/kir/status" and method == "GET":
                return self._json(200, kir.status())

            return self._json(404, {"error": "Not found"})
        except db.UserError as e:
            return self._json(400, {"error": str(e)})
        except kir.KirError as e:
            return self._json(502, {"error": str(e)})
        except ConnectionError:
            return
        except (ValueError, json.JSONDecodeError) as e:
            return self._json(400, {"error": str(e) or "Bad request"})
        except Exception:
            Handler.log_fn("ERROR " + traceback.format_exc(limit=3))
            return self._json(500, {"error": "Server error"})


class _HTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = sys.platform != "win32"
    request_queue_size = 128

    def handle_error(self, request, client_address):
        if isinstance(sys.exc_info()[1], ConnectionError):
            return
        super().handle_error(request, client_address)


class AnikirServer:

    def __init__(self, log=print):
        self.httpd = None
        self.thread = None
        self.port = None
        Handler.log_fn = log
        anilist.log = log

    @property
    def running(self):
        return self.httpd is not None

    def start(self, port=8000, host="0.0.0.0"):
        if self.httpd:
            return
        self.httpd = _HTTPServer((host, port), Handler)
        self.port = port
        self.thread = threading.Thread(target=self.httpd.serve_forever, name="anikir-http", daemon=True)
        self.thread.start()
        threading.Thread(target=lambda: news.get_news(), name="anikir-news", daemon=True).start()

    def stop(self):
        if not self.httpd:
            return
        self.httpd.shutdown()
        self.httpd.server_close()
        self.httpd = None
        self.thread = None


def _start_opencode():
    try:
        kir.start()
        print("OpenCode running for KIR", flush=True)
    except kir.KirError as e:
        print(f"OpenCode: {e}", flush=True)


def main():
    ap = argparse.ArgumentParser(description="ANIKIR server (console; online this is what Render runs)")
    ap.add_argument("--port", type=int, default=config.PORT, help="default: PORT, else ANIKIR_PORT, else 8000")
    ap.add_argument("--host", default="0.0.0.0")
    ap.add_argument("--opencode", action="store_true", default=config.START_OPENCODE,
                    help="also start OpenCode for KIR (default: ANIKIR_OPENCODE)")
    a = ap.parse_args()
    srv = AnikirServer()
    srv.start(a.port, a.host)
    print(f"ANIKIR running on port {a.port} · data: {db.DATA_DIR} · website: {SITE_DIR or 'none (API only)'}", flush=True)
    if a.opencode:
        threading.Thread(target=_start_opencode, name="anikir-opencode", daemon=True).start()
    if not config.TRUST_PROXY:
        print(f"  this PC: http://localhost:{a.port}", flush=True)
        for ip in lan_addresses():
            print(f"  on your network: http://{ip}:{a.port}", flush=True)
    try:
        while True:
            time.sleep(3600)
    except KeyboardInterrupt:
        srv.stop()


if __name__ == "__main__":
    main()
