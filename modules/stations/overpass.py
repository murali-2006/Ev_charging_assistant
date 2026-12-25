"""Reliable OpenStreetMap Overpass API client with caching, retries, and fallback.

Features:
- Multiple Overpass endpoint fallback
- Short, configurable query & HTTP timeouts
- Limited retries on transient 429/502/503/504 errors
- Thread-safe in-memory TTL cache to reduce duplicate upstream requests
- Supports nodes, ways, and relations
- Deduplicates stations using canonical OSM identifiers (`type/id`)
- Never claims success if all Overpass servers fail
"""

import json
import logging
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Optional

from config import Config
from modules.geo import format_socket_label, is_valid_coordinate

logger = logging.getLogger(__name__)

_CACHE_LOCK = threading.Lock()
_CACHE: dict[tuple[float, float, int], tuple[float, list[dict[str, Any]], str]] = {}

_POWER_RE = re.compile(r"(\d+(?:\.\d+)?)\s*(kw|w|mw)?", re.IGNORECASE)
_TRANSIENT_HTTP_CODES = {429, 502, 503, 504}


def clear_overpass_cache() -> None:
    """Clear the in-memory Overpass cache (useful in tests)."""
    with _CACHE_LOCK:
        _CACHE.clear()


def _cache_key(latitude: float, longitude: float, radius_m: int) -> tuple[float, float, int]:
    # Round to ~110 m grid so slightly jittered GPS fixes share cached results
    return (round(latitude, 3), round(longitude, 3), int(radius_m))


def _get_cached(key: tuple[float, float, int]) -> Optional[tuple[list[dict[str, Any]], str]]:
    now = time.monotonic()
    with _CACHE_LOCK:
        entry = _CACHE.get(key)
        if not entry:
            return None
        expires_at, stations, server_url = entry
        if now >= expires_at:
            _CACHE.pop(key, None)
            return None
        # Return shallow copies so callers can safely annotate distance/compatibility
        return [dict(s) for s in stations], server_url


def _set_cached(key: tuple[float, float, int], stations: list[dict[str, Any]], server_url: str) -> None:
    if Config.OVERPASS_CACHE_TTL_SECONDS <= 0:
        return
    expires_at = time.monotonic() + Config.OVERPASS_CACHE_TTL_SECONDS
    with _CACHE_LOCK:
        if len(_CACHE) >= Config.OVERPASS_CACHE_MAX_ENTRIES:
            # Evict the oldest-expiring entry
            oldest_key = min(_CACHE, key=lambda k: _CACHE[k][0])
            _CACHE.pop(oldest_key, None)
        _CACHE[key] = (expires_at, [dict(s) for s in stations], server_url)


def _parse_power_kw(raw_value: Any) -> Optional[float]:
    """Parse an OSM output/power string (e.g. '60 kW', '7400 W', '22') into kW."""
    if raw_value is None:
        return None
    text_val = str(raw_value).strip()
    if not text_val:
        return None
    match = _POWER_RE.search(text_val)
    if not match:
        return None
    value = float(match.group(1))
    unit = (match.group(2) or "kw").lower()
    if unit == "w":
        value /= 1000.0
    elif unit == "mw":
        value *= 1000.0
    if value <= 0 or value > 2000:
        return None
    return round(value, 2)


def _extract_socket_info(tags: dict[str, Any]) -> tuple[str, Optional[float]]:
    """Extract human-readable socket types and maximum listed power (kW)."""
    socket_labels: list[str] = []
    seen_labels: set[str] = set()
    power_values: list[float] = []

    for key, raw_value in tags.items():
        if key.startswith("socket:"):
            parts = key.split(":")
            if len(parts) == 2:
                # e.g. socket:type2_combo=yes or socket:type2=2
                val = str(raw_value).strip().lower()
                if val in ("no", "0", "none", "false"):
                    continue
                label = format_socket_label(parts[1])
                if label.lower() not in seen_labels:
                    seen_labels.add(label.lower())
                    socket_labels.append(label)
            elif len(parts) == 3 and parts[2] == "output":
                kw = _parse_power_kw(raw_value)
                if kw is not None:
                    power_values.append(kw)
        elif key in ("output", "max_power", "charging_station:output", "power_output"):
            kw = _parse_power_kw(raw_value)
            if kw is not None:
                power_values.append(kw)

    socket_text = ", ".join(socket_labels) if socket_labels else "Not specified"
    max_power_kw = max(power_values) if power_values else None
    return socket_text, max_power_kw


def _extract_address(tags: dict[str, Any]) -> str:
    parts = [
        tags.get("addr:full"),
        tags.get("addr:street"),
        tags.get("addr:suburb") or tags.get("addr:neighbourhood"),
        tags.get("addr:city") or tags.get("addr:town") or tags.get("addr:village"),
    ]
    cleaned = [str(p).strip() for p in parts if p and str(p).strip()]
    return ", ".join(cleaned) if cleaned else "Address not listed (OpenStreetMap)"


