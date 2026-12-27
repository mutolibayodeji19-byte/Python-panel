import os
import posixpath
import shutil
import zipfile
from datetime import datetime
from pathlib import Path

from urllib.parse import quote

from flask import (
    Blueprint, render_template, request, redirect, url_for,
    flash, abort, current_app, jsonify
)
from flask_login import login_required, current_user
from werkzeug.utils import secure_filename

from database.database import db
from database.hosting_models import HostingServer, ServerOrder
from database.models import User
from plans import PLANS, RUNTIMES, get_plan, create_payload
from routes.worker import worker_request, valid_identifier
from security import csrf_protected

hosting = Blueprint("hosting", __name__, url_prefix="/hosting")
ALLOWED_RUNTIMES = {"python", "node"}
MAX_UPLOAD_BYTES = 25 * 1024 * 1024
MAX_ZIP_FILES = 200
MAX_ZIP_UNPACKED = 50 * 1024 * 1024


def server_dir(server):
    root = Path(current_app.instance_path) / "hosting_data"
    root.mkdir(parents=True, exist_ok=True)
    folder = root / str(server.id)
    folder.mkdir(parents=True, exist_ok=True)
    return folder



def server_action_redirect(server):
    if request.form.get("return_to") == "dashboard":
        return redirect(url_for("dashboard.home", server=server.id))
    return redirect(url_for("hosting.detail", server_id=server.id))

def get_server(server_id):
    server = db.session.get(HostingServer, server_id)
    if server is None:
        abort(404)
    if server.owner_id != current_user.id and not getattr(current_user, "is_admin", False):
        abort(403)
    return server


def list_files(folder):
    result = []
    for path in sorted(folder.rglob("*")):
        if path.is_file():
            result.append({
                "name": path.relative_to(folder).as_posix(),
                "size": path.stat().st_size
            })
    return result[:500]


def safe_zip_extract(archive, destination):
    with zipfile.ZipFile(archive) as zf:
        entries = [x for x in zf.infolist() if not x.is_dir()]
        if len(entries) > MAX_ZIP_FILES:
            raise ValueError("ZIP contains too many files (maximum 200).")

        total = sum(x.file_size for x in entries)
        if total > MAX_ZIP_UNPACKED:
            raise ValueError("ZIP expands beyond the 50 MB limit.")

        for item in entries:
            name = item.filename.replace("\\", "/")
            normalized = posixpath.normpath(name)

            if (name.startswith("/") or normalized in (".", "..")
                    or normalized.startswith("../")
                    or ":" in normalized.split("/")[0]):
                raise ValueError("ZIP contains an unsafe file path.")

            # Do not extract symbolic links.
            if (item.external_attr >> 16) & 0o170000 == 0o120000:
                raise ValueError("ZIP symbolic links are not allowed.")

            parts = [secure_filename(p) for p in normalized.split("/")]
            if not parts or any(not p or p in (".", "..") for p in parts):
                raise ValueError("ZIP contains an invalid filename.")

            target = destination.joinpath(*parts)
            target.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(item) as source, open(target, "wb") as output:
                shutil.copyfileobj(source, output)


@hosting.route("/")
@login_required
def index():
    if getattr(current_user, "is_admin", False):
        servers = HostingServer.query.order_by(HostingServer.created_at.desc()).all()
    else:
        servers = HostingServer.query.filter_by(owner_id=current_user.id).order_by(
            HostingServer.created_at.desc()
        ).all()
    is_admin = getattr(current_user, "is_admin", False)
    my_orders = ServerOrder.query.filter_by(user_id=current_user.id).order_by(
        ServerOrder.created_at.desc()).limit(20).all()
    pending = []
    if is_admin:
        pending = ServerOrder.query.filter(
            ServerOrder.status.in_(("pending", "creating"))
        ).order_by(ServerOrder.created_at.asc()).all()
        names = {u.id: u.username for u in User.query.filter(
            User.id.in_({o.user_id for o in pending} or {0})).all()}
        for order in pending:
            order.username = names.get(order.user_id, "unknown")
    plan_labels = {p["key"]: p["label"] for p in PLANS}
    return render_template(
        "hosting.html", servers=servers, plans=PLANS, my_orders=my_orders,
        pending_orders=pending, plan_labels=plan_labels,
        contact_url=os.environ.get("ORDER_CONTACT_URL", ""))


