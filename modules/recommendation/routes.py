"""Smart battery-based recommendations, charging cost, and charging time estimation."""

from typing import Any, Optional

from flask import Blueprint, jsonify, render_template, request, session
from sqlalchemy import text

from config import Config
from database.db import db, get_enabled_district_codes
from modules.auth import login_required, parse_float
from modules.geo import (
    check_compatibility,
    find_supported_district,
    is_valid_coordinate,
)
from modules.stations.overpass import fetch_overpass_stations
from modules.stations.routes import load_database_stations, merge_and_rank_stations

recommendation_bp = Blueprint("recommendation", __name__)


def calculate_battery_metrics(
    battery_capacity_kwh: float,
    current_pct: float,
    target_pct: float,
    efficiency_km_per_kwh: float,
) -> dict[str, float]:
    """Calculate remaining energy, required charge energy, and estimated driving range."""
    remaining_energy_kwh = battery_capacity_kwh * (current_pct / 100.0)
    required_energy_kwh = max(0.0, battery_capacity_kwh * ((target_pct - current_pct) / 100.0))
    estimated_range_km = remaining_energy_kwh * efficiency_km_per_kwh
    safe_range_km = estimated_range_km * Config.RANGE_SAFETY_BUFFER_FACTOR
    return {
        "remaining_energy_kwh": round(remaining_energy_kwh, 2),
        "required_energy_kwh": round(required_energy_kwh, 2),
        "estimated_range_km": round(estimated_range_km, 1),
        "safe_range_km": round(safe_range_km, 1),
    }


def estimate_charging_cost(
    required_energy_kwh: float,
    station_price_per_kwh: Optional[float],
    station_price_verified: bool,
    user_price_per_kwh: Optional[float],
) -> dict[str, Any]:
    """Estimate charging cost using verified station price or user-supplied estimate."""
    if required_energy_kwh <= 0:
        return {
            "available": True,
            "amount": 0.0,
            "price_per_kwh": None,
            "price_source": "No charging required",
            "is_estimate": False,
            "label": "₹0.00 (already at or above target %)",
        }

    if station_price_per_kwh is not None:
        amount = round(required_energy_kwh * station_price_per_kwh, 2)
        source_label = "Verified station price" if station_price_verified else "Estimated station price"
        return {
            "available": True,
            "amount": amount,
            "price_per_kwh": round(station_price_per_kwh, 2),
            "price_source": source_label,
            "is_estimate": not station_price_verified,
            "label": f"₹{amount:.2f} ({source_label}: ₹{station_price_per_kwh:g}/kWh)",
        }

    if user_price_per_kwh is not None and user_price_per_kwh > 0:
        amount = round(required_energy_kwh * user_price_per_kwh, 2)
        return {
            "available": True,
            "amount": amount,
            "price_per_kwh": round(user_price_per_kwh, 2),
            "price_source": "Estimated (your entered tariff)",
            "is_estimate": True,
            "label": f"₹{amount:.2f} (Estimated at ₹{user_price_per_kwh:g}/kWh — not a confirmed operator tariff)",
        }

    return {
        "available": False,
        "amount": None,
        "price_per_kwh": None,
        "price_source": "Unavailable",
        "is_estimate": False,
        "label": "Charging cost unavailable.",
    }


def format_duration(hours: float) -> str:
    total_minutes = max(1, round(hours * 60))
    hrs, mins = divmod(total_minutes, 60)
    if hrs == 0:
        return f"{mins} min"
    if mins == 0:
        return f"{hrs} hr"
    return f"{hrs} hr {mins} min"


def estimate_charging_time(
    required_energy_kwh: float,
    station_power_kw: Optional[float],
    vehicle_max_power_kw: Optional[float],
) -> dict[str, Any]:
    """Estimate approximate charging time using the lower available power limit."""
    if required_energy_kwh <= 0:
        return {
            "available": True,
            "effective_power_kw": None,
            "hours": 0.0,
            "minutes": 0,
            "label": "0 min",
            "note": "Battery is already at or above the target percentage.",
        }

    available_powers = [p for p in (station_power_kw, vehicle_max_power_kw) if p is not None and p > 0]
    if not available_powers:
        return {
            "available": False,
            "effective_power_kw": None,
            "hours": None,
            "minutes": None,
            "label": "Charging time unavailable (power rating missing).",
            "note": "Add your vehicle max charging power or choose a station with a listed kW rating.",
        }

    effective_power = min(available_powers)
    hours = required_energy_kwh / effective_power
    minutes = round(hours * 60)

    if station_power_kw and vehicle_max_power_kw:
        limiting = "station charger" if station_power_kw <= vehicle_max_power_kw else "vehicle max charging power"
        note = (
            f"Estimated using {effective_power:g} kW (limited by {limiting}). "
            "Actual charging time may vary due to charging curves, battery temperature, and charging conditions."
        )
    elif station_power_kw:
        note = (
            f"Estimated using station power ({effective_power:g} kW); vehicle max power not provided. "
            "Actual charging time may vary due to charging curves, battery temperature, and charging conditions."
        )
    else:
        note = (
            f"Estimated using vehicle max power ({effective_power:g} kW); station power not listed. "
            "Actual charging time may vary due to charging curves, battery temperature, and charging conditions."
        )

    return {
        "available": True,
        "effective_power_kw": round(effective_power, 2),
        "hours": round(hours, 2),
        "minutes": minutes,
        "label": format_duration(hours),
        "note": note,
    }


