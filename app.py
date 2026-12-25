"""Main Flask application entry point for Smart EV Charging Assistant."""

import logging

from flask import Flask, flash, jsonify, redirect, render_template, request

from config import Config
from database.db import create_tables, db
from modules.auth import generate_csrf_token, is_api_request, validate_csrf_token
from modules.recommendation.routes import recommendation_bp
from modules.reports.routes import reports_bp
from modules.stations.routes import station_bp
from modules.user.routes import user_bp
from modules.vehicle.routes import vehicle_bp

logging.basicConfig(
    level=logging.INFO if not Config.IS_PRODUCTION else logging.WARNING,
    format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
)
logger = logging.getLogger(__name__)


def create_app() -> Flask:
    app = Flask(__name__)
    app.config.from_object(Config)

    if Config.IS_PRODUCTION and Config.SECRET_KEY_IS_EPHEMERAL:
        logger.warning(
            "SECRET_KEY environment variable is not set! "
            "Set a strong persistent SECRET_KEY in production."
        )

    # Ensure database schema exists (non-destructive)
    create_tables()

    # Register blueprints
    app.register_blueprint(user_bp)
    app.register_blueprint(vehicle_bp)
    app.register_blueprint(station_bp)
    app.register_blueprint(recommendation_bp)
    app.register_blueprint(reports_bp)

    # Expose CSRF token helper to all Jinja templates
    @app.context_processor
    def inject_globals():
        return {
            "csrf_token": generate_csrf_token,
            "app_name": "Smart EV Charging Assistant",
        }

    # CSRF protection for state-changing requests
    @app.before_request
    def enforce_csrf():
        if not app.config.get("WTF_CSRF_ENABLED", True):
            return None
        if request.method in ("POST", "PUT", "PATCH", "DELETE"):
            if not validate_csrf_token():
                logger.warning("Blocked request due to missing/invalid CSRF token: %s %s", request.method, request.path)
                if is_api_request():
                    return jsonify({"success": False, "error": "Invalid or expired CSRF token. Please refresh the page."}), 400
                flash("Your form session expired. Please try again.", "warning")
                return redirect(request.referrer or "/")
        return None

    # Clean up scoped SQLAlchemy session after every request
    @app.teardown_appcontext
    def remove_session(exception=None):
        if exception:
            db.rollback()
        db.remove()

    # Safe security headers
    @app.after_request
    def add_security_headers(response):
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
        response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
        return response

    # Main landing page
    @app.route("/")
    def home():
        return render_template("index.html")

    # Friendly error handlers
    @app.errorhandler(403)
    def forbidden(_err):
        if is_api_request():
            return jsonify({"success": False, "error": "Administrator access required."}), 403
        return render_template(
            "error.html",
            code=403,
            title="Access Denied",
            message="You do not have permission to view this page.",
        ), 403

    @app.errorhandler(404)
    def not_found(_err):
        if is_api_request():
            return jsonify({"success": False, "error": "Resource not found."}), 404
        return render_template(
            "error.html",
            code=404,
            title="Page Not Found",
            message="The page or record you requested could not be found.",
        ), 404

    @app.errorhandler(500)
    def internal_error(_err):
        db.rollback()
        if is_api_request():
            return jsonify({"success": False, "error": "An unexpected server error occurred."}), 500
        return render_template(
            "error.html",
            code=500,
            title="Server Error",
            message="Something went wrong on our side. Please try again shortly.",
        ), 500

    return app


app = create_app()


if __name__ == "__main__":
    app.run(debug=Config.DEBUG)
