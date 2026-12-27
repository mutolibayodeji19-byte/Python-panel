"""Server creation: worker core -> fake Pterodactyl APPLICATION api, plus plan prices.

Run:  python3 -m pytest tests -q   (needs only pytest)
"""
import json
import os
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "worker-service"))

import core  # noqa: E402
import plans  # noqa: E402

APP_KEY = "ptla_test_key"
STATE = {"created": [], "auth": [], "mode": "ok"}

EGG = {"attributes": {
    "docker_image": "ghcr.io/pterodactyl/yolks:python_3.11",
    "startup": "python /home/container/{{PY_FILE}}",
    "relationships": {"variables": {"data": [
        {"attributes": {"env_variable": "PY_FILE", "default_value": "main.py"}},
        {"attributes": {"env_variable": "REQUIREMENTS_FILE", "default_value": None}},
    ]}},
}}


def allocations(page):
    if STATE["mode"] == "full":
        data = [{"attributes": {"id": i, "assigned": True}} for i in range(1, 4)]
        return {"data": data, "meta": {"pagination": {"total_pages": 1}}}
    if page == 1:
        data = [{"attributes": {"id": i, "assigned": True}} for i in range(1, 4)]
    else:
        data = [{"attributes": {"id": 7, "assigned": False}},
                {"attributes": {"id": 8, "assigned": False}}]
    return {"data": data, "meta": {"pagination": {"total_pages": 2}}}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, code, body):
        raw = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        STATE["auth"].append(self.headers.get("Authorization"))
        url = urlparse(self.path)
        if url.path == "/api/application/nests/5/eggs/17":
            return self._send(200, EGG)
        if url.path == "/api/application/nodes/2/allocations":
            return self._send(200, allocations(int(parse_qs(url.query).get("page", ["1"])[0])))
        self._send(404, {"errors": [{"detail": "not found"}]})

    def do_POST(self):
        STATE["auth"].append(self.headers.get("Authorization"))
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if self.path != "/api/application/servers":
            return self._send(404, {"errors": [{"detail": "not found"}]})
        if STATE["mode"] == "reject":
            return self._send(422, {"errors": [{"detail": "The name is invalid."}]})
        STATE["created"].append(body)
        self._send(201, {"attributes": {"identifier": "abc12345", "uuid": "u-1",
                                         "id": 9, "name": body["name"]}})


@pytest.fixture(scope="module")
def fake():
    srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_address[1]}"
    srv.shutdown()


@pytest.fixture()
def env(fake, monkeypatch):
    STATE.update(created=[], auth=[], mode="ok")
    for k, v in {"PTERO_URL": fake, "WORKER_ALLOW_LOCAL_HTTP": "1", "PTERO_APP_KEY": APP_KEY,
                 "PTERO_NODE_ID": "2", "PTERO_NEST_ID": "5", "PTERO_EGG_PYTHON": "17",
                 "PTERO_EGG_NODE": "18", "PTERO_OWNER_ID": "1"}.items():
        monkeypatch.setenv(k, v)
    monkeypatch.delenv("PTERO_ENV_JSON", raising=False)


def order(**over):
    body = {"name": "My Bot", "runtime": "python", "memory_mb": 2048, "disk_mb": 2048, "cpu": 100}
    body.update(over)
    return body


def test_creates_server_with_limits_free_port_and_egg_defaults(env):
    code, out = core.server_create(order())
    assert code == 200 and out["identifier"] == "abc12345"
    sent = STATE["created"][0]
    assert sent["name"] == "My Bot" and sent["user"] == 1 and sent["egg"] == 17
    assert sent["limits"]["memory"] == 2048 and sent["limits"]["disk"] == 2048
    assert sent["allocation"]["default"] == 7          # first free port, found on page 2
    assert sent["environment"] == {"PY_FILE": "main.py", "REQUIREMENTS_FILE": ""}
    assert sent["docker_image"].endswith("python_3.11")
    assert sent["startup"].startswith("python ")
    assert all(a == "Bearer " + APP_KEY for a in STATE["auth"])  # uses the application key


def test_unlimited_plan_sends_zero_memory(env):
    plan = plans.get_plan("unlimited")
    code, _ = core.server_create(plans.create_payload("Big", "python", plan))
    assert code == 200
    limits = STATE["created"][0]["limits"]
    assert limits["memory"] == 0 and limits["cpu"] == 0 and limits["disk"] == 20480


def test_env_json_overrides_variable(env, monkeypatch):
    monkeypatch.setenv("PTERO_ENV_JSON", '{"PY_FILE": "bot.py"}')
    core.server_create(order())
    assert STATE["created"][0]["environment"]["PY_FILE"] == "bot.py"


def test_no_free_port_gives_409(env):
    STATE["mode"] = "full"
    code, out = core.server_create(order())
    assert code == 409 and "free port" in out["error"] and not STATE["created"]


def test_pterodactyl_error_is_passed_on(env):
    STATE["mode"] = "reject"
    code, out = core.server_create(order())
    assert code >= 400 and "name is invalid" in out["error"]


def test_missing_settings_are_listed(env, monkeypatch):
    monkeypatch.delenv("PTERO_APP_KEY")
    monkeypatch.delenv("PTERO_NODE_ID")
    code, out = core.server_create(order())
    assert code == 503 and "PTERO_APP_KEY" in out["error"] and "PTERO_NODE_ID" in out["error"]


@pytest.mark.parametrize("bad", [
    {"runtime": "ruby"}, {"memory_mb": -1}, {"memory_mb": "2048"},
    {"disk_mb": True}, {"cpu": 99999}, {"name": ""},
])
def test_bad_input_is_refused(env, bad):
    code, _ = core.server_create(order(**bad))
    assert code == 400 and not STATE["created"]


def test_status_reports_whether_creation_is_ready(env, monkeypatch):
    monkeypatch.delenv("PTERO_OWNER_ID")
    _, body = core.status(client=core.PteroClient("", ""))
    assert body["server_creation"]["ready"] is False
    assert body["server_creation"]["missing"] == ["PTERO_OWNER_ID"]


def test_plan_prices_match_the_owner_list():
    prices = {p["label"]: p["price"] for p in plans.PLANS}
    assert prices == {"1 GB": 500, "2 GB": 1000, "3 GB": 1500, "4 GB": 1700,
                      "5 GB": 2000, "6 GB": 2500, "7 GB": 3000, "Unlimited": 3500}
    assert plans.get_plan("nope") is None