def parse_overpass_elements(elements: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Convert raw Overpass JSON elements into validated, deduplicated station dicts."""
    stations: list[dict[str, Any]] = []
    seen_ids: set[str] = set()

    for element in elements:
        osm_type = element.get("type")
        raw_id = element.get("id")
        if osm_type not in ("node", "way", "relation") or raw_id is None:
            continue

        osm_id = f"{osm_type}/{raw_id}"
        if osm_id in seen_ids:
            continue

        if osm_type == "node":
            lat = element.get("lat")
            lon = element.get("lon")
        else:
            center = element.get("center") or {}
            lat = center.get("lat")
            lon = center.get("lon")

        if not is_valid_coordinate(lat, lon):
            continue

        tags = element.get("tags") or {}
        raw_name = (tags.get("name") or "").strip()
        operator = (tags.get("operator") or tags.get("brand") or "").strip()
        if raw_name:
            name = raw_name
        elif operator:
            name = f"{operator} Charging Station"
        else:
            name = "Unnamed Charging Station"

        socket_type, max_power_kw = _extract_socket_info(tags)
        fee = str(tags.get("fee")).strip() if tags.get("fee") else "Not specified"
        capacity = str(tags.get("capacity")).strip() if tags.get("capacity") else "Not specified"
        opening_hours = str(tags.get("opening_hours")).strip() if tags.get("opening_hours") else "Not specified"

        seen_ids.add(osm_id)
        stations.append({
            "id": osm_id,
            "db_id": None,
            "osm_id": osm_id,
            "osm_type": osm_type,
            "name": name,
            "location": _extract_address(tags),
            "operator": operator or "Not specified",
            "latitude": float(lat),
            "longitude": float(lon),
            "socket_type": socket_type,
            "charger_type": socket_type,
            "charging_power_kw": max_power_kw,
            "charging_speed": f"{max_power_kw:g} kW" if max_power_kw is not None else "Not specified",
            "capacity": capacity,
            "fee": fee,
            "opening_hours": opening_hours,
            "price_per_kwh": None,
            "price_verified": False,
            "availability": "Unknown",
            "source": "OpenStreetMap",
            "verified": False,
        })

    return stations


def _build_query(latitude: float, longitude: float, radius_m: int) -> str:
    timeout = Config.OVERPASS_QUERY_TIMEOUT
    return (
        f"[out:json][timeout:{timeout}];"
        f"("
        f'node["amenity"="charging_station"](around:{radius_m},{latitude},{longitude});'
        f'way["amenity"="charging_station"](around:{radius_m},{latitude},{longitude});'
        f'relation["amenity"="charging_station"](around:{radius_m},{latitude},{longitude});'
        f");"
        f"out center tags;"
    )


def fetch_overpass_stations(latitude: float, longitude: float, radius_m: int) -> dict[str, Any]:
    """Fetch charging stations around GPS coordinates with caching and fallback."""
    key = _cache_key(latitude, longitude, radius_m)
    cached = _get_cached(key)
    if cached is not None:
        stations, server_url = cached
        return {
            "ok": True,
            "cached": True,
            "server": server_url,
            "stations": stations,
            "errors": [],
            "error_message": None,
        }

    query = _build_query(latitude, longitude, radius_m)
    payload = urllib.parse.urlencode({"data": query}).encode("utf-8")
    errors: list[str] = []

    for server_url in Config.OVERPASS_SERVERS:
        attempts = 1 + max(0, Config.OVERPASS_RETRIES_PER_SERVER)
        for attempt in range(1, attempts + 1):
            try:
                logger.info("Querying Overpass server %s (attempt %d/%d)", server_url, attempt, attempts)
                req = urllib.request.Request(
                    server_url,
                    data=payload,
                    headers={
                        "Content-Type": "application/x-www-form-urlencoded",
                        "User-Agent": Config.OVERPASS_USER_AGENT,
                    },
                    method="POST",
                )
                with urllib.request.urlopen(req, timeout=Config.OVERPASS_HTTP_TIMEOUT) as response:
                    body = response.read().decode("utf-8")
                data = json.loads(body)
                if not isinstance(data, dict) or "elements" not in data:
                    raise ValueError("Unexpected Overpass JSON payload.")

                stations = parse_overpass_elements(data.get("elements", []))
                _set_cached(key, stations, server_url)
                return {
                    "ok": True,
                    "cached": False,
                    "server": server_url,
                    "stations": stations,
                    "errors": errors,
                    "error_message": None,
                }
            except urllib.error.HTTPError as err:
                msg = f"{server_url} returned HTTP {err.code}"
                logger.warning(msg)
                errors.append(msg)
                if err.code in _TRANSIENT_HTTP_CODES and attempt < attempts:
                    time.sleep(0.4)
                    continue
                break
            except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, ValueError) as err:
                msg = f"{server_url} failed: {err}"
                logger.warning(msg)
                errors.append(msg)
                if attempt < attempts:
                    time.sleep(0.3)
                    continue
                break
            except Exception as err:
                msg = f"{server_url} unexpected error: {err}"
                logger.warning(msg)
                errors.append(msg)
                break

    return {
        "ok": False,
        "cached": False,
        "server": None,
        "stations": [],
        "errors": errors,
        "error_message": (
            "All live OpenStreetMap charging station services are temporarily unavailable. "
            "Showing manually verified database stations instead."
        ),
    }

