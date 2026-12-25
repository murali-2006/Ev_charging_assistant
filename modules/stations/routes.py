"""Charging station discovery, map API, and admin station management routes."""

import logging
from typing import Any, Optional

from flask import Blueprint, abort, flash, jsonify, redirect, render_template, request, session, url_for
from sqlalchemy import text

from config import Config
from database.db import db, get_enabled_district_codes
from modules.auth import admin_required, parse_float
from modules.geo import (
    check_compatibility,
    find_supported_district,
    haversine_km,
    is_valid_coordinate,
    load_district_boundary,
)
from modules.stations.overpass import fetch_overpass_stations

logger = logging.getLogger(__name__)
station_bp = Blueprint("stations", __name__)


def _get_active_vehicle(user_id: Optional[int]) -> Optional[dict[str, Any]]:
    if not user_id:
        return None
    row = db.execute(
        text("""
            SELECT id, vehicle_name, battery_capacity, connector_type,
                   max_charging_power, efficiency_km_per_kwh, is_active
            FROM vehicles
            WHERE user_id = :user_id
            ORDER BY is_active DESC, id DESC
            LIMIT 1
        """),
        {"user_id": user_id},
    ).fetchone()
    return dict(row._mapping) if row else None


def load_database_stations(district_code: Optional[str] = None, verified_only: bool = True) -> list[dict[str, Any]]:
    """Load charging stations from MySQL in unified station format.

    By default returns ONLY verified stations so unverified/rejected entries
    are never presented to drivers as confirmed charging locations.
    """
    where_clauses: list[str] = []
    params: dict[str, Any] = {}
    if district_code:
        where_clauses.append("(district_code = :district_code OR district_code IS NULL OR district_code = '')")
        params["district_code"] = district_code
    if verified_only:
        where_clauses.append("(verified = 1 AND (verification_status = 'VERIFIED' OR verification_status IS NULL))")

    sql = "SELECT * FROM stations"
    if where_clauses:
        sql += " WHERE " + " AND ".join(where_clauses)
    sql += " ORDER BY id DESC"

    rows = db.execute(text(sql), params).fetchall()

    results: list[dict[str, Any]] = []
    for row in rows:
        data = dict(row._mapping)
        speed = float(data["charging_speed"]) if data.get("charging_speed") is not None else None
        price = float(data["price_per_kwh"]) if data.get("price_per_kwh") is not None else None
        is_verified = bool(data.get("verified", 0)) and (data.get("verification_status") in ("VERIFIED", None))
        results.append({
            "id": f"db/{data['id']}",
            "db_id": data["id"],
            "osm_id": data.get("osm_id") or None,
            "name": data.get("station_name") or "Unnamed Charging Station",
            "location": data.get("location") or "Not specified",
            "operator": data.get("operator") or "Not specified",
            "latitude": float(data["latitude"]) if is_valid_coordinate(data.get("latitude"), data.get("longitude")) else None,
            "longitude": float(data["longitude"]) if is_valid_coordinate(data.get("latitude"), data.get("longitude")) else None,
            "socket_type": data.get("charger_type") or "Not specified",
            "charger_type": data.get("charger_type") or "Not specified",
            "charging_power_kw": speed,
            "charging_speed": f"{speed:g} kW" if speed is not None else "Not specified",
            "capacity": "Not specified",
            "fee": f"₹{price:g}/kWh (Verified)" if (price is not None and is_verified) else (
                f"₹{price:g}/kWh" if price is not None else "Not specified"
            ),
            "opening_hours": "Not specified",
            "price_per_kwh": price,
            "price_verified": bool(price is not None and is_verified),
            "availability": data.get("availability") or "Unknown",
            "district_code": data.get("district_code") or "tiruppur",
            "source": "Database",
            "source_name": data.get("source_name") or "Database",
            "source_url": data.get("source_url") or None,
            "verification_status": data.get("verification_status") or ("VERIFIED" if is_verified else "NEEDS_REVIEW"),
            "verified": is_verified,
        })
    return results


