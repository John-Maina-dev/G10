# G-10 Self Help Group — Production Deployment Guide

This guide covers deploying the **G-10 Self Help Group Management System** (`g10_system`) safely to production using `g10_system.settings_prod`, PostgreSQL (or MySQL), Gunicorn + Nginx + Let's Encrypt TLS on Linux (Ubuntu 22.04/24.04 LTS), or Waitress on Windows Server.

---

## 1. Architecture Overview

| Layer | Component | Notes |
|---|---|---|
| **Web / Reverse Proxy** | Nginx + Let's Encrypt TLS | Terminates HTTPS, enforces TLS 1.2+, proxies to Gunicorn |
| **Application Server** | Gunicorn (Linux) / Waitress (Windows) | Serves `g10_system.wsgi:application` with `DJANGO_SETTINGS_MODULE=g10_system.settings_prod` |
| **Static Files** | WhiteNoise (`CompressedManifestStaticFilesStorage`) | Serves compressed, content-hashed CSS/JS/SVG from `staticfiles/` |
| **Database** | PostgreSQL 15+ (recommended) or MySQL 8+ | Configured cleanly via `.env` (`DB_ENGINE=postgresql`) |
| **Shared Cache** | File-based (`cache/`) or Redis | Shares brute-force login lockout counters across workers |
| **PII Encryption** | Fernet (AES-128-CBC + HMAC-SHA256) | Encrypts confidential Next of Kin IDs/notes via `G10_DATA_ENCRYPTION_KEY` |
| **Healthcheck** | `GET /health/` | Unauthenticated JSON DB liveness probe (`200 OK` / `503`) |

---

## 2. Server Preparation (Ubuntu 22.04 / 24.04 LTS)

```bash
sudo apt update && sudo apt upgrade -y
sudo apt install -y python3 python3-venv python3-pip postgresql postgresql-contrib nginx certbot python3-certbot-nginx git
```

Create a dedicated non-root service user and application directory:

```bash
sudo adduser --system --group --home /srv/g10 g10
sudo mkdir -p /srv/g10/app /srv/g10/backups /srv/g10/logs
sudo chown -R g10:g10 /srv/g10
```

---

## 3. PostgreSQL Database Setup

```bash
sudo -u postgres psql
```

```sql
CREATE DATABASE g10_db;
CREATE USER g10_user WITH PASSWORD 'REPLACE_WITH_STRONG_DB_PASSWORD';
ALTER ROLE g10_user SET client_encoding TO 'utf8';
ALTER ROLE g10_user SET default_transaction_isolation TO 'read committed';
ALTER ROLE g10_user SET timezone TO 'Africa/Nairobi';
GRANT ALL PRIVILEGES ON DATABASE g10_db TO g10_user;
\c g10_db
GRANT ALL ON SCHEMA public TO g10_user;
\q
```

---

## 4. Application Installation & Dependencies

```bash
sudo -u g10 -H bash
cd /srv/g10/app
# Clone or copy the repository into /srv/g10/app
python3 -m venv venv
source venv/bin/activate
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
python -m pip install "gunicorn>=23.0" "psycopg[binary]>=3.2"
```

*(If running on Windows Server instead of Linux, install `waitress>=3.0` instead of `gunicorn`.)*

---

## 5. Production Environment File (`.env`)

Copy `.env.example` to `.env` and lock down file permissions (`chmod 600 .env`):

```bash
cp .env.example .env
chmod 600 .env
```

Generate two **independent** cryptographic keys:

```bash
# 1. Django SECRET_KEY
python -c "from django.core.management.utils import get_random_secret_key; print(get_random_secret_key())"

# 2. Dedicated Fernet key for confidential Next-of-Kin encryption at rest
python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
```

> **CRITICAL:** Store a printed/offline copy of `G10_DATA_ENCRYPTION_KEY` in the group's secure custody (sealed envelope with Chairperson & Secretary). Without this key, encrypted Next of Kin ID numbers and notes in database backups cannot be decrypted.

Configure `/srv/g10/app/.env`:

