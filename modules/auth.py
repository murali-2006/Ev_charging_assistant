"""Authentication, authorization, CSRF protection, and validation helpers."""

import re
import secrets
from functools import wraps
from typing import Optional
from urllib.parse import urlparse

from flask import abort, flash, jsonify, redirect, request, session, url_for
from sqlalchemy import text

from database.db import db

EMAIL_REGEX = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def generate_csrf_token() -> str:
    """Return the session CSRF token, creating one if needed."""
    token = session.get("_csrf_token")
    if not token:
        token = secrets.token_urlsafe(32)
        session["_csrf_token"] = token
    return token


def validate_csrf_token() -> bool:
    """Validate CSRF token submitted via form field or HTTP header."""
    expected = session.get("_csrf_token")
    if not expected:
        return False
    provided = (
        request.form.get("csrf_token")
        or request.headers.get("X-CSRF-Token")
        or ""
    )
    return secrets.compare_digest(expected, provided)


def is_api_request() -> bool:
    """Check whether the current request expects a JSON response."""
    return (
        request.path.startswith("/api/")
        or request.accept_mimetypes.best == "application/json"
        and not request.accept_mimetypes.accept_html
    )


def current_user():
    """Fetch the currently logged-in user row, or None."""
    user_id = session.get("user_id")
    if not user_id:
        return None
    return db.execute(
        text("SELECT id, username, email, is_admin FROM users WHERE id = :id"),
        {"id": user_id},
    ).fetchone()


def login_required(view):
    """Protect routes that require an authenticated user."""
    @wraps(view)
    def wrapped(*args, **kwargs):
        user = current_user()
        if not user:
            session.clear()
            if is_api_request():
                return jsonify({"success": False, "error": "Authentication required."}), 401
            flash("Please log in to continue.", "warning")
            return redirect(url_for("user.login", next=request.path))
        # Keep session flags synced with DB
        session["username"] = user.username
        session["is_admin"] = bool(user.is_admin)
        return view(*args, **kwargs)
    return wrapped


def admin_required(view):
    """Protect admin routes using server-side database verification."""
    @wraps(view)
    def wrapped(*args, **kwargs):
        user = current_user()
        if not user:
            session.clear()
            if is_api_request():
                return jsonify({"success": False, "error": "Authentication required."}), 401
            flash("Please log in with an administrator account.", "warning")
            return redirect(url_for("user.login", next=request.path))
        session["username"] = user.username
        session["is_admin"] = bool(user.is_admin)
        if not user.is_admin:
            if is_api_request():
                return jsonify({"success": False, "error": "Administrator access required."}), 403
            abort(403)
        return view(*args, **kwargs)
    return wrapped


def is_safe_redirect_url(target: Optional[str]) -> bool:
    """Allow only relative internal redirects."""
    if not target:
        return False
    parsed = urlparse(target)
    return not parsed.scheme and not parsed.netloc and target.startswith("/") and not target.startswith("//")


def is_valid_email(email: str) -> bool:
    return bool(email and len(email) <= 150 and EMAIL_REGEX.match(email))


def parse_float(raw_value, *, field_name: str, min_value: Optional[float] = None,
                max_value: Optional[float] = None, required: bool = True) -> tuple[Optional[float], Optional[str]]:
    """Parse and range-check a floating-point input."""
    if raw_value is None or str(raw_value).strip() == "":
        if required:
            return None, f"{field_name} is required."
        return None, None
    try:
        value = float(str(raw_value).strip())
    except ValueError:
        return None, f"{field_name} must be a valid number."
    if min_value is not None and value < min_value:
        return None, f"{field_name} must be at least {min_value:g}."
    if max_value is not None and value > max_value:
        return None, f"{field_name} must be at most {max_value:g}."
    return value, None