def _completeness_score(station: dict[str, Any]) -> int:
    score = 0
    if station.get("name") and station["name"] != "Unnamed Charging Station":
        score += 1
    if station.get("operator") and station["operator"] != "Not specified":
        score += 1
    if station.get("socket_type") and station["socket_type"] != "Not specified":
        score += 2
    if station.get("charging_power_kw") is not None:
        score += 2
    if station.get("verified"):
        score += 2
    if station.get("price_per_kwh") is not None:
        score += 1
    return score


def score_and_explain_station(
    station: dict[str, Any],
    estimated_range_km: float,
    safe_range_km: float,
    current_battery_pct: float,
    required_energy_kwh: float,
    vehicle_max_power_kw: Optional[float],
    user_price_per_kwh: Optional[float],
) -> dict[str, Any]:
    """Attach reachability, suitability score, recommendation reason, cost & time."""
    item = dict(station)
    distance_km = float(item["distance_km"])
    compat = item.get("compatibility") or {"code": "unknown", "status": "Compatibility unknown"}

    # Reachability classification
    if distance_km <= safe_range_km:
        reachability = "Reachable"
        reach_code = "safe"
    elif distance_km <= estimated_range_km:
        reachability = "Borderline (low safety margin)"
        reach_code = "borderline"
    else:
        reachability = "Out of estimated range"
        reach_code = "unreachable"

    is_explicitly_unavailable = item.get("availability") == "Unavailable"
    completeness = _completeness_score(item)

    # Recommendation score (higher is better)
    score = 0.0
    reasons: list[str] = []

    if reach_code == "safe":
        score += 100.0
        reasons.append(f"Reachable within your safe estimated range ({safe_range_km:.1f} km).")
    elif reach_code == "borderline":
        score += 40.0
        reasons.append(
            f"Within raw range ({estimated_range_km:.1f} km) but close to the limit ({distance_km:.2f} km)."
        )
    else:
        score -= 100.0
        reasons.append(
            f"Beyond your estimated remaining range of {estimated_range_km:.1f} km."
        )

    if compat["code"] == "compatible":
        score += 60.0
        reasons.append("Confirmed compatible with your vehicle connector.")
    elif compat["code"] == "unknown":
        score += 15.0
        reasons.append("Connector compatibility unknown — confirm socket before traveling.")
    else:
        score -= 80.0
        reasons.append("Connector does not match your vehicle.")

    if is_explicitly_unavailable:
        score -= 120.0
        reasons.append("Currently marked Unavailable in the database.")
    elif item.get("availability") == "Available":
        score += 20.0
        reasons.append("Marked Available in database.")

    # Favor closer stations strongly, especially at low battery
    distance_weight = 4.0 if current_battery_pct <= 25 else 2.2
    score += max(0.0, 50.0 - distance_km * distance_weight)
    reasons.append(f"{distance_km:.2f} km from your current location.")

    # Slightly favor stations with complete/verified data
    score += completeness * 2.5
    if item.get("verified"):
        reasons.append("Verified database station record.")

    is_recommended = (
        reach_code in ("safe", "borderline")
        and compat["code"] != "incompatible"
        and not is_explicitly_unavailable
    )

    cost_est = estimate_charging_cost(
        required_energy_kwh,
        item.get("price_per_kwh"),
        bool(item.get("price_verified")),
        user_price_per_kwh,
    )
    time_est = estimate_charging_time(
        required_energy_kwh,
        item.get("charging_power_kw"),
        vehicle_max_power_kw,
    )

    item["reachability"] = reachability
    item["reach_code"] = reach_code
    item["completeness_score"] = completeness
    item["recommendation_score"] = round(score, 1)
    item["is_recommended"] = is_recommended
    item["recommendation_reasons"] = reasons
    item["cost_estimate"] = cost_est
    item["time_estimate"] = time_est
    return item


