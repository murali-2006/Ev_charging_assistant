"""Central application configuration.

Loads settings from environment variables (and an optional local `.env` file)
so secrets and database credentials are never hardcoded in source code.
"""

import os
import secrets
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent


def _load_dotenv(env_path: Path) -> None:
    """Load simple KEY=VALUE pairs from a `.env` file if present."""
    if not env_path.is_file():
        return
    try:
        from dotenv import load_dotenv  # type: ignore
        load_dotenv(env_path, override=False)
        return
    except ImportError:
        pass

    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = value


_load_dotenv(BASE_DIR / ".env")


def _get_bool(name: str, default: bool = False) -> bool:
    raw = os.environ.get(name)
    if raw is None:
        return default
    return raw.strip().lower() in ("1", "true", "yes", "on")


def _get_int(name: str, default: int) -> int:
    raw = os.environ.get(name)
    if raw is None:
        return default
    try:
        return int(raw.strip())
    except ValueError:
        return default


def _get_float(name: str, default: float) -> float:
    raw = os.environ.get(name)
    if raw is None:
        return default
    try:
        return float(raw.strip())
    except ValueError:
        return default


def _build_database_url() -> str:
    """Return SQLAlchemy database URL from env or local XAMPP MySQL defaults."""
    explicit_url = os.environ.get("DATABASE_URL", "").strip()
    if explicit_url:
        # Normalize mysql:// URLs to use PyMySQL driver
        if explicit_url.startswith("mysql://"):
            return "mysql+pymysql://" + explicit_url[len("mysql://"):]
        return explicit_url

    user = os.environ.get("DB_USER", "root").strip()
    password = os.environ.get("DB_PASSWORD", "")
    host = os.environ.get("DB_HOST", "localhost").strip()
    port = os.environ.get("DB_PORT", "3306").strip()
    name = os.environ.get("DB_NAME", "ev_charging_db").strip()

    if password:
        return f"mysql+pymysql://{user}:{password}@{host}:{port}/{name}?charset=utf8mb4"
    return f"mysql+pymysql://{user}@{host}:{port}/{name}?charset=utf8mb4"


