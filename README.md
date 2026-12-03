<<<<<<< HEAD
# G-10 Self Help Group Management System

A Django web application for managing the **G-10 Self Help Group** (Kitale, Kenya — formed **28 April 2019**), implementing the group's constitution across membership, shares, loans, welfare, investments, meetings, I&M Bank signatory controls, dividends, fines, governance, and reporting.

See [PLAN.md](PLAN.md) for architecture & roadmap, [docs/USER_GUIDE.md](docs/USER_GUIDE.md) for the role-based officer & member manual, and [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md) for production deployment (PostgreSQL, WhiteNoise, Gunicorn/Waitress, Nginx, HTTPS, and automated backups).

---

## Tech Stack & Standards

- **Backend:** Django 6.1 (`g10_system`) on Python 3.14 with dedicated production settings (`g10_system.settings_prod`) & WhiteNoise static serving
- **Frontend:** Responsive Bootstrap 5.3 + Bootstrap Icons, official G-10 SVG crest/favicon, and flash-free Light/Dark theme switcher (`Alt+T`)
- **Database:** SQLite for development; `.env`-configurable for **PostgreSQL** or **MySQL**
- **Security:** SHA-256 hash-chained immutable Audit Log, Fernet encryption at rest for Next of Kin, role-based National ID masking, 30-min idle timeout, login brute-force lockout, and magic-byte upload validation
- **Timezone:** `Africa/Nairobi`
- **Currency:** `KES` (`Ksh`), using `DecimalField` for all monetary values

## Registered Django Apps (Phase 0 Scaffolding)

`core`, `accounts`, `members`, `contributions`, `loans`, `welfare`, `investments`, `meetings`, `finance`, `governance`, `reports`

---

## Local Setup (Windows PowerShell)

### 1. Create & Activate the Virtual Environment

```powershell
python -m venv venv
.\venv\Scripts\Activate.ps1
```

*(On macOS/Linux: `python3 -m venv venv && source venv/bin/activate`)*

### 2. Install Dependencies

```powershell
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
```

### 3. Configure Environment Variables (`.env`)

Copy `.env.example` to `.env` and set a strong `SECRET_KEY`:

```powershell
Copy-Item .env.example .env
```

Generate a random Django `SECRET_KEY`:

```powershell
python -c "from django.core.management.utils import get_random_secret_key; print(get_random_secret_key())"
```

Paste the generated key into `SECRET_KEY=...` inside `.env`.

### 4. Run Database Migrations, Seed Constitution Rules & Roles

```powershell
python manage.py migrate
python manage.py setup_roles
python manage.py seed_constitution
python manage.py seed_chart_of_accounts
```
*(Note: `migrate` also auto-seeds all 50 default G-10 constitutional settings and the 23-account Chart of Accounts via `post_migrate` signals.)*

### 5. Create a Superuser Account & Import the 10 G-10 Members

The system uses a custom `User` model (`accounts.User`) supporting login via **email or Kenyan phone number** (`07...` / `+254...`). Create a System Admin superuser:

```powershell
python manage.py createsuperuser
```

To bulk-onboard all **10 G-10 members** (login accounts, roles, encrypted Next of Kin, optional opening balances, 4 I&M Bank signatories, and 2-year office bearer terms) from a CSV or Excel `.xlsx` file (see sample [data/g10_members_template.csv](data/g10_members_template.csv)):

```powershell
# 1. Validate first without modifying the database
python manage.py import_g10_members data/g10_members_template.csv --dry-run

# 2. Commit import and export temporary initial credentials securely
python manage.py import_g10_members data/g10_members_template.csv --credentials-out data/onboarding_credentials.csv
```

### 6. Run Tests

```powershell
python manage.py test core accounts members contributions loans welfare investments meetings finance governance reports -v 2
```

### 7. Verified Backups, Month-End Penalties & Automated Reminders

Create a SHA-256-verified backup archive (hot SQLite / `pg_dump` / `mysqldump` + optional media + JSON fixture + retention pruning, recorded in the immutable Audit Log):

```powershell
python manage.py backup_g10 --include-media --include-json-fixture --verify --keep 14
```

Run after month end (or via scheduled task / officer dashboards) to assess monthly share default penalties (Ksh 2,000), 3-month missed flags, 5% compounded monthly late loan penalties, >6-month AGM share deduction flags, and constitutional reminders:

```powershell
python manage.py assess_contribution_defaults
python manage.py assess_loan_penalties
python manage.py flag_agm_loan_arrears
python manage.py send_g10_reminders
```

### 8. Run the Development Server

```powershell
python manage.py runserver
```

Then open in your browser:
- **Login:** `http://127.0.0.1:8000/login/`
- **Dashboard:** `http://127.0.0.1:8000/` (requires login)
- **Django Admin:** `http://127.0.0.1:8000/admin/`

> **Windows Note:** Prefer `python manage.py ...` and `python -m django ...` rather than calling `django-admin.exe` directly, as Windows Application Control policies may block unsigned pip `.exe` wrappers.

---

## Switching to PostgreSQL or MySQL

Update `.env` and install the corresponding driver from `requirements.txt`:

### PostgreSQL
```env
DB_ENGINE=postgresql
DB_NAME=g10_db
DB_USER=g10_user
DB_PASSWORD=your-secure-password
DB_HOST=127.0.0.1
DB_PORT=5432
```
```powershell
python -m pip install "psycopg[binary]>=3.2"
python manage.py migrate
```

### MySQL / MariaDB
```env
DB_ENGINE=mysql
DB_NAME=g10_db
DB_USER=g10_user
DB_PASSWORD=your-secure-password
DB_HOST=127.0.0.1
DB_PORT=3306
```
```powershell
python -m pip install "mysqlclient>=2.2"
python manage.py migrate
```

=======
# G10
>>>>>>> dd5f4b9cc9440286b43ca7d14f2c245efc63caa9
