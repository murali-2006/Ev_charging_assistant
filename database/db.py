"""Database connection, session management, and non-destructive migrations.

Supports:
- Local XAMPP MySQL (`DB_HOST`, `DB_USER`, `DB_PASSWORD`, `DB_NAME`)
- Hosted MySQL-compatible services via `DATABASE_URL` (for Render deployment)
- SQLite via `DATABASE_URL=sqlite:///...` (for automated unit/integration tests)
"""

import logging
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import scoped_session, sessionmaker
from werkzeug.security import generate_password_hash

from config import Config

logger = logging.getLogger(__name__)


def _ensure_mysql_database_exists() -> None:
    """Create the local MySQL database if it does not exist yet."""
    if not Config.DB_AUTO_CREATE:
        return
    if not Config.DATABASE_URL.startswith("mysql+pymysql://"):
        return

    if Config.DB_PASSWORD:
        server_url = (
            f"mysql+pymysql://{Config.DB_USER}:{Config.DB_PASSWORD}"
            f"@{Config.DB_HOST}:{Config.DB_PORT}/?charset=utf8mb4"
        )
    else:
        server_url = (
            f"mysql+pymysql://{Config.DB_USER}"
            f"@{Config.DB_HOST}:{Config.DB_PORT}/?charset=utf8mb4"
        )

    # Validate DB name strictly to avoid SQL injection from misconfigured env
    if not Config.DB_NAME.replace("_", "").isalnum():
        raise ValueError(f"Unsafe DB_NAME value: {Config.DB_NAME!r}")

    server_engine = create_engine(server_url, pool_pre_ping=True, connect_args={"connect_timeout": 5})
    try:
        with server_engine.connect() as connection:
            connection.execute(
                text(f"CREATE DATABASE IF NOT EXISTS `{Config.DB_NAME}` CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci")
            )
            connection.commit()
    finally:
        server_engine.dispose()


def _create_app_engine(database_url: str) -> Engine:
    kwargs = {"pool_pre_ping": True}
    if database_url.startswith("mysql+pymysql://"):
        kwargs["pool_recycle"] = 280
        kwargs["connect_args"] = {"connect_timeout": 5}
    elif database_url.startswith("sqlite"):
        kwargs["connect_args"] = {"check_same_thread": False}
    return create_engine(database_url, **kwargs)


engine: Engine = _create_app_engine(Config.DATABASE_URL)

db = scoped_session(
    sessionmaker(
        autocommit=False,
        autoflush=False,
        bind=engine,
    )
)


def _column_exists(connection, table_name: str, column_name: str) -> bool:
    inspector = inspect(connection)
    if not inspector.has_table(table_name):
        return False
    return any(col["name"] == column_name for col in inspector.get_columns(table_name))


def _index_exists(connection, table_name: str, index_name: str) -> bool:
    inspector = inspect(connection)
    if not inspector.has_table(table_name):
        return False
    return any(idx.get("name") == index_name for idx in inspector.get_indexes(table_name))


def _safe_add_column(connection, table_name: str, column_name: str, ddl_type: str) -> None:
    if not _column_exists(connection, table_name, column_name):
        connection.execute(text(f"ALTER TABLE {table_name} ADD COLUMN {column_name} {ddl_type}"))
        logger.info("Added column %s.%s", table_name, column_name)


def _safe_add_index(connection, table_name: str, index_name: str, columns_sql: str) -> None:
    if not _index_exists(connection, table_name, index_name):
        connection.execute(text(f"CREATE INDEX {index_name} ON {table_name} ({columns_sql})"))
        logger.info("Created index %s on %s", index_name, table_name)


