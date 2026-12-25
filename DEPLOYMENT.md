# Deployment Guide — Smart EV Charging Assistant (Render + Hosted MySQL)

This guide covers both **local development (XAMPP MySQL)** and **production deployment (Render + hosted MySQL-compatible database)**.

---

## 1. Local Development (XAMPP MySQL)

1. Start **MySQL** in XAMPP Control Panel.
2. Activate your existing virtual environment:
   ```powershell
   .\venv\Scripts\Activate.ps1
   ```
3. (Optional) Copy `.env.example` to `.env` and set `SECRET_KEY` and `ADMIN_EMAIL` / `ADMIN_PASSWORD` to bootstrap an admin user:
   ```powershell
   Copy-Item .env.example .env
   ```
4. Run the app:
   ```powershell
   python app.py
   ```
5. Open `http://127.0.0.1:5000`.

### Promoting an Existing User to Admin (Optional)
If you already registered an account locally and want to grant admin access:
```sql
USE ev_charging_db;
UPDATE users SET is_admin = 1 WHERE email = 'your-email@example.com';
```

---

## 2. Hosted MySQL Database (Required for Render)

Local XAMPP MySQL (`localhost:3306`) is **not** reachable from Render. Create a free or managed MySQL-compatible database on a provider such as:
- **Aiven for MySQL**
- **TiDB Cloud Serverless (MySQL-compatible)**
- **Railway MySQL**

Copy the connection URI and format it for SQLAlchemy + PyMySQL:
```text
mysql+pymysql://USER:PASSWORD@HOST:PORT/DATABASE?charset=utf8mb4
```
(The app also automatically converts `mysql://` URLs to `mysql+pymysql://`.)

---

## 3. Deploy on Render

1. Push your repository to GitHub (`.env` and `venv/` are ignored by `.gitignore`).
2. In **Render Dashboard** → **New** → **Web Service** → connect your GitHub repository.
3. Configure service settings:
   - **Runtime:** Python 3
   - **Build Command:** `pip install -r requirements.txt`
   - **Start Command:** `gunicorn app:app --bind 0.0.0.0:$PORT --workers 2 --timeout 60`
4. Add **Environment Variables** in Render:

| Variable | Value |
| --- | --- |
| `FLASK_ENV` | `production` |
| `FLASK_DEBUG` | `false` |
| `SECRET_KEY` | Output of `python -c "import secrets; print(secrets.token_hex(32))"` |
| `SESSION_COOKIE_SECURE` | `true` |
| `DATABASE_URL` | Your hosted MySQL `mysql+pymysql://...` connection URL |
| `DB_AUTO_CREATE` | `false` |
| `ADMIN_EMAIL` | *(optional)* Initial admin email |
| `ADMIN_PASSWORD` | *(optional)* Strong initial admin password |
| `ADMIN_USERNAME` | *(optional)* Admin display name |

5. Deploy! On startup, `create_tables()` non-destructively creates any missing tables (`users`, `vehicles`, `stations`, `reports`, `districts`), safely adds new columns, and seeds the `tiruppur` district registry row.

---

## 4. Expanding to More Districts Later

District configuration is centralized in [`config.py`](config.py) (`Config.DISTRICTS`) and synced with the `districts` table:
1. Save the district's official GeoJSON boundary polygon to `data/districts/<district>.geojson` (e.g., `coimbatore.geojson`).
2. Set `"enabled": True` in `config.py` (or update `districts.enabled = 1` in MySQL).
3. No route or template rewrites required!

---

## 5. Production Notes

- Flask debug mode is automatically disabled when `FLASK_ENV=production` or `RENDER=true`.
- Keep `SECRET_KEY` persistent so user sessions and CSRF tokens stay valid across restarts.
- In-memory Overpass caching works per Gunicorn worker and reduces duplicate upstream API requests automatically.
- Browser GPS (`navigator.geolocation`) requires **HTTPS** in production — Render provides HTTPS automatically.

