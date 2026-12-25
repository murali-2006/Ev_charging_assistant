"""Safe, reusable EV charging station import script for Tiruppur district.

Modes:
  --dry-run   (DEFAULT) Validate and preview records without modifying MySQL.
  --import    Insert ONLY VERIFIED, valid, inside-district, non-duplicate records
              inside a database transaction (never overwrites existing records).

Usage:
  .\\venv\\Scripts\\python.exe scripts\\import_stations.py --dry-run
  .\\venv\\Scripts\\python.exe scripts\\import_stations.py --import
"""

import argparse
import json
import re
import sys
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from sqlalchemy import inspect, text  # noqa: E402

from config import Config  # noqa: E402
from database.db import create_tables, engine  # noqa: E402
from modules.geo import haversine_km, is_valid_coordinate, point_in_district  # noqa: E402

VALID_STATUSES = {"VERIFIED", "NEEDS_REVIEW", "REJECTED"}
DUPLICATE_DISTANCE_KM = 0.05  # 50 meters


def _norm_text(value: Optional[str]) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (value or "").strip().lower()).strip()


def _is_duplicate(candidate: dict[str, Any], existing_rows: list[dict[str, Any]]) -> Optional[str]:
    """Return duplicate reason if candidate matches an existing or staged record."""
    cand_osm = (candidate.get("osm_id") or "").strip()
    cand_lat = float(candidate["latitude"])
    cand_lon = float(candidate["longitude"])
    cand_name = _norm_text(candidate.get("station_name"))
    cand_op = _norm_text(candidate.get("operator"))

    for existing in existing_rows:
        ex_osm = (existing.get("osm_id") or "").strip()
        if cand_osm and ex_osm and cand_osm == ex_osm:
            return f"Duplicate OSM ID ({cand_osm})"

        ex_lat = existing.get("latitude")
        ex_lon = existing.get("longitude")
        if is_valid_coordinate(ex_lat, ex_lon):
            dist_km = haversine_km(cand_lat, cand_lon, float(ex_lat), float(ex_lon))
            if dist_km <= DUPLICATE_DISTANCE_KM:
                ex_name = _norm_text(existing.get("station_name"))
                ex_op = _norm_text(existing.get("operator"))
                if cand_name == ex_name or (cand_op and ex_op and cand_op == ex_op):
                    return (
                        f"Duplicate nearby station ({dist_km * 1000:.1f} m from "
                        f"'{existing.get('station_name')}')"
                    )
    return None


def _validate_candidate(record: dict[str, Any], district_code: str) -> tuple[bool, list[str]]:
    """Validate required fields, coordinate bounds, district polygon, and status."""
    reasons: list[str] = []

    status = str(record.get("verification_status") or "").strip().upper()
    if status not in VALID_STATUSES:
        reasons.append(f"Invalid verification_status: {status!r}")

    name = str(record.get("station_name") or "").strip()
    location = str(record.get("location") or "").strip()
    charger_type = str(record.get("charger_type") or "").strip()
    source_name = str(record.get("source_name") or "").strip()
    source_url = str(record.get("source_url") or "").strip()
    rec_district = str(record.get("district_code") or district_code).strip().lower()

    if not name:
        reasons.append("Missing required field: station_name")
    if not location:
        reasons.append("Missing required field: location")
    if not charger_type:
        reasons.append("Missing required field: charger_type")
    elif len(charger_type) > 50:
        reasons.append("charger_type exceeds 50 characters")
    if not source_name:
        reasons.append("Missing required field: source_name")
    if not source_url or not source_url.startswith(("http://", "https://")):
        reasons.append("Missing or invalid source_url")

    speed = record.get("charging_speed")
    if speed is None or speed == "":
        reasons.append("Missing required field: charging_speed")
    else:
        try:
            speed_val = float(speed)
            if speed_val <= 0 or speed_val > 1000:
                reasons.append(f"charging_speed out of valid range: {speed_val}")
        except (TypeError, ValueError):
            reasons.append(f"Invalid charging_speed: {speed!r}")

    price = record.get("price_per_kwh")
    if price is not None and price != "":
        try:
            price_val = float(price)
            if price_val < 0 or price_val > 500:
                reasons.append(f"price_per_kwh out of range: {price_val}")
        except (TypeError, ValueError):
            reasons.append(f"Invalid price_per_kwh: {price!r}")

    lat = record.get("latitude")
    lon = record.get("longitude")
    if not is_valid_coordinate(lat, lon):
        reasons.append("Missing or invalid latitude/longitude")
    elif rec_district not in Config.DISTRICTS:
        reasons.append(f"Unsupported district_code: {rec_district!r}")
    elif not point_in_district(float(lat), float(lon), rec_district):
        reasons.append(f"Coordinates ({lat}, {lon}) are outside {rec_district} district boundary")

    return len(reasons) == 0, reasons


