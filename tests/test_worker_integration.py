"""End-to-end check: panel client -> worker logic -> (fake) Pterodactyl.

Run:  python3 -m pytest tests -q
Needs only Flask + pytest. flask_login is stubbed so the panel's worker
client can be imported without the full panel dependencies.
"""
import json
import os
import sys
import threading
import types
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "worker-service"))
sys.path.insert(0, ROOT)

# --- stub flask_login (not needed for the pure client function) ----------
fl = types.ModuleType("flask_login")
fl.login_required = lambda f: f
fl.current_user = types.SimpleNamespace(is_admin=True, id=1)
sys.modules.setdefault("flask_login", fl)

import core  # noqa: E402
from flask import Flask  # noqa: E402

PTERO_KEY = "ptlc_test_key"
RECEIVED = []


class FakePtero(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, code, body=None):
        raw = json.dumps(body).encode() if body is not None else b""
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _auth(self):
        if self.headers.get("Authorization") != "Bearer " + PTERO_KEY:
            self._send(403, {"errors": [{"detail": "bad key"}]})
            return False
        return True

    def do_GET(self):
        if not self._auth():
            return
        if self.path == "/api/client/account":
            return self._send(200, {"attributes": {"id": 1}})
        if self.path == "/api/client":
            return self._send(200, {"data": [{"attributes": {
                "identifier": "abcd1234", "name": "Bot One", "description": "",
                "node": "n1", "is_suspended": False, "is_installing": False}}]})
        if self.path == "/api/client/servers/abcd1234/resources":
            return self._send(200, {"attributes": {
                "current_state": "running", "is_suspended": False,
                "resources": {"cpu_absolute": 3.5, "memory_bytes": 52428800,
                              "disk_bytes": 1048576, "network_rx_bytes": 10,
                              "network_tx_bytes": 20, "uptime": 1000}}})
        self._send(404, {"errors": [{"detail": "not found"}]})

    def do_POST(self):
        if not self._auth():
            return
        n = int(self.headers.get("Content-Length", 0))
        body = json.loads(self.rfile.read(n) or b"{}")
        RECEIVED.append((self.path, body))
        if self.path in ("/api/client/servers/abcd1234/power",
                         "/api/client/servers/abcd1234/command"):
            return self._send(204)
        self._send(404, {"errors": [{"detail": "not found"}]})


class WorkerHandler(BaseHTTPRequestHandler):
    """Tiny HTTP wrapper around core.* that mirrors worker-service/app.py routes."""
    def log_message(self, *a):
        pass

    def _go(self, method):
        denied = core.check_key(self.headers.get("X-Worker-Key"))
        if denied:
            return self._out(*denied)
        n = int(self.headers.get("Content-Length", 0))
        body = json.loads(self.rfile.read(n) or b"{}") if n else {}
        p = self.path.split("/")
        if self.path == "/worker/status":
            r = core.status()
        elif self.path == "/worker/servers":
            r = core.servers()
        elif len(p) == 5 and p[4] == "status":
            r = core.server_status(p[3])
        elif len(p) == 5 and p[4] == "power" and method == "POST":
            r = core.server_power(p[3], body.get("signal"))
        elif len(p) == 5 and p[4] == "command" and method == "POST":
            r = core.server_command(p[3], body.get("command"))
        else:
            r = (404, {"error": "not found"})
        self._out(*r)

    def _out(self, code, body):
        raw = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        self._go("GET")

    def do_POST(self):
        self._go("POST")


def serve(handler):
    srv = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, f"http://127.0.0.1:{srv.server_address[1]}"


@pytest.fixture(scope="module")
def stack():
    ptero, ptero_url = serve(FakePtero)
    os.environ.update(
        WORKER_KEY="shared-secret-123", PTERO_URL=ptero_url,
        PTERO_CLIENT_KEY=PTERO_KEY, WORKER_ALLOW_LOCAL_HTTP="1")
    worker, worker_url = serve(WorkerHandler)

    from routes import worker as panel_worker
    app = Flask(__name__)
    app.config["WORKER_BASE_URL"] = worker_url
    app.config["WORKER_KEY"] = "shared-secret-123"
    yield app, panel_worker, worker_url
    ptero.shutdown()
    worker.shutdown()