```env
DJANGO_SETTINGS_MODULE=g10_system.settings_prod
DEBUG=False
SECRET_KEY=<generated-secret-key>
G10_DATA_ENCRYPTION_KEY=<generated-fernet-key>
G10_REQUIRE_DEDICATED_ENCRYPTION_KEY=True

ALLOWED_HOSTS=g10.example.or.ke,www.g10.example.or.ke
CSRF_TRUSTED_ORIGINS=https://g10.example.or.ke,https://www.g10.example.or.ke

DB_ENGINE=postgresql
DB_NAME=g10_db
DB_USER=g10_user
DB_PASSWORD=REPLACE_WITH_STRONG_DB_PASSWORD
DB_HOST=127.0.0.1
DB_PORT=5432
DB_CONN_MAX_AGE=60

TIME_ZONE=Africa/Nairobi
CURRENCY_CODE=KES
CURRENCY_SYMBOL=Ksh

# Session & Brute-Force Protection
SESSION_COOKIE_AGE=1800
G10_SESSION_IDLE_TIMEOUT_SECONDS=1800
G10_LOGIN_MAX_ATTEMPTS=5
G10_LOGIN_LOCKOUT_SECONDS=900

# Shared Cache (file or redis)
G10_CACHE_BACKEND=file
G10_LOG_DIR=/srv/g10/logs

# Production SMTP Email
DEFAULT_FROM_EMAIL=noreply@g10.example.or.ke
EMAIL_HOST=smtp.example.com
EMAIL_PORT=587
EMAIL_USE_TLS=True
EMAIL_HOST_USER=smtp-user@g10.example.or.ke
EMAIL_HOST_PASSWORD=smtp-app-password
DJANGO_ADMINS=System Admin:admin@g10.example.or.ke

# SMS Integration (Africa's Talking)
G10_SMS_ENABLED=True
G10_SMS_BACKEND=africastalking
AFRICASTALKING_USERNAME=your-at-username
AFRICASTALKING_API_KEY=your-at-api-key
AFRICASTALKING_SENDER_ID=G10KITALE
```

---

## 6. Database Bootstrap, Static Files & 10-Member Onboarding

Run all commands with `DJANGO_SETTINGS_MODULE=g10_system.settings_prod`:

```bash
export DJANGO_SETTINGS_MODULE=g10_system.settings_prod

# 1. Verify production security settings
python manage.py check --deploy

# 2. Apply migrations & seed constitutional rules, roles, and Chart of Accounts
python manage.py migrate --noinput
python manage.py setup_roles
python manage.py seed_constitution
python manage.py seed_chart_of_accounts

# 3. Collect hashed & compressed static assets for WhiteNoise
python manage.py collectstatic --noinput

# 4. Create System Admin account
python manage.py createsuperuser

# 5. Validate your prepared 10-member spreadsheet (no database changes)
python manage.py import_g10_members data/my_10_members.csv --dry-run

# 6. Import all 10 members (exports one-time onboarding passwords securely)
python manage.py import_g10_members data/my_10_members.csv --credentials-out /tmp/g10_onboarding_credentials.csv
```

> Distribute temporary passwords securely to each member, instruct them to change passwords immediately, and securely shred/delete `/tmp/g10_onboarding_credentials.csv`.

---

## 7. Gunicorn + systemd Service

Create `/etc/systemd/system/g10.service`:

```ini
[Unit]
Description=G-10 Self Help Group Management System (Gunicorn)
After=network.target postgresql.service

[Service]
User=g10
Group=g10
WorkingDirectory=/srv/g10/app
Environment="DJANGO_SETTINGS_MODULE=g10_system.settings_prod"
ExecStart=/srv/g10/app/venv/bin/gunicorn \
    --workers 3 \
    --bind 127.0.0.1:8000 \
    --timeout 60 \
    --access-logfile /srv/g10/logs/gunicorn_access.log \
    --error-logfile /srv/g10/logs/gunicorn_error.log \
    g10_system.wsgi:application
Restart=always
RestartSec=5
UMask=0027

[Install]
WantedBy=multi-user.target
```

Enable and start the service:

```bash
sudo systemctl daemon-reload
sudo systemctl enable --now g10
sudo systemctl status g10
curl -fsS http://127.0.0.1:8000/health/
```

