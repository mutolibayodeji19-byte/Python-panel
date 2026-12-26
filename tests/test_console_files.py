"""Console (websocket) and file-manager checks: worker core -> fake Pterodactyl.

Run:  python3 -m pytest tests -q   (needs only pytest)
"""
import base64
import hashlib
import json
import os
import socket
import struct
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "worker-service"))

import core  # noqa: E402
from ptero import PteroClient  # noqa: E402

KEY = "ptlc_files_test"
FILES = {"/main.py": "print('hi')\n", "/data.bin": "a\x00b"}
DIRS = {"/": ["main.py", "data.bin", "logs"], "/logs": ["latest.log"]}
WRITTEN, DELETED, FOLDERS = {}, [], []
WS_PORT = {}


# ---------------------------------------------------------------- fake ws
def ws_frame(text):
    data = text.encode()
    n = len(data)
    head = bytes([0x81]) + (bytes([n]) if n < 126 else bytes([126]) + struct.pack("!H", n))
    return head + data


def read_client_frame(conn):
    def need(n):
        buf = b""
        while len(buf) < n:
            c = conn.recv(n - len(buf))
            if not c:
                raise EOFError
            buf += c
        return buf
    b1, b2 = need(2)
    opcode, n = b1 & 0x0F, b2 & 0x7F
    if n == 126:
        n = struct.unpack("!H", need(2))[0]
    mask = need(4)
    payload = bytes(b ^ mask[i % 4] for i, b in enumerate(need(n)))
    return opcode, payload


