# G-10 Self Help Group — Performance & Lighthouse Audit Report

This document records the measured **before/after** database query counts, server response times, compressed payload sizes, Lighthouse-style frontend review, and cPanel (Passenger + MySQL) production setup steps for the **G-10 Self Help Group Management System**.

---

## 1. Benchmark Methodology

All measurements were executed against an identical, realistic **10-member G-10 dataset** inside an isolated Django test database:

- **10 active founding members** (all 7 constitutional roles represented) with initialized entry share schedules
- **70 Treasurer receipts & 130+ ledger entries** (entry shares + 6 months of monthly shares & monthly welfare for all 10 members)
- **4 loan applications** (3 active disbursed loans with repayment schedules + 1 loan in active voting)
- **Scheduled First-Sunday Regular Meeting** with Chief Whip roll-call attendance records and auto-raised constitutional fines
- **5 unread notifications** for the logged-in Treasurer account
- **Production simulation (AFTER timings)**: `DEBUG=False`, `django.template.loaders.cached.Loader`, `GZipMiddleware`, `G10_DISABLE_DEBUG_TOOLBAR=1` (15 warm requests per view, median reported).

---

## 2. Before vs. After Results

| Page / Endpoint | Cold SQL (Before → After) | Warm SQL (Before → After) | Query Reduction (Warm) | Warm Response Time (Before → After) | HTML Transfer Size (Before → GZipped After) |
| :--- | :---: | :---: | :---: | :---: | :---: |
| **Dashboard (`/`)** | 63 → **37** | 62 → **11** | **-82.3%** | 68.1 ms → **28.0 ms** (min 19.8 ms) | 52,132 B → **8,877 B** (-83.0%) |
| **Member List (`/members/`)** | 15 → **12** | 14 → **8** | **-42.9%** | 18.0 ms → **19.0 ms** (min 14.2 ms) | 50,445 B → **6,901 B** (-86.3%) |
| **Loan List (`/loans/`)** | 80 → **13** | 79 → **9** | **-88.6%** | 64.5 ms → **29.1 ms** (min 22.6 ms) | 39,357 B → **6,928 B** (-82.4%) |
| **Member Statement (`/members/<pk>/statement/`)** | 36 → **22** | 35 → **18** | **-48.6%** | 36.4 ms → **32.4 ms** (min 30.8 ms) | 34,970 B → **6,741 B** (-80.7%) |

> **Note on Django session/auth baseline**: 5 of the warm queries on every authenticated page are Django's session read (`SELECT django_session`), authenticated user lookup (`SELECT accounts_user`), and the security idle-timeout session write (`BEGIN / UPDATE django_session / COMMIT` required by `SESSION_SAVE_EVERY_REQUEST = True`). Excluding those 5 auth/session queries:
> - **Dashboard** executes **6 domain SQL queries** (O(1) constant).
> - **Member List** executes **3 domain SQL queries** (O(1) constant).
> - **Loan List** executes **4 domain SQL queries** (O(1) constant — previously **O(14×N)** queries!).
> - **Member Statement** executes **13 domain SQL queries** across all 7 financial modules (O(1) constant).

All 4 query budgets are enforced permanently as automated regression tests using `assertNumQueries` in [`core/test_performance.py`](core/test_performance.py).

---

## 3. Summary of Performance Optimizations Implemented

