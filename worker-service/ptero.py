"""Minimal Pterodactyl *client API* wrapper (standard library only).

Uses a Pterodactyl CLIENT API key (starts with ptlc_), created in the
Pterodactyl panel under Account -> API Credentials.
"""
import json
import re
from urllib.error import HTTPError, URLError
from urllib.parse import urlparse
from urllib.request import Request, build_opener, HTTPRedirectHandler

IDENTIFIER_RE = re.compile(r"[A-Za-z0-9\-]{1,64}")
VALID_SIGNALS = {"start", "stop", "restart", "kill"}


class PteroError(Exception):
    def __init__(self, message, http_status=None, stage="pterodactyl"):
        super().__init__(message)
        self.message = message
        self.http_status = http_status
        self.stage = stage


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def valid_identifier(value):
    return bool(value and IDENTIFIER_RE.fullmatch(value))


class PteroClient:
    def __init__(self, base_url, api_key, timeout=15, allow_insecure_localhost=False):
        self.base_url = (base_url or "").strip().rstrip("/")
        self.api_key = (api_key or "").strip()
        self.timeout = timeout
        self.allow_insecure_localhost = allow_insecure_localhost

    # ------------------------------------------------------------------
    @property
    def configured(self):
        return bool(self.base_url and self.api_key)

    def _check_url(self):
        parsed = urlparse(self.base_url)
        if parsed.scheme == "https" and parsed.hostname:
            return
        if (
            self.allow_insecure_localhost
            and parsed.scheme == "http"
            and parsed.hostname in ("127.0.0.1", "localhost")
        ):
            return
        raise PteroError("PTERO_URL must be a valid https:// URL.", stage="configuration")

    def _request(self, method, path, payload=None):
        if not self.configured:
            raise PteroError(
                "PTERO_URL and PTERO_CLIENT_KEY are not configured.",
                stage="configuration",
            )
        self._check_url()

        body = json.dumps(payload).encode() if payload is not None else None
        req = Request(
            self.base_url + path,
            data=body,
            method=method,
            headers={
                "Authorization": "Bearer " + self.api_key,
                "Accept": "Application/vnd.pterodactyl.v1+json",
                "Content-Type": "application/json",
                "User-Agent": "PRIME-ZENITH-WORKER/2.4",
            },
        )
        opener = build_opener(_NoRedirect())
        try:
            with opener.open(req, timeout=self.timeout) as resp:
                raw = resp.read()
                status = resp.status
        except HTTPError as exc:
            detail = ""
            try:
                data = json.loads(exc.read(4000).decode())
                errors = data.get("errors") or []
                if errors:
                    detail = errors[0].get("detail") or errors[0].get("code") or ""
            except (ValueError, UnicodeDecodeError, OSError):
                pass
            raise PteroError(
                detail or f"Pterodactyl returned HTTP {exc.code}.",
                http_status=exc.code,
            )
        except (URLError, TimeoutError, OSError) as exc:
            raise PteroError(
                f"Could not reach Pterodactyl ({type(exc).__name__}).",
                stage="connection",
            )

        if not raw:
            return status, {}
        try:
            return status, json.loads(raw.decode())
        except (ValueError, UnicodeDecodeError):
            raise PteroError("Pterodactyl returned invalid JSON.", http_status=status)

    # ------------------------------------------------------------------
    def check_auth(self):
        """Return HTTP status of an authenticated call (raises on failure)."""
        status, _ = self._request("GET", "/api/client/account")
        return status

    def list_servers(self):
        _, data = self._request("GET", "/api/client")
        servers = []
        for item in data.get("data", []):
            a = item.get("attributes", {})
            servers.append({
                "identifier": a.get("identifier"),
                "name": a.get("name"),
                "description": a.get("description"),
                "node": a.get("node"),
                "is_suspended": a.get("is_suspended", False),
                "is_installing": a.get("is_installing", False),
            })
        return servers

    def server_status(self, identifier):
        self._need_id(identifier)
        _, data = self._request("GET", f"/api/client/servers/{identifier}/resources")
        a = data.get("attributes", {})
        r = a.get("resources", {})
        return {
            "identifier": identifier,
            "state": a.get("current_state", "unknown"),
            "is_suspended": a.get("is_suspended", False),
            "cpu_percent": r.get("cpu_absolute"),
            "memory_bytes": r.get("memory_bytes"),
            "disk_bytes": r.get("disk_bytes"),
            "network_rx_bytes": r.get("network_rx_bytes"),
            "network_tx_bytes": r.get("network_tx_bytes"),
            "uptime_ms": r.get("uptime"),
        }

    def power(self, identifier, signal):
        self._need_id(identifier)
        if signal not in VALID_SIGNALS:
            raise PteroError("Invalid power signal.", http_status=400, stage="validation")
        self._request("POST", f"/api/client/servers/{identifier}/power", {"signal": signal})
        return {"identifier": identifier, "signal": signal, "accepted": True}

    def command(self, identifier, command):
        self._need_id(identifier)
        command = (command or "").strip()
        if not command or len(command) > 500 or "\n" in command or "\r" in command:
            raise PteroError("Command must be 1-500 characters on one line.",
                             http_status=400, stage="validation")
        self._request("POST", f"/api/client/servers/{identifier}/command", {"command": command})
        return {"identifier": identifier, "accepted": True}

    @staticmethod
    def _need_id(identifier):
        if not valid_identifier(identifier):
            raise PteroError("Invalid server identifier.", http_status=400, stage="validation")