def ws_server():
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(5)
    WS_PORT["p"] = srv.getsockname()[1]
    seen_origin = []
    WS_PORT["origins"] = seen_origin

    def handle(conn):
        try:
            data = b""
            while b"\r\n\r\n" not in data:
                data += conn.recv(4096)
            text = data.decode()
            key = [l.split(": ", 1)[1] for l in text.split("\r\n") if l.lower().startswith("sec-websocket-key")][0]
            origin = [l.split(": ", 1)[1] for l in text.split("\r\n") if l.lower().startswith("origin")]
            seen_origin.append(origin[0] if origin else None)
            acc = base64.b64encode(hashlib.sha1((key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode()).digest()).decode()
            conn.sendall(("HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\n"
                          "Connection: Upgrade\r\nSec-WebSocket-Accept: " + acc + "\r\n\r\n").encode())
            while True:
                op, payload = read_client_frame(conn)
                if op == 8:
                    return
                msg = json.loads(payload)
                if msg["event"] == "auth":
                    ok = msg["args"][0] == "good-token"
                    conn.sendall(ws_frame(json.dumps(
                        {"event": "auth success" if ok else "jwt error", "args": [] if ok else ["bad token"]})))
                elif msg["event"] == "send logs":
                    for line in ["\x1b[33m[Server] starting\x1b[0m\r", "Hello world", "x" * 300]:
                        conn.sendall(ws_frame(json.dumps({"event": "console output", "args": [line]})))
                    conn.sendall(ws_frame(json.dumps({"event": "status", "args": ["running"]})))
        except (EOFError, OSError):
            pass
        finally:
            conn.close()

    def loop():
        while True:
            try:
                c, _ = srv.accept()
            except OSError:
                return
            threading.Thread(target=handle, args=(c,), daemon=True).start()
    threading.Thread(target=loop, daemon=True).start()
    return srv


# ----------------------------------------------------------- fake ptero http
class FakePtero(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, code, body=None, raw=None):
        data = raw if raw is not None else (json.dumps(body).encode() if body is not None else b"")
        self.send_response(code)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _ok(self):
        if self.headers.get("Authorization") != "Bearer " + KEY:
            self._send(403, {"errors": [{"detail": "bad key"}]})
            return False
        return True

    def do_GET(self):
        if not self._ok():
            return
        u = urlparse(self.path)
        q = parse_qs(u.query)
        if u.path.endswith("/websocket"):
            return self._send(200, {"data": {"token": "good-token",
                                             "socket": f"ws://127.0.0.1:{WS_PORT['p']}/ws"}})
        if u.path.endswith("/files/list"):
            d = q["directory"][0]
            names = DIRS.get(d)
            if names is None:
                return self._send(404, {"errors": [{"detail": "no such dir"}]})
            items = [{"attributes": {"name": n, "is_file": "." in n, "size": 5,
                                     "mimetype": "text/plain", "modified_at": "2026-01-01T00:00:00+00:00"}}
                     for n in names]
            return self._send(200, {"data": items})
        if u.path.endswith("/files/contents"):
            f = q["file"][0]
            if f not in FILES:
                return self._send(404, {"errors": [{"detail": "missing"}]})
            return self._send(200, raw=FILES[f].encode())
        self._send(404, {"errors": [{"detail": "not found"}]})

    def do_POST(self):
        if not self._ok():
            return
        n = int(self.headers.get("Content-Length", 0))
        body = self.rfile.read(n)
        u = urlparse(self.path)
        if u.path.endswith("/files/write"):
            WRITTEN[parse_qs(u.query)["file"][0]] = (body.decode(), self.headers.get("Content-Type"))
            return self._send(204)
        if u.path.endswith("/files/delete"):
            DELETED.append(json.loads(body))
            return self._send(204)
        if u.path.endswith("/files/create-folder"):
            FOLDERS.append(json.loads(body))
            return self._send(204)
        self._send(404, {"errors": [{"detail": "not found"}]})


@pytest.fixture(scope="module")
def client():
    wssrv = ws_server()
    http = ThreadingHTTPServer(("127.0.0.1", 0), FakePtero)
    threading.Thread(target=http.serve_forever, daemon=True).start()
    c = PteroClient(f"http://127.0.0.1:{http.server_address[1]}", KEY,
                    allow_insecure_localhost=True)
    yield c
    http.shutdown()
    wssrv.close()


# ------------------------------------------------------------------- tests
def test_console_logs_clean_and_ordered(client):
    code, body = core.server_logs("abcd1234", client)
    assert code == 200
    assert body["lines"][0] == "[Server] starting"          # ANSI + \r removed
    assert body["lines"][1] == "Hello world"
    assert len(body["lines"]) == 3 and body["state"] == "running"
    assert WS_PORT["origins"][-1].startswith("http://127.0.0.1")  # Origin header sent


def test_console_bad_token_reports_error(client, monkeypatch):
    real = client._request

    def bad(method, path, *a, **k):
        status, data = real(method, path, *a, **k)
        if path.endswith("/websocket"):
            data["data"]["token"] = "wrong"
        return status, data
    monkeypatch.setattr(client, "_request", bad)
    code, body = core.server_logs("abcd1234", client)
    assert code >= 400 and "bad token" in body["error"]


def test_list_files_folders_first(client):
    code, body = core.files_list("abcd1234", "/", client)
    assert code == 200
    names = [i["name"] for i in body["items"]]
    assert names[0] == "logs" and set(names) == {"logs", "main.py", "data.bin"}
    assert body["items"][0]["is_file"] is False


def test_read_and_write_roundtrip(client):
    code, body = core.files_read("abcd1234", "/main.py", client)
    assert code == 200 and body["content"] == "print('hi')\n"
    code, body = core.files_write("abcd1234", "/main.py", "print('new')\n", client)
    assert code == 200 and body["saved"] is True
    assert WRITTEN["/main.py"] == ("print('new')\n", "text/plain")


def test_binary_file_refused(client):
    code, body = core.files_read("abcd1234", "/data.bin", client)
    assert code == 415 or code >= 400
    assert "binary" in body["error"]


def test_missing_file_gives_clear_error(client):
    code, body = core.files_read("abcd1234", "/nope.txt", client)
    assert code == 404 and "missing" in body["error"]


def test_delete_and_folder(client):
    assert core.files_delete("abcd1234", "/", ["old.txt"], client)[0] == 200
    assert DELETED[-1] == {"root": "/", "files": ["old.txt"]}
    assert core.files_folder("abcd1234", "/", "plugins", client)[0] == 200
    assert FOLDERS[-1] == {"root": "/", "name": "plugins"}


@pytest.mark.parametrize("path", ["main.py", "/../etc/passwd", "/a/../b", "/", "/x\x00y"])
def test_bad_paths_rejected(client, path):
    code, body = core.files_read("abcd1234", path, client)
    assert code == 400


def test_bad_delete_names_rejected(client):
    for names in (["../x"], ["a/b"], [], [""], ["."]):
        assert core.files_delete("abcd1234", "/", names, client)[0] == 400
    assert core.files_folder("abcd1234", "/", "a/b", client)[0] == 400


def test_oversize_write_rejected(client):
    code, body = core.files_write("abcd1234", "/big.txt", "x" * (1024 * 1024 + 1), client)
    assert code == 400


def test_bad_identifier_rejected(client):
    assert core.server_logs("../x", client)[0] == 400
    assert core.files_list("a b", "/", client)[0] == 400