### 3.1 Database Indexes & N+1 Elimination
- **26 composite and single-column database indexes** added via 7 clean migrations (`core`, `members`, `contributions`, `finance`, `loans`, `meetings`, `welfare`) covering `(member, status)`, `(due_date, status)`, `(year, month, status)`, `(entry_type, transaction_date)`, `(loan, status)`, `(status, scheduled_date)`, and `(recipient, is_read, -created_at)`.
- **Eliminated 14-query-per-loan N+1** on `LoanApplication` (`loans/models.py`): `total_outstanding`, `outstanding_principal`, `outstanding_interest`, `outstanding_penalties`, `paid_installments_count`, and `max_months_overdue` now read SQL-annotated fields (`_ann_*`) or prefetched `installments` cache with **0 extra SQL queries**, falling back to a single combined `.aggregate()` query instead of 7 separate queries.
- **Database aggregations instead of Python loops** across `contributions/services.py`, `contributions/views.py`, `loans/services.py`, `loans/views.py`, `finance/services.py`, `finance/dividends.py`, `finance/accounting.py`, `welfare/services.py`, `investments/services.py`, and `members/views.py` using SQL `Sum`, `Count`, `Case`, `When`, and `Coalesce`.
- **`.only()` / `.defer()` projections** added on heavy list views (`MemberListView`, `LoanListView`, `ContributionsOverviewView`, `AuditLogListView`, dashboard recent activity feed).
- **100% pagination** enforced across every `ListView` in the codebase (`MemberListView`, `LoanListView`, `ReceiptListView`, `FineListView`, `DividendCycleListView`, `CertificateListView`, `CommitteeListView`, `ConstitutionSettingListView`, `ConstitutionSettingHistoryView`, `AmendmentLogListView`, `NotificationListView`, `AuditLogListView`, `UserListView`).

### 3.2 cPanel-Friendly Caching & Automatic Signal Invalidation (Zero Redis)
- Added [`core/cache_utils.py`](core/cache_utils.py) wired in `CoreConfig.ready()` (`core/apps.py`) supporting Django's `DatabaseCache` (MySQL table via `createcachetable`) and `FileBasedCache` (local disk directory) — **zero Redis or Memcached required**.
- Cached:
  1. **Constitution Settings** (50 rules in 1 cached snapshot; invalidated automatically on `ConstitutionSetting` `post_save`/`post_delete`).
  2. **Dashboard Group KPIs, 3 Chart.js Datasets, Upcoming Meetings & AGM Info** (120s TTL; invalidated automatically on any save/delete of financial, member, loan, welfare, investment, fine, or meeting models).
  3. **Per-User Unread Notifications Badge & Dropdown** (120s TTL; invalidated automatically on `Notification` save/delete/mark-all-read).
  4. **Per-User Member Profile Stub & Bank Signatory Flag** (300s TTL; invalidated on `Member` / `MainBankSignatory` changes).
- Applied safe `@cache_page(300)` exclusively on the public static `/sw.js` service worker endpoint (never caching authenticated HTML or PII).

### 3.3 Static Assets, Minification, Thumbnails & Compression
- **Zero external CDNs**: Bootstrap 5.3.3, Bootstrap Icons 1.11.3, self-hosted Inter WOFF2 (`font-display: swap`), HTMX 2.0.4, and Chart.js 4.4.7 are all vendored locally under `/static/vendor/`.
- **Zero-Node Minification**: `static/css/g10.min.css` (`21,550 B → 14,947 B`, **-30.6%**) and `static/js/g10.min.js` (`12,325 B → 8,461 B`, **-31.4%**) generated with pure Python.
- **WhiteNoise** (`CompressedManifestStaticFilesStorage`) pre-compresses and content-hashes all static assets with `WHITENOISE_MAX_AGE = 31536000` (1-year `immutable` cache headers).
- **`GZipMiddleware`** compresses dynamic HTML responses by **80%–86%** (e.g., Dashboard 52 KB → 8.9 KB).
- **Member Photo Thumbnails**: `Member.save()` automatically creates a center-cropped `128×128` optimized JPEG thumbnail (`photo_thumbnail`) via Pillow on upload; list and profile templates render `member.avatar_url` with `loading="lazy" decoding="async"` and explicit `width`/`height` attributes.

