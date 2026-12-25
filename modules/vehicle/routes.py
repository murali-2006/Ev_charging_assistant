"""Vehicle CRUD and active vehicle selection routes."""

from flask import Blueprint, abort, flash, redirect, render_template, request, session, url_for
from sqlalchemy import text

from config import Config
from database.db import db
from modules.auth import login_required, parse_float

vehicle_bp = Blueprint("vehicle", __name__)


def _validate_vehicle_form(form):
    errors = []
    vehicle_name = (form.get("vehicle_name") or "").strip()
    connector_type = (form.get("connector_type") or "").strip()
    other_connector = (form.get("other_connector") or "").strip()

    if len(vehicle_name) < 2 or len(vehicle_name) > 100:
        errors.append("Vehicle name must be between 2 and 100 characters.")

    if connector_type == "Other" and other_connector:
        connector_type = other_connector[:50]
    elif connector_type not in Config.SUPPORTED_CONNECTORS:
        errors.append("Please select a valid connector type.")

    battery_capacity, err = parse_float(
        form.get("battery_capacity"),
        field_name="Battery capacity (kWh)",
        min_value=1,
        max_value=300,
        required=True,
    )
    if err:
        errors.append(err)

    max_charging_power, err = parse_float(
        form.get("max_charging_power"),
        field_name="Maximum charging power (kW)",
        min_value=0.5,
        max_value=500,
        required=False,
    )
    if err:
        errors.append(err)

    efficiency, err = parse_float(
        form.get("efficiency_km_per_kwh"),
        field_name="Estimated efficiency (km/kWh)",
        min_value=1,
        max_value=30,
        required=False,
    )
    if err:
        errors.append(err)

    if errors:
        return None, errors

    return {
        "vehicle_name": vehicle_name,
        "battery_capacity": battery_capacity,
        "connector_type": connector_type,
        "max_charging_power": max_charging_power,
        "efficiency_km_per_kwh": efficiency,
    }, []


def _fetch_user_vehicles(user_id: int):
    return db.execute(
        text("""
            SELECT id, vehicle_name, battery_capacity, connector_type,
                   max_charging_power, efficiency_km_per_kwh, is_active
            FROM vehicles
            WHERE user_id = :user_id
            ORDER BY is_active DESC, id DESC
        """),
        {"user_id": user_id},
    ).fetchall()


@vehicle_bp.route("/vehicle", methods=["GET", "POST"])
@login_required
def vehicle():
    user_id = session["user_id"]

    if request.method == "POST":
        data, errors = _validate_vehicle_form(request.form)
        if errors:
            for msg in errors:
                flash(msg, "danger")
            return render_template(
                "vehicle.html",
                vehicles=_fetch_user_vehicles(user_id),
                connector_options=Config.SUPPORTED_CONNECTORS,
                default_efficiency=Config.DEFAULT_EFFICIENCY_KM_PER_KWH,
                editing_vehicle=None,
            ), 400

        existing_count = db.execute(
            text("SELECT COUNT(*) FROM vehicles WHERE user_id = :user_id"),
            {"user_id": user_id},
        ).scalar() or 0

        make_active = 1 if (existing_count == 0 or request.form.get("set_active") in ("1", "on", "true")) else 0
        if make_active:
            db.execute(
                text("UPDATE vehicles SET is_active = 0 WHERE user_id = :user_id"),
                {"user_id": user_id},
            )

        data["user_id"] = user_id
        data["is_active"] = make_active

        db.execute(
            text("""
                INSERT INTO vehicles
                (user_id, vehicle_name, battery_capacity, connector_type,
                 max_charging_power, efficiency_km_per_kwh, is_active)
                VALUES
                (:user_id, :vehicle_name, :battery_capacity, :connector_type,
                 :max_charging_power, :efficiency_km_per_kwh, :is_active)
            """),
            data,
        )
        db.commit()
        flash(f"Vehicle '{data['vehicle_name']}' saved.", "success")
        return redirect(url_for("vehicle.vehicle"))

    return render_template(
        "vehicle.html",
        vehicles=_fetch_user_vehicles(user_id),
        connector_options=Config.SUPPORTED_CONNECTORS,
        default_efficiency=Config.DEFAULT_EFFICIENCY_KM_PER_KWH,
        editing_vehicle=None,
    )