def merge_and_rank_stations(
    user_lat: float,
    user_lon: float,
    db_stations: list[dict[str, Any]],
    osm_stations: list[dict[str, Any]],
    radius_m: int,
    active_vehicle: Optional[dict[str, Any]] = None,
    filter_db_by_radius: bool = True,
) -> tuple[list[dict[str, Any]], int, int]:
    """Deduplicate DB vs OSM stations, calculate distance, compatibility, and sort."""
    radius_km = radius_m / 1000.0
    claimed_osm_ids = {s["osm_id"] for s in db_stations if s.get("osm_id")}
    vehicle_connector = active_vehicle["connector_type"] if active_vehicle else None

    combined: list[dict[str, Any]] = []
    db_count = 0
    osm_count = 0

    for station in db_stations:
        if not is_valid_coordinate(station.get("latitude"), station.get("longitude")):
            continue
        item = dict(station)
        dist = haversine_km(user_lat, user_lon, item["latitude"], item["longitude"])
        within_radius = dist <= radius_km
        if filter_db_by_radius and not within_radius:
            continue
        item["distance_km"] = round(dist, 2)
        item["within_radius"] = within_radius
        item["compatibility"] = check_compatibility(vehicle_connector, item.get("socket_type"))
        combined.append(item)
        db_count += 1

    seen_osm: set[str] = set()
    for station in osm_stations:
        osm_id = station.get("osm_id")
        if osm_id and (osm_id in claimed_osm_ids or osm_id in seen_osm):
            continue
        if not is_valid_coordinate(station.get("latitude"), station.get("longitude")):
            continue
        if osm_id:
            seen_osm.add(osm_id)
        item = dict(station)
        dist = haversine_km(user_lat, user_lon, item["latitude"], item["longitude"])
        if dist > radius_km:
            continue
        item["distance_km"] = round(dist, 2)
        item["within_radius"] = True
        item["compatibility"] = check_compatibility(vehicle_connector, item.get("socket_type"))
        combined.append(item)
        osm_count += 1

    combined.sort(key=lambda s: s["distance_km"])
    return combined, db_count, osm_count


def _validate_station_form(form) -> tuple[Optional[dict[str, Any]], list[str]]:
    errors: list[str] = []

    station_name = (form.get("station_name") or "").strip()
    location = (form.get("location") or "").strip()
    charger_type = (form.get("charger_type") or "").strip()
    availability = (form.get("availability") or "Unknown").strip()
    operator = (form.get("operator") or "").strip() or None
    osm_id = (form.get("osm_id") or "").strip() or None
    district_code = (form.get("district_code") or "tiruppur").strip().lower()
    source_name = (form.get("source_name") or "").strip() or None
    source_url = (form.get("source_url") or "").strip() or None
    verification_status = (form.get("verification_status") or "").strip().upper()
    if not verification_status:
        verification_status = "VERIFIED" if form.get("verified") in ("1", "on", "true", "yes") else "NEEDS_REVIEW"
    verified = 1 if verification_status == "VERIFIED" else 0

    if not station_name:
        errors.append("Station name is required.")
    if not location:
        errors.append("Location description is required.")
    if not charger_type:
        errors.append("Charger type is required.")
    elif len(charger_type) > 50:
        errors.append("Charger type must be 50 characters or fewer.")
    if availability not in ("Available", "Unavailable", "Unknown"):
        errors.append("Invalid availability status.")
    if verification_status not in ("VERIFIED", "NEEDS_REVIEW", "REJECTED"):
        errors.append("Invalid verification status.")
    if source_url and not source_url.startswith(("http://", "https://")):
        errors.append("Source URL must start with http:// or https://.")
    if district_code not in Config.DISTRICTS:
        errors.append("Unsupported district code.")

    latitude, err = parse_float(form.get("latitude"), field_name="Latitude", min_value=-90, max_value=90, required=False)
    if err:
        errors.append(err)
    longitude, err = parse_float(form.get("longitude"), field_name="Longitude", min_value=-180, max_value=180, required=False)
    if err:
        errors.append(err)
    if (latitude is None) != (longitude is None):
        errors.append("Provide both latitude and longitude, or leave both empty.")

    charging_speed, err = parse_float(form.get("charging_speed"), field_name="Charging speed (kW)", min_value=0.5, max_value=1000, required=True)
    if err:
        errors.append(err)

    price_per_kwh, err = parse_float(form.get("price_per_kwh"), field_name="Price per kWh", min_value=0, max_value=500, required=False)
    if err:
        errors.append(err)

    if errors:
        return None, errors

    return {
        "station_name": station_name[:150],
        "location": location[:255],
        "latitude": latitude,
        "longitude": longitude,
        "charger_type": charger_type[:100],
        "charging_speed": charging_speed,
        "availability": availability,
        "operator": operator[:150] if operator else None,
        "price_per_kwh": price_per_kwh,
        "osm_id": osm_id[:64] if osm_id else None,
        "district_code": district_code,
        "verified": verified,
        "source_name": source_name[:100] if source_name else None,
        "source_url": source_url[:500] if source_url else None,
        "verification_status": verification_status,
    }, []