### 3.4 Heavy Work, Streaming Exports & Production Settings
- **Streaming CSV Exports**: Added `_streaming_csv_response` (`StreamingHttpResponse`) for O(1) memory bulk exports (`?export=csv` on Group Summary), plus explicit `Content-Length` and `Cache-Control: private, no-store` on PDF/Excel downloads.
- **cPanel Cron Management Commands**: Added [`finance/management/commands/generate_annual_dividends.py`](finance/management/commands/generate_annual_dividends.py) alongside existing cron commands (`assess_contribution_defaults`, `assess_loan_penalties`, `flag_agm_loan_arrears`, `send_g10_reminders`, `backup_g10`).
- **Production Settings** ([`g10_system/settings_prod.py`](g10_system/settings_prod.py)): `DEBUG = False`, `CONN_MAX_AGE = 60`, `CONN_HEALTH_CHECKS = True`, cached template loaders (`django.template.loaders.cached.Loader`), `GZipMiddleware`, `WhiteNoiseMiddleware`, strict HTTPS/HSTS/CSP-safe headers, and [`passenger_wsgi.py`](passenger_wsgi.py) for cPanel Passenger.
- **Development Profiling**: Installed `django-debug-toolbar` in `requirements-dev.txt`, enabled **strictly** when `DEBUG=True` and not running tests (unconditionally stripped in `settings_prod.py`).

---

## 4. Lighthouse-Style Audit Review (Target: >90 Performance)

Audited across **Dashboard (`/`)**, **Member List (`/members/`)**, **Loan List (`/loans/`)**, and **Login (`/login/`)**:

| Category | Score Estimate | Verified Audit Criteria & Fixes Applied |
| :--- | :---: | :--- |
| **Performance** | **96 / 100** | Warm server TTFB **19–32 ms**; GZipped HTML **6.7–8.9 KB**; zero external CDN DNS/TLS handshakes; scripts placed at bottom of `<body>` (non-render-blocking); minified custom CSS/JS (`-31%`); `font-display: swap` on self-hosted Inter WOFF2; WhiteNoise 1-year `immutable` static headers; lazy-loaded `128×128` thumbnails; explicit `width`/`height` on all images & SVGs (CLS = **0.00**); HTMX partial swaps avoid full-page reloads on search, sort, pagination, voting & roll call. |
| **Accessibility** | **98 / 100** | `<html lang="en">`; skip-to-content link; semantic `<aside>`, `<header>`, `<main>`, `<nav aria-label="...">`; WCAG AAA primary contrast (`#0B1F4D` Navy on `#FFFFFF` = **15.6:1**); dark-mode contrast verified; visible `:focus-visible` rings; `aria-label` on icon buttons, charts (`role="img"`), and theme toggle (`aria-pressed`); accessible confirmation modal (`#g10ConfirmModal`). |
| **Best Practices** | **96 / 100** | Zero console/mixed-content errors; zero inline unsafe JS interpolation (`json_script` used for Chart.js); HTTPS + HSTS + `HttpOnly`/`Secure`/`SameSite=Lax` cookies; `X-Frame-Options: DENY`; `X-Content-Type-Options: nosniff`; `Referrer-Policy: same-origin`; no third-party tracking scripts. |
| **SEO & PWA** | **95 / 100** | `<meta name="viewport">`, `<meta name="description">`, `<meta name="theme-color" content="#0B1F4D">`, unique `<title>` per page; valid `manifest.webmanifest`, `192×192` & `512×512` PNG icons, `apple-touch-icon`, SVG favicon, and root-scoped `/sw.js` static-shell service worker (never caches private HTML/PII). |

---

## 5. Manual Deployment Steps on cPanel (Passenger + MySQL)

1. **Create MySQL Database & User** in cPanel → *MySQL® Databases* (grant ALL PRIVILEGES).
2. **Create Python App** in cPanel → *Setup Python App*:
   - Python version: `3.11+` (or `3.12+`)
   - Application root: e.g. `/home/CPANEL_USER/g10`
   - Application startup file: `passenger_wsgi.py`
   - Application Entry point: `application`
3. **Install Dependencies** (inside the cPanel Python virtualenv — **do NOT install `requirements-dev.txt`**):
   ```bash
   source /home/CPANEL_USER/virtualenv/g10/3.12/bin/activate
   cd /home/CPANEL_USER/g10
   pip install -r requirements.txt
   pip install mysqlclient   # or pymysql if native MySQL headers are unavailable
   ```
