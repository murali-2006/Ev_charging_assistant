"""User station issue reporting and admin report review routes."""

from flask import Blueprint, abort, flash, redirect, render_template, request, session, url_for
from sqlalchemy import text

from config import Config
from database.db import db
from modules.auth import admin_required, login_required

reports_bp = Blueprint("reports", __name__)


@reports_bp.route("/reports")
@login_required
def my_reports():
    user_id = session["user_id"]
    rows = db.execute(
        text("""
            SELECT r.*, s.station_name AS db_station_name
            FROM reports r
            LEFT JOIN stations s ON r.station_id = s.id
            WHERE r.user_id = :user_id
            ORDER BY r.report_date DESC
        """),
        {"user_id": user_id},
    ).fetchall()

    stations_list = db.execute(
        text("SELECT id, station_name, location FROM stations ORDER BY station_name ASC")
    ).fetchall()

    prefill_station_id = request.args.get("station_id", "")
    prefill_osm_id = request.args.get("osm_id", "")
    prefill_station_name = request.args.get("station_name", "")

    return render_template(
        "reports.html",
        reports=rows,
        stations=stations_list,
        report_types=Config.REPORT_TYPES,
        prefill_station_id=prefill_station_id,
        prefill_osm_id=prefill_osm_id,
        prefill_station_name=prefill_station_name,
    )


@reports_bp.route("/reports/submit", methods=["POST"])
@login_required
def submit_report():
    user_id = session["user_id"]
    raw_station_id = (request.form.get("station_id") or "").strip()
    osm_id = (request.form.get("osm_id") or "").strip()[:64] or None
    station_name = (request.form.get("station_name") or "").strip()[:150] or None
    report_type = (request.form.get("report_type") or "").strip()
    description = (request.form.get("description") or "").strip()

    errors = []
    if report_type not in Config.REPORT_TYPES:
        errors.append("Please select a valid report type.")
    if len(description) < 10 or len(description) > 1500:
        errors.append("Description must be between 10 and 1500 characters.")

    station_id = None
    if raw_station_id:
        try:
            station_id = int(raw_station_id)
        except ValueError:
            errors.append("Invalid database station ID.")
        else:
            row = db.execute(
                text("SELECT id, station_name FROM stations WHERE id = :id"),
                {"id": station_id},
            ).fetchone()
            if not row:
                errors.append("Selected database station was not found.")
            elif not station_name:
                station_name = row.station_name

    if not station_id and not osm_id and not station_name:
        errors.append("Please specify a station (from database, OpenStreetMap ID, or station name).")

    if errors:
        for msg in errors:
            flash(msg, "danger")
        return redirect(url_for("reports.my_reports"))

    # Note: submitting a report never automatically modifies official station records.
    db.execute(
        text("""
            INSERT INTO reports
            (user_id, station_id, osm_id, station_name, report_type, description, report_status)
            VALUES
            (:user_id, :station_id, :osm_id, :station_name, :report_type, :description, 'Pending')
        """),
        {
            "user_id": user_id,
            "station_id": station_id,
            "osm_id": osm_id,
            "station_name": station_name,
            "report_type": report_type,
            "description": description,
        },
    )
    db.commit()
    flash("Thank you! Your report has been submitted for admin review.", "success")
    return redirect(url_for("reports.my_reports"))


@reports_bp.route("/admin/reports/<int:report_id>/status", methods=["POST"])
@admin_required
def update_report_status(report_id: int):
    new_status = (request.form.get("report_status") or "").strip()
    admin_notes = (request.form.get("admin_notes") or "").strip()[:1000] or None

    if new_status not in Config.REPORT_STATUSES:
        flash("Invalid report status.", "danger")
        return redirect(url_for("stations.admin"))

    existing = db.execute(
        text("SELECT id FROM reports WHERE id = :id"),
        {"id": report_id},
    ).fetchone()
    if not existing:
        abort(404)

    db.execute(
        text("""
            UPDATE reports
            SET report_status = :status,
                admin_notes = :admin_notes,
                updated_at = CURRENT_TIMESTAMP
            WHERE id = :id
        """),
        {
            "status": new_status,
            "admin_notes": admin_notes,
            "id": report_id,
        },
    )
    db.commit()
    flash(f"Report #{report_id} updated to '{new_status}'.", "success")
    return redirect(url_for("stations.admin") + "#reports-section")