@vehicle_bp.route("/vehicle/edit/<int:vehicle_id>", methods=["GET", "POST"])
@login_required
def edit_vehicle(vehicle_id: int):
    user_id = session["user_id"]
    vehicle_row = db.execute(
        text("SELECT * FROM vehicles WHERE id = :id AND user_id = :user_id"),
        {"id": vehicle_id, "user_id": user_id},
    ).fetchone()
    if not vehicle_row:
        abort(404)

    if request.method == "POST":
        data, errors = _validate_vehicle_form(request.form)
        if errors:
            for msg in errors:
                flash(msg, "danger")
            return render_template(
                "vehicle.html",
                vehicles=_fetch_user_vehicles(user_id),
                connector_options=Config.SUPPORTED_CONNECTORS,
                default_efficiency=Config.DEFAULT_EFFICIENCY_KM_PER_KWH,
                editing_vehicle=vehicle_row,
            ), 400

        data["id"] = vehicle_id
        data["user_id"] = user_id
        db.execute(
            text("""
                UPDATE vehicles
                SET vehicle_name = :vehicle_name,
                    battery_capacity = :battery_capacity,
                    connector_type = :connector_type,
                    max_charging_power = :max_charging_power,
                    efficiency_km_per_kwh = :efficiency_km_per_kwh
                WHERE id = :id AND user_id = :user_id
            """),
            data,
        )
        db.commit()
        flash(f"Vehicle '{data['vehicle_name']}' updated.", "success")
        return redirect(url_for("vehicle.vehicle"))

    return render_template(
        "vehicle.html",
        vehicles=_fetch_user_vehicles(user_id),
        connector_options=Config.SUPPORTED_CONNECTORS,
        default_efficiency=Config.DEFAULT_EFFICIENCY_KM_PER_KWH,
        editing_vehicle=vehicle_row,
    )


@vehicle_bp.route("/vehicle/delete/<int:vehicle_id>", methods=["POST"])
@login_required
def delete_vehicle(vehicle_id: int):
    user_id = session["user_id"]
    row = db.execute(
        text("SELECT id, is_active FROM vehicles WHERE id = :id AND user_id = :user_id"),
        {"id": vehicle_id, "user_id": user_id},
    ).fetchone()
    if not row:
        abort(404)

    was_active = bool(row.is_active)
    db.execute(
        text("DELETE FROM vehicles WHERE id = :id AND user_id = :user_id"),
        {"id": vehicle_id, "user_id": user_id},
    )

    if was_active:
        next_vehicle = db.execute(
            text("SELECT id FROM vehicles WHERE user_id = :user_id ORDER BY id DESC LIMIT 1"),
            {"user_id": user_id},
        ).fetchone()
        if next_vehicle:
            db.execute(
                text("UPDATE vehicles SET is_active = 1 WHERE id = :id"),
                {"id": next_vehicle.id},
            )

    db.commit()
    flash("Vehicle deleted.", "success")
    return redirect(url_for("vehicle.vehicle"))


@vehicle_bp.route("/vehicle/select/<int:vehicle_id>", methods=["POST"])
@login_required
def select_vehicle(vehicle_id: int):
    user_id = session["user_id"]
    row = db.execute(
        text("SELECT id, vehicle_name FROM vehicles WHERE id = :id AND user_id = :user_id"),
        {"id": vehicle_id, "user_id": user_id},
    ).fetchone()
    if not row:
        abort(404)

    db.execute(text("UPDATE vehicles SET is_active = 0 WHERE user_id = :user_id"), {"user_id": user_id})
    db.execute(text("UPDATE vehicles SET is_active = 1 WHERE id = :id AND user_id = :user_id"), {"id": vehicle_id, "user_id": user_id})
    db.commit()
    flash(f"'{row.vehicle_name}' is now your active vehicle.", "success")
    return redirect(url_for("vehicle.vehicle"))