# ---------------------------------
# PUBLIC STATION FINDER PAGE
# ---------------------------------

@station_bp.route("/stations")
def stations():
    db_station_list = load_database_stations()
    active_vehicle = _get_active_vehicle(session.get("user_id"))
    enabled_codes = get_enabled_district_codes()
    enabled_districts = [
        {"code": c, "name": Config.DISTRICTS[c]["name"], "state": Config.DISTRICTS[c]["state"]}
        for c in enabled_codes
        if c in Config.DISTRICTS
    ]
    return render_template(
        "stations.html",
        stations=db_station_list,
        active_vehicle=active_vehicle,
        enabled_districts=enabled_districts,
        default_radius_m=Config.DEFAULT_SEARCH_RADIUS_M,
        initial_visible=Config.INITIAL_VISIBLE_STATIONS,
        unsupported_area_message=Config.UNSUPPORTED_AREA_MESSAGE,
        report_types=Config.REPORT_TYPES,
    )


# ---------------------------------
# DISTRICT BOUNDARY GEOJSON API
# ---------------------------------

@station_bp.route("/api/districts/<district_code>/boundary")
def district_boundary(district_code: str):
    code = district_code.strip().lower()
    if code not in Config.DISTRICTS:
        return jsonify({"success": False, "error": "District not found."}), 404
    boundary = load_district_boundary(code)
    if not boundary:
        return jsonify({"success": False, "error": "District boundary data is not configured yet."}), 404
    return jsonify({
        "success": True,
        "code": boundary["code"],
        "name": boundary["name"],
        "state": boundary["state"],
        "geojson": boundary["geojson"],
    })


# ---------------------------------
# AUTOMATIC NEARBY STATION SEARCH API
# ---------------------------------

@station_bp.route("/api/nearby-stations")
def nearby_stations():
    raw_lat = request.args.get("lat")
    raw_lon = request.args.get("lon")
    raw_radius = request.args.get("radius", str(Config.DEFAULT_SEARCH_RADIUS_M))

    if not is_valid_coordinate(raw_lat, raw_lon):
        return jsonify({
            "success": False,
            "error": "Invalid latitude or longitude coordinates.",
        }), 400

    try:
        latitude = float(raw_lat)
        longitude = float(raw_lon)
        radius = int(raw_radius)
        if not (Config.MIN_SEARCH_RADIUS_M <= radius <= Config.MAX_SEARCH_RADIUS_M):
            raise ValueError()
    except (TypeError, ValueError):
        return jsonify({
            "success": False,
            "error": (
                f"Search radius must be between {Config.MIN_SEARCH_RADIUS_M} and "
                f"{Config.MAX_SEARCH_RADIUS_M} meters."
            ),
        }), 400

    # Enforce configured district polygon boundary (currently Tiruppur only)
    enabled_codes = get_enabled_district_codes()
    district = find_supported_district(latitude, longitude, enabled_codes)
    if district is None:
        return jsonify({
            "success": False,
            "outside_supported_area": True,
            "supported_districts": [Config.DISTRICTS[c]["name"] for c in enabled_codes if c in Config.DISTRICTS],
            "error": Config.UNSUPPORTED_AREA_MESSAGE,
            "stations": [],
        }), 422

    active_vehicle = _get_active_vehicle(session.get("user_id"))
    db_stations = load_database_stations(district["code"])
    overpass_result = fetch_overpass_stations(latitude, longitude, radius)

    combined, db_count, osm_count = merge_and_rank_stations(
        latitude,
        longitude,
        db_stations,
        overpass_result["stations"] if overpass_result["ok"] else [],
        radius,
        active_vehicle=active_vehicle,
        filter_db_by_radius=overpass_result["ok"],
    )

    payload: dict[str, Any] = {
        "success": overpass_result["ok"],
        "overpass_ok": overpass_result["ok"],
        "fallback_used": not overpass_result["ok"],
        "cached": overpass_result["cached"],
        "district": {
            "code": district["code"],
            "name": district["name"],
            "state": district["state"],
        },
        "radius_m": radius,
        "count": len(combined),
        "osm_count": osm_count,
        "db_count": db_count,
        "initial_visible": Config.INITIAL_VISIBLE_STATIONS,
        "active_vehicle": active_vehicle,
        "stations": combined,
        "disclaimer": (
            "OpenStreetMap may not include every charging station. "
            "Unverified station availability and tariffs are shown as unknown."
        ),
    }

    if not overpass_result["ok"]:
        payload["error"] = overpass_result["error_message"]
        payload["details"] = overpass_result["errors"]
        return jsonify(payload), 502

    return jsonify(payload)