def run_station_import(
    records: list[dict[str, Any]],
    connection,
    *,
    dry_run: bool = True,
    district_code: str = "tiruppur",
) -> dict[str, Any]:
    """Validate and optionally import station candidates inside caller's transaction."""
    existing_rows = []
    if inspect(connection).has_table("stations"):
        existing_rows = [
            dict(row._mapping)
            for row in connection.execute(
                text("SELECT id, station_name, operator, latitude, longitude, osm_id FROM stations")
            ).fetchall()
        ]
    staged_rows: list[dict[str, Any]] = list(existing_rows)

    summary: dict[str, Any] = {
        "dry_run": dry_run,
        "total": len(records),
        "verified": 0,
        "needs_review": 0,
        "rejected": 0,
        "duplicates": 0,
        "invalid": 0,
        "eligible": 0,
        "inserted": 0,
        "decisions": [],
    }

    now_dt = datetime.utcnow().replace(microsecond=0)

    for rec in records:
        name = str(rec.get("station_name") or "<unnamed>").strip()
        status = str(rec.get("verification_status") or "").strip().upper()

        if status == "VERIFIED":
            summary["verified"] += 1
        elif status == "NEEDS_REVIEW":
            summary["needs_review"] += 1
        elif status == "REJECTED":
            summary["rejected"] += 1

        if status == "REJECTED":
            summary["decisions"].append({
                "station_name": name,
                "action": "SKIPPED",
                "status": status,
                "reasons": [rec.get("notes") or "Marked REJECTED in candidate dataset"],
            })
            continue

        if status == "NEEDS_REVIEW":
            summary["decisions"].append({
                "station_name": name,
                "action": "SKIPPED",
                "status": status,
                "reasons": [rec.get("notes") or "Marked NEEDS_REVIEW; manual verification required"],
            })
            continue

        is_valid, reasons = _validate_candidate(rec, district_code)
        if not is_valid:
            summary["invalid"] += 1
            summary["decisions"].append({
                "station_name": name,
                "action": "REJECTED_INVALID",
                "status": status or "UNKNOWN",
                "reasons": reasons,
            })
            continue

        dup_reason = _is_duplicate(rec, staged_rows)
        if dup_reason:
            summary["duplicates"] += 1
            summary["decisions"].append({
                "station_name": name,
                "action": "SKIPPED_DUPLICATE",
                "status": status,
                "reasons": [dup_reason],
            })
            continue

        availability = str(rec.get("availability") or "Unknown").strip()
        if availability not in ("Available", "Unavailable", "Unknown"):
            availability = "Unknown"

        price_val = None
        if rec.get("price_per_kwh") not in (None, ""):
            price_val = float(rec["price_per_kwh"])

        row_params = {
            "station_name": name[:150],
            "location": str(rec["location"]).strip()[:255],
            "latitude": float(rec["latitude"]),
            "longitude": float(rec["longitude"]),
            "charger_type": str(rec["charger_type"]).strip()[:50],
            "charging_speed": float(rec["charging_speed"]),
            "availability": availability,
            "operator": (str(rec.get("operator")).strip()[:150] if rec.get("operator") else None),
            "price_per_kwh": price_val,
            "osm_id": (str(rec.get("osm_id")).strip()[:64] if rec.get("osm_id") else None),
            "district_code": str(rec.get("district_code") or district_code).strip().lower(),
            "verified": 1,
            "source_name": str(rec["source_name"]).strip()[:100],
            "source_url": str(rec["source_url"]).strip()[:500],
            "verification_status": "VERIFIED",
            "verified_at": now_dt,
            "location_checked_at": now_dt,
        }

        summary["eligible"] += 1
        staged_rows.append(row_params)

        if dry_run:
            summary["decisions"].append({
                "station_name": name,
                "action": "WOULD_INSERT",
                "status": status,
                "reasons": [
                    f"Verified inside {row_params['district_code']} "
                    f"({row_params['latitude']}, {row_params['longitude']}), "
                    f"{row_params['charger_type']} {row_params['charging_speed']:g} kW"
                ],
            })
        else:
            connection.execute(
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
                     :verification_status, :verified_at, :location_checked_at)
                """),
                row_params,
            )
            summary["inserted"] += 1
            summary["decisions"].append({
                "station_name": name,
                "action": "INSERTED",
                "status": status,
                "reasons": ["Inserted into stations table"],
            })

    return summary


def _print_summary(summary: dict[str, Any]) -> None:
    mode_label = "DRY RUN (no database changes made)" if summary["dry_run"] else "IMPORT"
    print(f"=== EV Charging Station Import — {mode_label} ===")
    for d in summary["decisions"]:
        print(f"[{d['action']}] ({d['status']}) {d['station_name']}")
        for r in d["reasons"]:
            print(f"    - {r}")
    print("\n--- Summary ---")
    print(f"Total candidates           : {summary['total']}")
    print(f"Verified candidates        : {summary['verified']}")
    print(f"Needs-review candidates    : {summary['needs_review']}")
    print(f"Rejected candidates        : {summary['rejected']}")
    print(f"Duplicate candidates       : {summary['duplicates']}")
    print(f"Invalid candidates         : {summary['invalid']}")
    print(f"Eligible for import        : {summary['eligible']}")
    print(f"Successfully inserted      : {summary['inserted']}")


def main() -> int:
    parser = argparse.ArgumentParser(description="Validate and import verified Tiruppur EV stations.")
    parser.add_argument(
        "--file",
        default=str(PROJECT_ROOT / "data" / "stations" / "tiruppur_candidates.json"),
        help="Path to candidate JSON file.",
    )
    mode_group = parser.add_mutually_exclusive_group()
    mode_group.add_argument("--dry-run", action="store_true", help="Preview only (default).")
    mode_group.add_argument("--import", dest="do_import", action="store_true", help="Insert eligible verified records.")
    args = parser.parse_args()

    dry_run = not args.do_import
    json_path = Path(args.file)
    if not json_path.is_file():
        print(f"ERROR: File not found: {json_path}")
        return 1

    payload = json.loads(json_path.read_text(encoding="utf-8"))
    records = payload.get("stations", payload) if isinstance(payload, dict) else payload
    district_code = (
        payload.get("metadata", {}).get("district_code", "tiruppur")
        if isinstance(payload, dict)
        else "tiruppur"
    )

    if not dry_run:
        create_tables()

    try:
        with engine.begin() as conn:
            summary = run_station_import(records, conn, dry_run=dry_run, district_code=district_code)
            if dry_run:
                conn.rollback()
    except Exception as exc:
        print(f"ERROR: Transaction rolled back due to error: {exc}")
        return 1

    _print_summary(summary)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