@hosting.route("/create", methods=["POST"])
@login_required
def create():
    name = request.form.get("name", "").strip()
    runtime = request.form.get("runtime", "").lower().strip()

    if not name or len(name) > 80:
        flash("Enter a server name of 1–80 characters.", "error")
        return redirect(url_for("hosting.index"))

    if runtime not in ALLOWED_RUNTIMES:
        flash("Choose Python or Node.js.", "error")
        return redirect(url_for("hosting.index"))

    server = HostingServer(
        name=name,
        runtime=runtime,
        owner_id=current_user.id,
        startup_command="python main.py" if runtime == "python" else "node index.js"
    )
    db.session.add(server)
    db.session.commit()
    server_dir(server)
    flash("Project created. Upload its files to continue.", "success")
    return redirect(url_for("hosting.detail", server_id=server.id))


@hosting.route("/<int:server_id>")
@login_required
def detail(server_id):
    server = get_server(server_id)
    folder = server_dir(server)
    return render_template(
        "hosting_detail.html",
        server=server,
        files=list_files(folder)
    )


@hosting.route("/<int:server_id>/upload", methods=["POST"])
@login_required
def upload(server_id):
    server = get_server(server_id)
    if request.content_length and request.content_length > MAX_UPLOAD_BYTES:
        flash("Upload too large. Maximum request size is 25 MB.", "error")
        return server_action_redirect(server)

    folder = server_dir(server)
    uploaded = request.files.getlist("files")
    if not uploaded or all(not f.filename for f in uploaded):
        flash("Choose a file or ZIP first.", "error")
        return server_action_redirect(server)

    try:
        for file in uploaded:
            if not file.filename:
                continue
            original = file.filename.replace("\\", "/").split("/")[-1]
            filename = secure_filename(original)
            if not filename:
                raise ValueError("A filename is invalid.")

            if filename.lower().endswith(".zip"):
                import tempfile
                with tempfile.NamedTemporaryFile(suffix=".zip") as temp:
                    file.save(temp.name)
                    safe_zip_extract(temp.name, folder)
            else:
                file.save(folder / filename)

        flash("Upload completed.", "success")
    except (ValueError, zipfile.BadZipFile, OSError) as exc:
        flash(f"Upload failed: {exc}", "error")

    return server_action_redirect(server)


@hosting.route("/<int:server_id>/settings", methods=["POST"])
@login_required
def settings(server_id):
    server = get_server(server_id)
    command = request.form.get("startup_command", "").strip()
    if not command or len(command) > 500:
        flash("Startup command must contain 1–500 characters.", "error")
    else:
        server.startup_command = command
        db.session.commit()
        flash("Startup command saved. It is not executed until a worker is connected.", "success")
    return server_action_redirect(server)


@hosting.route("/<int:server_id>/delete-file", methods=["POST"])
@login_required
def delete_file(server_id):
    server = get_server(server_id)
    name = request.form.get("name", "")
    folder = server_dir(server).resolve()
    target = (folder / name).resolve()

    if target == folder or folder not in target.parents or not target.is_file():
        abort(400)

    target.unlink()
    flash("File deleted.", "success")
    return server_action_redirect(server)


@hosting.route("/<int:server_id>/delete", methods=["POST"])
@login_required
def delete_server(server_id):
    server = get_server(server_id)
    folder = server_dir(server)
    shutil.rmtree(folder, ignore_errors=True)
    db.session.delete(server)
    db.session.commit()
    flash("Project and its uploaded files were deleted.", "success")
    return redirect(url_for("hosting.index"))


# ----------------------------------------------------------------------
# Live server controls (through the PRIME ZENITH worker -> Pterodactyl)
# ----------------------------------------------------------------------
@hosting.route("/<int:server_id>/link", methods=["POST"])
@login_required
def link_server(server_id):
    """Admin only: connect this project to a Pterodactyl server identifier."""
    if not getattr(current_user, "is_admin", False):
        abort(403)

    server = get_server(server_id)
    identifier = request.form.get("identifier", "").strip()

    if identifier and not valid_identifier(identifier):
        flash("Identifier must be letters and numbers only (max 64).", "error")
    else:
        server.pterodactyl_identifier = identifier or None
        db.session.commit()
        flash(
            "Project linked to Pterodactyl server." if identifier
            else "Pterodactyl link removed.",
            "success",
        )
    return server_action_redirect(server)


def _linked_identifier(server):
    identifier = server.pterodactyl_identifier
    if not identifier or not valid_identifier(identifier):
        return None
    return identifier


@hosting.route("/<int:server_id>/status", methods=["GET"])
@login_required
def live_status(server_id):
    server = get_server(server_id)
    identifier = _linked_identifier(server)

    if not identifier:
        return jsonify(linked=False, state="not_linked",
                       message="This project is not linked to a server yet."), 200

    data, error, code = worker_request(f"/worker/servers/{identifier}/status")
    if error:
        current_app.logger.warning(
            "Live status failed for project %s: %s", server.id, error.get("error"))
        return jsonify(linked=True, state="unavailable",
                       message=error.get("error", "Worker error."),
                       stage=error.get("stage")), 200

    return jsonify(linked=True, **data), 200


