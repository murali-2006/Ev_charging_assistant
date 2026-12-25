"""User authentication, registration, dashboard, and logout routes."""

from flask import Blueprint, flash, redirect, render_template, request, session, url_for
from sqlalchemy import text
from werkzeug.security import check_password_hash, generate_password_hash

from config import Config
from database.db import db
from modules.auth import is_safe_redirect_url, is_valid_email, login_required

user_bp = Blueprint("user", __name__)


@user_bp.route("/register", methods=["GET", "POST"])
def register():
    if session.get("user_id"):
        return redirect(url_for("user.dashboard"))

    if request.method == "POST":
        username = (request.form.get("username") or "").strip()
        email = (request.form.get("email") or "").strip().lower()
        password = request.form.get("password") or ""
        confirm_password = request.form.get("confirm_password")

        errors = []
        if len(username) < 2 or len(username) > 100:
            errors.append("Full name must be between 2 and 100 characters.")
        if not is_valid_email(email):
            errors.append("Please enter a valid email address.")
        if len(password) < 6:
            errors.append("Password must be at least 6 characters long.")
        if confirm_password is not None and password != confirm_password:
            errors.append("Passwords do not match.")

        if errors:
            for msg in errors:
                flash(msg, "danger")
            return render_template("register.html", form_username=username, form_email=email), 400

        existing_user = db.execute(
            text("SELECT id FROM users WHERE email = :email"),
            {"email": email},
        ).fetchone()
        if existing_user:
            flash("An account with that email is already registered.", "warning")
            return render_template("register.html", form_username=username, form_email=email), 409

        hashed_password = generate_password_hash(password)
        db.execute(
            text("""
                INSERT INTO users (username, email, password, is_admin)
                VALUES (:username, :email, :password, 0)
            """),
            {"username": username, "email": email, "password": hashed_password},
        )
        db.commit()
        flash("Account created successfully! Please log in.", "success")
        return redirect(url_for("user.login"))

    return render_template("register.html")


@user_bp.route("/login", methods=["GET", "POST"])
def login():
    if session.get("user_id"):
        return redirect(url_for("user.dashboard"))

    if request.method == "POST":
        email = (request.form.get("email") or "").strip().lower()
        password = request.form.get("password") or ""
        next_url = request.args.get("next") or request.form.get("next")

        if not email or not password:
            flash("Please enter both email and password.", "danger")
            return render_template("login.html", form_email=email), 400

        user = db.execute(
            text("SELECT id, username, email, password, is_admin FROM users WHERE email = :email"),
            {"email": email},
        ).fetchone()

        if user and check_password_hash(user.password, password):
            # Regenerate session state while preserving CSRF token
            session.clear()
            session.permanent = True
            session["user_id"] = user.id
            session["username"] = user.username
            session["email"] = user.email
            session["is_admin"] = bool(user.is_admin)

            flash(f"Welcome back, {user.username}!", "success")
            if is_safe_redirect_url(next_url):
                return redirect(next_url)
            if user.is_admin:
                return redirect(url_for("stations.admin"))
            return redirect(url_for("user.dashboard"))

        flash("Invalid email or password.", "danger")
        return render_template("login.html", form_email=email), 401

    return render_template("login.html")


@user_bp.route("/dashboard")
@login_required
def dashboard():
    user_id = session["user_id"]
    vehicles = db.execute(
        text("""
            SELECT id, vehicle_name, battery_capacity, connector_type,
                   max_charging_power, efficiency_km_per_kwh, is_active
            FROM vehicles
            WHERE user_id = :user_id
            ORDER BY is_active DESC, id DESC
        """),
        {"user_id": user_id},
    ).fetchall()

    active_vehicle = vehicles[0] if vehicles else None
    report_count = db.execute(
        text("SELECT COUNT(*) FROM reports WHERE user_id = :user_id"),
        {"user_id": user_id},
    ).scalar() or 0
    station_count = db.execute(text("SELECT COUNT(*) FROM stations")).scalar() or 0

    return render_template(
        "dashboard.html",
        active_vehicle=active_vehicle,
        vehicle_count=len(vehicles),
        report_count=report_count,
        station_count=station_count,
        default_efficiency=Config.DEFAULT_EFFICIENCY_KM_PER_KWH,
    )


@user_bp.route("/logout")
def logout():
    session.clear()
    flash("You have been logged out.", "info")
    return redirect(url_for("user.login"))
