"""Framework-free worker logic. app.py only wraps these for FastAPI.

Every handler returns (http_status, json_dict).
"""
import hmac
import os
from datetime import datetime, timezone

from ptero import PteroClient, PteroError

VERSION = "2.5.0"


def now_iso():
    return datetime.now(timezone.utc).isoformat()


def shared_key():
    # WORKER_KEY is the name used by the panel. The old name still works.
    return (os.environ.get("WORKER_KEY") or os.environ.get("WORKER_SHARED_SECRET") or "").strip()


def make_client():
    return PteroClient(
        os.environ.get("PTERO_URL", ""),
        os.environ.get("PTERO_CLIENT_KEY", ""),
        allow_insecure_localhost=os.environ.get("WORKER_ALLOW_LOCAL_HTTP") == "1",
    )


def check_key(supplied):
    """Return None when allowed, otherwise (status, body)."""
    expected = shared_key()
    if not expected:
        return 503, {"error": "Worker key is not configured on the worker."}
    if not supplied or not hmac.compare_digest(supplied.strip(), expected):
        return 401, {"error": "Unauthorized"}
    return None


def _fail(exc):
    code = exc.http_status or (503 if exc.stage in ("configuration", "connection") else 502)
    if exc.stage == "validation":
        code = 400
    # Pterodactyl 401/403 means OUR Pterodactyl key is bad, not the panel's key.
    if exc.http_status in (401, 403) and exc.stage == "pterodactyl":
        code = 502
    return code, {"error": exc.message, "stage": exc.stage,
                  "pterodactyl_http_status": exc.http_status}


def status(client=None):
    client = client or make_client()
    body = {
        "service": "PRIME ZENITH Worker",
        "version": VERSION,
        "status": "online",
        "connected": True,
        "time": now_iso(),
        "pterodactyl": {"configured": client.configured, "authenticated": False,
                        "http_status": None, "error": None},
        "execution_enabled": False,
    }
    if not client.configured:
        body["pterodactyl"]["error"] = "PTERO_URL / PTERO_CLIENT_KEY not set."
        body["message"] = "Worker online; Pterodactyl not configured."
        return 200, body
    try:
        code = client.check_auth()
        body["pterodactyl"].update(authenticated=True, http_status=code)
        body["execution_enabled"] = True
        body["message"] = "Worker online; Pterodactyl authentication succeeded."
    except PteroError as exc:
        body["pterodactyl"].update(http_status=exc.http_status, error=exc.message)
        body["message"] = "Worker online; Pterodactyl authentication failed."
    return 200, body


def servers(client=None):
    client = client or make_client()
    try:
        items = client.list_servers()
    except PteroError as exc:
        return _fail(exc)
    return 200, {"count": len(items), "servers": items, "time": now_iso()}


def server_status(identifier, client=None):
    client = client or make_client()
    try:
        return 200, client.server_status(identifier)
    except PteroError as exc:
        return _fail(exc)


def server_power(identifier, signal, client=None):
    client = client or make_client()
    try:
        return 200, client.power(identifier, str(signal or "").lower())
    except PteroError as exc:
        return _fail(exc)


def server_command(identifier, command, client=None):
    client = client or make_client()
    try:
        return 200, client.command(identifier, command)
    except PteroError as exc:
        return _fail(exc)


def server_logs(identifier, client=None):
    client = client or make_client()
    try:
        return 200, client.console_logs(identifier)
    except PteroError as exc:
        return _fail(exc)


def files_list(identifier, directory, client=None):
    client = client or make_client()
    try:
        return 200, client.list_files(identifier, directory)
    except PteroError as exc:
        return _fail(exc)


def files_read(identifier, path, client=None):
    client = client or make_client()
    try:
        return 200, client.read_file(identifier, path)
    except PteroError as exc:
        return _fail(exc)


def files_write(identifier, path, content, client=None):
    client = client or make_client()
    try:
        return 200, client.write_file(identifier, path, content)
    except PteroError as exc:
        return _fail(exc)


def files_delete(identifier, root, names, client=None):
    client = client or make_client()
    try:
        return 200, client.delete_files(identifier, root, names)
    except PteroError as exc:
        return _fail(exc)


def files_folder(identifier, root, name, client=None):
    client = client or make_client()
    try:
        return 200, client.create_folder(identifier, root, name)
    except PteroError as exc:
        return _fail(exc)