Expected response:

```json
{"status": "ok", "database": "ok", "group": "G-10 Self Help Group"}
```

### Windows Server Alternative (Waitress)

```powershell
$env:DJANGO_SETTINGS_MODULE = "g10_system.settings_prod"
.\venv\Scripts\python.exe -m waitress --host=127.0.0.1 --port=8000 --threads=4 g10_system.wsgi:application
```

---

## 8. Nginx Reverse Proxy & HTTPS (Let's Encrypt)

Create `/etc/nginx/sites-available/g10`:

```nginx
server {
    listen 80;
    server_name g10.example.or.ke www.g10.example.or.ke;

    client_max_body_size 12M;

    location = /health/ {
        proxy_pass http://127.0.0.1:8000;
        proxy_set_header Host $host;
        access_log off;
    }

    location /media/ {
        alias /srv/g10/app/media/;
        add_header X-Content-Type-Options nosniff;
        add_header Content-Disposition attachment;
    }

    location / {
        proxy_pass http://127.0.0.1:8000;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_read_timeout 90s;
    }
}
```

Enable the site and provision free HTTPS certificates via Certbot:

```bash
sudo ln -s /etc/nginx/sites-available/g10 /etc/nginx/sites-enabled/g10
sudo nginx -t
sudo systemctl reload nginx
sudo certbot --nginx -d g10.example.or.ke -d www.g10.example.or.ke
```

---

## 9. Scheduled Jobs (Cron / Windows Task Scheduler)

Edit `g10`'s crontab (`sudo -u g10 crontab -e`):

```cron
DJANGO_SETTINGS_MODULE=g10_system.settings_prod
PYTHON=/srv/g10/app/venv/bin/python
APP=/srv/g10/app

# Daily verified encrypted-PII-safe backup at 02:00 EAT (retains 30 daily archives)
0 2 * * * $PYTHON $APP/manage.py backup_g10 --output-dir /srv/g10/backups --include-media --include-json-fixture --verify --keep 30 >> /srv/g10/logs/cron_backup.log 2>&1

# Daily constitutional reminders at 08:00 EAT (monthly shares, loans, meetings, AGM 30-day deadline)
0 8 * * * $PYTHON $APP/manage.py send_g10_reminders >> /srv/g10/logs/cron_reminders.log 2>&1

# Month-end default & penalty engines on the 1st of every month at 06:00 EAT
0 6 1 * * $PYTHON $APP/manage.py assess_contribution_defaults && $PYTHON $APP/manage.py assess_loan_penalties && $PYTHON $APP/manage.py flag_agm_loan_arrears >> /srv/g10/logs/cron_penalties.log 2>&1
```

---

## 10. Backup Verification, Disaster Recovery & Audit Checks