# ---------------------------------
# ADMIN DASHBOARD & STATION CRUD
# ---------------------------------

@station_bp.route("/admin")
@admin_required
def admin():
    status_filter = (request.args.get("status") or "all").strip().upper()
    if status_filter not in ("ALL", "VERIFIED", "NEEDS_REVIEW", "REJECTED", "UNVERIFIED"):
        status_filter = "ALL"

    all_stations_count = db.execute(text("SELECT COUNT(*) FROM stations")).scalar() or 0
    verified_count = db.execute(
        text("SELECT COUNT(*) FROM stations WHERE verified = 1 AND verification_status = 'VERIFIED'")
    ).scalar() or 0
    needs_review_count = db.execute(
        text("SELECT COUNT(*) FROM stations WHERE verification_status = 'NEEDS_REVIEW'")
    ).scalar() or 0
    rejected_count = db.execute(
        text("SELECT COUNT(*) FROM stations WHERE verification_status = 'REJECTED'")
    ).scalar() or 0

    if status_filter == "VERIFIED":
        station_rows = db.execute(
            text("SELECT * FROM stations WHERE verified = 1 AND verification_status = 'VERIFIED' ORDER BY id DESC")
        ).fetchall()
    elif status_filter == "NEEDS_REVIEW":
        station_rows = db.execute(
            text("SELECT * FROM stations WHERE verification_status = 'NEEDS_REVIEW' ORDER BY id DESC")
        ).fetchall()
    elif status_filter == "REJECTED":
        station_rows = db.execute(
            text("SELECT * FROM stations WHERE verification_status = 'REJECTED' ORDER BY id DESC")
        ).fetchall()
    elif status_filter == "UNVERIFIED":
        station_rows = db.execute(
            text("SELECT * FROM stations WHERE verified = 0 OR verification_status != 'VERIFIED' ORDER BY id DESC")
        ).fetchall()
    else:
        station_rows = db.execute(text("SELECT * FROM stations ORDER BY id DESC")).fetchall()

    total_users = db.execute(text("SELECT COUNT(*) FROM users")).scalar() or 0
    total_vehicles = db.execute(text("SELECT COUNT(*) FROM vehicles")).scalar() or 0
    total_reports = db.execute(text("SELECT COUNT(*) FROM reports")).scalar() or 0
    pending_reports = db.execute(
        text("SELECT COUNT(*) FROM reports WHERE report_status IN ('Pending', 'Under Review')")
    ).scalar() or 0

    reports_rows = db.execute(text("""
        SELECT r.*, u.username AS reporter_name, u.email AS reporter_email,
               s.station_name AS db_station_name
        FROM reports r
        JOIN users u ON r.user_id = u.id
        LEFT JOIN stations s ON r.station_id = s.id
        ORDER BY r.report_date DESC
        LIMIT 100
    """)).fetchall()

    districts_rows = db.execute(text("SELECT * FROM districts ORDER BY name ASC")).fetchall()

    return render_template(
        "admin.html",
        stations=station_rows,
        reports=reports_rows,
        districts=districts_rows,
        status_filter=status_filter,
        stats={
            "total_users": total_users,
            "total_vehicles": total_vehicles,
            "total_stations": all_stations_count,
            "verified_stations": verified_count,
            "needs_review_stations": needs_review_count,
            "rejected_stations": rejected_count,
            "total_reports": total_reports,
            "pending_reports": pending_reports,
        },
        connector_options=Config.SUPPORTED_CONNECTORS,
        report_statuses=Config.REPORT_STATUSES,
    )


@station_bp.route("/admin/add-station", methods=["POST"])
@admin_required
def add_station():
    data, errors = _validate_station_form(request.form)
    if errors:
        for message in errors:
            flash(message, "danger")
        return redirect(url_for("stations.admin"))

    db.execute(
        text("""
            INSERT INTO stations
            (station_name, location, latitude, longitude, charger_type,
             charging_speed, availability, operator, price_per_kwh,
             osm_id, district_code, verified, source_name, source_url,
             verification_status, verified_at, location_checked_at)
            VALUES
            (:station_name, :location, :latitude, :longitude, :charger_type,
             :charging_speed, :availability, :operator, :price_per_kwh,
             :osm_id, :district_code, :verified, :source_name, :source_url,
             :verification_status,
             CASE WHEN :verified = 1 THEN CURRENT_TIMESTAMP ELSE NULL END,
             CASE WHEN :latitude IS NOT NULL AND :longitude IS NOT NULL THEN CURRENT_TIMESTAMP ELSE NULL END)
        """),
        data,
    )
    db.commit()
    flash(f"Station '{data['station_name']}' added ({data['verification_status']}).", "success")
    return redirect(url_for("stations.admin"))


