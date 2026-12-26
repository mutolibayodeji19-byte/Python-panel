"""Tiny RFC 6455 WebSocket client (standard library only).

Only what the worker needs: connect, send text, receive text, close.
"""
import base64
import hashlib
import os
import socket
import ssl
import struct
from urllib.parse import urlparse

GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
MAX_MESSAGE = 1024 * 1024


class WSError(Exception):
    pass


class WSClient:
    def __init__(self, sock):
        self.sock = sock
        self.buf = b""
        self.closed = False

    # -- low level ------------------------------------------------------
    def _read(self, n):
        while len(self.buf) < n:
            chunk = self.sock.recv(65536)
            if not chunk:
                raise WSError("Connection closed.")
            self.buf += chunk
        out, self.buf = self.buf[:n], self.buf[n:]
        return out

    def _send_frame(self, opcode, payload=b""):
        header = bytes([0x80 | opcode])
        n = len(payload)
        if n < 126:
            header += bytes([0x80 | n])
        elif n < 65536:
            header += bytes([0x80 | 126]) + struct.pack("!H", n)
        else:
            header += bytes([0x80 | 127]) + struct.pack("!Q", n)
        mask = os.urandom(4)
        masked = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
        self.sock.sendall(header + mask + masked)

    # -- public ---------------------------------------------------------
    def send_text(self, text):
        self._send_frame(0x1, text.encode("utf-8"))

    def recv_text(self, timeout):
        """Return the next text message, or None if nothing arrived in time."""
        self.sock.settimeout(timeout)
        message = b""
        try:
            while True:
                b1, b2 = self._read(2)
                fin, opcode = b1 & 0x80, b1 & 0x0F
                length = b2 & 0x7F
                if b2 & 0x80:
                    raise WSError("Server frames must not be masked.")
                if length == 126:
                    length = struct.unpack("!H", self._read(2))[0]
                elif length == 127:
                    length = struct.unpack("!Q", self._read(8))[0]
                if length > MAX_MESSAGE:
                    raise WSError("Message too large.")
                payload = self._read(length)
                if opcode == 0x8:
                    self.closed = True
                    return None
                if opcode == 0x9:
                    self._send_frame(0xA, payload)
                    continue
                if opcode == 0xA:
                    continue
                if opcode in (0x1, 0x0):
                    message += payload
                    if len(message) > MAX_MESSAGE:
                        raise WSError("Message too large.")
                    if fin:
                        return message.decode("utf-8", "replace")
        except socket.timeout:
            return None

    def close(self):
        try:
            if not self.closed:
                self._send_frame(0x8, b"")
        except OSError:
            pass
        try:
            self.sock.close()
        except OSError:
            pass


def connect(url, origin=None, timeout=10, allow_insecure_localhost=False):
    parsed = urlparse(url)
    host = parsed.hostname
    if not host:
        raise WSError("Invalid socket address.")
    if parsed.scheme == "wss":
        port = parsed.port or 443
        use_tls = True
    elif parsed.scheme == "ws" and allow_insecure_localhost and host in ("127.0.0.1", "localhost"):
        port = parsed.port or 80
        use_tls = False
    else:
        raise WSError("The server's console socket must use wss://.")

    raw = socket.create_connection((host, port), timeout=timeout)
    try:
        sock = ssl.create_default_context().wrap_socket(raw, server_hostname=host) if use_tls else raw
        key = base64.b64encode(os.urandom(16)).decode()
        path = (parsed.path or "/") + ("?" + parsed.query if parsed.query else "")
        lines = [
            f"GET {path} HTTP/1.1",
            f"Host: {host}:{port}",
            "Upgrade: websocket",
            "Connection: Upgrade",
            f"Sec-WebSocket-Key: {key}",
            "Sec-WebSocket-Version: 13",
        ]
        if origin:
            lines.append(f"Origin: {origin}")
        sock.settimeout(timeout)
        sock.sendall(("\r\n".join(lines) + "\r\n\r\n").encode())

        data = b""
        while b"\r\n\r\n" not in data:
            chunk = sock.recv(4096)
            if not chunk:
                raise WSError("Socket closed during handshake.")
            data += chunk
            if len(data) > 16384:
                raise WSError("Handshake too large.")
        head, rest = data.split(b"\r\n\r\n", 1)
        head_text = head.decode("latin-1")
        if " 101" not in head_text.split("\r\n", 1)[0]:
            raise WSError("Socket refused the connection.")
        expected = base64.b64encode(hashlib.sha1((key + GUID).encode()).digest()).decode()
        if expected.lower() not in head_text.lower():
            raise WSError("Socket handshake check failed.")
        client = WSClient(sock)
        client.buf = rest
        return client
    except Exception:
        raw.close()
        raise
