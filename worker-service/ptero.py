"""Minimal Pterodactyl *client API* wrapper (standard library only).

Uses a Pterodactyl CLIENT API key (starts with ptlc_), created in the
Pterodactyl panel under Account -> API Credentials.
"""
import json
import re
import time
from urllib.parse import quote
from urllib.error import HTTPError, URLError
from urllib.parse import urlparse
from urllib.request import Request, build_opener, HTTPRedirectHandler

import wsclient

IDENTIFIER_RE = re.compile(r"[A-Za-z0-9\-]{1,64}")
VALID_SIGNALS = {"start", "stop", "restart", "kill"}
ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b\][^\x07]*\x07|\x1b[()][A-Za-z0-9]")
MAX_FILE_BYTES = 1024 * 1024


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

    def _request(self, method, path, payload=None, raw_body=None, want_raw=False):
        if not self.configured:
            raise PteroError(
                "PTERO_URL and PTERO_CLIENT_KEY are not configured.",
                stage="configuration",
            )
        self._check_url()

        if raw_body is not None:
            body, ctype = raw_body.encode("utf-8"), "text/plain"
        else:
            body = json.dumps(payload).encode() if payload is not None else None
            ctype = "application/json"
        req = Request(
            self.base_url + path,
            data=body,
            method=method,
            headers={
                "Authorization": "Bearer " + self.api_key,
                "Accept": "Application/vnd.pterodactyl.v1+json",
                "Content-Type": ctype,
                "User-Agent": "PRIME-ZENITH-WORKER/2.4",
            },
        )
        opener = build_opener(_NoRedirect())
        try:
            with opener.open(req, timeout=self.timeout) as resp:
                raw = resp.read(MAX_FILE_BYTES + 1 if want_raw else -1)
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

        if want_raw:
            if len(raw) > MAX_FILE_BYTES:
                raise PteroError("File is larger than 1 MB.", http_status=413, stage="validation")
            return status, raw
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

    # ------------------------------------------------------------------
    # Creating servers (needs an APPLICATION api key, ptla_...)
    # ------------------------------------------------------------------
    def _free_allocation(self, node_id):
        for page in range(1, 51):
            _, data = self._request(
                "GET", f"/api/application/nodes/{int(node_id)}/allocations?per_page=100&page={page}")
            for item in data.get("data", []):
                attrs = item.get("attributes", {})
                if not attrs.get("assigned"):
                    return attrs.get("id")
            pagination = (data.get("meta") or {}).get("pagination") or {}
            if page >= int(pagination.get("total_pages") or 1):
                break
        raise PteroError("No free port is left on the node. Add more allocations in Pterodactyl.",
                         http_status=409, stage="capacity")

    def create_server(self, name, owner_id, node_id, nest_id, egg_id,
                      memory, disk, cpu, env_overrides=None):
        name = (name or "").strip()
        if not name or len(name) > 80:
            raise PteroError("Server name must be 1-80 characters.", http_status=400, stage="validation")
        for label, value in (("owner", owner_id), ("node", node_id), ("nest", nest_id),
                             ("egg", egg_id), ("memory", memory), ("disk", disk), ("cpu", cpu)):
            if not isinstance(value, int) or isinstance(value, bool) or value < 0:
                raise PteroError(f"Invalid {label} value.", http_status=400, stage="validation")

        _, egg_data = self._request(
            "GET", f"/api/application/nests/{nest_id}/eggs/{egg_id}?include=variables")
        egg = egg_data.get("attributes", {})
        image = egg.get("docker_image")
        if not image:
            images = egg.get("docker_images") or {}
            image = next(iter(images.values()), None)
        if not image or not egg.get("startup"):
            raise PteroError("The egg has no Docker image or startup command.",
                             http_status=502, stage="pterodactyl")
        environment = {}
        for var in (egg.get("relationships", {}).get("variables", {}).get("data") or []):
            attrs = var.get("attributes", {})
            if attrs.get("env_variable"):
                environment[attrs["env_variable"]] = attrs.get("default_value") or ""
        environment.update(env_overrides or {})

        allocation_id = self._free_allocation(node_id)
        body = {
            "name": name,
            "user": owner_id,
            "egg": egg_id,
            "docker_image": image,
            "startup": egg["startup"],
            "environment": environment,
            "limits": {"memory": memory, "swap": 0, "disk": disk, "io": 500, "cpu": cpu},
            "feature_limits": {"databases": 0, "allocations": 1, "backups": 1},
            "allocation": {"default": allocation_id},
            "start_on_completion": True,
        }
        _, created = self._request("POST", "/api/application/servers", body)
        attrs = created.get("attributes", {})
        if not attrs.get("identifier"):
            raise PteroError("Pterodactyl did not return a server identifier.",
                             http_status=502, stage="pterodactyl")
        return {"identifier": attrs["identifier"], "uuid": attrs.get("uuid"),
                "id": attrs.get("id"), "name": attrs.get("name", name)}

    # ------------------------------------------------------------------
    # Files
    # ------------------------------------------------------------------
    @staticmethod
    def _clean_path(path, allow_root=True):
        path = path or "/"
        if (not path.startswith("/") or "\x00" in path or len(path) > 1024
                or any(part == ".." for part in path.split("/"))):
            raise PteroError("Invalid file path.", http_status=400, stage="validation")
        if not allow_root and path == "/":
            raise PteroError("Invalid file path.", http_status=400, stage="validation")
        return path

    def list_files(self, identifier, directory="/"):
        self._need_id(identifier)
        directory = self._clean_path(directory)
        _, data = self._request(
            "GET", f"/api/client/servers/{identifier}/files/list?directory={quote(directory, safe='')}")
        items = []
        for item in data.get("data", []):
            a = item.get("attributes", {})
            items.append({
                "name": a.get("name"),
                "is_file": bool(a.get("is_file")),
                "size": a.get("size"),
                "mimetype": a.get("mimetype"),
                "modified_at": a.get("modified_at"),
            })
        items.sort(key=lambda i: (i["is_file"], (i["name"] or "").lower()))
        return {"directory": directory, "items": items}

    def read_file(self, identifier, path):
        self._need_id(identifier)
        path = self._clean_path(path, allow_root=False)
        _, raw = self._request(
            "GET", f"/api/client/servers/{identifier}/files/contents?file={quote(path, safe='')}",
            want_raw=True)
        if b"\x00" in raw:
            raise PteroError("This looks like a binary file and can't be edited here.",
                             http_status=415, stage="validation")
        return {"path": path, "content": raw.decode("utf-8", "replace")}

    def write_file(self, identifier, path, content):
        self._need_id(identifier)
        path = self._clean_path(path, allow_root=False)
        if not isinstance(content, str) or len(content.encode("utf-8")) > MAX_FILE_BYTES:
            raise PteroError("Content must be text under 1 MB.", http_status=400, stage="validation")
        self._request(
            "POST", f"/api/client/servers/{identifier}/files/write?file={quote(path, safe='')}",
            raw_body=content)
        return {"path": path, "saved": True}

    def delete_files(self, identifier, root, names):
        self._need_id(identifier)
        root = self._clean_path(root)
        if (not isinstance(names, list) or not names or len(names) > 50
                or any((not isinstance(n, str) or not n or "/" in n or n in (".", "..")) for n in names)):
            raise PteroError("Invalid file names.", http_status=400, stage="validation")
        self._request("POST", f"/api/client/servers/{identifier}/files/delete",
                      {"root": root, "files": names})
        return {"deleted": names}

    def create_folder(self, identifier, root, name):
        self._need_id(identifier)
        root = self._clean_path(root)
        if not isinstance(name, str) or not name or "/" in name or name in (".", "..") or len(name) > 200:
            raise PteroError("Invalid folder name.", http_status=400, stage="validation")
        self._request("POST", f"/api/client/servers/{identifier}/files/create-folder",
                      {"root": root, "name": name})
        return {"created": name}

    # ------------------------------------------------------------------
    # Console output (Pterodactyl websocket)
    # ------------------------------------------------------------------
    def console_logs(self, identifier, max_seconds=3.0, max_lines=300):
        self._need_id(identifier)
        _, data = self._request("GET", f"/api/client/servers/{identifier}/websocket")
        info = data.get("data", {})
        token, socket_url = info.get("token"), info.get("socket")
        if not token or not socket_url:
            raise PteroError("Pterodactyl gave no console socket.", stage="pterodactyl")

        deadline = time.monotonic() + max_seconds
        lines, state = [], None
        try:
            ws = wsclient.connect(
                socket_url, origin=self.base_url, timeout=8,
                allow_insecure_localhost=self.allow_insecure_localhost)
        except (wsclient.WSError, OSError) as exc:
            raise PteroError(f"Could not open the console socket ({exc}).", stage="connection")
        try:
            ws.send_text(json.dumps({"event": "auth", "args": [token]}))
            authed = False
            while time.monotonic() < deadline:
                raw = ws.recv_text(timeout=0.8 if authed else 3.0)
                if raw is None:
                    if ws.closed or authed:
                        break
                    continue
                try:
                    msg = json.loads(raw)
                except ValueError:
                    continue
                event, args = msg.get("event"), msg.get("args") or []
                if event == "auth success":
                    authed = True
                    ws.send_text(json.dumps({"event": "send logs", "args": [None]}))
                elif event == "console output" and args:
                    lines.append(ANSI_RE.sub("", str(args[0])).rstrip("\r\n"))
                elif event == "status" and args:
                    state = args[0]
                elif event in ("jwt error", "daemon error"):
                    raise PteroError(str(args[0]) if args else "Console socket error.", stage="pterodactyl")
            if not authed:
                raise PteroError("Console socket did not authenticate.", stage="connection")
        except (wsclient.WSError, OSError) as exc:
            raise PteroError(f"Console socket failed ({exc}).", stage="connection")
        finally:
            ws.close()
        return {"identifier": identifier, "lines": lines[-max_lines:], "state": state}

    @staticmethod
    def _need_id(identifier):
        if not valid_identifier(identifier):
            raise PteroError("Invalid server identifier.", http_status=400, stage="validation")