@station_bp.route("/admin/stations/<int:station_id>/review", methods=["POST"])
@admin_required
def review_station(station_id: int):
    decision = (request.form.get("verification_status") or "").strip().upper()
    if decision not in ("VERIFIED", "NEEDS_REVIEW", "REJECTED"):
        flash("Invalid verification status.", "danger")
        return redirect(url_for("stations.admin"))

    station = db.execute(
        text("SELECT id, station_name, latitude, longitude, district_code FROM stations WHERE id = :id"),
        {"id": station_id},
    ).fetchone()
    if not station:
        abort(404)

    # Do not allow approving a station without valid coordinates inside its district boundary
    if decision == "VERIFIED":
        if not is_valid_coordinate(station.latitude, station.longitude):
            flash("Cannot mark VERIFIED without valid latitude and longitude.", "danger")
            return redirect(url_for("stations.admin"))
        dist_code = (station.district_code or "tiruppur").strip().lower()
        if not find_supported_district(float(station.latitude), float(station.longitude), [dist_code]):
            flash(f"Cannot mark VERIFIED: coordinates fall outside {dist_code} district boundary.", "danger")
            return redirect(url_for("stations.admin"))

    is_verified = 1 if decision == "VERIFIED" else 0
    db.execute(
        text("""
            UPDATE stations
            SET verification_status = :status,
                verified = :verified,
                verified_at = CASE WHEN :verified = 1 THEN CURRENT_TIMESTAMP ELSE NULL END,
                location_checked_at = CURRENT_TIMESTAMP
            WHERE id = :id
        """),
        {"status": decision, "verified": is_verified, "id": station_id},
    )
    db.commit()
    flash(f"Station '{station.station_name}' marked as {decision}.", "success")
    return redirect(url_for("stations.admin"))


@station_bp.route("/admin/edit-station/<int:station_id>", methods=["GET", "POST"])
@admin_required
def edit_station(station_id: int):
    station = db.execute(
        text("SELECT * FROM stations WHERE id = :station_id"),
        {"station_id": station_id},
    ).fetchone()

    if station is None:
        abort(404)

    if request.method == "POST":
        data, errors = _validate_station_form(request.form)
        if errors:
            for message in errors:
                flash(message, "danger")
            return render_template(
                "edit_station.html",
                station=station,
                connector_options=Config.SUPPORTED_CONNECTORS,
                districts=Config.DISTRICTS,
            )

        data["station_id"] = station_id
        db.execute(
            text("""
                UPDATE stations
                SET station_name = :station_name,
                    location = :location,
                    latitude = :latitude,
                    longitude = :longitude,
                    charger_type = :charger_type,
                    charging_speed = :charging_speed,
                    availability = :availability,
                    operator = :operator,
                    price_per_kwh = :price_per_kwh,
                    osm_id = :osm_id,
                    district_code = :district_code,
                    verified = :verified,
                    source_name = :source_name,
                    source_url = :source_url,
                    verification_status = :verification_status,
                    verified_at = CASE WHEN :verified = 1 THEN CURRENT_TIMESTAMP ELSE NULL END,
                    location_checked_at = CASE WHEN :latitude IS NOT NULL AND :longitude IS NOT NULL THEN CURRENT_TIMESTAMP ELSE location_checked_at END
                WHERE id = :station_id
            """),
            data,
        )
        db.commit()
        flash(f"Station '{data['station_name']}' updated.", "success")
        return redirect(url_for("stations.admin"))

    return render_template(
        "edit_station.html",
        station=station,
        connector_options=Config.SUPPORTED_CONNECTORS,
        districts=Config.DISTRICTS,
    )


@station_bp.route("/admin/delete-station/<int:station_id>", methods=["POST"])
@admin_required
def delete_station(station_id: int):
    result = db.execute(
        text("DELETE FROM stations WHERE id = :station_id"),
        {"station_id": station_id},
    )
    if result.rowcount == 0:
        db.rollback()
        abort(404)
    db.commit()
    flash("Station deleted.", "success")
    return redirect(url_for("stations.admin"))
