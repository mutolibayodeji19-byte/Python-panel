"""Small CSRF helper for JSON endpoints (no extra dependency needed)."""
import hmac
import secrets
from functools import wraps

from flask import jsonify, request, session


def csrf_token():
    token = session.get("_csrf")
    if not token:
        token = secrets.token_urlsafe(32)
        session["_csrf"] = token
    return token


def csrf_protected(view):
    """Require the X-CSRF-Token header to match the session token."""
    @wraps(view)
    def wrapper(*args, **kwargs):
        sent = request.headers.get("X-CSRF-Token", "")
        expected = session.get("_csrf", "")
        if not expected or not hmac.compare_digest(sent, expected):
            return jsonify(error="Invalid or missing CSRF token. Refresh the page."), 400
        return view(*args, **kwargs)
    return wrapper