def call(stack, path, method="GET", payload=None):
    app, pw, _ = stack
    with app.app_context():
        return pw.worker_request(path, method=method, payload=payload)


def test_status_authenticated(stack):
    data, err, code = call(stack, "/worker/status")
    assert err is None and code == 200
    assert data["connected"] is True and data["execution_enabled"] is True
    assert data["pterodactyl"]["authenticated"] is True


def test_list_servers(stack):
    data, err, _ = call(stack, "/worker/servers")
    assert err is None and data["count"] == 1
    assert data["servers"][0]["identifier"] == "abcd1234"


def test_server_status_real_fields(stack):
    data, err, _ = call(stack, "/worker/servers/abcd1234/status")
    assert err is None
    assert data["state"] == "running" and data["cpu_percent"] == 3.5
    assert data["memory_bytes"] == 52428800


def test_power_and_command_reach_pterodactyl(stack):
    RECEIVED.clear()
    data, err, _ = call(stack, "/worker/servers/abcd1234/power", "POST", {"signal": "restart"})
    assert err is None and data["accepted"] is True
    data, err, _ = call(stack, "/worker/servers/abcd1234/command", "POST", {"command": "say hi"})
    assert err is None
    assert ("/api/client/servers/abcd1234/power", {"signal": "restart"}) in RECEIVED
    assert ("/api/client/servers/abcd1234/command", {"command": "say hi"}) in RECEIVED


def test_bad_inputs_rejected(stack):
    _, err, code = call(stack, "/worker/servers/abcd1234/power", "POST", {"signal": "format"})
    assert code == 400
    _, err, code = call(stack, "/worker/servers/abcd1234/command", "POST", {"command": "a\nb"})
    assert code == 400
    _, err, code = call(stack, "/worker/servers/..%2Fadmin/status")
    assert err is not None  # panel rejects the identifier


def test_wrong_worker_key_is_refused(stack):
    app, pw, url = stack
    app.config["WORKER_KEY"] = "wrong"
    try:
        _, err, code = call(stack, "/worker/status")
        assert code == 401
    finally:
        app.config["WORKER_KEY"] = "shared-secret-123"


def test_bad_pterodactyl_key_reports_not_executing(stack):
    os.environ["PTERO_CLIENT_KEY"] = "wrong"
    try:
        data, err, code = call(stack, "/worker/status")
        assert data["execution_enabled"] is False
        assert data["pterodactyl"]["authenticated"] is False
        _, err, code = call(stack, "/worker/servers/abcd1234/power", "POST", {"signal": "start"})
        assert err is not None and code == 502
    finally:
        os.environ["PTERO_CLIENT_KEY"] = PTERO_KEY


def test_worker_down_is_reported(stack):
    app, pw, _ = stack
    app.config["WORKER_BASE_URL"] = "http://127.0.0.1:1"
    try:
        _, err, code = call(stack, "/worker/status")
        assert err["stage"] == "connection" and code == 502
    finally:
        app.config["WORKER_BASE_URL"] = stack[2]


def test_unconfigured_worker():
    saved = {k: os.environ.pop(k) for k in ("PTERO_URL", "PTERO_CLIENT_KEY") if k in os.environ}
    try:
        code, body = core.status()
        assert code == 200 and body["execution_enabled"] is False
        assert body["pterodactyl"]["configured"] is False
    finally:
        os.environ.update(saved)


def test_csrf_decorator():
    import security
    app = Flask(__name__)
    app.secret_key = "t"

    @app.route("/x", methods=["POST"])
    @security.csrf_protected
    def x():
        return "ok"

    @app.route("/t")
    def t():
        return security.csrf_token()

    c = app.test_client()
    assert c.post("/x").status_code == 400
    token = c.get("/t").get_data(as_text=True)
    assert c.post("/x", headers={"X-CSRF-Token": "nope"}).status_code == 400
    assert c.post("/x", headers={"X-CSRF-Token": token}).status_code == 200
