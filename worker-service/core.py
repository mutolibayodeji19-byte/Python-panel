"""Framework-free worker logic. app.py only wraps these for FastAPI.

Every handler returns (http_status, json_dict).
"""
import hmac
import json
import os
from datetime import datetime, timezone

from ptero import PteroClient, PteroError

VERSION = "2.6.0"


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


def make_app_client():
    """Client that uses the APPLICATION key (ptla_), needed to create servers."""
    return PteroClient(
        os.environ.get("PTERO_URL", ""),
        os.environ.get("PTERO_APP_KEY", ""),
        allow_insecure_localhost=os.environ.get("WORKER_ALLOW_LOCAL_HTTP") == "1",
    )


CREATE_SETTINGS = ("PTERO_APP_KEY", "PTERO_NODE_ID", "PTERO_NEST_ID",
                   "PTERO_EGG_PYTHON", "PTERO_EGG_NODE", "PTERO_OWNER_ID")


def missing_create_settings():
    return [name for name in CREATE_SETTINGS if not (os.environ.get(name) or "").strip()]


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
        "server_creation": {"ready": not missing_create_settings(),
                            "missing": missing_create_settings()},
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


def _int_env(name):
    return int((os.environ.get(name) or "").strip())


def server_create(body, client=None):
    missing = missing_create_settings()
    if missing:
        return 503, {"error": "Server creation is not set up on the worker. Missing: "
                              + ", ".join(missing), "stage": "configuration"}
    body = body or {}
    runtime = str(body.get("runtime") or "").lower()
    if runtime not in ("python", "node"):
        return 400, {"error": "runtime must be python or node.", "stage": "validation"}
    limits = {}
    for field, top in (("memory_mb", 65536), ("disk_mb", 1048576), ("cpu", 1600)):
        value = body.get(field)
        if not isinstance(value, int) or isinstance(value, bool) or value < 0 or value > top:
            return 400, {"error": f"{field} is invalid.", "stage": "validation"}
        limits[field] = value
    try:
        overrides = json.loads(os.environ.get("PTERO_ENV_JSON") or "{}")
        if not isinstance(overrides, dict):
            raise ValueError
        egg = _int_env("PTERO_EGG_PYTHON" if runtime == "python" else "PTERO_EGG_NODE")
        settings = dict(owner_id=_int_env("PTERO_OWNER_ID"), node_id=_int_env("PTERO_NODE_ID"),
                        nest_id=_int_env("PTERO_NEST_ID"), egg_id=egg)
    except ValueError:
        return 503, {"error": "A PTERO_* setting on the worker is not a valid number or JSON.",
                     "stage": "configuration"}
    client = client or make_app_client()
    try:
        created = client.create_server(
            body.get("name"), memory=limits["memory_mb"], disk=limits["disk_mb"],
            cpu=limits["cpu"], env_overrides={str(k): str(v) for k, v in overrides.items()},
            **settings)
    except PteroError as exc:
        return _fail(exc)
    return 200, created