### Create & Verify an On-Demand Backup
```bash
python manage.py backup_g10 --output-dir /srv/g10/backups --include-media --include-json-fixture --verify --keep 30
```
Each `.zip` archive contains:
- `database/` (`database.pgdump`, `database.sql`, or `database.sqlite3`)
- `media/` (uploaded receipts, collateral, lawyer's oaths, audit reports, signed minutes)
- `fixture.json` (portable Django JSON export)
- `manifest.json` (per-file SHA-256 digests + live `AuditLog` hash-chain head snapshot)

### Restore PostgreSQL From Backup
```bash
unzip g10_backup_YYYYMMDD_HHMMSS.zip -d /tmp/g10_restore
pg_restore --clean --no-owner -h 127.0.0.1 -U g10_user -d g10_db /tmp/g10_restore/database/database.pgdump
cp -a /tmp/g10_restore/media/* /srv/g10/app/media/
```

### Verify Immutable Audit Log Integrity
Visit `/constitution/audit-log/` (as Auditor, Chairperson, Secretary, or System Admin) or run:

```bash
python manage.py shell -c "from core.audit import verify_audit_log_chain; print(verify_audit_log_chain())"
```
Confirm `is_valid: True` and `broken_ids: []`.


---

## 11. Safaricom Daraja M-Pesa STK Push & C2B on cPanel (Passenger + MySQL)

This integration requires **zero Celery, Redis, Node, or WebSockets**. It uses Python's standard library (`urllib`), Django's file/database cache for OAuth bearer tokens, HTMX polling on the browser, and a single lightweight cPanel cron job.

### 11.1 HTTPS Requirement & Secret Callback URLs
Safaricom Daraja strictly requires valid **HTTPS (TLS)** with a publicly trusted SSL certificate (AutoSSL / Let's Encrypt on cPanel) and **does not follow HTTP 301/302 redirects** on webhooks.

Set **Callback Base URL** in **System Settings → M-Pesa (Daraja)** (`/settings/?tab=mpesa`) to your exact canonical HTTPS origin (e.g. `https://g10.example.or.ke`, without trailing slash). The system auto-generates a strong encrypted `<SECRET_TOKEN>` and builds three protected callback endpoints:
- **STK Push Callback**: `https://g10.example.or.ke/mpesa/callback/<SECRET_TOKEN>/`
- **C2B Validation URL**: `https://g10.example.or.ke/mpesa/c2b/validate/<SECRET_TOKEN>/`
- **C2B Confirmation URL**: `https://g10.example.or.ke/mpesa/c2b/confirm/<SECRET_TOKEN>/`

Optionally populate **Allowed Safaricom IPs** in `/settings/?tab=mpesa` (official Safaricom Daraja callback IP list is documented in `.env.example`).

### 11.2 Registering on the Safaricom Daraja Portal
1. Create an account and app on [developer.safaricom.co.ke](https://developer.safaricom.co.ke/) enabling **Lipa na M-Pesa Sandbox** (or **Go Live** for production) and **M-Pesa Express / C2B**.
2. Copy **Consumer Key**, **Consumer Secret**, **Business Shortcode** (`174379` in sandbox; your Paybill/Till in production), and **Lipa na M-Pesa Online Passkey** into **System Settings → M-Pesa (Daraja)** (`/settings/?tab=mpesa`) and click **Save M-Pesa Settings**.
3. Click **Test Daraja Connection** to confirm OAuth bearer token retrieval & caching.
4. For Direct Paybill (C2B) payments made outside the portal, click **Register C2B URLs with Safaricom** right on the M-Pesa Settings tab (registers both Validation & Confirmation URLs with your secret token).
5. In **Production**, switch Environment to `Production`, complete Safaricom Go-Live verification, and verify that the orange **SANDBOX TEST MODE** banner disappears.

### 11.3 cPanel Cron Jobs (No Celery Required)
In **cPanel → Cron Jobs**, add the M-Pesa STK Query fallback job every 5 minutes (replaces missing callbacks and times out stale prompts):

```cron
# Poll Daraja STK Push Query API for pending payments & time out stale prompts (every 5 minutes)
*/5 * * * * /home/<cpanel_user>/virtualenv/g10/3.12/bin/python /home/<cpanel_user>/g10/manage.py check_pending_mpesa >> /home/<cpanel_user>/logs/cron_mpesa.log 2>&1

# Existing daily backup, reminders & monthly penalty jobs on cPanel
0 2 * * * /home/<cpanel_user>/virtualenv/g10/3.12/bin/python /home/<cpanel_user>/g10/manage.py backup_g10 --output-dir /home/<cpanel_user>/backups --include-media --include-json-fixture --verify --keep 30 >> /home/<cpanel_user>/logs/cron_backup.log 2>&1
0 8 * * * /home/<cpanel_user>/virtualenv/g10/3.12/bin/python /home/<cpanel_user>/g10/manage.py send_g10_reminders >> /home/<cpanel_user>/logs/cron_reminders.log 2>&1
0 6 1 * * /home/<cpanel_user>/virtualenv/g10/3.12/bin/python /home/<cpanel_user>/g10/manage.py assess_contribution_defaults && /home/<cpanel_user>/virtualenv/g10/3.12/bin/python /home/<cpanel_user>/g10/manage.py assess_loan_penalties && /home/<cpanel_user>/virtualenv/g10/3.12/bin/python /home/<cpanel_user>/g10/manage.py flag_agm_loan_arrears >> /home/<cpanel_user>/logs/cron_penalties.log 2>&1
```
