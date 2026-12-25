"""Geospatial, district boundary, and vehicle/charger compatibility utilities.

Uses pure Python ray-casting point-in-polygon checks over real GeoJSON boundary
polygons configured centrally in `config.py`, so no heavy C geospatial libraries
are required and new districts can be added cleanly.
"""

import json
import logging
import math
import re
from pathlib import Path
from typing import Any, Optional

from config import Config

logger = logging.getLogger(__name__)

# Cache loaded district geometries in memory: code -> parsed boundary dict
_DISTRICT_CACHE: dict[str, dict[str, Any]] = {}


def is_valid_coordinate(latitude: Any, longitude: Any) -> bool:
    """Return True if latitude/longitude are finite numbers within valid bounds."""
    if latitude is None or longitude is None or latitude == "" or longitude == "":
        return False
    try:
        lat = float(latitude)
        lon = float(longitude)
    except (TypeError, ValueError):
        return False
    return (
        math.isfinite(lat)
        and math.isfinite(lon)
        and -90.0 <= lat <= 90.0
        and -180.0 <= lon <= 180.0
    )


def haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Compute great-circle distance in kilometers between two GPS points."""
    earth_radius_km = 6371.0
    d_lat = math.radians(lat2 - lat1)
    d_lon = math.radians(lon2 - lon1)
    a = (
        math.sin(d_lat / 2) ** 2
        + math.cos(math.radians(lat1))
        * math.cos(math.radians(lat2))
        * math.sin(d_lon / 2) ** 2
    )
    c = 2 * math.atan2(math.sqrt(a), math.sqrt(1 - a))
    return earth_radius_km * c


def _ring_bbox(ring: list[list[float]]) -> tuple[float, float, float, float]:
    lons = [p[0] for p in ring]
    lats = [p[1] for p in ring]
    return min(lons), min(lats), max(lons), max(lats)


def _point_in_ring(lon: float, lat: float, ring: list[list[float]]) -> bool:
    """Ray-casting point-in-ring test. GeoJSON coordinates are [lon, lat]."""
    inside = False
    n = len(ring)
    if n < 3:
        return False

    j = n - 1
    for i in range(n):
        xi, yi = ring[i][0], ring[i][1]
        xj, yj = ring[j][0], ring[j][1]

        # Check if point lies directly on the segment (inclusive boundary)
        cross = (lat - yi) * (xj - xi) - (lon - xi) * (yj - yi)
        if abs(cross) < 1e-12:
            if min(xi, xj) - 1e-12 <= lon <= max(xi, xj) + 1e-12 and \
               min(yi, yj) - 1e-12 <= lat <= max(yi, yj) + 1e-12:
                return True

        intersects = ((yi > lat) != (yj > lat)) and (
            lon < (xj - xi) * (lat - yi) / ((yj - yi) if (yj - yi) != 0 else 1e-15) + xi
        )
        if intersects:
            inside = not inside
        j = i

    return inside


def _extract_polygons(geojson_data: dict[str, Any]) -> list[dict[str, Any]]:
    """Extract normalized Polygon dicts with outer ring, holes, and bbox."""
    geometries: list[dict[str, Any]] = []
    gtype = geojson_data.get("type")

    if gtype == "FeatureCollection":
        for feature in geojson_data.get("features", []):
            geom = feature.get("geometry")
            if geom:
                geometries.append(geom)
    elif gtype == "Feature":
        if geojson_data.get("geometry"):
            geometries.append(geojson_data["geometry"])
    elif gtype in ("Polygon", "MultiPolygon"):
        geometries.append(geojson_data)

    polygons: list[dict[str, Any]] = []
    for geom in geometries:
        geom_type = geom.get("type")
        coords = geom.get("coordinates", [])
        if geom_type == "Polygon" and coords:
            outer = coords[0]
            holes = coords[1:]
            polygons.append({
                "outer": outer,
                "holes": holes,
                "bbox": _ring_bbox(outer),
            })
        elif geom_type == "MultiPolygon":
            for poly_coords in coords:
                if poly_coords:
                    outer = poly_coords[0]
                    holes = poly_coords[1:]
                    polygons.append({
                        "outer": outer,
                        "holes": holes,
                        "bbox": _ring_bbox(outer),
                    })
    return polygons


def load_district_boundary(code: str) -> Optional[dict[str, Any]]:
    """Load and cache a configured district GeoJSON boundary."""
    if code in _DISTRICT_CACHE:
        return _DISTRICT_CACHE[code]

    district_cfg = Config.DISTRICTS.get(code)
    if not district_cfg:
        return None

    path = Path(district_cfg.get("geojson_file", ""))
    if not path.is_file():
        logger.warning("Boundary file missing for district '%s': %s", code, path)
        return None

    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        polygons = _extract_polygons(raw)
        if not polygons:
            logger.warning("No polygons found in boundary file for '%s'", code)
            return None

        overall_bbox = (
            min(p["bbox"][0] for p in polygons),
            min(p["bbox"][1] for p in polygons),
            max(p["bbox"][2] for p in polygons),
            max(p["bbox"][3] for p in polygons),
        )
        entry = {
            "code": code,
            "name": district_cfg["name"],
            "state": district_cfg.get("state", "Tamil Nadu"),
            "default_radius_m": district_cfg.get("default_radius_m", Config.DEFAULT_SEARCH_RADIUS_M),
            "polygons": polygons,
            "bbox": overall_bbox,
            "geojson": raw,
        }
        _DISTRICT_CACHE[code] = entry
        return entry
    except Exception as error:
        logger.error("Failed to load district boundary '%s': %s", code, error)
        return None


def point_in_district(latitude: float, longitude: float, district_code: str) -> bool:
    """Return True if (latitude, longitude) lies inside the district polygon."""
    boundary = load_district_boundary(district_code)
    if not boundary:
        return False

    min_lon, min_lat, max_lon, max_lat = boundary["bbox"]
    if not (min_lon <= longitude <= max_lon and min_lat <= latitude <= max_lat):
        return False

    for poly in boundary["polygons"]:
        pmin_lon, pmin_lat, pmax_lon, pmax_lat = poly["bbox"]
        if not (pmin_lon <= longitude <= pmax_lon and pmin_lat <= latitude <= pmax_lat):
            continue
        if _point_in_ring(longitude, latitude, poly["outer"]):
            in_hole = any(_point_in_ring(longitude, latitude, hole) for hole in poly["holes"])
            if not in_hole:
                return True
    return False


def find_supported_district(latitude: float, longitude: float, enabled_codes: list[str]) -> Optional[dict[str, Any]]:
    """Return the first enabled district containing (latitude, longitude), or None."""
    for code in enabled_codes:
        if point_in_district(latitude, longitude, code):
            return load_district_boundary(code)
    return None


# ------------------------------------------------------------------
# Connector normalization & vehicle compatibility helpers
# ------------------------------------------------------------------

# Map canonical connector names to aliases found in OSM socket:* tags & DB entries
_CONNECTOR_ALIASES = {
    "ccs2": {
        "ccs2", "type2_combo", "type2combo", "combo2", "ccs_type_2",
        "iec_62196_t2_combo", "ccs",
    },
    "type2": {
        "type2", "type_2", "mennekes", "iec_62196_t2", "t2",
    },
    "chademo": {
        "chademo",
    },
    "gbt": {
        "gbt", "gb/t", "gb_t", "gb/t_dc", "gb/t_ac", "gbt_dc", "gbt_ac",
    },
    "type1": {
        "type1", "type_1", "j1772", "sae_j1772", "type1_combo", "ccs1",
    },
    "bharatdc001": {
        "bharatdc001", "bharat_dc_001", "bharatdc", "dc001",
    },
    "bharatac001": {
        "bharatac001", "bharat_ac_001", "bharatac", "ac001", "iec60309",
    },
}

_DISPLAY_NAMES = {
    "type2_combo": "CCS2",
    "type2combo": "CCS2",
    "combo2": "CCS2",
    "ccs2": "CCS2",
    "ccs_type_2": "CCS2",
    "iec_62196_t2_combo": "CCS2",
    "type2": "Type 2",
    "type_2": "Type 2",
    "mennekes": "Type 2",
    "iec_62196_t2": "Type 2",
    "chademo": "CHAdeMO",
    "type1": "Type 1",
    "type_1": "Type 1",
    "j1772": "Type 1",
    "type1_combo": "CCS1",
    "gbt": "GB/T",
    "gb/t": "GB/T",
    "bharatdc001": "Bharat DC-001",
    "bharatac001": "Bharat AC-001",
}


def _normalize_token(raw: str) -> str:
    return re.sub(r"[^a-z0-9/]+", "_", raw.strip().lower()).strip("_")


def canonical_connector_group(raw: str) -> Optional[str]:
    """Return canonical connector group key, or None if unknown/empty."""
    if not raw:
        return None
    token = _normalize_token(raw)
    if not token or token in ("not_specified", "unknown", "none", "n/a", "other"):
        return None
    compact = token.replace("_", "").replace("/", "")
    for group, aliases in _CONNECTOR_ALIASES.items():
        if token in aliases or compact in {a.replace("_", "").replace("/", "") for a in aliases}:
            return group
    return token


def format_socket_label(raw_socket: str) -> str:
    """Turn an OSM socket key (e.g. `type2_combo`) into a readable label."""
    token = _normalize_token(raw_socket)
    if token in _DISPLAY_NAMES:
        return _DISPLAY_NAMES[token]
    return raw_socket.replace("_", " ").strip().title()


def parse_station_connectors(socket_text: Optional[str]) -> list[str]:
    """Split a comma/semicolon-separated connector list into non-empty entries."""
    if not socket_text:
        return []
    cleaned = str(socket_text).strip()
    if not cleaned or cleaned.lower() in ("not specified", "unknown", "none", "n/a"):
        return []
    return [part.strip() for part in re.split(r"[,;/|]+", cleaned) if part.strip()]


def check_compatibility(vehicle_connector: Optional[str], station_socket_info: Optional[str]) -> dict[str, str]:
    """Compare a vehicle connector against station socket information.

    Returns status in: 'Compatible', 'Not compatible', 'Compatibility unknown'.
    Never falsely labels unknown station socket information as Compatible.
    """
    if not vehicle_connector or not str(vehicle_connector).strip():
        return {
            "status": "Compatibility unknown",
            "reason": "Select a vehicle to check connector compatibility.",
            "code": "unknown",
        }

    station_sockets = parse_station_connectors(station_socket_info)
    if not station_sockets:
        return {
            "status": "Compatibility unknown",
            "reason": "Station does not list connector/socket information.",
            "code": "unknown",
        }

    vehicle_group = canonical_connector_group(vehicle_connector)
    if not vehicle_group:
        return {
            "status": "Compatibility unknown",
            "reason": f"Vehicle connector '{vehicle_connector}' cannot be matched automatically.",
            "code": "unknown",
        }

    station_groups = {canonical_connector_group(s) for s in station_sockets}
    station_groups.discard(None)
    if not station_groups:
        return {
            "status": "Compatibility unknown",
            "reason": "Station connector data is incomplete.",
            "code": "unknown",
        }

    if vehicle_group in station_groups:
        return {
            "status": "Compatible",
            "reason": f"Matches your vehicle's {vehicle_connector} connector.",
            "code": "compatible",
        }

    return {
        "status": "Not compatible",
        "reason": (
            f"Station lists {', '.join(station_sockets)}, "
            f"which does not match {vehicle_connector}."
        ),
        "code": "incompatible",
    }

