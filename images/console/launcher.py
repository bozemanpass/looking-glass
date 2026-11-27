#!/usr/bin/env python3
"""looking-glass console launcher.

Serves a small page (behind the bastion's auth gate) that starts and stops one
ipmi-connect process per configured BMC console. ipmi-connect binds a fixed
loopback port per console and prints a launch link whose one-time code signs a
browser in; the launcher captures that link and redirects the browser to the
console's public hostname, which Caddy proxies to the loopback port.

Standard library only. State is in memory: a restart stops every console.
"""

import collections
import html
import json
import os
import re
import signal
import subprocess
import sys
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

CONSOLES_FILE = os.environ.get("LG_CONSOLES", "/config/consoles.json")
BIN = os.environ.get("IPMI_CONNECT_BIN", "/usr/local/bin/ipmi-connect")
LISTEN = ("127.0.0.1", int(os.environ.get("LG_LAUNCHER_PORT", "7700")))
START_TIMEOUT = float(os.environ.get("LG_START_TIMEOUT", "90"))
STOP_TIMEOUT = 15
LAUNCH_RE = re.compile(r"Console: http://127\.0\.0\.1:(\d+)/#c=([0-9a-f]+)")


class StartError(Exception):
    pass


class Console:
    def __init__(self, spec: dict):
        self.spec = spec
        self.proc: subprocess.Popen | None = None
        self.log: collections.deque[str] = collections.deque(maxlen=200)
        self.lock = threading.Lock()
        self.launch: tuple[int, str] | None = None
        self.launched_event = threading.Event()
        self.started_at: float | None = None
        self.started_by = ""

    @property
    def name(self) -> str:
        return self.spec["name"]

    @property
    def running(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    def _pump(self, proc: subprocess.Popen):
        assert proc.stdout is not None
        for line in proc.stdout:
            line = line.rstrip("\n")
            self.log.append(f"{time.strftime('%H:%M:%S')} {line}")
            m = LAUNCH_RE.search(line)
            if m and not self.launched_event.is_set():
                self.launch = (int(m.group(1)), m.group(2))
                self.launched_event.set()
        rc = proc.wait()
        self.log.append(f"{time.strftime('%H:%M:%S')} [launcher] ipmi-connect exited with status {rc}")
        self.launched_event.set()  # wake a waiting start() so it can report the failure

    def start(self, user: str, password: str, who: str) -> str:
        """Start ipmi-connect; return the public launch URL (with the one-time code)."""
        with self.lock:
            if self.running:
                raise StartError("already running")
            cmd = [BIN, self.spec["host"], "-u", user, "--web-port", str(self.spec["web_port"]), "--no-browser"]
            if self.spec.get("type", "auto") != "auto":
                cmd += ["--type", self.spec["type"]]
            env = {
                "PATH": os.environ.get("PATH", "/usr/local/bin:/usr/bin:/bin"),
                "HOME": os.environ.get("HOME", "/tmp"),
                "IPMI_CONNECT_PASSWORD": password,
            }
            self.log.clear()
            self.launch = None
            self.launched_event.clear()
            self.log.append(f"{time.strftime('%H:%M:%S')} [launcher] {' '.join(cmd)}")
            try:
                self.proc = subprocess.Popen(
                    cmd, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT, text=True, errors="replace", start_new_session=True,
                )
            except OSError as e:
                raise StartError(f"cannot run {BIN}: {e}") from e
            self.started_at = time.time()
            self.started_by = who
            threading.Thread(target=self._pump, args=(self.proc,), daemon=True).start()

        if not self.launched_event.wait(START_TIMEOUT):
            self.stop()
            raise StartError(f"no console link after {START_TIMEOUT:.0f}s")
        if self.launch is None:
            raise StartError("ipmi-connect exited before serving a console")
        port, code = self.launch
        if port != self.spec["web_port"]:
            self.stop()
            raise StartError(f"bound port {port} instead of {self.spec['web_port']} (port in use?)")
        return f"{self.spec['public_url']}/#c={code}"

    def stop(self):
        with self.lock:
            proc = self.proc
            if proc is None or proc.poll() is not None:
                return
            # SIGINT lets ipmi-connect log out of the BMC (Dell allows one console session).
            try:
                os.killpg(proc.pid, signal.SIGINT)
            except ProcessLookupError:
                return
        deadline = time.time() + STOP_TIMEOUT
        while time.time() < deadline and proc.poll() is None:
            time.sleep(0.2)
        if proc.poll() is None:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            self.log.append(f"{time.strftime('%H:%M:%S')} [launcher] killed")


def load_consoles() -> tuple[dict, dict[str, Console]]:
    with open(CONSOLES_FILE) as f:
        data = json.load(f)
    return data, {c["name"]: Console(c) for c in data.get("consoles", [])}


STATE, CONSOLES = load_consoles()

STYLE = """
:root{color-scheme:light dark;--fg:#222;--bg:#fafafa;--muted:#666;--line:#ddd;--accent:#2563eb;--bad:#b91c1c;--good:#15803d}
@media (prefers-color-scheme:dark){:root{--fg:#e5e5e5;--bg:#141414;--muted:#999;--line:#333;--accent:#60a5fa;--bad:#f87171;--good:#4ade80}}
*{box-sizing:border-box}body{margin:0;font:15px/1.45 system-ui,sans-serif;color:var(--fg);background:var(--bg)}
header{display:flex;align-items:baseline;gap:1.5rem;padding:1rem 16px;border-bottom:1px solid var(--line)}
header h1{margin:0;font-size:1.25rem}header a{color:var(--accent);text-decoration:none}header small{color:var(--muted);margin-left:auto}
main{padding:0 16px 2rem;max-width:960px}
.card{border:1px solid var(--line);border-radius:6px;padding:1rem;margin:1rem 0}
.card.focus{border-color:var(--accent)}
.card h2{margin:0 0 .25rem;font-size:1.1rem}.card h2 small{color:var(--muted);font-weight:normal;margin-left:.5rem}
.meta{color:var(--muted);font-size:.9rem;margin-bottom:.75rem}
.status{font-weight:600}.status.up{color:var(--good)}.status.down{color:var(--muted)}
form{display:flex;flex-wrap:wrap;gap:.5rem;align-items:center}
input{font:inherit;padding:.35rem .5rem;border:1px solid var(--line);border-radius:4px;background:transparent;color:inherit}
button{font:inherit;padding:.35rem .9rem;border:1px solid var(--accent);border-radius:4px;background:transparent;color:var(--accent);cursor:pointer}
button.stop{border-color:var(--bad);color:var(--bad)}
.error{color:var(--bad);border:1px solid var(--bad);border-radius:6px;padding:.75rem 1rem;margin:1rem 0}
details{margin-top:.75rem}summary{cursor:pointer;color:var(--muted);font-size:.9rem}
pre{font-size:.8rem;overflow:auto;max-height:16rem;background:rgba(127,127,127,.08);padding:.5rem;border-radius:4px}
"""


def page(body: str, user: str, status: int = 200) -> tuple[int, bytes]:
    doc = f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>looking-glass consoles</title>
<style>{STYLE}</style></head><body>
<header><h1>Consoles</h1><a href="{html.escape(STATE.get('landing_url', '/'))}/">Home</a>
<small>{html.escape(user or '')}</small></header>
<main>{body}</main></body></html>"""
    return status, doc.encode()


def render_console(c: Console, focus: bool) -> str:
    s = c.spec
    e = html.escape
    up = c.running
    status = (
        f'<span class="status up">running</span> since {time.strftime("%H:%M", time.localtime(c.started_at))}'
        f'{" by " + e(c.started_by) if c.started_by else ""}'
        if up else '<span class="status down">stopped</span>'
    )
    if up:
        form = f"""<form method="post" action="/stop">
<input type="hidden" name="name" value="{e(c.name)}">
<a href="{e(s['public_url'])}/" target="_blank" rel="noopener"><button type="button">Open</button></a>
<button class="stop" type="submit">Stop</button>
<small style="color:var(--muted)">Open works in the browser that started it; another browser needs Stop then Start.</small>
</form>"""
    else:
        form = f"""<form method="post" action="/start">
<input type="hidden" name="name" value="{e(c.name)}">
<input name="user" value="{e(s.get('user', ''))}" placeholder="BMC user" required autocomplete="username">
<input name="password" type="password" placeholder="BMC password" required autocomplete="current-password" {"autofocus" if focus else ""}>
<button type="submit">Start</button>
</form>"""
    log = "\n".join(c.log)
    details = f"<details{' open' if (focus and not up and log) else ''}><summary>ipmi-connect log</summary><pre>{e(log) or '(empty)'}</pre></details>" if log else ""
    return f"""<section class="card{' focus' if focus else ''}" id="{e(c.name)}">
<h2>{e(c.name)}{f"<small>{e(s['description'])}</small>" if s.get('description') else ''}</h2>
<div class="meta">{e(s['site'])} · <code>{e(s['host'])}</code> · {e(s.get('type', 'auto'))} · {status}</div>
{form}{details}</section>"""


def index(user: str, focus: str = "", error: str = "") -> tuple[int, bytes]:
    parts = []
    if error:
        parts.append(f'<div class="error">{html.escape(error)}</div>')
    if not CONSOLES:
        parts.append("<p>No consoles configured. Add <code>ikvm:</code> to a target and run <code>lg render</code>.</p>")
    for c in CONSOLES.values():
        parts.append(render_console(c, c.name == focus))
    return page("\n".join(parts), user)


class Handler(BaseHTTPRequestHandler):
    server_version = "lg-console-launcher"
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):  # quieter, and never log form bodies
        sys.stderr.write("%s %s\n" % (self.address_string(), fmt % args))

    def _send(self, status: int, body: bytes = b"", ctype: str = "text/html; charset=utf-8", headers: dict | None = None):
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Referrer-Policy", "no-referrer")
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _user(self) -> str:
        return self.headers.get("Remote-User", "")

    def do_GET(self):
        u = urllib.parse.urlsplit(self.path)
        if u.path == "/healthz":
            self._send(200, b"ok\n", "text/plain")
            return
        if u.path != "/":
            self._send(404, b"not found\n", "text/plain")
            return
        q = urllib.parse.parse_qs(u.query)
        status, body = index(self._user(), focus=q.get("target", [""])[0], error=q.get("error", [""])[0])
        self._send(status, body)

    do_HEAD = do_GET

    def _form(self) -> dict[str, str]:
        n = int(self.headers.get("Content-Length") or 0)
        if n > 65536:
            raise ValueError("body too large")
        raw = self.rfile.read(n).decode()
        return {k: v[0] for k, v in urllib.parse.parse_qs(raw, keep_blank_values=True).items()}

    def _same_site(self) -> bool:
        # Browsers send Sec-Fetch-Site on every request; refuse cross-site form posts.
        site = self.headers.get("Sec-Fetch-Site")
        return site in (None, "", "same-origin", "none")

    def do_POST(self):
        if not self._same_site():
            self._send(403, b"cross-site request refused\n", "text/plain")
            return
        try:
            form = self._form()
        except ValueError as e:
            self._send(400, f"{e}\n".encode(), "text/plain")
            return
        name = form.get("name", "")
        c = CONSOLES.get(name)
        if c is None:
            self._send(404, b"unknown console\n", "text/plain")
            return
        back = "/?" + urllib.parse.urlencode({"target": name})
        if self.path == "/start":
            user = form.get("user", "").strip() or c.spec.get("user", "")
            password = form.get("password", "")
            if not password:
                self._send(303, headers={"Location": back + "&" + urllib.parse.urlencode({"error": "password required"})})
                return
            try:
                url = c.start(user, password, self._user())
            except StartError as e:
                self._send(303, headers={"Location": back + "&" + urllib.parse.urlencode({"error": f"{name}: {e}"})})
                return
            self._send(303, headers={"Location": url})
        elif self.path == "/stop":
            c.stop()
            self._send(303, headers={"Location": back})
        else:
            self._send(404, b"not found\n", "text/plain")


def main():
    srv = ThreadingHTTPServer(LISTEN, Handler)
    srv.daemon_threads = True

    def shutdown(*_):
        for c in CONSOLES.values():
            c.stop()
        os._exit(0)

    signal.signal(signal.SIGTERM, shutdown)
    signal.signal(signal.SIGINT, shutdown)
    print(f"launcher: {len(CONSOLES)} console(s), listening on {LISTEN[0]}:{LISTEN[1]}", flush=True)
    srv.serve_forever()


if __name__ == "__main__":
    main()
