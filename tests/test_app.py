"""Automated test suite covering core Smart EV Charging Assistant scenarios.

Runs against an isolated temporary SQLite database via DATABASE_URL so it never
modifies production/local MySQL data.
"""

import json
import os
import re
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest.mock import MagicMock, patch

# Configure isolated test environment BEFORE importing app modules
_TEST_DB_FILE = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
_TEST_DB_FILE.close()

os.environ["DATABASE_URL"] = f"sqlite:///{_TEST_DB_FILE.name.replace(os.sep, '/')}"
os.environ["DB_AUTO_CREATE"] = "false"
os.environ["FLASK_ENV"] = "testing"
os.environ["FLASK_DEBUG"] = "false"
os.environ["SECRET_KEY"] = "test-secret-key-for-automated-suite"
os.environ["SESSION_COOKIE_SECURE"] = "false"

import app as app_module  # noqa: E402
from database.db import db  # noqa: E402
from modules.geo import check_compatibility, haversine_km, point_in_district  # noqa: E402
from modules.recommendation.routes import (  # noqa: E402
    calculate_battery_metrics,
    estimate_charging_cost,
    estimate_charging_time,
)
from modules.stations.overpass import clear_overpass_cache, parse_overpass_elements  # noqa: E402
from scripts.import_stations import run_station_import  # noqa: E402
from sqlalchemy import text  # noqa: E402
from werkzeug.security import generate_password_hash  # noqa: E402

# Real coordinates inside and outside Tiruppur district
TIRUPPUR_LAT, TIRUPPUR_LON = 11.1085, 77.3411   # Tiruppur city center
DHARAPURAM_LAT, DHARAPURAM_LON = 10.7380, 77.5320  # Inside Tiruppur district (south)
COIMBATORE_LAT, COIMBATORE_LON = 11.0168, 76.9558  # Outside Tiruppur district
CHENNAI_LAT, CHENNAI_LON = 13.0827, 80.2707        # Outside Tiruppur district


def _extract_csrf(html_bytes: bytes) -> str:
    html = html_bytes.decode("utf-8", errors="ignore")
    match = re.search(r'<meta\s+name="csrf-token"\s+content="([^"]+)"', html)
    if match:
        return match.group(1)
    match = re.search(r'name="csrf_token"\s+value="([^"]+)"', html)
    if match:
        return match.group(1)
    raise AssertionError("No CSRF token found in response HTML.")


class SmartEVTestCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = app_module.app
        cls.app.config["TESTING"] = True

    @classmethod
    def tearDownClass(cls):
        db.remove()
        try:
            Path(_TEST_DB_FILE.name).unlink(missing_ok=True)
        except OSError:
            pass

    def setUp(self):
        clear_overpass_cache()
        self.client = self.app.test_client()
        with self.app.app_context():
            db.execute(text("DELETE FROM reports"))
            db.execute(text("DELETE FROM vehicles"))
            db.execute(text("DELETE FROM stations"))
            db.execute(text("DELETE FROM users"))
            # Seed one admin user and one verified DB station in Tiruppur
            db.execute(
                text("""
                    INSERT INTO users (username, email, password, is_admin)
                    VALUES ('Admin User', 'admin@test.com', :pw, 1)
                """),
                {"pw": generate_password_hash("adminpass123")},
            )
            db.execute(
                text("""
                    INSERT INTO stations
                    (station_name, location, latitude, longitude, charger_type,
                     charging_speed, availability, operator, price_per_kwh,
                     osm_id, district_code, verified, verification_status,
                     source_name, source_url)
                    VALUES
                    ('Tiruppur Central Fast Charger', 'Avinashi Road, Tiruppur',
                     11.1100, 77.3450, 'CCS2', 60, 'Available', 'Tata Power', 18.0,
                     'node/999001', 'tiruppur', 1, 'VERIFIED',
                     'Test Seed', 'https://example.com')
                """)
            )
            db.commit()

    def _get_csrf(self, path="/login") -> str:
        resp = self.client.get(path)
        return _extract_csrf(resp.data)

    def _register_and_login_user(self, email="driver@test.com", password="password123", name="Test Driver"):
        csrf = self._get_csrf("/register")
        reg = self.client.post("/register", data={
            "csrf_token": csrf,
            "username": name,
            "email": email,
            "password": password,
            "confirm_password": password,
        }, follow_redirects=True)
        self.assertEqual(reg.status_code, 200)
        csrf = _extract_csrf(reg.data)
        login = self.client.post("/login", data={
            "csrf_token": csrf,
            "email": email,
            "password": password,
        }, follow_redirects=True)
        self.assertEqual(login.status_code, 200)
        return _extract_csrf(login.data)

    def _login_admin(self):
        csrf = self._get_csrf("/login")
        resp = self.client.post("/login", data={
            "csrf_token": csrf,
            "email": "admin@test.com",
            "password": "adminpass123",
        }, follow_redirects=True)
        self.assertEqual(resp.status_code, 200)
        return _extract_csrf(resp.data)

    # 1-3. Registration, Login, Invalid Login & CSRF
    def test_01_register_login_invalid_login(self):
        csrf = self._get_csrf("/register")
        r = self.client.post("/register", data={
            "csrf_token": csrf,
            "username": "Murali",
            "email": "murali@test.com",
            "password": "secretpassword",
            "confirm_password": "secretpassword",
        }, follow_redirects=True)
        self.assertEqual(r.status_code, 200)
        self.assertIn(b"Account created successfully", r.data)

        # Duplicate registration blocked
        csrf = _extract_csrf(r.data)
        dup = self.client.post("/register", data={
            "csrf_token": csrf,
            "username": "Murali 2",
            "email": "murali@test.com",
            "password": "secretpassword",
            "confirm_password": "secretpassword",
        })
        self.assertEqual(dup.status_code, 409)

        # Invalid password rejected
        bad = self.client.post("/login", data={
            "csrf_token": self._get_csrf("/login"),
            "email": "murali@test.com",
            "password": "wrongpassword",
        })
        self.assertEqual(bad.status_code, 401)
        self.assertIn(b"Invalid email or password", bad.data)

        # Valid login succeeds
        ok = self.client.post("/login", data={
            "csrf_token": self._get_csrf("/login"),
            "email": "murali@test.com",
            "password": "secretpassword",
        }, follow_redirects=True)
        self.assertEqual(ok.status_code, 200)
        self.assertIn(b"Welcome, Murali", ok.data)

        # Missing CSRF token rejected
        no_csrf = self.client.post("/vehicle", data={"vehicle_name": "Evil"})
        self.assertIn(no_csrf.status_code, (302, 400))

    # 4-5. Vehicle CRUD & Active Selection
    def test_02_vehicle_crud_and_selection(self):
        csrf = self._register_and_login_user()

        # Add first vehicle (becomes active automatically)
        r = self.client.post("/vehicle", data={
            "csrf_token": csrf,
            "vehicle_name": "Tata Nexon EV",
            "battery_capacity": "40.5",
            "connector_type": "CCS2",
            "max_charging_power": "50",
            "efficiency_km_per_kwh": "7.0",
        }, follow_redirects=True)
        self.assertEqual(r.status_code, 200)
        self.assertIn(b"Tata Nexon EV", r.data)
        self.assertIn(b"Active Vehicle", r.data)

        # Add second vehicle
        csrf = _extract_csrf(r.data)
        r2 = self.client.post("/vehicle", data={
            "csrf_token": csrf,
            "vehicle_name": "MG ZS EV",
            "battery_capacity": "50.3",
            "connector_type": "Type 2",
        }, follow_redirects=True)
        self.assertEqual(r2.status_code, 200)

        with self.app.app_context():
            rows = db.execute(text("SELECT id, vehicle_name, is_active FROM vehicles ORDER BY id ASC")).fetchall()
            self.assertEqual(len(rows), 2)
            v1_id, v2_id = rows[0].id, rows[1].id
            self.assertEqual(rows[0].is_active, 1)

        # Edit first vehicle
        csrf = _extract_csrf(r2.data)
        re_edit = self.client.post(f"/vehicle/edit/{v1_id}", data={
            "csrf_token": csrf,
            "vehicle_name": "Tata Nexon EV Max",
            "battery_capacity": "40.5",
            "connector_type": "CCS2",
            "max_charging_power": "50",
            "efficiency_km_per_kwh": "7.2",
        }, follow_redirects=True)
        self.assertIn(b"Tata Nexon EV Max", re_edit.data)

        # Select second vehicle as active
        csrf = _extract_csrf(re_edit.data)
        sel = self.client.post(f"/vehicle/select/{v2_id}", data={"csrf_token": csrf}, follow_redirects=True)
        self.assertEqual(sel.status_code, 200)
        with self.app.app_context():
            active_id = db.execute(text("SELECT id FROM vehicles WHERE is_active = 1")).scalar()
            self.assertEqual(active_id, v2_id)

        # Delete active vehicle -> first becomes active again
        csrf = _extract_csrf(sel.data)
        self.client.post(f"/vehicle/delete/{v2_id}", data={"csrf_token": csrf}, follow_redirects=True)
        with self.app.app_context():
            remaining = db.execute(text("SELECT id, is_active FROM vehicles")).fetchall()
            self.assertEqual(len(remaining), 1)
            self.assertEqual(remaining[0].id, v1_id)
            self.assertEqual(remaining[0].is_active, 1)

    # 8-9. Real Tiruppur district polygon check
    def test_03_tiruppur_district_boundary(self):
        self.assertTrue(point_in_district(TIRUPPUR_LAT, TIRUPPUR_LON, "tiruppur"))
        self.assertTrue(point_in_district(DHARAPURAM_LAT, DHARAPURAM_LON, "tiruppur"))
        self.assertFalse(point_in_district(COIMBATORE_LAT, COIMBATORE_LON, "tiruppur"))
        self.assertFalse(point_in_district(CHENNAI_LAT, CHENNAI_LON, "tiruppur"))

        # API enforces boundary message (including Hyderabad coordinates)
        hyderabad_lat, hyderabad_lon = 17.388412601781347, 78.44816599999999
        for lat, lon in (
            (COIMBATORE_LAT, COIMBATORE_LON),
            (hyderabad_lat, hyderabad_lon),
        ):
            out = self.client.get(f"/api/nearby-stations?lat={lat}&lon={lon}&radius=15000")
            self.assertEqual(out.status_code, 422)
            payload = out.get_json()
            self.assertFalse(payload["success"])
            self.assertTrue(payload["outside_supported_area"])
            self.assertEqual(
                payload["error"],
                "Currently, charging station search is available only in Tiruppur district.",
            )
            self.assertEqual(payload["stations"], [])

        # Invalid coordinates return 400
        bad = self.client.get("/api/nearby-stations?lat=invalid&lon=77.34&radius=15000")
        self.assertEqual(bad.status_code, 400)
        self.assertFalse(bad.get_json()["success"])

        # Verify geolocation helper configuration & 422 handling in static assets / template
        script_js = Path("static/js/script.js").read_text(encoding="utf-8")
        self.assertIn("enableHighAccuracy: true", script_js)
        self.assertIn("maximumAge: 0", script_js)
        self.assertIn("POSITION_UNAVAILABLE", script_js)
        self.assertIn("PERMISSION_DENIED", script_js)
        self.assertIn("TIMEOUT", script_js)

        stations_html = Path("templates/stations.html").read_text(encoding="utf-8")
        self.assertIn("response.status === 422 || data.outside_supported_area", stations_html)
        self.assertIn("Reported coordinates:", stations_html)
        self.assertIn("manual-pin-btn", stations_html)
        self.assertIn("Manual Map Selection (not GPS)", stations_html)
        self.assertNotIn("ipapi", script_js.lower())
        self.assertNotIn("ip-api", script_js.lower())

        # Boundary GeoJSON endpoint works
        geo_resp = self.client.get("/api/districts/tiruppur/boundary")
        self.assertEqual(geo_resp.status_code, 200)
        self.assertTrue(geo_resp.get_json()["success"])

    # 10, 14, 15. Overpass success, dedup, node/way/relation parsing, caching, distance sorting
    def test_04_overpass_success_dedup_and_caching(self):
        sample_elements = [
            {
                "type": "node", "id": 999001, "lat": 11.1100, "lon": 77.3450,
                "tags": {"name": "Duplicate of DB Station", "socket:type2_combo": "yes"},
            },
            {
                "type": "node", "id": 1001, "lat": 11.1250, "lon": 77.3600,
                "tags": {
                    "name": "Farther OSM Node",
                    "operator": "Zeon",
                    "socket:type2_combo": "yes",
                    "socket:type2_combo:output": "50 kW",
                    "capacity": "2",
                    "fee": "yes",
                },
            },
            {
                "type": "way", "id": 2002, "center": {"lat": 11.1120, "lon": 77.3420},
                "tags": {"socket:type2": "2"},  # Unnamed station with Type 2
            },
            {
                "type": "relation", "id": 3003, "center": {"lat": 11.1150, "lon": 77.3430},
                "tags": {"name": "Unknown Socket Hub"},
            },
            {
                "type": "node", "id": 1001, "lat": 11.1250, "lon": 77.3600,  # Exact dup
                "tags": {"name": "Farther OSM Node"},
            },
            {
                "type": "node", "id": 4004, "lat": 999.0, "lon": 77.34,  # Invalid coords
                "tags": {"name": "Bad Coords"},
            },
        ]

        parsed = parse_overpass_elements(sample_elements)
        self.assertEqual(len(parsed), 4)  # Deduplicated & invalid filtered
        unnamed = next(s for s in parsed if s["osm_id"] == "way/2002")
        self.assertEqual(unnamed["name"], "Unnamed Charging Station")

        mock_resp = MagicMock()
        mock_resp.read.return_value = json.dumps({"elements": sample_elements}).encode("utf-8")
        mock_resp.__enter__.return_value = mock_resp

        with patch("urllib.request.urlopen", return_value=mock_resp) as mock_open:
            r1 = self.client.get(f"/api/nearby-stations?lat={TIRUPPUR_LAT}&lon={TIRUPPUR_LON}&radius=15000")
            self.assertEqual(r1.status_code, 200)
            d1 = r1.get_json()
            self.assertTrue(d1["success"])
            self.assertTrue(d1["overpass_ok"])
            self.assertFalse(d1["cached"])
            self.assertEqual(d1["db_count"], 1)
            # 3 OSM stations remain after deduplicating node/999001 against DB station
            self.assertEqual(d1["osm_count"], 3)
            # Verify ascending distance sort
            distances = [s["distance_km"] for s in d1["stations"]]
            self.assertEqual(distances, sorted(distances))
            self.assertEqual(mock_open.call_count, 1)

            # Second identical request hits cache — zero extra HTTP calls
            r2 = self.client.get(f"/api/nearby-stations?lat={TIRUPPUR_LAT}&lon={TIRUPPUR_LON}&radius=15000")
            self.assertTrue(r2.get_json()["cached"])
            self.assertEqual(mock_open.call_count, 1)

    # 11-13. Overpass 502 failure, all servers down, honest failure + DB fallback
    def test_05_overpass_502_and_db_fallback(self):
        http_502 = urllib.error.HTTPError(
            url="https://overpass-api.de/api/interpreter",
            code=502,
            msg="Bad Gateway",
            hdrs=None,
            fp=None,
        )
        with patch("urllib.request.urlopen", side_effect=http_502):
            resp = self.client.get(f"/api/nearby-stations?lat={TIRUPPUR_LAT}&lon={TIRUPPUR_LON}&radius=15000")
            self.assertEqual(resp.status_code, 502)
            data = resp.get_json()
            self.assertFalse(data["success"])
            self.assertFalse(data["overpass_ok"])
            self.assertTrue(data["fallback_used"])
            self.assertEqual(data["db_count"], 1)
            self.assertEqual(data["stations"][0]["source"], "Database")

    # 16. Vehicle compatibility rules
    def test_06_compatibility_logic(self):
        self.assertEqual(check_compatibility("CCS2", "CCS2, Type 2")["status"], "Compatible")
        self.assertEqual(check_compatibility("CCS2", "CHAdeMO")["status"], "Not compatible")
        self.assertEqual(check_compatibility("CCS2", "Not specified")["status"], "Compatibility unknown")
        self.assertEqual(check_compatibility("CCS2", "")["status"], "Compatibility unknown")
        self.assertEqual(check_compatibility(None, "CCS2")["status"], "Compatibility unknown")

    # 17-19. Battery-based recommendations, charging cost & charging time
    def test_07_recommendations_cost_and_time(self):
        metrics = calculate_battery_metrics(40.0, 20.0, 80.0, 6.5)
        self.assertEqual(metrics["remaining_energy_kwh"], 8.0)
        self.assertEqual(metrics["required_energy_kwh"], 24.0)
        self.assertEqual(metrics["estimated_range_km"], 52.0)

        # Cost with unavailable tariff
        c_unavail = estimate_charging_cost(24.0, None, False, None)
        self.assertFalse(c_unavail["available"])
        self.assertEqual(c_unavail["label"], "Charging cost unavailable.")

        # Cost with verified station price
        c_verified = estimate_charging_cost(24.0, 18.0, True, 20.0)
        self.assertEqual(c_verified["amount"], 432.0)
        self.assertFalse(c_verified["is_estimate"])

        # Cost with user estimated price
        c_est = estimate_charging_cost(24.0, None, False, 15.0)
        self.assertEqual(c_est["amount"], 360.0)
        self.assertTrue(c_est["is_estimate"])

        # Time uses LOWER of station (60 kW) vs vehicle (50 kW)
        t_est = estimate_charging_time(25.0, 60.0, 50.0)
        self.assertEqual(t_est["effective_power_kw"], 50.0)
        self.assertEqual(t_est["minutes"], 30)
        self.assertIn("Actual charging time may vary", t_est["note"])

        # Full API recommendation flow with very low battery warning
        csrf = self._register_and_login_user()
        self.client.post("/vehicle", data={
            "csrf_token": csrf,
            "vehicle_name": "Tata Nexon EV",
            "battery_capacity": "40",
            "connector_type": "CCS2",
            "max_charging_power": "50",
            "efficiency_km_per_kwh": "6.0",
        })

        # Mock Overpass returning empty list so only DB station (0.46 km away, CCS2) exists
        mock_empty = MagicMock()
        mock_empty.read.return_value = json.dumps({"elements": []}).encode("utf-8")
        mock_empty.__enter__.return_value = mock_empty

        with patch("urllib.request.urlopen", return_value=mock_empty):
            # Reachable test (25% battery -> 60 km range)
            rec_ok = self.client.post(
                "/api/recommendations",
                json={
                    "lat": TIRUPPUR_LAT,
                    "lon": TIRUPPUR_LON,
                    "radius": 15000,
                    "current_battery": 25,
                    "target_battery": 80,
                    "price_per_kwh": 16,
                },
                headers={"X-CSRF-Token": csrf},
            )
            self.assertEqual(rec_ok.status_code, 200)
            payload = rec_ok.get_json()
            self.assertTrue(payload["success"])
            self.assertEqual(payload["recommended_count"], 1)
            self.assertEqual(payload["recommendations"][0]["compatibility"]["status"], "Compatible")
            self.assertEqual(payload["recommendations"][0]["cost_estimate"]["amount"], 396.0)  # 22 kWh * verified ₹18

            # Unreachable test (0% battery -> 0 km range) -> clear warning, 0 recommended
            rec_zero = self.client.post(
                "/api/recommendations",
                json={
                    "lat": TIRUPPUR_LAT,
                    "lon": TIRUPPUR_LON,
                    "radius": 15000,
                    "current_battery": 0,
                    "target_battery": 80,
                },
                headers={"X-CSRF-Token": csrf},
            )
            zdata = rec_zero.get_json()
            self.assertEqual(zdata["recommended_count"], 0)
            self.assertIsNotNone(zdata["warning"])

    # 20-22. User reports, admin report review, normal user blocked from admin
    def test_08_reports_and_admin_authorization(self):
        # Unauthenticated blocked from /admin
        anon = self.client.get("/admin")
        self.assertEqual(anon.status_code, 302)
        self.assertIn("/login", anon.location)

        # Normal user submits report & is blocked from /admin and /admin/add-station
        user_csrf = self._register_and_login_user()
        blocked_page = self.client.get("/admin")
        self.assertEqual(blocked_page.status_code, 403)
        blocked_post = self.client.post("/admin/add-station", data={"csrf_token": user_csrf, "station_name": "Hack"})
        self.assertEqual(blocked_post.status_code, 403)

        # Confirm seeded station ID dynamically
        with self.app.app_context():
            station_id = db.execute(text("SELECT id FROM stations LIMIT 1")).scalar()

        rep = self.client.post("/reports/submit", data={
            "csrf_token": user_csrf,
            "station_id": str(station_id),
            "report_type": "Charger unavailable",
            "description": "Connector was out of service during my visit today.",
        }, follow_redirects=True)
        self.assertEqual(rep.status_code, 200)
        self.assertIn(b"submitted for admin review", rep.data)

        # Confirm official station availability was NOT auto-changed
        with self.app.app_context():
            avail = db.execute(text("SELECT availability FROM stations WHERE id = :id"), {"id": station_id}).scalar()
            self.assertEqual(avail, "Available")
            report_id = db.execute(text("SELECT id FROM reports ORDER BY id DESC LIMIT 1")).scalar()

        # Logout and login as Admin
        self.client.get("/logout")
        admin_csrf = self._login_admin()

        admin_page = self.client.get("/admin")
        self.assertEqual(admin_page.status_code, 200)
        self.assertIn(b"Tiruppur Central Fast Charger", admin_page.data)
        self.assertIn(b"Charger unavailable", admin_page.data)

        # Resolve report
        upd = self.client.post(f"/admin/reports/{report_id}/status", data={
            "csrf_token": admin_csrf,
            "report_status": "Resolved",
            "admin_notes": "Checked with operator and confirmed restored.",
        }, follow_redirects=True)
        self.assertEqual(upd.status_code, 200)
        with self.app.app_context():
            status = db.execute(text("SELECT report_status FROM reports WHERE id = :id"), {"id": report_id}).scalar()
            self.assertEqual(status, "Resolved")

        # Admin can add, edit, and delete a station
        add_s = self.client.post("/admin/add-station", data={
            "csrf_token": admin_csrf,
            "station_name": "Avinashi Highway EV Hub",
            "location": "NH544, Avinashi",
            "latitude": "11.1920",
            "longitude": "77.2680",
            "charger_type": "CCS2",
            "charging_speed": "120",
            "availability": "Available",
            "district_code": "tiruppur",
            "verified": "1",
        }, follow_redirects=True)
        self.assertEqual(add_s.status_code, 200)
        self.assertIn(b"Avinashi Highway EV Hub", add_s.data)

        # Edit and delete the newly added station
        with self.app.app_context():
            new_sid = db.execute(
                text("SELECT id FROM stations WHERE station_name = 'Avinashi Highway EV Hub'")
            ).scalar()
        edit_s = self.client.post(f"/admin/edit-station/{new_sid}", data={
            "csrf_token": admin_csrf,
            "station_name": "Avinashi Highway EV Hub Updated",
            "location": "NH544, Avinashi",
            "latitude": "11.1920",
            "longitude": "77.2680",
            "charger_type": "CCS2",
            "charging_speed": "120",
            "availability": "Available",
            "district_code": "tiruppur",
            "verified": "1",
        }, follow_redirects=True)
        self.assertEqual(edit_s.status_code, 200)
        self.assertIn(b"Avinashi Highway EV Hub Updated", edit_s.data)

        del_s = self.client.post(f"/admin/delete-station/{new_sid}", data={
            "csrf_token": admin_csrf,
        }, follow_redirects=True)
        self.assertEqual(del_s.status_code, 200)
        self.assertIn(b"Station deleted.", del_s.data)

        # Verify standalone estimate API and key pages render cleanly
        est = self.client.post("/api/estimate-charging", json={
            "battery_capacity": 40,
            "current_battery": 20,
            "target_battery": 80,
            "price_per_kwh": 15,
            "station_power_kw": 60,
            "vehicle_power_kw": 30,
        }, headers={"X-CSRF-Token": admin_csrf})
        self.assertEqual(est.status_code, 200)
        est_data = est.get_json()
        self.assertEqual(est_data["required_energy_kwh"], 24.0)
        self.assertEqual(est_data["cost_estimate"]["amount"], 360.0)
        self.assertEqual(est_data["time_estimate"]["effective_power_kw"], 30.0)

        for route in ("/", "/stations", "/dashboard", "/vehicle", "/recommendations", "/reports"):
            page = self.client.get(route)
            self.assertEqual(page.status_code, 200, f"Route {route} failed")


    def test_09_db_radius_filtering_and_fallback(self):
        # Add a DB station ~45 km away in Coimbatore tagged with district_code='tiruppur'
        with self.app.app_context():
            db.execute(
                text("""
                    INSERT INTO stations
                    (station_name, location, latitude, longitude, charger_type,
                     charging_speed, availability, district_code, verified, verification_status)
                    VALUES
                    ('Far Away Test Station', 'Coimbatore', 11.0168, 76.9558,
                     'CCS2', 60, 'Available', 'tiruppur', 1, 'VERIFIED')
                """)
            )
            db.commit()

        # Normal search with 15 km radius excludes the 45 km station
        mock_empty = MagicMock()
        mock_empty.read.return_value = json.dumps({"elements": []}).encode("utf-8")
        mock_empty.__enter__.return_value = mock_empty
        with patch("urllib.request.urlopen", return_value=mock_empty):
            r_ok = self.client.get(f"/api/nearby-stations?lat={TIRUPPUR_LAT}&lon={TIRUPPUR_LON}&radius=15000")
            d_ok = r_ok.get_json()
            self.assertEqual(r_ok.status_code, 200)
            self.assertEqual(d_ok["db_count"], 1)
            names = [s["name"] for s in d_ok["stations"]]
            self.assertIn("Tiruppur Central Fast Charger", names)
            self.assertNotIn("Far Away Test Station", names)

        # Clear cache before simulating upstream Overpass 502 outage
        clear_overpass_cache()
        # Fallback mode (all Overpass down) returns all district DB stations with within_radius flag
        http_502 = urllib.error.HTTPError(
            url="https://overpass-api.de/api/interpreter",
            code=502, msg="Bad Gateway", hdrs=None, fp=None,
        )
        with patch("urllib.request.urlopen", side_effect=http_502):
            r_fb = self.client.get(f"/api/nearby-stations?lat={TIRUPPUR_LAT}&lon={TIRUPPUR_LON}&radius=15000")
            d_fb = r_fb.get_json()
            self.assertEqual(r_fb.status_code, 502)
            self.assertTrue(d_fb["fallback_used"])
            self.assertEqual(d_fb["db_count"], 2)
            far = next(s for s in d_fb["stations"] if s["name"] == "Far Away Test Station")
            self.assertFalse(far["within_radius"])

    def test_10_admin_charger_type_length_validation(self):
        admin_csrf = self._login_admin()
        too_long = "C" * 60
        resp = self.client.post("/admin/add-station", data={
            "csrf_token": admin_csrf,
            "station_name": "Too Long Charger Station",
            "location": "Tiruppur",
            "charger_type": too_long,
            "charging_speed": "30",
            "availability": "Available",
            "district_code": "tiruppur",
        }, follow_redirects=True)
        self.assertEqual(resp.status_code, 200)
        self.assertIn(b"Charger type must be 50 characters or fewer", resp.data)
        with self.app.app_context():
            exists = db.execute(
                text("SELECT COUNT(*) FROM stations WHERE station_name = 'Too Long Charger Station'")
            ).scalar()
            self.assertEqual(exists, 0)

    def test_11_station_import_dry_run_import_validation_and_dedup(self):
        test_records = [
            {
                "station_name": "Valid Tiruppur Station",
                "operator": "OnePlug EV",
                "location": "Tiruppur Road",
                "latitude": 11.1028125,
                "longitude": 77.3619375,
                "charger_type": "CCS2",
                "charging_speed": 30,
                "availability": "Unknown",
                "price_per_kwh": None,
                "osm_id": None,
                "district_code": "tiruppur",
                "source_name": "OnePlug EV Official",
                "source_url": "https://oneplugev.com",
                "verification_status": "VERIFIED",
            },
            {
                "station_name": "Duplicate OSM Station",
                "operator": "Tata Power",
                "location": "Avinashi Road",
                "latitude": 11.1100,
                "longitude": 77.3450,
                "charger_type": "CCS2",
                "charging_speed": 60,
                "availability": "Unknown",
                "osm_id": "node/999001",  # Matches seeded DB station
                "district_code": "tiruppur",
                "source_name": "OSM",
                "source_url": "https://www.openstreetmap.org/node/999001",
                "verification_status": "VERIFIED",
            },
            {
                "station_name": "Duplicate Nearby Operator",
                "operator": "OnePlug EV",
                "location": "Tiruppur Road",
                "latitude": 11.1028200,  # < 5 m from Valid Tiruppur Station
                "longitude": 77.3619400,
                "charger_type": "CCS2",
                "charging_speed": 30,
                "availability": "Unknown",
                "district_code": "tiruppur",
                "source_name": "PlugShare",
                "source_url": "https://www.plugshare.com",
                "verification_status": "VERIFIED",
            },
            {
                "station_name": "Outside District Station",
                "operator": "Op",
                "location": "Coimbatore",
                "latitude": 11.0168,
                "longitude": 76.9558,
                "charger_type": "CCS2",
                "charging_speed": 60,
                "availability": "Unknown",
                "district_code": "tiruppur",
                "source_name": "Test",
                "source_url": "https://example.com",
                "verification_status": "VERIFIED",
            },
            {
                "station_name": "Invalid Coords Station",
                "operator": "Op",
                "location": "Tiruppur",
                "latitude": 999.0,
                "longitude": 77.34,
                "charger_type": "CCS2",
                "charging_speed": 30,
                "availability": "Unknown",
                "district_code": "tiruppur",
                "source_name": "Test",
                "source_url": "https://example.com",
                "verification_status": "VERIFIED",
            },
            {
                "station_name": "Missing Fields Station",
                "operator": "Op",
                "location": "",
                "latitude": 11.105,
                "longitude": 77.345,
                "charger_type": "CCS2",
                "charging_speed": None,
                "availability": "Unknown",
                "district_code": "tiruppur",
                "source_name": "",
                "source_url": "bad-url",
                "verification_status": "VERIFIED",
            },
            {
                "station_name": "Needs Review Station",
                "operator": "ZEON",
                "location": "Tiruppur",
                "latitude": 11.106,
                "longitude": 77.346,
                "charger_type": "CCS2",
                "charging_speed": 120,
                "availability": "Unknown",
                "district_code": "tiruppur",
                "source_name": "ZEON",
                "source_url": "https://zeoncharging.com",
                "verification_status": "NEEDS_REVIEW",
            },
            {
                "station_name": "Rejected Station",
                "operator": "Op",
                "location": "Coimbatore",
                "latitude": 11.0168,
                "longitude": 76.9558,
                "charger_type": "CCS2",
                "charging_speed": 60,
                "availability": "Unknown",
                "district_code": "tiruppur",
                "source_name": "Audit",
                "source_url": "https://example.com",
                "verification_status": "REJECTED",
            },
        ]

        # Dry run writes ZERO rows
        with self.app.app_context():
            dry_summary = run_station_import(test_records, db.connection(), dry_run=True)
            db.rollback()
            count_after_dry = db.execute(text("SELECT COUNT(*) FROM stations")).scalar()
        self.assertEqual(count_after_dry, 1)
        self.assertEqual(dry_summary["total"], 8)
        self.assertEqual(dry_summary["verified"], 6)
        self.assertEqual(dry_summary["needs_review"], 1)
        self.assertEqual(dry_summary["rejected"], 1)
        self.assertEqual(dry_summary["duplicates"], 2)
        self.assertEqual(dry_summary["invalid"], 3)
        self.assertEqual(dry_summary["eligible"], 1)
        self.assertEqual(dry_summary["inserted"], 0)

        # Real import inserts ONLY the 1 eligible VERIFIED station & preserves existing row
        with self.app.app_context():
            imp_summary = run_station_import(test_records, db.connection(), dry_run=False)
            db.commit()
            count_after_imp = db.execute(text("SELECT COUNT(*) FROM stations")).scalar()
        self.assertEqual(imp_summary["inserted"], 1)
        self.assertEqual(count_after_imp, 2)

        # Verify rollback behavior preserves prior count
        with self.app.app_context():
            run_station_import(
                [{
                    "station_name": "Rollback Test Station",
                    "operator": "Op",
                    "location": "Tiruppur",
                    "latitude": 11.1500,
                    "longitude": 77.3800,
                    "charger_type": "Type 2",
                    "charging_speed": 7,
                    "availability": "Unknown",
                    "district_code": "tiruppur",
                    "source_name": "Test",
                    "source_url": "https://example.com",
                    "verification_status": "VERIFIED",
                }],
                db.connection(),
                dry_run=False,
            )
            db.rollback()
            count_after_rb = db.execute(text("SELECT COUNT(*) FROM stations")).scalar()
        self.assertEqual(count_after_rb, 2)

    def test_12_admin_filters_review_and_public_hides_unverified(self):
        admin_csrf = self._login_admin()

        # Add a NEEDS_REVIEW station inside Tiruppur
        self.client.post("/admin/add-station", data={
            "csrf_token": admin_csrf,
            "station_name": "Unverified Review Hub",
            "location": "Palladam Road, Tiruppur",
            "latitude": "11.0950",
            "longitude": "77.3400",
            "charger_type": "CCS2",
            "charging_speed": "60",
            "availability": "Unknown",
            "district_code": "tiruppur",
            "source_name": "Directory",
            "source_url": "https://example.com",
            "verification_status": "NEEDS_REVIEW",
        })

        # Admin filter shows it under needs_review, NOT under verified
        nr_page = self.client.get("/admin?status=needs_review")
        self.assertEqual(nr_page.status_code, 200)
        self.assertIn(b"Unverified Review Hub", nr_page.data)

        v_page = self.client.get("/admin?status=verified")
        self.assertNotIn(b"Unverified Review Hub", v_page.data)
        self.assertIn(b"Tiruppur Central Fast Charger", v_page.data)

        # Public API MUST hide unverified station
        mock_empty = MagicMock()
        mock_empty.read.return_value = json.dumps({"elements": []}).encode("utf-8")
        mock_empty.__enter__.return_value = mock_empty
        with patch("urllib.request.urlopen", return_value=mock_empty):
            pub = self.client.get(f"/api/nearby-stations?lat={TIRUPPUR_LAT}&lon={TIRUPPUR_LON}&radius=15000")
            names = [s["name"] for s in pub.get_json()["stations"]]
            self.assertIn("Tiruppur Central Fast Charger", names)
            self.assertNotIn("Unverified Review Hub", names)

        # Admin approves the station -> now visible publicly
        with self.app.app_context():
            sid = db.execute(
                text("SELECT id FROM stations WHERE station_name = 'Unverified Review Hub'")
            ).scalar()
        self.client.post(f"/admin/stations/{sid}/review", data={
            "csrf_token": admin_csrf,
            "verification_status": "VERIFIED",
        })
        clear_overpass_cache()
        with patch("urllib.request.urlopen", return_value=mock_empty):
            pub2 = self.client.get(f"/api/nearby-stations?lat={TIRUPPUR_LAT}&lon={TIRUPPUR_LON}&radius=15000")
            names2 = [s["name"] for s in pub2.get_json()["stations"]]
            self.assertIn("Unverified Review Hub", names2)

        # Admin cannot approve a station missing coordinates
        self.client.post("/admin/add-station", data={
            "csrf_token": admin_csrf,
            "station_name": "No Coords Hub",
            "location": "Tiruppur",
            "charger_type": "CCS2",
            "charging_speed": "30",
            "availability": "Unknown",
            "district_code": "tiruppur",
            "verification_status": "NEEDS_REVIEW",
        })
        with self.app.app_context():
            no_coord_id = db.execute(
                text("SELECT id FROM stations WHERE station_name = 'No Coords Hub'")
            ).scalar()
        bad_approve = self.client.post(f"/admin/stations/{no_coord_id}/review", data={
            "csrf_token": admin_csrf,
            "verification_status": "VERIFIED",
        }, follow_redirects=True)
        self.assertIn(b"without valid latitude and longitude", bad_approve.data)
        with self.app.app_context():
            v_flag = db.execute(text("SELECT verified FROM stations WHERE id = :id"), {"id": no_coord_id}).scalar()
            self.assertEqual(v_flag, 0)

        # Check manual lat/lon fields exist on /stations page
        st_html = self.client.get("/stations").data.decode("utf-8")
        self.assertIn('id="manual-lat"', st_html)
        self.assertIn('id="manual-lon"', st_html)
        self.assertIn('id="search-manual-coords"', st_html)


if __name__ == "__main__":
    unittest.main(verbosity=2)