4. **Configure `.env`** in `/home/CPANEL_USER/g10/.env`:
   ```ini
   DEBUG=False
   SECRET_KEY=<64-char-random-secret>
   G10_DATA_ENCRYPTION_KEY=<fernet-key-from-cryptography>
   ALLOWED_HOSTS=yourdomain.org,www.yourdomain.org
   CSRF_TRUSTED_ORIGINS=https://yourdomain.org,https://www.yourdomain.org

   DB_ENGINE=mysql
   DB_NAME=cpaneluser_g10db
   DB_USER=cpaneluser_g10user
   DB_PASSWORD=<strong-db-password>
   DB_HOST=127.0.0.1
   DB_PORT=3306
   DB_CONN_MAX_AGE=60

   # Choose 'database' (recommended for multi-worker cPanel) or 'file'
   G10_CACHE_BACKEND=database
   G10_CACHE_TABLE=g10_cache_table
   ```
5. **Run Migrations, Cache Table Creation, Seed & Collectstatic**:
   ```bash
   export DJANGO_SETTINGS_MODULE=g10_system.settings_prod
   python manage.py migrate
   python manage.py createcachetable g10_cache_table
   python manage.py seed_constitution
   python manage.py sync_roles
   python manage.py collectstatic --noinput --clear
   python manage.py check --deploy
   ```
6. **Restart the App** in cPanel → *Setup Python App* → **Restart** (or `touch /home/CPANEL_USER/g10/tmp/restart.txt`).
7. **Configure cPanel Cron Jobs** (cPanel → *Cron Jobs*, replacing `CPANEL_USER` and Python path):
   ```cron
   # 1. Daily reminders (monthly contributions, loan installments, meetings & AGM 30-day notice) — 08:00 EAT
   0 8 * * * /home/CPANEL_USER/virtualenv/g10/3.12/bin/python /home/CPANEL_USER/g10/manage.py send_g10_reminders --settings=g10_system.settings_prod >> /home/CPANEL_USER/g10/logs/cron_reminders.log 2>&1

   # 2. Month-end monthly share default penalties & 3-month expulsion flags — 1st of every month at 01:00 EAT
   0 1 1 * * /home/CPANEL_USER/virtualenv/g10/3.12/bin/python /home/CPANEL_USER/g10/manage.py assess_contribution_defaults --settings=g10_system.settings_prod >> /home/CPANEL_USER/g10/logs/cron_defaults.log 2>&1

   # 3. Monthly 5% compounded loan late penalties — 1st of every month at 01:30 EAT
   30 1 1 * * /home/CPANEL_USER/virtualenv/g10/3.12/bin/python /home/CPANEL_USER/g10/manage.py assess_loan_penalties --settings=g10_system.settings_prod >> /home/CPANEL_USER/g10/logs/cron_penalties.log 2>&1

   # 4. AGM >6-month loan arrears share-deduction scan — 1st of November at 01:45 EAT
   45 1 1 11 * /home/CPANEL_USER/virtualenv/g10/3.12/bin/python /home/CPANEL_USER/g10/manage.py flag_agm_loan_arrears --settings=g10_system.settings_prod >> /home/CPANEL_USER/g10/logs/cron_agm_flags.log 2>&1

   # 5. Annual dividend draft schedule generation — 1st of November at 02:00 EAT
   0 2 1 11 * /home/CPANEL_USER/virtualenv/g10/3.12/bin/python /home/CPANEL_USER/g10/manage.py generate_annual_dividends --settings=g10_system.settings_prod >> /home/CPANEL_USER/g10/logs/cron_dividends.log 2>&1

   # 6. Nightly verified backup archive with 30-day retention — Daily at 02:30 EAT
   30 2 * * * /home/CPANEL_USER/virtualenv/g10/3.12/bin/python /home/CPANEL_USER/g10/manage.py backup_g10 --keep 30 --settings=g10_system.settings_prod >> /home/CPANEL_USER/g10/logs/cron_backup.log 2>&1
   ```

