# Final Manual Testing Checklist — Smart EV Charging Assistant

Follow each test step manually in your browser against your local XAMPP MySQL server (`python app.py`, open `http://127.0.0.1:5000`) **before** deploying to Render.

Status legend:
- `PASS` – Tested and working
- `FAIL` – Tested and not working
- `NOT TESTED` – Requires manual testing or unavailable environment
- `BLOCKED` – Cannot test because a dependency is unavailable

> **Important:** Every manual item below starts as `NOT TESTED`. Update the **Actual Result** and **Status** columns only after performing the test yourself.

---

## Pre-Test Setup Notes

1. Start **MySQL** in XAMPP Control Panel.
2. Start the Flask app:
   ```powershell
   .\venv\Scripts\python.exe app.py
   ```
3. To test **Admin** workflows, promote your test account in MySQL first (do this manually via phpMyAdmin or MySQL CLI):
   ```sql
   USE ev_charging_db;
   UPDATE users SET is_admin = 1 WHERE email = 'your-admin-email@example.com';
   ```
4. **Known pre-existing record to review in `/admin`**:
   - Existing station `#1` (`Test EV Station`) has `location = 'Coimbatore'` (`11.0168, 76.9558`) with `district_code = 'tiruppur'` and a leading tab character in its name. Edit or delete it via `/admin` if you only want Tiruppur stations stored.
   - Existing vehicle `#1` (`Tata nexon`) has `is_active = 0` from before the migration; the UI now labels it `Active (Default)`, and clicking **Set Active** sets `is_active = 1`.

---

## A. Authentication & Session Management

| # | Feature | Test Steps | Expected Result | Actual Result | Status |
|---|---|---|---|---|---|
| A1 | Home page links | Open `/`; click **Find Nearby Stations**, **Login**, **Register** | All links navigate cleanly with no broken `#` links | | NOT TESTED |
| A2 | New user registration | Register a new email with matching password (≥ 6 chars) | Redirects to `/login` with success message | | NOT TESTED |
| A3 | Duplicate email check | Try registering the same email again | Rejected with warning message (`409`) | | NOT TESTED |
| A4 | Registration validation | Submit short password or mismatched confirm password | Rejected with clear validation error message | | NOT TESTED |
| A5 | Invalid login | Login with wrong password | Rejected with *"Invalid email or password."* | | NOT TESTED |
| A6 | Valid login | Login with registered credentials | Redirects to `/dashboard` (or `/admin` for admin) showing greeting | | NOT TESTED |
| A7 | Protected route redirect | Log out and visit `/dashboard`, `/vehicle`, `/recommendations`, `/reports` | Redirected to `/login` | | NOT TESTED |
| A8 | Logout | Click **Logout** in navbar | Session cleared, redirected to `/login` with logout message | | NOT TESTED |

---

## B. Vehicle Management

| # | Feature | Test Steps | Expected Result | Actual Result | Status |
|---|---|---|---|---|---|
| B1 | Add vehicle | Open `/vehicle`; add EV with name, battery kWh, connector, optional max power & efficiency | Saved and displayed in **Saved Vehicles** list | | NOT TESTED |
| B2 | "Other" connector type | Select **Other** in Connector Type dropdown | Custom text input appears and saves entered value | | NOT TESTED |
| B3 | Edit vehicle | Click **Edit** on a saved vehicle, change details, submit | Updated values appear on card | | NOT TESTED |
| B4 | Set active vehicle | Add a second vehicle; click **Set Active** | Badge switches to **Active Vehicle**; Dashboard & Stations reflect it | | NOT TESTED |
| B5 | Delete vehicle | Click **Delete** and confirm dialog | Vehicle removed; if active was deleted, another becomes active | | NOT TESTED |
| B6 | Input validation | Try entering negative/zero battery capacity or invalid power | Clear error message displayed; record not saved | | NOT TESTED |

---

## C. EV Charging Station Finder & Geolocation