@recommendation_bp.route("/recommendations")
@login_required
def recommendations():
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
    return render_template(
        "recommendations.html",
        vehicles=vehicles,
        default_efficiency=Config.DEFAULT_EFFICIENCY_KM_PER_KWH,
        default_radius_m=Config.DEFAULT_SEARCH_RADIUS_M,
        safety_buffer_pct=int(Config.RANGE_SAFETY_BUFFER_FACTOR * 100),
        unsupported_area_message=Config.UNSUPPORTED_AREA_MESSAGE,
    )


@recommendation_bp.route("/api/recommendations", methods=["GET", "POST"])
@login_required
def api_recommendations():
    user_id = session["user_id"]
    params = request.get_json(silent=True) if request.method == "POST" else request.args
    if params is None:
        params = request.form

    raw_lat = params.get("lat")
    raw_lon = params.get("lon")
    if not is_valid_coordinate(raw_lat, raw_lon):
        return jsonify({
            "success": False,
            "error": "Valid GPS latitude and longitude are required.",
        }), 400

    latitude = float(raw_lat)
    longitude = float(raw_lon)

    radius_raw = params.get("radius", Config.DEFAULT_SEARCH_RADIUS_M)
    try:
        radius = int(radius_raw)
        if not (Config.MIN_SEARCH_RADIUS_M <= radius <= Config.MAX_SEARCH_RADIUS_M):
            raise ValueError()
    except (TypeError, ValueError):
        return jsonify({"success": False, "error": "Invalid search radius."}), 400

    # Check supported district boundary first (Tiruppur initially)
    enabled_codes = get_enabled_district_codes()
    district = find_supported_district(latitude, longitude, enabled_codes)
    if district is None:
        return jsonify({
            "success": False,
            "outside_supported_area": True,
            "error": Config.UNSUPPORTED_AREA_MESSAGE,
            "recommendations": [],
        }), 422

    current_pct, err = parse_float(params.get("current_battery"), field_name="Current battery %", min_value=0, max_value=100, required=True)
    if err:
        return jsonify({"success": False, "error": err}), 400

    target_pct, err = parse_float(params.get("target_battery", 80), field_name="Target battery %", min_value=1, max_value=100, required=True)
    if err:
        return jsonify({"success": False, "error": err}), 400

    if target_pct < current_pct:
        return jsonify({
            "success": False,
            "error": "Target battery percentage must be greater than or equal to current battery percentage.",
        }), 400

    # Load selected or active vehicle
    vehicle_id = params.get("vehicle_id")
    if vehicle_id:
        try:
            vid = int(vehicle_id)
        except (TypeError, ValueError):
            return jsonify({"success": False, "error": "Invalid vehicle selection."}), 400
        vehicle_row = db.execute(
            text("SELECT * FROM vehicles WHERE id = :id AND user_id = :user_id"),
            {"id": vid, "user_id": user_id},
        ).fetchone()
    else:
        vehicle_row = db.execute(
            text("""
                SELECT * FROM vehicles
                WHERE user_id = :user_id
                ORDER BY is_active DESC, id DESC
                LIMIT 1
            """),
            {"user_id": user_id},
        ).fetchone()

    if not vehicle_row:
        return jsonify({
            "success": False,
            "error": "Please add a vehicle in 'My Vehicle' before requesting recommendations.",
        }), 400

    vehicle = dict(vehicle_row._mapping)

    efficiency_raw = params.get("efficiency_km_per_kwh")
    if efficiency_raw is not None and str(efficiency_raw).strip() != "":
        efficiency, err = parse_float(efficiency_raw, field_name="Efficiency (km/kWh)", min_value=1, max_value=30, required=True)
        if err:
            return jsonify({"success": False, "error": err}), 400
    else:
        efficiency = float(vehicle["efficiency_km_per_kwh"]) if vehicle.get("efficiency_km_per_kwh") else Config.DEFAULT_EFFICIENCY_KM_PER_KWH

    user_price, err = parse_float(params.get("price_per_kwh"), field_name="Electricity price per kWh", min_value=0, max_value=500, required=False)
    if err:
        return jsonify({"success": False, "error": err}), 400

    metrics = calculate_battery_metrics(
        float(vehicle["battery_capacity"]),
        current_pct,
        target_pct,
        efficiency,
    )

    db_stations = load_database_stations(district["code"])
    overpass_result = fetch_overpass_stations(latitude, longitude, radius)
    combined, db_count, osm_count = merge_and_rank_stations(
        latitude,
        longitude,
        db_stations,
        overpass_result["stations"] if overpass_result["ok"] else [],
        radius,
        active_vehicle=vehicle,
        filter_db_by_radius=overpass_result["ok"],
    )

    scored = [
        score_and_explain_station(
            station,
            estimated_range_km=metrics["estimated_range_km"],
            safe_range_km=metrics["safe_range_km"],
            current_battery_pct=current_pct,
            required_energy_kwh=metrics["required_energy_kwh"],
            vehicle_max_power_kw=float(vehicle["max_charging_power"]) if vehicle.get("max_charging_power") else None,
            user_price_per_kwh=user_price,
        )
        for station in combined
    ]

    # Sort: recommended first, then highest score, then closest distance
    scored.sort(key=lambda s: (not s["is_recommended"], -s["recommendation_score"], s["distance_km"]))

    recommended = [s for s in scored if s["is_recommended"]]
    warning = None
    if not recommended:
        if not scored:
            warning = (
                "No charging stations were found in the selected search radius. "
                "Try expanding the radius or verify station coverage."
            )
        else:
            warning = (
                "No compatible, available station was found within your estimated remaining range "
                f"({metrics['estimated_range_km']:.1f} km). Do NOT rely on out-of-range or incompatible stations as safe."
            )

    return jsonify({
        "success": True,
        "overpass_ok": overpass_result["ok"],
        "fallback_used": not overpass_result["ok"],
        "overpass_error": overpass_result["error_message"] if not overpass_result["ok"] else None,
        "district": {"code": district["code"], "name": district["name"], "state": district["state"]},
        "vehicle": {
            "id": vehicle["id"],
            "vehicle_name": vehicle["vehicle_name"],
            "battery_capacity": float(vehicle["battery_capacity"]),
            "connector_type": vehicle["connector_type"],
            "max_charging_power": float(vehicle["max_charging_power"]) if vehicle.get("max_charging_power") else None,
            "efficiency_km_per_kwh": efficiency,
        },
        "battery": {
            "current_pct": current_pct,
            "target_pct": target_pct,
            **metrics,
            "safety_buffer_factor": Config.RANGE_SAFETY_BUFFER_FACTOR,
        },
        "user_price_per_kwh": user_price,
        "db_count": db_count,
        "osm_count": osm_count,
        "recommended_count": len(recommended),
        "warning": warning,
        "recommendations": recommended[:10],
        "other_stations": [s for s in scored if not s["is_recommended"]][:10],
        "disclaimer": (
            "Range, charging cost (when not marked verified), and charging time are estimates only. "
            "Actual values vary with driving style, terrain, battery temperature, charging curves, and operator tariffs."
        ),
    })