@hosting.route("/<int:server_id>/power", methods=["POST"])
@login_required
@csrf_protected
def live_power(server_id):
    server = get_server(server_id)
    identifier = _linked_identifier(server)
    if not identifier:
        return jsonify(error="This project is not linked to a server."), 409

    payload = request.get_json(silent=True) or {}
    signal = str(payload.get("signal", "")).lower()
    if signal not in {"start", "stop", "restart"}:
        return jsonify(error="Signal must be start, stop or restart."), 400

    data, error, code = worker_request(
        f"/worker/servers/{identifier}/power", method="POST",
        payload={"signal": signal})
    if error:
        current_app.logger.warning(
            "Power %s failed for project %s: %s", signal, server.id, error.get("error"))
        return jsonify(error=error.get("error", "Worker error.")), (
            code if code in (400, 409, 502, 503) else 502)

    current_app.logger.info(
        "User %s sent %s to project %s", current_user.id, signal, server.id)
    return jsonify(data), 200


@hosting.route("/<int:server_id>/command", methods=["POST"])
@login_required
@csrf_protected
def live_command(server_id):
    server = get_server(server_id)
    identifier = _linked_identifier(server)
    if not identifier:
        return jsonify(error="This project is not linked to a server."), 409

    payload = request.get_json(silent=True) or {}
    command = str(payload.get("command", "")).strip()
    if not command or len(command) > 500 or "\n" in command or "\r" in command:
        return jsonify(error="Command must be 1-500 characters on one line."), 400

    data, error, code = worker_request(
        f"/worker/servers/{identifier}/command", method="POST",
        payload={"command": command})
    if error:
        return jsonify(error=error.get("error", "Worker error.")), (
            code if code in (400, 409, 502, 503) else 502)

    current_app.logger.info(
        "User %s sent a console command to project %s", current_user.id, server.id)
    return jsonify(data), 200


# ----------------------------------------------------------------------
# Console output and file manager (through the worker -> Pterodactyl)
# ----------------------------------------------------------------------
def _proxy(server, path, method="GET", payload=None, ok_codes=(400, 404, 409, 413, 415, 502, 503)):
    """Call the worker for a linked project and return a Flask JSON response."""
    identifier = _linked_identifier(server)
    if not identifier:
        return jsonify(error="This project is not linked to a server."), 409
    data, error, code = worker_request(
        path.replace("{id}", identifier), method=method, payload=payload)
    if error:
        current_app.logger.warning(
            "Worker call %s failed for project %s: %s", path.split("{id}")[-1],
            server.id, error.get("error"))
        return jsonify(error=error.get("error", "Worker error."),
                       stage=error.get("stage")), (code if code in ok_codes else 502)
    return jsonify(data), 200


@hosting.route("/<int:server_id>/logs", methods=["GET"])
@login_required
def live_logs(server_id):
    return _proxy(get_server(server_id), "/worker/servers/{id}/logs")


@hosting.route("/<int:server_id>/files", methods=["GET"])
@login_required
def live_files(server_id):
    directory = request.args.get("directory", "/")
    return _proxy(get_server(server_id),
                  "/worker/servers/{id}/files?directory=" + quote(directory, safe=""))


@hosting.route("/<int:server_id>/file", methods=["GET"])
@login_required
def live_file_read(server_id):
    path = request.args.get("path", "")
    return _proxy(get_server(server_id),
                  "/worker/servers/{id}/files/contents?file=" + quote(path, safe=""))


@hosting.route("/<int:server_id>/file", methods=["POST"])
@login_required
@csrf_protected
def live_file_write(server_id):
    payload = request.get_json(silent=True) or {}
    path, content = payload.get("path"), payload.get("content")
    if not isinstance(path, str) or not isinstance(content, str):
        return jsonify(error="Path and content are required."), 400
    current_app.logger.info("User %s saved %s in project %s", current_user.id, path, server_id)
    return _proxy(get_server(server_id), "/worker/servers/{id}/files/write",
                  method="POST", payload={"file": path, "content": content})


@hosting.route("/<int:server_id>/file/delete", methods=["POST"])
@login_required
@csrf_protected
def live_file_delete(server_id):
    payload = request.get_json(silent=True) or {}
    root, names = payload.get("root", "/"), payload.get("files")
    if not isinstance(root, str) or not isinstance(names, list):
        return jsonify(error="Invalid request."), 400
    current_app.logger.info("User %s deleted %s in project %s", current_user.id, names, server_id)
    return _proxy(get_server(server_id), "/worker/servers/{id}/files/delete",
                  method="POST", payload={"root": root, "files": names})