| # | Feature | Test Steps | Expected Result | Actual Result | Status |
|---|---|---|---|---|---|
| C1 | District boundary overlay | Open `/stations` | Dashed teal Tiruppur district polygon renders on Leaflet map | | NOT TESTED |
| C2 | GPS permission allowed (inside Tiruppur) | Click **Detect My Location & Search** from phone/device inside Tiruppur | Exact lat/lon/accuracy/time displayed; stations loaded & sorted by distance | | NOT TESTED |
| C3 | GPS permission denied | Deny browser location prompt and click detect button | Clear permission denied message; button re-enabled (no stuck spinner) | | NOT TESTED |
| C4 | Laptop inaccurate/home location (e.g. Hyderabad) | Click **Detect My Location & Search** when network reports outside Tiruppur | Displays HTTP `422` warning: *"Currently, charging station search is available only in Tiruppur district."* + exact reported coords + no search circle over Hyderabad | | NOT TESTED |
| C5 | Manual map pin fallback (inside Tiruppur) | Click **Pick Location on Map**, then click inside Tiruppur polygon | Pin labeled *"Manual Map Selection (not GPS)"* drops; searches exact clicked coords | | NOT TESTED |
| C6 | Manual map pin fallback (outside Tiruppur) | Click **Pick Location on Map**, then click outside Tiruppur (e.g., Coimbatore) | Shows Tiruppur-only `422` warning message and clears results | | NOT TESTED |
| C7 | Search radius selector | Change radius between 5, 10, 15, 25, 50 km | Re-queries around current pin and updates stations & map circle | | NOT TESTED |
| C8 | Nearest 5 + Show All toggle | With > 5 results, check initial count then click **Show All Stations** | Initially shows 5 nearest; toggle reveals all and switches back | | NOT TESTED |
| C9 | Map markers & popups | Click station marker on Leaflet map | Popup shows name, source, socket, power, status, compatibility, distance, Directions link | | NOT TESTED |
| C10 | Directions link | Click **Directions** on a station card | Opens OpenStreetMap route from detected/selected coords to station | | NOT TESTED |
| C11 | Overpass unavailable fallback | Disconnect internet briefly or test when Overpass returns 502 | Displays clear warning (never fakes success) and falls back to DB stations with out-of-radius badge if applicable | | NOT TESTED |
| C12 | Station data disclaimer | Inspect bottom of `/stations` | Shows note that OSM may not include every station and unverified availability is *Unknown* | | NOT TESTED |

---

## D. Vehicle Compatibility

| # | Feature | Test Steps | Expected Result | Actual Result | Status |
|---|---|---|---|---|---|
| D1 | Compatible badge | Set active vehicle connector to match a station (e.g. `CCS2`) | Green **Compatible** badge shown | | NOT TESTED |
| D2 | Incompatible badge | Set active vehicle connector to a different type (e.g. `CHAdeMO`) vs `CCS2` station | Red **Not compatible** badge shown | | NOT TESTED |
| D3 | Unknown compatibility | Check a station with `Not specified` socket info | Amber **Compatibility unknown** badge shown (never falsely *Compatible*) | | NOT TESTED |

---

## E. Smart Recommendations, Cost & Time

| # | Feature | Test Steps | Expected Result | Actual Result | Status |
|---|---|---|---|---|---|
| E1 | Remaining & required energy | Open `/recommendations`; enter 25% current, 80% target, 40 kWh EV | Shows 10 kWh remaining, 22 kWh needed, estimated range, safe range (85%) | | NOT TESTED |
| E2 | Recommended station reasons | Run with reachable location & sufficient battery | Compatible reachable stations appear under **Recommended Stations** with bulleted **Why** reasons | | NOT TESTED |
| E3 | Unreachable / low battery warning | Enter `0%` or `1%` current battery | Clear warning displayed; unreachable stations placed under **Other Nearby Stations (Not Recommended)** | | NOT TESTED |
| E4 | Verified vs estimated vs unavailable cost | Check with blank price vs entered price (e.g., `18`) vs verified DB station price | Blank + unverified shows *"Charging cost unavailable."*; entered price labeled as *Estimated*; DB verified labeled *Verified* | | NOT TESTED |
| E5 | Charging time formula | Test standalone calculator: 40 kWh, 20%→80% (24 kWh), station 60 kW, vehicle 30 kW | Uses `30 kW` (lower value) → ~`48 min` with charging-curve disclaimer | | NOT TESTED |