@recommendation_bp.route("/api/estimate-charging", methods=["POST"])
def api_estimate_charging():
    """Standalone cost and charging time calculator endpoint."""
    params = request.get_json(silent=True) or request.form
    battery_capacity, err = parse_float(params.get("battery_capacity"), field_name="Battery capacity (kWh)", min_value=1, max_value=300, required=True)
    if err:
        return jsonify({"success": False, "error": err}), 400
    current_pct, err = parse_float(params.get("current_battery"), field_name="Current battery %", min_value=0, max_value=100, required=True)
    if err:
        return jsonify({"success": False, "error": err}), 400
    target_pct, err = parse_float(params.get("target_battery"), field_name="Target battery %", min_value=1, max_value=100, required=True)
    if err:
        return jsonify({"success": False, "error": err}), 400
    if target_pct < current_pct:
        return jsonify({"success": False, "error": "Target percentage must be >= current percentage."}), 400

    price, err = parse_float(params.get("price_per_kwh"), field_name="Price per kWh", min_value=0, max_value=500, required=False)
    if err:
        return jsonify({"success": False, "error": err}), 400
    station_power, err = parse_float(params.get("station_power_kw"), field_name="Station power (kW)", min_value=0.5, max_value=1000, required=False)
    if err:
        return jsonify({"success": False, "error": err}), 400
    vehicle_power, err = parse_float(params.get("vehicle_power_kw"), field_name="Vehicle max power (kW)", min_value=0.5, max_value=500, required=False)
    if err:
        return jsonify({"success": False, "error": err}), 400

    required_energy = round(battery_capacity * (target_pct - current_pct) / 100.0, 2)
    return jsonify({
        "success": True,
        "required_energy_kwh": required_energy,
        "cost_estimate": estimate_charging_cost(required_energy, None, False, price),
        "time_estimate": estimate_charging_time(required_energy, station_power, vehicle_power),
    })