@hosting.route("/<int:server_id>/file/folder", methods=["POST"])
@login_required
@csrf_protected
def live_file_folder(server_id):
    payload = request.get_json(silent=True) or {}
    root, name = payload.get("root", "/"), payload.get("name")
    if not isinstance(root, str) or not isinstance(name, str):
        return jsonify(error="Invalid request."), 400
    return _proxy(get_server(server_id), "/worker/servers/{id}/files/folder",
                  method="POST", payload={"root": root, "name": name})


@hosting.route("/servers-list", methods=["GET"])
@login_required
def servers_list():
    """Admin only: real Pterodactyl servers, so one can be picked instead of typed."""
    if not getattr(current_user, "is_admin", False):
        abort(403)
    data, error, code = worker_request("/worker/servers")
    if error:
        return jsonify(error=error.get("error", "Worker error."),
                       stage=error.get("stage")), (code if code in (400, 409, 502, 503) else 502)
    return jsonify(servers=data.get("servers", [])), 200



# ----------------------------------------------------------------------
# Server orders: the customer asks, the owner confirms, then it is created.
# ----------------------------------------------------------------------
@hosting.route("/order", methods=["POST"])
@login_required
@csrf_protected
def order_server():
    data = request.get_json(silent=True) or {}
    name = str(data.get("name", "")).strip()
    runtime = str(data.get("runtime", "")).lower().strip()
    plan = get_plan(str(data.get("plan", "")))
    if not name or len(name) > 80:
        return jsonify(error="Enter a server name of 1-80 characters."), 400
    if runtime not in RUNTIMES:
        return jsonify(error="Choose Python or Node.js."), 400
    if plan is None:
        return jsonify(error="Choose a plan."), 400
    open_orders = ServerOrder.query.filter(
        ServerOrder.user_id == current_user.id,
        ServerOrder.status.in_(("pending", "creating"))).count()
    if open_orders >= 3:
        return jsonify(error="You already have 3 orders waiting for confirmation."), 429
    order = ServerOrder(user_id=current_user.id, name=name, runtime=runtime,
                        plan_key=plan["key"], price=plan["price"])
    db.session.add(order)
    db.session.commit()
    return jsonify(ok=True, id=order.id, price=order.price), 201


def _admin_only():
    if not getattr(current_user, "is_admin", False):
        abort(403)


@hosting.route("/orders/<int:order_id>/confirm", methods=["POST"])
@login_required
@csrf_protected
def confirm_order(order_id):
    _admin_only()
    order = db.session.get(ServerOrder, order_id)
    if order is None:
        abort(404)
    # Claim the order first so a double tap cannot create two servers.
    claimed = ServerOrder.query.filter_by(id=order_id, status="pending").update(
        {"status": "creating", "error": None})
    db.session.commit()
    if not claimed:
        return jsonify(error="This order is not waiting for confirmation."), 409
    order = db.session.get(ServerOrder, order_id)
    plan = get_plan(order.plan_key)
    if plan is None:
        order.status, order.error = "pending", "Plan no longer exists."
        db.session.commit()
        return jsonify(error=order.error), 400

    data, error, code = worker_request(
        "/worker/servers/create", method="POST",
        payload=create_payload(order.name, order.runtime, plan))
    if error:
        order.status = "pending"
        order.error = str(error.get("error", "Worker error."))[:300]
        db.session.commit()
        return jsonify(error=order.error, stage=error.get("stage")), (
            code if code in (400, 409, 502, 503) else 502)

    identifier = (data or {}).get("identifier")
    if not valid_identifier(identifier or ""):
        order.status, order.error = "pending", "Worker returned no valid server identifier."
        db.session.commit()
        return jsonify(error=order.error), 502
    server = HostingServer(
        name=order.name, runtime=order.runtime, owner_id=order.user_id,
        startup_command="python main.py" if order.runtime == "python" else "node index.js",
        pterodactyl_identifier=identifier)
    db.session.add(server)
    db.session.flush()
    order.status, order.server_id, order.error = "confirmed", server.id, None
    order.reviewed_at = datetime.utcnow()
    db.session.commit()
    return jsonify(ok=True, server_id=server.id, identifier=identifier), 200


@hosting.route("/orders/<int:order_id>/reject", methods=["POST"])
@login_required
@csrf_protected
def reject_order(order_id):
    _admin_only()
    changed = ServerOrder.query.filter_by(id=order_id, status="pending").update(
        {"status": "rejected", "reviewed_at": datetime.utcnow()})
    db.session.commit()
    if not changed:
        return jsonify(error="This order is not waiting for confirmation."), 409
    return jsonify(ok=True), 200