---

## F. User Reports

| # | Feature | Test Steps | Expected Result | Actual Result | Status |
|---|---|---|---|---|---|
| F1 | Prefilled report from station card | Click **Report Issue** on a station card in `/stations` | `/reports` opens with station ID / OSM ID / name prefilled | | NOT TESTED |
| F2 | Submit report | Choose report type, enter description (≥ 10 chars), submit | Saved with status **Pending**; appears in **My Submitted Reports** | | NOT TESTED |
| F3 | No auto-modification | Check station availability in `/stations` or `/admin` after reporting | Official station status is **unchanged** until admin reviews | | NOT TESTED |
| F4 | Validation | Submit description < 10 chars or empty station info | Clear error message displayed; report not saved | | NOT TESTED |

---

## G. Admin Dashboard & Authorization

| # | Feature | Test Steps | Expected Result | Actual Result | Status |
|---|---|---|---|---|---|
| G1 | Normal user blocked | Log in as non-admin user and open `/admin` | Returns **403 Access Denied** page | | NOT TESTED |
| G2 | Admin stats | Log in as admin and open `/admin` | Shows accurate totals for Users, Vehicles, Manual DB Stations, Pending Reports | | NOT TESTED |
| G3 | Add station | Fill Add New Charging Station form (with verified price & district) and submit | Station appears in grid and `/stations` | | NOT TESTED |
| G4 | Edit station | Click **Edit** on a station, update price/speed/availability, save | Updated values persist after page reload | | NOT TESTED |
| G5 | Delete station | Click **Delete** on a test station and confirm | Station removed from DB and grid | | NOT TESTED |
| G6 | Review report | Change report status to **Under Review** / **Resolved** / **Rejected** + admin notes | Saved; user sees updated status and admin notes in `/reports` | | NOT TESTED |
| G7 | Configured districts table | Inspect bottom of `/admin` | Shows `tiruppur` Enabled; `coimbatore`, `erode`, `chennai` Planned / Disabled | | NOT TESTED |

---

## H. UI/UX, Console & Mobile Responsiveness

| # | Feature | Test Steps | Expected Result | Actual Result | Status |
|---|---|---|---|---|---|
| H1 | Browser console errors | Open DevTools Console on `/`, `/dashboard`, `/vehicle`, `/stations`, `/recommendations`, `/reports`, `/admin` | Zero uncaught JS errors | | NOT TESTED |
| H2 | Mobile layout | Toggle DevTools Device Toolbar (375px width) across pages | Navbar wraps cleanly; forms, tables, cards, and map remain usable with no horizontal overflow | | NOT TESTED |
| H3 | Error pages | Visit `/nonexistent-page-xyz` | Clean styled `404` page with links back to Home / Nearby Stations | | NOT TESTED |
| H4 | Overpass caching | Search same coordinates twice within 5 minutes | Second response shows `(cached)` tag in status banner | | NOT TESTED |

---

## I. Pre-Deployment Checklist (Do Before Pushing to Render)

- [ ] Clean up / update existing station `#1` (`Test EV Station`) in `/admin` if needed.
- [ ] Create a hosted MySQL-compatible database (Aiven / TiDB Cloud / Railway) and copy `mysql+pymysql://...` connection URI.
- [ ] Set `FLASK_ENV=production`, `FLASK_DEBUG=false`, `SESSION_COOKIE_SECURE=true`, `DB_AUTO_CREATE=false`, persistent `SECRET_KEY`, and `DATABASE_URL` in Render Environment Variables.
- [ ] Optionally set `ADMIN_EMAIL`, `ADMIN_PASSWORD`, `ADMIN_USERNAME` in Render to bootstrap the first admin account safely.
- [ ] Verify HTTPS URL on Render works with browser geolocation on a real mobile phone with GPS.