class Config:
    # Environment
    ENV = os.environ.get("FLASK_ENV", "development").strip().lower()
    IS_PRODUCTION = ENV == "production" or _get_bool("RENDER", False)
    DEBUG = _get_bool("FLASK_DEBUG", default=not IS_PRODUCTION)

    # Security
    # Always set SECRET_KEY in production environment variables.
    _env_secret = os.environ.get("SECRET_KEY", "").strip()
    SECRET_KEY = _env_secret if _env_secret else secrets.token_hex(32)
    SECRET_KEY_IS_EPHEMERAL = not bool(_env_secret)

    SESSION_COOKIE_HTTPONLY = True
    SESSION_COOKIE_SAMESITE = "Lax"
    SESSION_COOKIE_SECURE = _get_bool("SESSION_COOKIE_SECURE", default=IS_PRODUCTION)
    PERMANENT_SESSION_LIFETIME = _get_int("SESSION_LIFETIME_SECONDS", 60 * 60 * 24)
    WTF_CSRF_ENABLED = True

    # Database
    DATABASE_URL = _build_database_url()
    DB_USER = os.environ.get("DB_USER", "root").strip()
    DB_PASSWORD = os.environ.get("DB_PASSWORD", "")
    DB_HOST = os.environ.get("DB_HOST", "localhost").strip()
    DB_PORT = os.environ.get("DB_PORT", "3306").strip()
    DB_NAME = os.environ.get("DB_NAME", "ev_charging_db").strip()
    DB_AUTO_CREATE = _get_bool(
        "DB_AUTO_CREATE",
        default=(not bool(os.environ.get("DATABASE_URL", "").strip())),
    )

    # Optional initial admin bootstrap via environment variables
    ADMIN_EMAIL = os.environ.get("ADMIN_EMAIL", "").strip().lower()
    ADMIN_PASSWORD = os.environ.get("ADMIN_PASSWORD", "")
    ADMIN_USERNAME = os.environ.get("ADMIN_USERNAME", "Admin").strip()

    # Overpass API reliability settings
    _overpass_env = os.environ.get("OVERPASS_SERVERS", "").strip()
    OVERPASS_SERVERS = (
        [s.strip() for s in _overpass_env.split(",") if s.strip()]
        if _overpass_env
        else [
            "https://overpass-api.de/api/interpreter",
            "https://overpass.kumi.systems/api/interpreter",
            "https://overpass.nchc.org.tw/api/interpreter",
        ]
    )
    OVERPASS_QUERY_TIMEOUT = _get_int("OVERPASS_QUERY_TIMEOUT", 10)
    OVERPASS_HTTP_TIMEOUT = _get_int("OVERPASS_HTTP_TIMEOUT", 12)
    OVERPASS_RETRIES_PER_SERVER = _get_int("OVERPASS_RETRIES_PER_SERVER", 1)
    OVERPASS_CACHE_TTL_SECONDS = _get_int("OVERPASS_CACHE_TTL_SECONDS", 300)
    OVERPASS_CACHE_MAX_ENTRIES = _get_int("OVERPASS_CACHE_MAX_ENTRIES", 128)
    OVERPASS_USER_AGENT = os.environ.get(
        "OVERPASS_USER_AGENT",
        "SmartEVChargingAssistant/2.0 (Flask EV locator)",
    )

    # Search radius defaults (meters)
    DEFAULT_SEARCH_RADIUS_M = _get_int("DEFAULT_SEARCH_RADIUS_M", 15000)
    MIN_SEARCH_RADIUS_M = 1000
    MAX_SEARCH_RADIUS_M = 50000
    INITIAL_VISIBLE_STATIONS = 5

    # Vehicle & recommendation defaults
    DEFAULT_EFFICIENCY_KM_PER_KWH = _get_float("DEFAULT_EFFICIENCY_KM_PER_KWH", 6.5)
    RANGE_SAFETY_BUFFER_FACTOR = _get_float("RANGE_SAFETY_BUFFER_FACTOR", 0.85)
    SUPPORTED_CONNECTORS = [
        "CCS2",
        "Type 2",
        "CHAdeMO",
        "GB/T",
        "Type 1",
        "Bharat DC-001",
        "Bharat AC-001",
        "Other",
    ]
    REPORT_TYPES = [
        "Station location incorrect",
        "Station permanently closed",
        "Charger unavailable",
        "Connector information incorrect",
        "Duplicate station",
        "Other issue",
    ]
    REPORT_STATUSES = ["Pending", "Under Review", "Resolved", "Rejected"]

    # Central district boundary configuration.
    # To enable another district later, place its GeoJSON file in data/districts/
    # and set "enabled": True (or enable it in the `districts` database table).
    DISTRICTS_DIR = BASE_DIR / "data" / "districts"
    UNSUPPORTED_AREA_MESSAGE = (
        "Currently, charging station search is available only in Tiruppur district."
    )
    DISTRICTS = {
        "tiruppur": {
            "code": "tiruppur",
            "name": "Tiruppur",
            "state": "Tamil Nadu",
            "geojson_file": str(DISTRICTS_DIR / "tiruppur.geojson"),
            "default_radius_m": 15000,
            "enabled": True,
        },
        "coimbatore": {
            "code": "coimbatore",
            "name": "Coimbatore",
            "state": "Tamil Nadu",
            "geojson_file": str(DISTRICTS_DIR / "coimbatore.geojson"),
            "default_radius_m": 15000,
            "enabled": False,
        },
        "erode": {
            "code": "erode",
            "name": "Erode",
            "state": "Tamil Nadu",
            "geojson_file": str(DISTRICTS_DIR / "erode.geojson"),
            "default_radius_m": 15000,
            "enabled": False,
        },
        "chennai": {
            "code": "chennai",
            "name": "Chennai",
            "state": "Tamil Nadu",
            "geojson_file": str(DISTRICTS_DIR / "chennai.geojson"),
            "default_radius_m": 15000,
            "enabled": False,
        },
    }