def create_tables() -> bool:
    """Create missing tables and safely add new columns without dropping data."""
    try:
        _ensure_mysql_database_exists()
    except Exception as error:
        logger.warning("Could not auto-create database (will still attempt connecting): %s", error)

    is_sqlite = engine.dialect.name == "sqlite"
    id_pk = "INTEGER PRIMARY KEY AUTOINCREMENT" if is_sqlite else "INT AUTO_INCREMENT PRIMARY KEY"
    bool_false = "0" if is_sqlite else "TINYINT(1) DEFAULT 0"
    bool_true = "1" if is_sqlite else "TINYINT(1) DEFAULT 1"
    bool_false_col = "INTEGER NOT NULL DEFAULT 0" if is_sqlite else "TINYINT(1) NOT NULL DEFAULT 0"
    bool_true_col = "INTEGER NOT NULL DEFAULT 1" if is_sqlite else "TINYINT(1) NOT NULL DEFAULT 1"
    datetime_default = "DATETIME DEFAULT CURRENT_TIMESTAMP"
    text_type = "TEXT"

    try:
        with engine.begin() as connection:
            # 1. Users table
            connection.execute(text(f"""
                CREATE TABLE IF NOT EXISTS users (
                    id {id_pk},
                    username VARCHAR(100) NOT NULL,
                    email VARCHAR(150) UNIQUE NOT NULL,
                    password VARCHAR(255) NOT NULL,
                    is_admin {bool_false_col},
                    created_at {datetime_default}
                )
            """))

            # 2. Vehicles table
            connection.execute(text(f"""
                CREATE TABLE IF NOT EXISTS vehicles (
                    id {id_pk},
                    user_id INT NOT NULL,
                    vehicle_name VARCHAR(100) NOT NULL,
                    battery_capacity FLOAT NOT NULL,
                    connector_type VARCHAR(50) NOT NULL,
                    max_charging_power FLOAT NULL,
                    efficiency_km_per_kwh FLOAT NULL,
                    is_active {bool_false_col},
                    created_at {datetime_default},
                    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
                )
            """))

            # 3. Charging stations table (manually managed / verified DB stations)
            connection.execute(text(f"""
                CREATE TABLE IF NOT EXISTS stations (
                    id {id_pk},
                    station_name VARCHAR(150) NOT NULL,
                    location VARCHAR(255) NOT NULL,
                    latitude DOUBLE NULL,
                    longitude DOUBLE NULL,
                    charger_type VARCHAR(100) NOT NULL,
                    charging_speed FLOAT NOT NULL,
                    availability VARCHAR(30) NOT NULL,
                    operator VARCHAR(150) NULL,
                    price_per_kwh FLOAT NULL,
                    osm_id VARCHAR(64) NULL,
                    district_code VARCHAR(50) NOT NULL DEFAULT 'tiruppur',
                    verified {bool_true_col},
                    source_name VARCHAR(100) NULL,
                    source_url VARCHAR(500) NULL,
                    verification_status VARCHAR(20) NOT NULL DEFAULT 'NEEDS_REVIEW',
                    verified_at DATETIME NULL,
                    location_checked_at DATETIME NULL,
                    updated_at {datetime_default}
                )
            """))

            # 4. User reports table
            connection.execute(text(f"""
                CREATE TABLE IF NOT EXISTS reports (
                    id {id_pk},
                    user_id INT NOT NULL,
                    station_id INT NULL,
                    osm_id VARCHAR(64) NULL,
                    station_name VARCHAR(150) NULL,
                    report_type VARCHAR(80) NOT NULL,
                    description {text_type} NOT NULL,
                    report_status VARCHAR(30) NOT NULL DEFAULT 'Pending',
                    admin_notes {text_type} NULL,
                    report_date {datetime_default},
                    updated_at {datetime_default},
                    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE,
                    FOREIGN KEY (station_id) REFERENCES stations(id) ON DELETE SET NULL
                )
            """))

            # 5. Districts configuration table (synced from config.py; easy multi-district expansion)
            connection.execute(text(f"""
                CREATE TABLE IF NOT EXISTS districts (
                    id {id_pk},
                    code VARCHAR(50) UNIQUE NOT NULL,
                    name VARCHAR(100) NOT NULL,
                    state VARCHAR(100) NOT NULL DEFAULT 'Tamil Nadu',
                    geojson_file VARCHAR(255) NULL,
                    default_radius_m INT NOT NULL DEFAULT 15000,
                    enabled {bool_false_col}
                )
            """))

            # Non-destructive migrations for pre-existing tables
            _safe_add_column(connection, "users", "is_admin", bool_false_col)
            _safe_add_column(connection, "users", "created_at", "DATETIME NULL")

            _safe_add_column(connection, "vehicles", "max_charging_power", "FLOAT NULL")
            _safe_add_column(connection, "vehicles", "efficiency_km_per_kwh", "FLOAT NULL")
            _safe_add_column(connection, "vehicles", "is_active", bool_false_col)
            _safe_add_column(connection, "vehicles", "created_at", "DATETIME NULL")

            _safe_add_column(connection, "stations", "operator", "VARCHAR(150) NULL")
            _safe_add_column(connection, "stations", "price_per_kwh", "FLOAT NULL")
            _safe_add_column(connection, "stations", "osm_id", "VARCHAR(64) NULL")
            _safe_add_column(connection, "stations", "district_code", "VARCHAR(50) NOT NULL DEFAULT 'tiruppur'")
            _safe_add_column(connection, "stations", "verified", bool_true_col)
            _safe_add_column(connection, "stations", "source_name", "VARCHAR(100) NULL")
            _safe_add_column(connection, "stations", "source_url", "VARCHAR(500) NULL")
            _safe_add_column(connection, "stations", "verification_status", "VARCHAR(20) NOT NULL DEFAULT 'NEEDS_REVIEW'")
            _safe_add_column(connection, "stations", "verified_at", "DATETIME NULL")
            _safe_add_column(connection, "stations", "location_checked_at", "DATETIME NULL")
            _safe_add_column(connection, "stations", "updated_at", "DATETIME NULL")

            # Indexes for common lookups
            _safe_add_index(connection, "vehicles", "idx_vehicles_user_id", "user_id")
            _safe_add_index(connection, "stations", "idx_stations_district", "district_code")
            _safe_add_index(connection, "stations", "idx_stations_osm_id", "osm_id")
            _safe_add_index(connection, "stations", "idx_stations_verification_status", "verification_status")
            _safe_add_index(connection, "reports", "idx_reports_user_id", "user_id")
            _safe_add_index(connection, "reports", "idx_reports_status", "report_status")
            _safe_add_index(connection, "reports", "idx_reports_station_id", "station_id")

            # Seed district registry without overwriting admin-toggled rows
            for code, cfg in Config.DISTRICTS.items():
                existing = connection.execute(
                    text("SELECT id FROM districts WHERE code = :code"),
                    {"code": code},
                ).fetchone()
                if not existing:
                    connection.execute(
                        text("""
                            INSERT INTO districts (code, name, state, geojson_file, default_radius_m, enabled)
                            VALUES (:code, :name, :state, :geojson_file, :default_radius_m, :enabled)
                        """),
                        {
                            "code": code,
                            "name": cfg["name"],
                            "state": cfg.get("state", "Tamil Nadu"),
                            "geojson_file": cfg.get("geojson_file"),
                            "default_radius_m": cfg.get("default_radius_m", Config.DEFAULT_SEARCH_RADIUS_M),
                            "enabled": 1 if cfg.get("enabled", False) else 0,
                        },
                    )

            # Optional initial admin account from environment variables
            if Config.ADMIN_EMAIL and Config.ADMIN_PASSWORD:
                existing_admin = connection.execute(
                    text("SELECT id FROM users WHERE email = :email"),
                    {"email": Config.ADMIN_EMAIL},
                ).fetchone()
                if not existing_admin:
                    connection.execute(
                        text("""
                            INSERT INTO users (username, email, password, is_admin)
                            VALUES (:username, :email, :password, 1)
                        """),
                        {
                            "username": Config.ADMIN_USERNAME,
                            "email": Config.ADMIN_EMAIL,
                            "password": generate_password_hash(Config.ADMIN_PASSWORD),
                        },
                    )
                    logger.info("Created initial admin user from ADMIN_EMAIL environment variable.")

        logger.info("Database schema verified successfully.")
        return True
    except Exception as error:
        logger.error("Database initialization failed: %s", error)
        return False


def get_enabled_district_codes() -> list[str]:
    """Return enabled district codes from DB, falling back to Config.DISTRICTS."""
    try:
        rows = db.execute(text("SELECT code FROM districts WHERE enabled = 1")).fetchall()
        if rows:
            return [row.code for row in rows if row.code in Config.DISTRICTS]
    except Exception as error:
        logger.warning("Falling back to config districts list: %s", error)
    return [code for code, cfg in Config.DISTRICTS.items() if cfg.get("enabled", False)]
