# Release Notes

## v1.25.8 (2026-12-19)
### Fixed — `ValueError: cannot convert float NaN to integer` in Stock Cron Sync & ICICI Direct 6-Letter Ticker Resolution
- **Root Cause 1 (Crash):** Legacy `investments` rows with `NULL` `family_id` materialized as `float('nan')` in pandas; `int(r.get("family_id") or 1)` in `scripts/sync_prices_job.py` raised `ValueError` right after updating prices in Turso.
- **Root Cause 2 (ICICI Direct 6-letter codes):** Equity rows imported with ICICI Direct internal codes (`HDFBAN`, `RELIND`, `INFTEC`, `STABAN`, `LARTOU`, `ANARAT`, `ASHLEY`, `BHAELE`, `ICI150`, `MOTNAS`, etc.) failed `yfinance` lookup as `<CODE>.NS` / `<CODE>.BO`.
- **Fixes (`scripts/sync_prices_job.py`, `live_market_tracker.py`):**
  - Added `_safe_int()` and `_safe_float()` helpers handling `None`, `NaN`, `inf`, and `pd.NA` safely across snapshot recording, alert evaluation, and live-price math.
  - Added 49 verified ICICI Direct 6-letter scrip code → official `.NS` ticker mappings in `COMMON_NSE_ALIASES`, plus an automatic Yahoo Finance Search API fallback (`_search_yahoo_indian_ticker`, resolving by ISIN first, then company name/code) that caches the resolved ticker into Turso.
  - Replaced deprecated `datetime.datetime.utcnow()` calls with timezone-aware UTC `datetime.now(datetime.timezone.utc)`.
- **Unit Tests (`test_app.py`):** Expanded `test_live_price_cron_sync_and_alerts` to verify ICICI Direct code mappings and `NULL`/`NaN` `family_id` resilience.

## v1.25.7 (2026-12-19)
### Fixed — GitHub Actions Node.js 20 Deprecation Warning
- Updated `.github/workflows/sync_live_prices.yml` from `actions/checkout@v4` and `actions/setup-python@v5` to `actions/checkout@v7` and `actions/setup-python@v7` to run natively on Node.js 24 with zero deprecation warnings.

## v1.25.6 (2026-12-17)
### Fixed — GitHub Actions Scheduled Stock Auto-Sync Crash (`ModuleNotFoundError: No module named 'streamlit'`) & Yahoo Quote Resilience
- **Root Cause:** `.github/workflows/sync_live_prices.yml` runs on a lightweight runner without `streamlit`, while `scripts/sync_prices_job.py` imported `email_utils.py`, which had an unguarded top-level `import streamlit as st` — crashing every scheduled stock/MF cron run immediately on startup.
- **Headless Import Fix (`email_utils.py`):** Guarded `import streamlit as st` with `try/except ImportError` and routed both `send_otp_email()` and `send_price_alert_email()` through `_get_smtp_config()` (supports both `st.secrets["smtp"]` and headless `SMTP_*` env vars).
- **Explicit Turso Guard (`scripts/sync_prices_job.py`, `.github/workflows/sync_live_prices.yml`):** Added `--require-turso` in the GitHub Actions workflow so missing `TURSO_DATABASE_URL` / `TURSO_AUTH_TOKEN` secrets fail loudly with a clear message instead of silently writing to ephemeral runner SQLite.
- **Stock Quote Resilience & Zero-Units Visibility (`live_market_tracker.py`, `views/portfolio.py`):** Added MultiIndex-safe `yfinance 0.2.x/1.x` extraction plus a direct Yahoo Finance v8 Chart JSON fallback for any missed ticker, and surfaced `🟡 Add Units` on equity/MF holdings with `units == 0` so users immediately know why a manually entered holding was skipped.

## v1.25.5 (2026-12-12)
### Fixed — Anand Rathi (`@rathi.com`) & Wealth Agency Emails/Excel Sheets Missed During Gmail Wealth Scan
- **Quote-Free Gmail `X-GM-RAW` + Guaranteed RFC-3501 `FROM` Search (`imap_sync.py`):**
  - Eliminated embedded double quotes inside Gmail `X-GM-RAW` queries (which previously caused `imaplib` `BAD` syntax errors to silently fall back to only the last 400 raw emails) and added explicit RFC-3501 `SINCE ... FROM "rathi.com"` / `icicidirect` / `icicisecurities` / `icicipru` / `nuvama` / `camsonline` / `kfintech` / `nsdl` / `cdsl` searches so every Anand Rathi & ICICI email across the full time window is retrieved.
  - Prioritized wealth agency emails when sampling multi-year histories and increased body capture length from 4,500 to 8,000 characters.
- **Excel (`.xlsx` / `.xls`) Attachment Conversion for Gemini (`statement_parser.py`):**
  - Added `_convert_excel_bytes_to_text()` so Excel portfolio reports attached by Anand Rathi / ICICI / broker RMs are cleanly converted (all sheets) to `text/plain` CSV before sending to Gemini REST API (which rejects raw `.xlsx` MIME types).
- **Chunked Email-Body Parsing (`imap_sync.py`):**
  - Batched `inv_text_blocks` into chunks of 10 emails per Gemini call to prevent output token truncation across multi-year scans.
- **Transparent Scan Diagnostics (`views/portfolio.py`):**
  - Added a **`🔎 Scan Diagnostics`** expander in `📈 Portfolio → 📩 Email Wealth` showing exact matched sender domains (e.g. `rathi.com (14)`), any locked PDFs with password hints, and any parse warnings.

## v1.25.4 (2026-12-12)
### Improved — Dedicated `from:rathi.com` & Relationship Manager Email Capture
- **Guaranteed `@rathi.com` & Wealth Agency Capture (`imap_sync.py`):**
  - Added explicit `from:rathi.com` (and `from:icicidirect.com`, `from:icicisecurities.com`, `from:icicipruamc.com`) in Gmail server-side `X-GM-RAW` queries.
  - Updated `classify_financial_email()` so any non-promotional email from dedicated wealth agencies (`rathi.com`, `icicidirect`, `icicisecurities`, `nuvama.com`, `360.one`, `motilaloswal`, `njwealth`, `dezerv`, `camsonline`, `kfintech`, `nsdl`, `cdsl`, etc.) is captured even when Relationship Managers use casual/custom subject lines (e.g., *"Hi — updated sheet"*), while still filtering out webinar/newsletter/NFO promos.

## v1.25.3 (2026-12-12)
### Added — Expanded Wealth Agency Coverage (Anand Rathi, ICICI Wealth/Securities/Pru, Nuvama, 360 ONE, PMS/AIF/MLD) & Agency Filter
- **Wealth Agency Sender & Subject Coverage (`imap_sync.py`):**
  - Expanded `INVESTMENT_SENDER_KEYWORDS`, `INVESTMENT_SUBJECT_KEYWORDS`, and `classify_financial_email()` to detect emails from **Anand Rathi** (`@rathi.com`, `@anandrathi.com`, `@arwealth`), **ICICI Direct / ICICI Securities / ICICI Prudential / ICICI Wealth**, **Motilal Oswal**, **Nuvama / Edelweiss**, **360 ONE / IIFL Wealth**, **Kotak Wealth**, **HDFC / Axis / SBI Securities & Wealth**, **JM Financial**, **Centrum**, **ASK**, **Avendus**, **NJ Wealth**, **Prudent**, **FundsIndia**, **Sharekhan**, **Geojit**, **Prabhudas Lilladher**, and **PMS / AIF / MLD / Structured Product / Wealth Report** statements.
  - Upgraded `fetch_historical_investment_emails()` to union 3 focused Gmail `X-GM-RAW` server-side queries (Wealth Agencies + Core CAS/MF/Brokers + Dividends/Bonds/FDs), increased default scan depth to 80 emails, and added optional `custom_agencies` targeting.
- **Parser & UI Enhancements (`statement_parser.py`, `views/portfolio.py`, `test_app.py`):**
  - Added `"Structured Products / MLD"` and `"PMS / AIF"` asset types and wealth agency platform hints in `statement_parser.py`.
  - Added a dedicated **"Wealth Agencies (Anand Rathi, ICICI, Nuvama, 360 ONE, PMS/MLD)"** scope preset plus an optional **Filter by Specific Wealth Agencies / Brokers** input in `📈 Portfolio → 📩 Email Wealth` (defaulting time window to **Last 3 Years**).
  - Expanded `test_email_wealth_analyzer_and_cache` to assert Anand Rathi (`@rathi.com`), ICICI Securities/Pru, Nuvama, and 360 ONE classification & query coverage.

## v1.25.2 (2026-12-12)
### Fixed — `TypeError: object of type 'int' has no len()` in Gmail Wealth Scan
- **Root Cause:** `imap_sync.parse_financial_emails()` returns `auto_unlocked_pdfs` as an integer count, whereas `views/portfolio.py` called `len(parsed.get("auto_unlocked_pdfs", []))`.
- **Fix (`views/portfolio.py`):** Handled both `int` and sequence values safely when passing `auto_unlocked_pdfs` to `build_email_wealth_summary()`.

## v1.25.1 (2026-12-12)
### Fixed — `NameError: name '_strip_html' is not defined` in Multi-Year Gmail Wealth Scan
- **Root Cause:** `imap_sync.fetch_historical_investment_emails()` called `_strip_html(html_body)` instead of the module's existing `extract_text_from_html(html_body)` helper when parsing HTML-only investment emails.
- **Fix (`imap_sync.py`):** Replaced `_strip_html(html_body)` with `extract_text_from_html(html_body)` and verified all name bindings across `imap_sync.py`.

## v1.25.0 (2026-12-12)
### Added — `📈 Portfolio → 📩 Email Wealth` Multi-Year Gmail Investment Scanner & Growth Summary
- **Fast Multi-Year Gmail Investment Search (`imap_sync.py`):**
  - Added `build_gmail_investment_query()` and `fetch_historical_investment_emails()` using Gmail's server-side `X-GM-RAW` search across `[Gmail]/All Mail` (Inbox + Archived + Labels) with evenly spaced historical sampling across **6 Months, 1 Year, 3 Years, 5 Years, and All Time** (plus graceful standard IMAP fallback).
- **Email Wealth Timeline, XIRR & Narrative Engine (`email_wealth_analyzer.py`):**
  - Added `build_email_wealth_summary()`, Newton-Raphson `compute_xirr()`, and `generate_ai_wealth_narrative()` (with instant deterministic fallback) to aggregate SIPs, buys, redemptions, dividends, and periodic CAS/NSDL/CDSL valuation snapshots into Total Invested, Latest Valuation, Net Growth, XIRR, monthly cumulative invested vs. portfolio value timeline, Indian FY contribution totals, and holding/platform rollups.
- **Persistent Report Cache (`database.py`, `app.py`):**
  - Added idempotent `email_wealth_reports` table plus `save_email_wealth_report()` and `get_latest_email_wealth_report()` so cached wealth summaries load immediately on return visits.
- **Portfolio `📩 Email Wealth` Tab & Reports Shortcut (`views/portfolio.py`, `views/reports.py`):**
  - Added **`📩 Email Wealth`** as a dedicated pill tab in `📈 Portfolio` featuring 4 Executive KPI cards, Gemini-style Executive Wealth Summary card, Dual-Line Growth Over Time chart, FY Contributions bar chart, By-Scheme / By-Platform / Chronological Timeline drill-downs, and 1-click deduplicated **`💾 Sync Holdings to Portfolio`**.
  - Added a direct **`📩 Open Gmail Investment Summary`** shortcut button inside `📑 Reports → 📄 Statements`.
- **Unit Tests (`test_app.py`):** Added `test_email_wealth_analyzer_and_cache` verifying Gmail `X-GM-RAW` queries, historical sampling, XIRR math, NSE-vs-broker trade dedup, multi-year aggregation, and DB cache round-trips.

## v1.24.0 (2026-12-04)
### Added — Automated Live Price Cron Sync (AMFI Mutual Funds + NSE/BSE Stocks) & User-Controlled Alert Emails
- **Real Market Price Engine (`live_market_tracker.py`):**
  - Fixed AMFI `NAVAll.txt` parsing (`splitlines()`) and added 3-tier Mutual Fund matching: **Exact ISIN** → **AMFI Scheme Code** → **Normalized Scheme Name** (respecting Direct/Regular & Growth/IDCW).
  - Replaced simulated stock prices with real batched NSE (`.NS`) / BSE (`.BO`) quotes via `yfinance`, with symbol deduplication, curated Indian stock/ETF alias mapping, 1-day P&L (`prev_close_price`), manual-asset protection (FD/PPF/EPF untouched), and `>45%` anomaly glitch guards.
- **Headless GitHub Actions Cron + User-Controlled Cadence (`scripts/sync_prices_job.py`, `.github/workflows/sync_live_prices.yml`, `database.py`, `email_utils.py`):**
  - Added `.github/workflows/sync_live_prices.yml` running Mon–Fri every 30 min during NSE hours (`09:30–16:00 IST`) for stocks and twice nightly (`21:30 & 23:30 IST`) for AMFI NAVs (plus manual `workflow_dispatch`), writing directly to Turso Cloud DB at \$0/month.
  - Added per-user cadence columns (`stock_sync_freq`, `mf_sync_freq`, `alert_email_freq`), live price metadata columns (`ticker_symbol`, `prev_close_price`, `price_source`, `price_sync_status`, `price_as_of`), `price_sync_runs` audit log, and `price_alert_log` (deduplicates immediate Stop-Loss / Target Hit alert emails to max 1 per holding/day).
  - Extended `email_utils.py` with `send_price_alert_email()` supporting both `st.secrets["smtp"]` and headless `SMTP_*` environment variables.
- **Portfolio, Settings & Admin UX (`views/portfolio.py`, `views/settings.py`, `views/admin.py`, `app.py`):**
  - Added Portfolio header freshness badge (`🟢 Live` / `🌙 Closed` / `🟠 N need ticker`), **Today's Change (1D)** KPI card, dismissible in-app **Stop-Loss / Target Hit** alert banner, 60-second cooldown on **`🔄 Sync Live Prices`**, per-holding feed badges, and a 1-tap **`🟠 Fix Unmatched Holdings`** helper with live ticker test & save.
  - Added **⏱️ Automated Live Price Sync & Alert Emails** preferences form in `Settings → 🔌 Integrations` where each user sets their own stock sync cadence, MF sync cadence, and alert email frequency.
  - Added **`⏱️ Sync Monitor`** sub-tab inside `👑 Admin` displaying recent cron/manual runs and GitHub Actions setup checklist.
- **Unit Tests (`test_app.py`):** Added `test_live_price_cron_sync_and_alerts` covering AMFI ISIN matching, NSE batch pricing, manual-asset protection, per-user cadence gating, alert email deduplication, and audit logging.

## v1.23.4 (2026-12-04)
### Fixed — Indian `DD/MM/YYYY` Date Parsing & Display Across Transactions (No More Day/Month Swaps)
- **Root Cause:** Multiple import/reconciliation paths (`views/transactions.py` AI import, `_import_from_excel_or_csv`, `reconciliation_engine._safe_date`) parsed numeric dates with pandas' US `MM/DD/YYYY` default (`dayfirst=False`), and Gemini statement prompts did not explicitly enforce Indian `DD/MM/YYYY` order — causing dates like `12/10/2026` (12 Oct 2026) to flip to `2026-12-10` (10 Dec 2026). Additionally, `DateColumn` and `st.date_input` used default US/ISO formatting.
- **Centralized Unambiguous Date Parser (`config.py`, `app.py`, `database.py`, `reconciliation_engine.py`):**
  - Added `parse_indian_date()` and `normalize_indian_date_str()` in `config.py`: parses ISO `YYYY-MM-DD` strictly as Year-Month-Day (preventing pandas `dayfirst=True` flips on ISO strings), parses numeric `DD/MM/YYYY`, `DD-MM-YYYY`, `DD.MM.YYYY`, and `DD/MM/YY` strictly as Day-Month-Year, and supports named-month formats (`12 Oct 2026`, `Oct 12, 2026`).
  - Routed `database.insert_expenses`, `database.update_expenses_df`, `reconciliation_engine._safe_date`, and `app.py` hot-reload guard through `parse_indian_date()`.
- **Transactions Import, AI Prompts & UI Display (`views/transactions.py`, `statement_parser.py`, `ui.py`, `views/admin.py`):**
  - Added explicit Indian `DD/MM/YYYY` date-order rules + post-processing normalization to both Gemini expense and investment prompts in `statement_parser.py`.
  - Normalized dates via `normalize_indian_date_str()` during CSV/Excel and AI statement imports before duplicate detection.
  - Formatted read-only transaction tables as `DD MMM YYYY` (e.g. `12 Oct 2026`) and interactive `DateColumn` / `st.date_input` pickers as `DD/MM/YYYY`.
- **Unit Tests (`test_app.py`):** Added `test_indian_dmy_date_parsing_and_transactions` covering 13 date formats, CSV import, DB insert/update round-trips, and reconciliation.

## v1.23.3 (2026-11-28)
### Fixed — `ModuleNotFoundError: No module named 'httpx'` on Streamlit Cloud Biometric Login
- **Root Cause:** Streamlit Cloud's `streamlit==1.67.0` Starlette OIDC backend (`starlette_auth_routes.py`) loads `authlib.integrations.starlette_client`, which requires `httpx` (not installed automatically by `Authlib` alone).
- **Fix (`requirements.txt`):** Switched to `streamlit[auth]>=1.42.0` and explicitly added `httpx>=0.27.0` alongside `Authlib>=1.3.2`.

## v1.23.2 (2026-11-28)
### Fixed — Authlib Version Compatibility Pin & Biometric Login Error Diagnostics
- **Pinned `Authlib>=1.3.2,<=1.6.5` (`requirements.txt`):** Prevents Streamlit Cloud from installing `Authlib 1.6.6+`, which introduced a known `NoneType` session-state incompatibility with Streamlit's `st.login()` OIDC callback handler.
- **Clear Diagnostic Error Surfacing (`biometric_auth.py`):** Wrapped `st.login()` inside `trigger_biometric_login()` so any Streamlit/OIDC configuration exception surfaces an actionable, non-redacted message on screen instead of a generic redacted banner.

## v1.23.1 (2026-11-28)
### Fixed — Browser "Save Password" & Biometric Autofill on Sign-In / Sign-Up Forms
- **Root Cause:** Streamlit's `st.text_input(..., type="password")` defaults to `autocomplete="new-password"` and text inputs default to `autocomplete=""`, preventing Safari iCloud Keychain, Chrome Password Manager, and Android Autofill from offering **Save Password** and Face ID / Touch ID / Fingerprint autofill on the Sign In screen.
- **Fix (`app.py`):** Explicitly configured semantic HTML `autocomplete` attributes across all auth forms (`username` + `current-password` on Sign In; `username`, `name`, `email`, `new-password` on Register/Join Family; `off` on Beta Invite Code and Security Answer fields so browsers never mis-save them as passwords).

## v1.23.0 (2026-11-28)
### Added — Biometric / Passkey Login (Face ID, Touch ID, Android Fingerprint & Windows Hello)
- **Native OIDC Biometric / Passkey Helper (`biometric_auth.py`, `requirements.txt`):**
  - Added `biometric_auth.py` wrapping Streamlit's native top-level OIDC authentication (`st.login()`, `st.user`, `st.logout()`), bypassing sandboxed iframe WebAuthn restrictions cleanly on Streamlit Community Cloud.
  - Supports **Auth0 Passkeys** (`[auth.auth0]`), **Google OIDC** (`[auth.google]`), Microsoft/Okta, or a single unnamed `[auth]` block in Streamlit Secrets, degrading gracefully to standard username/password login whenever `[auth]` is not configured.
  - Updated `requirements.txt` with `streamlit>=1.42.0` and `Authlib>=1.3.2`.
- **Database OIDC Identity Linking & Household Provisioning (`database.py`):**
  - Added idempotent `users.oidc_sub` and `users.oidc_provider` migrations.
  - Added `get_user_by_oidc_sub_or_email()` (with automatic verified-email linking and transparent Fernet decryption of sensitive fields), `link_user_oidc()`, `unlink_user_oidc()`, `create_oidc_family()`, and `join_oidc_family_by_code()`.
- **Login Flow, Beta Gate Enforcement & Security Settings (`app.py`, `views/settings.py`):**
  - Added 1-tap `🔐 Sign in with Biometrics / Passkey` button(s) on the Sign In screen, automatic sign-in for matched accounts, a 1-step "Create My Household / Join Existing Family" completion flow for first-time biometric sign-ups (enforcing the 200-seat beta cap and optional invite code), and clean `st.logout()` on Sign Out.
  - Added a **🔐 Biometric / Passkey Login** card in `Settings → Security` to inspect link status, link an existing password account, or unlink biometric login at any time.
- **Unit Tests (`test_app.py`):** Added `test_biometric_oidc_auth_and_linking` covering `[auth]` Secrets parsing, email auto-linking, encrypted field decryption, unlink/re-link, and OIDC household creation/joining.

## v1.22.2 (2026-11-28)
### Fixed — `ImportError` on `database.get_beta_user_count` During Streamlit Cloud Hot-Reload
- **Root Cause:** During live Streamlit Cloud hot-reloads without worker reboot, cached `sys.modules` entries for `database`, `data_layer`, and `onboarding` from an earlier deploy did not yet expose `v1.22.0` symbols (`get_beta_user_count`, `get_beta_config`, `open_beta_feedback_dialog`), causing `from database import get_beta_user_count` in `app.py` to raise `ImportError`.
- **Fix (`app.py`):** Added lightweight `hasattr`-guarded `importlib.reload()` checks for `database`, `data_layer`, and `onboarding` before importing symbols in `app.py` (zero overhead when fresh; automatically reloads stale modules and triggers new table migrations via `init_db()` on hot-reload).

## v1.22.1 (2026-11-28)
### Changed — Increased Default Closed-Beta Seat Cap to 200
- Updated the default `BETA_MAX_USERS` capacity in `data_layer.get_beta_config()` from `20` to `200` seats (still overridable via `BETA_MAX_USERS` in environment or Streamlit Secrets) and updated unit test assertions in `test_app.py`.

## v1.22.0 (2026-11-28)
### Added — 20-User Closed-Beta Readiness Bundle (Encryption, Invite Cap, AI Quota, Feedback, Telemetry & Self-Delete)
- **Fernet Encryption at Rest (`crypto_utils.py`, `database.py`):**
  - Transparently encrypts sensitive user credentials (`pan_number`, `imap_app_password`, `pdf_password`, `cas_pdf_password`, `gemini_api_key`) with an `enc::` prefix via `cryptography.fernet.Fernet` (keyed from optional `DATA_ENCRYPTION_KEY` in Secrets/env) while remaining 100% backward-compatible with existing plaintext rows.
- **Invite-Only Gate, 20-User Cap & Beta Disclaimer (`app.py`, `data_layer.py`, `database.py`):**
  - Added `BETA_MAX_USERS` (default `20`) and optional `BETA_INVITE_CODE` enforcement on both `Register Family` and `Join Family`, a live open-seats badge on the login screen, and a clear Private Beta privacy & non-SEBI disclaimer.
- **Platform Beta AI Key Fallback + Daily Per-User Quota (`data_layer.py`, `views/settings.py`, `email_sync_ui.py`, `views/transactions.py`, `views/portfolio.py`):**
  - Beta users automatically use the platform's Gemini API key (with a configurable `BETA_DAILY_AI_LIMIT`, default `20/day` tracked in `ai_usage_log`) without needing to create their own Google AI Studio key; users who add a personal key get unlimited usage.
- **1-Click Account & Data Erasure (`database.py`, `views/settings.py`):**
  - Added `delete_user_account_and_data()` and a confirmed `⚠️ Delete My Account & All Personal Data` expander in `Settings → Data` (built-in `admin` protected).
- **In-App `💬 Beta Feedback` & Admin `📊 Beta Insights` (`onboarding.py`, `app.py`, `views/admin.py`):**
  - Added a sidebar `💬 Feedback` modal saving ratings/comments to `beta_feedback`, lightweight non-blocking `event_log` telemetry, and a `📊 Beta Insights` sub-tab inside `👑 Admin` tracking beta seats, 7d/14d active users, feature adoption, and submitted feedback.
- **Unit Tests (`test_app.py`):** Added `test_closed_beta_readiness` verifying Fernet encryption/passthrough, seat count, daily AI quota, feedback, telemetry summary, and cascade account deletion.

## v1.21.1 (2026-11-28)
### Added — Architecture & Design Documentation (`ARCHITECTURE.md`)
- Added comprehensive [ARCHITECTURE.md](ARCHITECTURE.md) documenting FinCompass `v1.21.0`: high-level system architecture, mobile-first navigation and UI patterns, 15-table entity-relationship data model, Turso Hrana v2 resilience & caching sequence, smart email sync + 100% local PDF unlock + cross-validation pipeline, hybrid reporting & wealth/tax engines, security controls, codebase module inventory, and testing governance.

## v1.21.0 (2026-11-27)
### Added — 100% Local Auto-Unlock for Encrypted Financial PDFs from Email Instructions
- **Local Email-Instruction PDF Password Resolver (`pdf_password_resolver.py`):**
  - Automatically reads password mechanisms described in bank, credit card, broker, AMC, CAMS/KFintech, NSDL/CDSL, and BSE/NSE emails (e.g., *first 4 letters of name + DDMM*, *10-char PAN*, *DOB in DDMMYYYY*, *Name + Mobile Last 4*, *Folio/Client ID in email*) and decrypts attached PDFs **100% locally in memory** using `pypdf` — user Name, DOB, PAN, and Mobile Last-4 are **never sent to Gemini or any external API**.
  - Runs a 3-stage local waterfall: (0) learned abstract formula per sender domain + saved fallback passwords, (1) local rule parser over the extracted email hint + email reference IDs, (2) ~45 curated Indian financial PDF password patterns.
  - Persists only the **abstract winning formula** (e.g., `FIRST4_UPPER+DOB_DDMM`) per sender domain in `pdf_password_patterns` so repeat statements unlock on Attempt #1.
- **Inline Unlock Fallback Without Inbox Re-Scan (`imap_sync.py`, `email_sync_ui.py`):**
  - Displays a quiet confirmation (`🔓 Auto-unlocked N encrypted PDF(s) locally`) when auto-unlock succeeds.
  - If a PDF uses an unrecognized custom password, surfaces a compact inline `🔒 Locked PDF` box inside the Sync Review panel showing the exact password hint extracted from the email so the user can enter the password and parse immediately without re-scanning the inbox.
- **Manual Uploads Stay Explicit (`views/portfolio.py`, `views/transactions.py`):**
  - Manual PDF uploads explicitly prompt the user to enter the PDF password rather than auto-guessing.
- **Settings & Database (`views/settings.py`, `database.py`, `test_app.py`):**
  - Added optional masked `PAN Number` and `Mobile Last 4 Digits` fields under `Settings → Integrations` (plus learned formula count & reset button) and idempotent `users.pan_number`, `users.mobile_last4`, and `pdf_password_patterns` migrations.
  - Added `test_auto_pdf_password_resolver` testing 6 real `pypdf`-encrypted Indian bank/depository/AMC PDFs, learned sender pattern hits, and graceful locked-PDF hint preservation.

## v1.20.2 (2026-11-27)
### Fixed — `AttributeError` on `imap_sync.is_imap_configured` During Streamlit Cloud Hot-Reload
- **Root Cause:** On Streamlit Cloud hot-reloads (pulling commits without restarting the Python worker), previously imported modules (`imap_sync`, `database`, `statement_parser`) can remain cached in `sys.modules` from an older deploy lacking newly added functions such as `is_imap_configured`, causing `AttributeError` when opening `Settings → Integrations`.
- **Fix (`email_sync_ui.py`, `views/settings.py`, `views/transactions.py`, `views/portfolio.py`, `data_layer.py`):**
  - Added self-contained `email_sync_ui.is_imap_configured()` and `_ensure_fresh_sync_modules()` to detect and reload stale `imap_sync`, `statement_parser`, or `database` module caches on demand (zero overhead when modules are already fresh).
  - Routed `Settings → Integrations`, `Transactions → Import`, and `Portfolio → Add / Import` through `email_sync_ui.is_imap_configured()`.

## v1.20.1 (2026-11-27)
### Added — Expanded Email Coverage for BSE, NSE, Indian Mutual Fund AMCs, RTAs & Fixed-Income Platforms
- **Exchanges & Clearing Corporations (`imap_sync.py`):** Added BSE (`bseindia`, `bsestar`, `bsealert`, `iccl`), NSE (`nseindia`, `nse.co.in`, `nsealert`, `nsccl`, `nseclearing`, `mfss`), MCX, and MSEI trade alerts, BSE StAR MF / NSE MFSS order confirmations, and Funds & Securities Balance statements.
- **35+ Indian Mutual Fund Houses & Stock RTAs (`imap_sync.py`, `statement_parser.py`):** Added coverage for Aditya Birla Sun Life, Quant, Motilal Oswal, Canara Robeco, Franklin Templeton, Invesco, Edelweiss, Bandhan/IDFC, PGIM, Sundaram, HSBC, Baroda BNP Paribas, LIC MF, Union, Mahindra Manulife, WhiteOak, 360 ONE, Navi, Zerodha Fund House, JM Financial, Bajaj Finserv, Samco, NJ, Old Bridge, Helios, Quantum, ITI, Trust, Groww MF, Shriram AMC, plus stock registrars (`linkintime`, `mufg`, `bigshareonline`, `cameoindia`, `alankit`, `integratedindia`), RBI Retail Direct (SGBs/G-Secs/T-Bills), bond platforms (Wint Wealth, GoldenPi, IndiaBonds, Jiraaf, Grip, Stable Money), digital gold, ULIPs, ESOPs, and additional brokers (Dhan, Fyers, 5paisa, Scripbox, ETMoney, Dezerv, Geojit, SBI Sec, Axis Direct, Vested).
- **Exchange-vs-Broker Trade Deduplication & Cross-Verification (`reconciliation_engine.py`):** Automatically merges duplicate equity/MF trades reported by both an exchange (NSE/BSE) and a broker/AMC on the same date (±1 day) into a single richer row marked `✅ Verified by NSE/BSE`, and expanded `BROKER_DEBIT_KEYWORDS` so bank debits for AMCs, BSE/NSE, bonds, and retirement accounts are categorized under `Insurance & Investments` with Portfolio tagging suggestions.
- **Unit Tests (`test_app.py`):** Expanded `test_email_investment_sync_and_reconciliation` to verify BSE, NSE, AMC, Link Intime, RBI Retail Direct, Wint Wealth classification, NFO promo filtering, and NSE-vs-Zerodha cross-verification deduplication.

## v1.20.0 (2026-11-27)
### Added — Smart Email Sync & Cross-Validation for Investments and Expenses
- **Fast Header-First IMAP Email Scanner (`imap_sync.py`):**
  - Upgraded inbox scanning to a 2-phase header-first fetch (`BODY.PEEK[HEADER.FIELDS ...]`) that skips already-reconciled `Message-ID`s logged in `email_sync_log` and downloads full bodies/attachments only for matched financial emails.
  - Added Indian investment email classification covering CAMS, KFintech, NSDL, CDSL, MFCentral, Zerodha/Coin, Groww, Upstox, ICICI Direct, HDFC Sec, Angel One, Kuvera, INDmoney, AMC SIP allotments, contract notes, dividend advices, FD/NPS/EPF statements, plus existing bank/UPI/card expense alerts while filtering out promotional spam.
  - Added stdlib HTML-to-text body fallback for HTML-only broker/AMC emails and support for PDF, CSV, and Excel attachments.
- **Password-Protected CAS & Broker PDF Support (`statement_parser.py`):**
  - Added shared `decrypt_pdf_bytes()` supporting both Bank/Card PDF passwords and separate CAS/Depository PDF passwords (`cas_pdf_password` in `Settings → Integrations`).
  - Enhanced `parse_investment_with_gemini()` to classify extracted items as `snapshot`, `trade` (`BUY`/`SELL`/`SIP`), or `dividend`, extracting `isin`, `folio_number`, and `trade_date`.
- **Cross-Validation & Reconciliation Engine (`reconciliation_engine.py`):**
  - **3-Tier Holding Matching:** Matches extracted email holdings against `investments` via ISIN/Folio, normalized name, or fuzzy similarity, detecting `🟢 Matched`, `🟡 Update Needed (Drift)`, `🔵 New Holding`, `💰 Dividend / Interest` income suggestions, and non-destructive `Missing in CAS` audit alerts.
  - **User-Controlled Drift Policy:** Lets users choose between *Update existing + add new* and *Add new only (keep existing manual)* as well as override any individual row's action; updates preserve user-configured `stop_loss_pct`, `target_profit_pct`, `market_cap`, and `sector_segment`.
  - **Investment / SIP Debit Tagging:** Bank debits matching SIP/broker investment transfers are automatically categorized under `Insurance & Investments` with an explicit `Suggested Tag / Count Under` recommendation showing which Portfolio holding/asset class they map to.
- **Uncluttered UI Integration (`email_sync_ui.py`, `views/transactions.py`, `views/portfolio.py`, `views/settings.py`):**
  - Kept `🏠 Home` untouched and added zero new top-level navigation pages; Smart Email Sync is cleanly surfaced inside `Transactions → Import` and `Portfolio → Add / Import Holdings` and enabled **only** when Gmail IMAP is configured in `Settings → Integrations`.
  - Added `CAS / Depository PDF Password` and `Clear Email Sync History` controls in `Settings → Integrations`.
- **Database & Tests (`database.py`, `data_layer.py`, `test_app.py`):**
  - Added idempotent migrations for `users.cas_pdf_password`, `investments.isin`, `investments.folio_number`, `investments.last_reconciled_at`, and the `email_sync_log` table, plus `apply_reconciled_investments()`.
  - Added `test_email_investment_sync_and_reconciliation` verifying header classification, HTML extraction, IMAP gating, 3-tier matching, drift policy toggling, SIP debit tagging, and alert preservation on update.

## v1.19.0 (2026-11-21)
### Added — First-Time User Onboarding & 4-Layer Navigation Help System
- **Layer 1 — 4-Step Interactive Welcome Tour (`onboarding.py`, `app.py`):**
  - Auto-launches once on first login (`onboarding_completed == 0`) via `@st.dialog` without trapping on close (`X`) and with `Skip Tour` on every step.
  - Covers the 4-zone navigation map (`Track / Analyze / Grow / Plan`), the Top Quick-Bar + Scope Bar, the 3 fastest ways to import data, and Step 4 starting CTAs (`➕ Log My First Transaction`, `🎮 Explore with Sample Data`, or `🏠 Go straight to Home`).
- **Layer 2 — Live "Getting Started" Checklist on Home (`views/home.py`, `onboarding.py`):**
  - Auto-detects setup progress across 5 milestones (income, first transaction, budgets, portfolio/loans, profile/reports) directly from already-cached Home DataFrames (zero extra DB queries), with 1-tap `Go →` deep-links, persistent `Hide`, and a dismissible `🎉 Setup Complete!` strip at 100%.
- **Layer 3 — Contextual Per-Page `❓ Guide` Popover (`ui.py`, all 12 `views/*.py`):**
  - Extended `ui.render_page_header(..., help_key=...)` with a compact `❓ Guide` `st.popover` tailored to every page's sub-pills and tips, plus a 1-tap `🎮 Preview with Sample Data` CTA on empty Home states and a `🚪 Exit Sample Data` button on the Sandbox banner.
- **Layer 4 — Searchable "Where Do I Find...?" Navigation Guide (`onboarding.py`, `app.py`, `views/settings.py`):**
  - Added a sidebar `❓ Navigation Guide` modal with instant keyword search (`"hdfc pdf"`, `"80c"`, `"sip"`, `"family"`, etc.) that deep-links straight to the target page and sub-pill, plus `Replay Welcome Tour`, `Show Getting Started Checklist`, and `Sample Data` controls in `Settings → Profile`.
- **Database Persistence & Tests (`database.py`, `test_app.py`):**
  - Added idempotent `onboarding_completed` and `onboarding_checklist_dismissed` migrations on `users` plus `update_user_onboarding_state()`.
  - Added `test_onboarding_state_and_navigation_guides` verifying DB persistence, all 12 page guides, searchable intent directory, and checklist math.

## v1.18.1 (2026-11-21)
### Fixed — Top Navigation Bar Visibility, Header Overlap & Sidebar Contrast
- **Root Cause:**
  1. `.block-container` set `padding-top: 1.1rem !important`, pulling the topmost content bar behind Streamlit's fixed `stHeader` bar (~`3.5rem` tall).
  2. `ui.render_mobile_quick_bar()` previously hid itself on desktop (`> 768px`) and only rendered emoji icons (`🏠`, `💸`, `🎯`, `📈`) without text labels (`Home`, `Transactions`, etc.).
- **Fix (`ui.py`):**
  - Increased `.block-container` top padding (`3.6rem` desktop / `3.3rem` mobile) so the top navigation bar always sits cleanly below Streamlit's fixed header.
  - Upgraded `render_mobile_quick_bar()` into an always-visible, clearly labeled Top Quick-Navigation Bar (`🏠 Home`, `💸 Transactions`, `🎯 Budgets`, `📊 Insights`, `📑 Reports`, `📈 Portfolio`, `➕ Add`) with active-page highlighting and responsive wrapping on mobile (`<= 768px`).
  - Added high-contrast styling and `max-height: none` for Streamlit's sidebar navigation (`[data-testid="stSidebarNavItems"]`) so all grouped sidebar items remain expanded and legible.

## v1.18.0 (2026-11-21)
### Added — Mobile-First UX Redesign, Grouped Navigation, Hybrid Reports Hub & Performance Architecture
- **Modular Page Architecture & Grouped Navigation (`st.navigation`):**
  - Refactored the 4,924-line `app.py` monolith into a clean ~380-line entrypoint backed by 12 lazy-loaded page modules under `views/` (`home`, `transactions`, `budgets`, `insights`, `reports`, `portfolio`, `loans`, `tax_income`, `retirement`, `academy`, `settings`, `admin`).
  - Reorganized navigation into 4 clear domain groups in the sidebar (**Track**, **Analyze**, **Grow**, **Plan**) plus **More** (`🎓 Academy`, `⚙️ Settings`, and role-gated top-level `👑 Admin`), reducing top-level clutter and ensuring only the active page executes per rerun.
  - Added a compact mobile-only top quick-bar (`🏠 Home`, `💸 Ledger`, `➕ Add`, `📈 Portfolio`) on screens `<= 768px` paired with Streamlit's native hamburger sidebar, responsive 2-up KPI grids, 44px touch targets, and native dark theme in `.streamlit/config.toml`.
- **1-Tap Global Quick-Add & Unified Scope Bar (`ui.py`):**
  - Added a global `@st.dialog` (`open_add_transaction_dialog`) accessible from the sidebar, mobile quick-bar, Home, and Transactions Ledger with `Save` and `Save & Add Another` actions.
  - Replaced duplicate FY/month/visibility pickers with a single compact **Scope Bar** (`st.session_state["scope"]`) featuring `◀ ▶` month navigation synchronized across all pages.
  - Added `🏠 Home` executive dashboard (`views/home.py`) surfacing This Month Cash Flow KPIs, 4 Quick Action chips, conditional Needs Attention alerts, Spending Mix donut, Recent 5 transaction cards, 6-Month Cash Flow trend, and Net Worth & Health Score summary.
- **Consolidated Daily Workflows:**
  - **Transactions (`views/transactions.py`):** Consolidated 6 legacy tabs into 3 clean pills (`📅 Ledger`, `📤 Import`, `🧹 Clean up`), defaulting to mobile-friendly transaction cards with an explicit `✏️ Edit / Bulk Entry` toggle for `st.data_editor`.
  - **Budgets & Goals (`views/budgets.py`):** Replaced the 125-widget budget adjuster (25 categories × 5 widgets) with an over-budget-first progress view and a single `st.data_editor` allocation table with 3 smart presets (`50/30/20`, `Match Last FY`, `Cut 10%`).
  - **Portfolio (`views/portfolio.py`):** Merged AI Strategist chat into the `🧭 Advisor` view, made duplicate scanning strictly on-demand, and deferred benchmark trend fetching until chat submission.
  - **Tax & Income (`views/tax_income.py`):** Added a visual 4-step guided stepper (`1. Income → 2. Deductions → 3. Capital Gains → 4. Tax Summary`) with on-demand passive income detection.
- **Hybrid Reporting & Central Reports Hub (`reports_engine.py`, `views/reports.py`):**
  - Added a dedicated `📑 Reports` hub (`📄 Statements`, `🩺 Health Report`, `📦 Exports`) supporting on-demand HTML/PDF and Excel generation across all 6 core reports: **Monthly Statement**, **FY Annual Summary**, **Portfolio Valuation Statement**, **Tax Liability Summary**, **Debt & Amortization Schedule**, and **360° Financial Health Audit**, alongside contextual download shortcuts inside individual modules.
- **Performance & Caching Overhaul (`data_layer.py`):**
  - Introduced `@st.cache_data(ttl=120)` cached read facade with automatic cache invalidation on writes (`invalidate_data_cache()`) and proper sandbox dispatch.
  - Cached Yahoo Finance market regime lookups (`@st.cache_data(ttl=3600)`) in `algo_advisor.py` and flattened 4th-level nested tabs into expanders.
  - Changed `financial_report.py` so HTML & `openpyxl` Excel artifacts are built strictly on-demand when clicking Generate rather than on every rerun.
  - Removed `importlib.reload()` calls in `views/retirement.py`.

### Fixed — Tax Dividend Ticker Lookup & Sandbox Investments Schema
- **Tax Passive Dividend Lookup (`tax_engine.py`):** Fixed `derive_investment_income()` to pass `description`/`resolved_name` instead of broker `platform` to `_fetch_equity_dividend()`, and added a 1-hour in-memory TTL cache to prevent repeated `yfinance` calls.
- **Sandbox Mode Parity (`sandbox_data.py`, `data_layer.py`):** Updated `sandbox_get_user_investments_df()` to include the complete `database.get_user_investments_df()` schema (`investment_type`, `platform`, `investment_amount`, `returns_pct`, `unrealized_gain`, `description`, `resolved_name`, `market_cap`, `sector_segment`) while preserving legacy compatibility columns, and gated `cached_get_all_financial_years()` for sandbox mode.
- **Unit & UI Verification (`test_app.py`):** Added `test_mobile_ux_modules_and_reports_engine` verifying all 12 view modules, month filtering, all `reports_engine` generators, and sandbox investment schema parity; verified all 34 view/sub-pill states via Streamlit `AppTest`.

## v1.17.2 (2026-11-16)
### Fixed — Turso Remote Database Unreachable Error (`'result'`) & Permanent Fallback Lockout
- **Root Cause:**
  1. Legacy `libsql_client` uses Turso's `/v1/execute` HTTP endpoint (`libsql_client/http.py`) and only checks `if not resp.ok`. When Turso returned an HTTP 200 JSON error payload (`{"message": ..., "code": ...}`) without a `"result"` key (such as on cold-start glitches or query errors), `libsql_client` raised `KeyError('result')`, whose string representation is literally `'result'`.
  2. In `database.py`, `LibSQLCursorWrapper.execute` did not retry `KeyError('result')` and treated *any* execution exception as a fatal transport error via `disable_turso(str(e))`, permanently setting `_turso_disabled = True` for the entire server process and causing every subsequent request and `check_turso_connection()` call to report `Turso Remote Database Unreachable ... 'result'` on local SQLite.
  3. Each `get_connection()` call previously spun up a new `libsql_client` `aiohttp` + thread executor and `seed_sample_data_if_empty()` queried `SELECT COUNT(*) FROM expenses` on every rerun.
- **Fix:**
  - Implemented `TursoPipelineClient` in `database.py` targeting Turso's modern Hrana v2 HTTP API (`/v2/pipeline`) over a pooled `requests.Session` (with `urllib.request` fallback), removing the `KeyError: 'result'` failure mode, eliminating per-query TLS/thread-spawning overhead, and batching `executemany` (`insert_expenses`, `batch_set_category_budgets`) into single `/v2/pipeline` requests.
  - Separated `TursoQueryError` (SQL-level errors, which propagate without disabling Turso) from `TursoTransportError` (network/server errors), and added retry + clear error formatting for `KeyError('result')`.
  - Replaced permanent process-wide `_turso_disabled` lockout with a 60-second automatic recovery cooldown (`_turso_disabled_until`) and added a `🔄 Retry Turso Cloud Connection` button to the warning banner in `app.py`.
  - Added `_SEED_CHECKED` process guard on `seed_sample_data_if_empty()` to avoid redundant `SELECT COUNT(*)` queries on every rerun, and added `requests>=2.31.0` to `requirements.txt`.
- **Unit Tests:** Expanded `test_turso_error_fallback_resilience` in `test_app.py` to test transient `KeyError('result')` retry recovery, persistent `KeyError('result')` human-readable error messaging, `TursoQueryError` non-disabling behavior, `TursoPipelineClient` v2 encoding/decoding, and cooldown auto-recovery.

## v1.17.1 (2026-11-09)
### Fixed — `KeyError: "Month_Year"` Crash & Accidental Sandbox Override for Users with DOB Set
- **Root Cause:** 
  1. In `app.py` (line 464), an `if st.session_state.get("is_sandbox_mode", False):` check had been accidentally replaced by `if current_user.get("dob"):`, causing any logged-in user with a Date of Birth configured in their profile to have `get_expenses_df`, `get_user_investments_df`, `get_budget_status`, and write functions silently overwritten with `sandbox_data` mocks!
  2. Furthermore, `sandbox_get_expenses_df` in `sandbox_data.py` did not populate the derived `Month_Year`, `Month_Key`, `Year`, `financial_year`, `quarter`, `half_year`, or `transaction_type` columns. When `app.py` (line 601) sorted `df_raw_for_months` by `expense_date` and indexed `df_sorted_m["Month_Year"]`, pandas raised `KeyError: 'Month_Year'`.
- **Fix:**
  - Restored the `if st.session_state.get("is_sandbox_mode", False):` guard in `app.py` so real users with a Date of Birth set always query and persist against the real database instead of sandbox mock data.
  - Updated `sandbox_get_expenses_df` in `sandbox_data.py` to match the full `database.get_expenses_df` signature and schema (`Month_Year`, `Month_Key`, `Year`, `financial_year`, `quarter`, `half_year`, `transaction_type`).
  - Added defensive fallback derivation of `Month_Year` from `expense_date` in `app.py` whenever `"Month_Year" not in df.columns` before indexing.
- **Unit Tests:** Expanded `test_monthly_view_and_transaction_type_handling` in `test_app.py` to verify `sandbox_get_expenses_df` schema completeness and ensure `app.py` strictly gates sandbox overrides behind `is_sandbox_mode`.

## v1.17.0 (2026-11-09)
### Fixed — Household Scoping Bug in Manage Records & Expense Analysis
- **Root Cause:** In **Transactions → Manage Records** (`tx_tab_manage`), the duplicate detector, and the **Insights & Analytics** itemized expense list, `get_expenses_df()` was invoked without passing `family_id`. As a result, the query defaulted to `family_id=1`, causing users in non-primary households to either see records belonging to household 1 or fail to see their own records.
- **Fix:** 
  - Passed `family_id=user_family_id` to all `get_expenses_df` calls in `app.py`.
  - Updated `database.get_expenses_df` to properly handle `transaction_type="All"` or `None` so queries fetch all transaction types (both Income and Expense) without returning empty result sets.
  - Enhanced `database.get_expenses_df` with `Month_Key` (`YYYY-MM`) for reliable chronological sorting across month boundaries.
  - Updated `database.update_expenses_df` to include `transaction_type` in the SQL `UPDATE` statement, allowing inline editors to reclassify transactions between Expense and Income.

### Added — Monthly Transactions & Net Savings View (`📅 Monthly View` Tab)
- **New Tab Under Transactions:** Placed a prominent `📅 Monthly View` as the first tab under **💸 Transactions** (`tx_tab_monthly`) in `app.py` via `monthly_view.py`.
- **Top Financial Summary Cards:** When any month is selected, a top-level summary strip displays:
  - 💵 **Total Income**: Aggregated from logged income transactions or configured recurring income sources.
  - 💸 **Total Expenses**: Sum of all categorized expense outflows for the month.
  - 💰 **Net Savings**: `Income - Expenses` with dynamic green surplus / red deficit indicators.
  - 📈 **Savings Rate (%)**: Percentage of monthly income retained, accompanied by contextual savings benchmark feedback.
  - 🧾 **Transaction Count**: Total records for the month with income source breakdown attribution.
- **Multi-View Filter:**
  - `All Transactions`: Complete monthly ledger showing both inflows and outflows.
  - `Income`: Inflow transactions for the selected month.
  - `Expenses`: Outflow transactions for the selected month.
  - `Net Savings`: Cash Flow Bridge waterfall chart (Plotly) comparing Income vs Top 5 Expense Categories vs Net Savings, side-by-side cash flow breakdown table, 50/30/20 benchmark evaluation, and dedicated Net Savings summary CSV export.
- **Inline Editing & Batch Operations:** Interactive `st.data_editor` allowing inline editing of Date, Type (`Expense` / `Income`), Category (including all expense and income categories), Description, Amount, and Visibility. Includes single-click `💾 Save Changes`, dynamic row additions, and `Delete?` checkbox batch removal.
- **Direct Exporting:** One-click `📥 Export to CSV` button for any active view filter with standardized filenames (`Transactions_{YYYY-MM}_{Filter}.csv`).
- **All Historical Months Discovery & Cross-FY Navigation:** 
  - In `monthly_view.py`, queried transactions across `fy="All FYs"` by default so that all earlier months (such as January, February, March 2026, May 2025, and April 2024) are immediately visible and navigable in the Month selector without being hidden behind the current Financial Year filter.
  - Added a dedicated "Filter Months by FY" selector in the Monthly View header and displayed the matching Indian Financial Year tag (`sel_month_fy`) alongside each month label (e.g. `March 2026 (FY 2025-26)`).
  - Fixed alphabetical month string sorting in `app.py` (sidebar month filter, Danger Zone, and Insights & Analytics) to strict chronological sorting descending by `expense_date`.
  - Added an in-tab FY scope switcher in **Manage Existing Records** (`tx_tab_manage`) to allow switching between the selected FY and all historical records directly.
- **Quick-Add Entry & NameError Fix:** Dedicated expander to log new Income or Expense entries directly into the selected month. Resolved a `NameError` where `today` was referenced before local initialization in `monthly_view._render_transactions_table_and_editor`.
- **Unit Tests:** Added `test_monthly_view_and_transaction_type_handling` to `test_app.py` verifying `transaction_type="All"` filtering, type reclassification, and net savings calculations. All test suite assertions pass cleanly.

## v1.16.1 (2026-11-09)
### Fixed — LibsqlError Crash on Turso Cloud Database Server Errors / Cold Starts
- **Root Cause:** When running on Streamlit Cloud with Turso configured via `libsql_client`, transient cloud server issues (such as `HTTP 500`, `502`, `503 Service Unavailable` on database cold boot, or `429` rate limits) caused `cursor.execute()` during `init_db()` to raise `LibsqlError: Server returned HTTP status {resp.status}, SERVER_ERROR`. Because `init_db()` ran unhandled at application startup and fired dozens of sequential HTTP queries on every single Streamlit script rerun, any remote glitch crashed the entire application with a red error screen.
- **Fix:**
  - **Transient Retry Engine:** Added automatic retry logic with exponential backoff (up to 3 attempts) in `LibSQLCursorWrapper.execute` to gracefully absorb momentary 5xx/429 responses and cold-start wake-up lag.
  - **Graceful Fallback to Local SQLite:** Wrapped `init_db()` and `seed_sample_data_if_empty()` so that if Turso cannot be initialized or fails, the application automatically catches the error, sets `_turso_disabled = True`, logs the reason, and initializes local SQLite (`data/expenses.db`). This allows the app to load normally and display the built-in warning banner (`⚠️ Turso Remote Database Unreachable`) instead of halting.
  - **Startup Lifecycle Caching:** Cached schema initialization via `_DB_INITIALIZED` so `init_db()` only executes once per process rather than firing 40+ DDL/PRAGMA network requests on every user interaction.
- **Unit Tests:** Added `test_turso_error_fallback_resilience` to `test_app.py` to ensure simulated Turso `LibsqlError` exceptions cleanly trigger local SQLite fallback without raising.

## v1.16.0 (2026-10-28)
### Added — Comprehensive Financial Health Status & Customisable Wealth Report
- **5-Pillar Financial Health Scoring Engine:** Implemented `compute_financial_health()` in `financial_report.py`, providing a 360° diagnostic score (0–100) and rating (Excellent / Good / Fair / Needs Action) across five pillars: Savings Rate, Emergency Runway, Debt Burden (DTI), Net Worth & Solvency, and Investment Diversification.
- **Deep Investment Portfolio Audit:** Integrated with the Risk-Budgeted Core-Satellite algorithmic model to provide holding-level actions (HOLD, BUY, TRIM, REVIEW), asset allocation drift analysis, and concentration risk monitoring.
- **Debt & Cashflow Analysis:** Computes Debt-to-Income (DTI) and Debt-to-Asset ratios, active loan amortization schedules, emergency fund adequacy (in months), and savings rate metrics.
- **User Customization Controls:** Users can tailor the generated report by toggling specific sections (Executive Summary, Net Worth Balance Sheet, Investment Audit, Debt Schedule, Cash Flow, Strategic Action Plan), customizing report title and personal cover notes, and choosing between holding-level granularity or summary view.
- **Dual Export Formats & Live Preview:**
  - **Print-Ready / PDF Report (`.html`):** Executive-styled HTML document with modern typography and `@media print` CSS for one-click browser printing/saving as clean A4 PDF.
  - **Multi-Tab Excel Workbook (`.xlsx`):** Formatted Excel workbook using `openpyxl` with tabs for Executive Summary, Holdings Audit, Debt Schedule, and Strategic Action Plan.
  - **In-App Live Preview:** Interactive preview toggle inside Wealth Planner → Net Worth Overview (`wp_tab_nw`).
- **Unit Tests:** Added `test_financial_health_report_and_customization` to `test_app.py` verifying metric bounds, pillar weights, customizable HTML section inclusion, and Excel workbook generation.

## v1.15.1 (2026-10-28)
### Fixed — Interactive Database Log KeyError on Missing Columns
- **Root cause:** In the **Interactive Database Log, Edit & Delete Manager** (`sa_tab1`), `expenses_table[cols_to_show]` unconditionally indexed columns like `source_note` which may be absent in existing database schemas, causing pandas to crash with `KeyError: "[...] not in index"`.
- **Fix:** Safely filtered `cols_to_show` and corresponding `column_config` dynamically to only columns that actually exist in the table. Added automatic `source_note` column migration in `database.init_db()` and safeguarded the inline editor.
- **Unit Tests:** Added `test_interactive_db_log_column_safeguards` in `test_app.py`.

### Added — Auto-Calculate Age from Date of Birth & Role-Based DOB Permissions
- **Auto-Calculated Age:** In the **👤 User Profile Settings** tab, Age is auto-calculated directly from Date of Birth and rendered as a read-only, non-editable field across all user roles to prevent manual discrepancies.
- **Admin & Super Admin DOB Edit Capability:** Date of Birth is unlocked and fully editable by Admins (`role == "Admin"`) and Super Admin (`username == "admin"` or `role == "Super Admin"`). When an Admin updates their Date of Birth, Age is automatically recalculated from the new date and both fields are saved to the database and updated in session state.
- **Member DOB Safeguard:** For regular Members, Date of Birth remains locked (`disabled=True`) once initially set to prevent accidental changes.
- **Unit Tests:** Updated `test_auto_calculate_age_and_lock_dob` in `test_app.py` verifying auto-calculated age accuracy, regular Member DOB locking, and Admin/Super Admin DOB editing with automatic age recalculation.

## v1.15.0 (2026-10-27)
### Added — Risk-Budgeted Core-Satellite Algorithmic Wealth Advisor
- Integrated the quantitative **Risk-Budgeted Core-Satellite Algorithmic Model** into the **Investments → Advisor** sub-tab (`algo_advisor.py`).
- **Profile-Driven Tiers:**
  - **Tier 1 (Low Risk, 9%–10% Target Return):** 65% Debt/Bonds/G-Secs, 15% Gold (SGB/ETF), 20% Large-Cap Equity. Algorithmic trigger freezes equity purchases if Nifty drops >10% from 52-week peak.
  - **Tier 2 (Moderate Risk, 10%–12% Target Return):** 50% Equity (35% Large-Cap Index + 15% Flexi-Cap), 35% Debt & Arbitrage, 15% Gold. Algorithmic trigger monitors 200-DMA; below 200-DMA, equity inflows are halved and parked in arbitrage funds.
  - **Tier 3 (High Risk, 12%–15% Target Return):** 75% Equity (40% Large-Cap + 20% Factor/Momentum + 15% Mid/Small-Cap), 10% Gold, 15% Opportunistic Liquid Cash. Triggers tranche deployment (5% per 3% drop) on 7%–10% flash corrections and guards against India VIX spikes (≥22).
- **Executive Summary & Holding-Level Action:** Provides an algorithmic Executive Summary with clear **HOLD**, **BUY**, **SELL / TRIM**, or **REVIEW** decisions for every portfolio holding, dynamic drift rebalancing (>5%), and monthly SIP allocation routing.
- **Automated Tests:** Added `test_algo_advisor` to `test_app.py` covering tier selection, holding classification, allocation drift, regime triggers, and edge cases.

## v1.14.0 (2026-10-25)
### Added — Database-Driven Fallback When AI Is Busy
- New `academy_fallback.py`: when Gemini is unavailable (503 / quota / timeout / network), the Financial Academy automatically switches to multiple-choice questions built from the user's own data (income, expenses, top spending category, debt, portfolio mix) with rule-based scoring into Beginner / Intermediate / Advanced, persona and summary. Falls back to generic wording where the user has no data.
- Learning-path generation falls back to a rule-based course built from curated resources, the user's knowledge level, location and interests (adds a foundation module for beginners / high debt).
- UI shows a notice when fallback content is used; AI is used whenever available. New `ai_errors.is_service_unavailable()` decides when to switch (missing/invalid API key still shows its own message).
- Test: `test_academy_fallback`.

## v1.13.2 (2026-10-25)
### Changed — User-Friendly AI Error Messages
- New `ai_errors.friendly_gemini_error()` converts raw Gemini/Google API exceptions into short plain-language messages (service busy / 503, usage limit / 429, invalid API key, timeout, network, blocked content, generic). The raw error JSON is no longer shown to users; it is only printed to the server log.
- Applied to the Financial Academy assessment and learning-path generators and the portfolio "Optimize" panel.
### Fixed
- The portfolio "Generate Replacements" action imported a non-existent `gemini_helper` module; it now uses `academy_assessment.get_gemini_client`.
- Test: `test_friendly_gemini_errors`.

## v1.13.1 (2026-10-24)
### Fixed — Option B Retirement Age / Expenses Stuck on Old Values
- **Root cause**: the Option B "Extracted Living Expense / Healthcare Buffer / Target Retirement Age" fields are keyed widgets; Streamlit ignores `value=` once a key has session state, so they stayed frozen on the first values shown (e.g. age 62) even after the vision text was edited. They are now re-seeded from the parsed text whenever the text (or profile age) changes, while manual tweaks are kept until the text changes again.
- The top "Desired Retirement Age" input is now labelled Option A and disabled when Option B is selected, so it can no longer be mistaken for the age in use.
### Added — Richer free-text understanding
- "X from YEAR for N years" recurring milestones (e.g. "7 lakhs from 2027 for 6 years" → 6 annual outlays).
- Compound clauses ("… and one time cost of 50 lakhs at 2035") are split; one-time costs get a clean "One-Time Expense" label.
- "standard expenses / getting older / ageing" now adds the ₹25,000/mo healthcare buffer.
- Family members ("son age 22, daughter age 17", typo tolerant) are detected and surfaced as planning suggestions.
- Test: `test_retire_at_55_statement_parsing`.

## v1.13.0 (2026-10-24)
### Changed — Investments UI Declutter & Retirement Planner Promotion
- **Investments split into 4 sub-tabs** (KPI header + Sync/Add actions stay always visible): 📊 Overview, 💼 Holdings, 🧭 Advisor, 🎯 SIP Planner.
  - **Overview**: one large breakdown chart with a selector (Asset Type / Market Cap / Sector / Platform) beside a Top Holdings chart, followed by a "Needs Attention" area (concentration alerts, Playbook, Movers & Shakers, optimizer) and projected passive income.
  - **Holdings**: grouped summary, full editable grid, and a single "Maintenance" expander for delete-by-ID, Delete All (now guarded by a confirmation checkbox) and duplicate finder.
  - **Advisor**: AI Portfolio Review plus Rebalance / Deploy New Money.
  - **SIP Planner**: SIP allocation, projections and AI wealth advisory.
- **Add / Import Holdings is now a modal dialog** (`st.dialog`) with "Import from Statement" and "Manual Entry" tabs, opened from a header button (falls back to an expander on older Streamlit).
- **Retirement Planner promoted to its own top-level Wealth tab** (🏖️ Retirement). Age and monthly investment are read from the SIP Planner inputs.
- **Fixed**: removed an expander nested inside an expander in the holdings editor (disallowed by Streamlit).
- **Requirements**: `streamlit>=1.37.0` (required for `st.dialog`).

## v1.12.3 (2026-10-21)
### Fixed — Option B Free-Text Selection Persistence & Strict Data Isolation
- **Option B Mode Reset Bug Fix**: Resolved a critical Streamlit widget state defect where `st.radio(..., index=default_choice_idx, key=...)` dynamically re-evaluated `default_choice_idx` to `0` whenever table data was present. When users selected Option B and clicked "🔮 Calculate Retirement Corpus", Streamlit's script rerun forced the widget back to index `0`, causing the app to silently execute with Option A data. Removed dynamic `index` forcing and stabilized the selector state using a persistent key.
- **Top-Level Mutually Exclusive Form Rendering**: Moved the mode selector to the top of the Retirement Planning inputs section. The interface now conditionally renders *only* the input form corresponding to the active mode:
  - **Option A Form**: Renders the One-Time Milestone Table editor and baseline living/recurring expense number inputs. Option B free-text is completely unrendered and suppressed.
  - **Option B Form**: Renders the Free-Text Vision text area, interactive confirmation/tweak fields for detected monthly living expenses (e.g., ₹1,75,000/mo) and healthcare buffers (₹25,000/mo), and an expandable extracted milestones table. Option A table inputs are completely unrendered.
- **Strict Single-Source Parameter Routing**: Guaranteed that when Option B is selected:
  - `calc_base_living_exp`, `calc_recurring_exp`, `calc_user_age`, `calc_ret_age`, and `active_milestones` originate strictly from the natural language vision statement and its confirmed fields. Option A table rows and number inputs are 100% ignored.
  - Conversely, when Option A is selected, `active_user_context` is emptied and `ignore_free_text_overrides=True` is enforced, preventing free text from overriding table data.
- **Active Calculation Mode Badge**: Added a prominent badge banner above the retirement plan metrics and cash flow views showing `📌 Active Plan Source: Option B (Free-Text Vision)` or `Option A (Structured Columns)` with calculation timestamp.
- **Unit Testing**: Added `test_option_b_full_resolution` to `test_app.py` confirming that entering data into Option A and then executing Option B correctly isolates Option B data, preserving detected age (53), living expense (₹1,75,000/mo), healthcare buffer (₹25,000/mo), and all 5 parsed milestone expenses without contamination from Option A.

## v1.12.2 (2026-10-21)
### Added — Explicit "OR" UI & Mutual Exclusivity for Retirement Inputs
- **Prominent Visual "⚡ OR ⚡" Separator**: Placed a high-visibility badge and divider between the structured data entry columns (Milestone Table & Expense Inputs) and the Natural Language Free-Text Vision Statement, making the distinction explicit in the Retirement Planner UI.
- **Strict Mutual Exclusivity Selection**: Implemented an explicit source selection control (`st.radio`) offering:
  - `📋 Option A: Structured Data Entry Columns (Milestone Table & Expense Inputs)`
  - `💬 Option B: Natural Language Free-Text Vision Statement`
- **Enforced Single-Source Engine Execution**: Updated calculation flows in `app.py` and `investment_planner.py` (`generate_detailed_retirement_expense_plan`) to ensure only the selected input source is utilized:
  - When **Option A** is active: Uses table milestones and manual living/recurring expense inputs; free-text milestones, cost-of-living overrides, and medical buffers are completely bypassed (`ignore_free_text_overrides=True`).
  - When **Option B** is active: Uses natural language parsed milestones, detected living expenses, medical buffers, and age; table entries and structured recurring inputs are completely bypassed.
  - Multi-source merging is avoided so calculations always use only one source at a time.
- **Unit Testing**: Added `test_mutual_exclusive_expense_sources` to `test_app.py` ensuring Option A strictly suppresses free-text overrides and Option B strictly uses parsed text goals.

## v1.12.1 (2026-10-21)
### Fixed — Cost of Living Extraction & Numbered Bullet Point Isolation
- **Numbered Bullet List Prefix Isolation**: Fixed an issue where bullet numbers (such as `1. ` in `1. cost of living 150,000` or `1. monthly living: 150,000`) were captured as `1.0` by the reverse regex, which subsequently clamped the baseline living expenses to `₹1,000/mo`. Added bullet prefix stripping (`clean_text = re.sub(r"(?:^|[\n\r;.]|\b)\s*(?:\(?\d{1,2}\)|\d{1,2}[.)])\s+", " ", raw_text)`) and ensured bare numbers below 1,000 without denominations are never misidentified as monthly living expenses.
- **Comprehensive Cost of Living Regex Expansion**: Added broad forward and reverse pattern support covering `cost of living (is/at/of/:)`, `living expense(s)`, `living cost(s)`, `household expense(s)`, `monthly living`, `monthly budget`, `150,000 a month`, `150,000/month`, `150,000/mo`, `1.5L / mo`, and `150k a month`.
- **Expense Baseline Safeguards & State Key**: Added `key="ret_base_living_expense"` to the Streamlit `number_input` widget to preserve user input across reruns, and implemented baseline safeguards ensuring `calc_base_living_exp` never falls back or clamps to `₹1,000/mo`.
- **Unit Testing**: Added `test_cost_of_living_variations_and_bullet_prefix_isolation` to `test_app.py` validating 22 variations of cost of living statements, confirming accurate extraction of ₹1,50,000 and full inflation surge compounding.

## v1.12.0 (2026-10-21)
### Added — Free-Text Retirement Milestones & Table Conflict Override
- **Natural Language Parameter Extraction (`extract_free_text_parameters`)**: Automatically parses free-text retirement vision statements for:
  - User's age (e.g., "I am 53 now", "turning 53")
  - Monthly living expenses (e.g., "monthly expense of 1.75 lakhs", "1.75L monthly")
  - Standard healthcare and medical contingency buffer (e.g., "add standard medical expense required" -> ₹25,000/mo buffer)
  - Multi-year recurring milestone expenses (e.g., "fixed expense of 7 lakhs a year starting 2027 for daughters education" -> 4 annual installments of ₹7L across 2027-2030)
  - Single-year milestone outlays with target years or ages (e.g., "additional marriage expense of 50 lakhs in 2035" -> ₹50L at age 62 in 2035)
- **Milestone Conflict Resolution Prompt**: If data is present in both the One-Time Milestone Table editor and parsed from the Free-Text Vision, the user is presented with an interactive selector asking which should override:
  - 📝 *Free-Text Vision Overrides Table*
  - 📋 *Table Overrides Free Text*
  - 🔀 *Merge Both (Combine Table + Free-Text Milestones)*
- **Source Tracking in Milestone Breakdown**: Retains `"Retirement Vision (Free Text)"` vs `"One-Time Milestone Table"` so users clearly see where each milestone originated in the breakdown table and roadmap.
- **Post-Retirement Milestone Outlays Earmark**: When milestone expenses occur after desired retirement age (e.g. child's marriage in 2035 when retiring at 60), the model calculates an earmarked reserve required at retirement age so that the 4% Safe Monthly Withdrawal rate for living expenses is protected.
- **Strategic Milestone & Financial Roadmap Cards**: Added dedicated proactive guidance cards addressing education fund de-risking into short-duration debt/arbitrage by 2027, child's marriage hybrid glide path to 2035, emergency reserves (₹10.5L+), and ₹1 Crore Super Top-up health insurance.
- **Unit Tests**: Added comprehensive test coverage in `test_app.py` validating regex extraction, milestone year/age calculations, inflation adjustments, and post-retirement reserve calculations.

### Fixed
- **Streamlit Cloud In-Memory Module Cache Hotfix**: Added an explicit `importlib.reload(investment_planner)` check and an infallible `_safe_extract_free_text_parameters` fallback in `app.py` to prevent `AttributeError` when running on persistent Streamlit Cloud container processes.
- **Safe Import for Pydantic**: Added graceful fallback for `pydantic.BaseModel` in `investment_planner.py` to prevent import failures in slim environments.
- **Database Function Signature**: Fixed missing `resolved_name` parameter in `insert_investment` within `database.py`.

## v1.11.0 (2026-09-14)
### Added & Fixed
- **Multi-Document Income Auto-Extraction**: Added a new tab under "Add New Income Source" allowing users to upload multiple tax documents (Form 16, Form 26AS, AIS). The system automatically parses these files, extracts salary and other incomes, and presents them in a review grid where the user can accept, edit, or reject the extracted entries.
- **AIS PDF Passive Income Extraction**: `_parse_ais_pdf` now extracts Salary (TDS-192), Dividend, Rent, and Interest from the AIS PDF instead of just Capital Gains.
- **Interactive AIS Auto-Fill**: After uploading an AIS PDF, users are presented with a grid of extracted passive income streams and a button to instantly inject them into the tax computation.
- **Salary Cross-Check UI**: Analyzes the salary extracted from the AIS PDF and compares it to the user's declared profile salary. Automatically calculates the discrepancy and provides a "➕ Append Missing Salary to Profile" button to add an adjustment row directly to the database.
- **Regex Fix for Capital Gains**: Fixed a bug where numbers with exactly four digits and no commas (like `1610`) were only partially extracted, leading to incorrect capital gains totals.
- **Tailored Investment Course**: Overhauled the Library & Courses tab into an interactive module where users specify knowledge level, location (Local/International), and specific topics of interest (Mutual Funds, Stocks, Real estate, etc.) to generate a bespoke curriculum with AI.
- **Income Breakdown UI**: Added a "View Income Breakdown" expander in Tax Planner to clarify where "Gross Slab Income" is derived from, making it transparent when Capital Gains (STCG) are being added to the slab income.
- **Other LTCG Tax Fix**: Fixed a bug where 'Other LTCG' was erroneously added to slab income. It is now correctly taxed at a flat 12.5%.
- **AIS PDF Debug Mode**: Modified `_parse_ais_pdf` to unconditionally expose raw parsed text to the UI to aid in debugging layout extraction issues.

## v1.10.0 (2026-09-14)
### Added — Grouped Category Budget Adjuster
- **8 logical category groups** in Budget & Goals: Food & Kitchen, Home & Utilities, Transport & Travel, Education & Growth, Health & Wellness, Lifestyle & Leisure, Other, and Debt & Liabilities.
- **Collapsible expanders**: Each group is a collapsible section showing group subtotal in the header (monthly + annual). Expands automatically if budget > 0.
- **Colour-coded accent bars**: Each group has a unique colour stripe for visual distinction.
- **Sub-categories inside groups**: Related categories (e.g., Groceries, Vegetables & Fruits, Milk & Dairy, Dining) are now visually nested under their parent group.
- **No database changes**: Grouping is display-only. The flat `EXPENSE_CATEGORIES` list and all DB schemas remain unchanged.
- **New config exports**: `CATEGORY_GROUPS` and `GROUP_COLOURS` added to `config.py` for reuse across the app.

## v1.9.1 (2026-09-12)
### Added — Multi-File Upload in Expense Statement Parser
- **Batch upload**: Users can now select and upload multiple files at once (PDFs, Excel, CSV, and images all in one batch).
- **Progress bar**: A live progress indicator shows which file is currently being parsed (`Parsing 2/5: statement_aug.pdf…`).
- **Per-file status**: Success (✅), warning (⚠️), or error (❌) messages shown for each individual file.
- **Merged review table**: All extracted transactions from all files are combined into a single review table with a new **"Source File"** column so users can see which file each row came from.
- **Image grid preview**: When multiple images are uploaded, thumbnails display in a responsive 3-column grid.


### Added — Image / Photo Scanning in Import Statement
- **Image format support**: The AI Statement Parser now accepts JPEG, JPG, PNG, WebP, BMP, TIFF, GIF, and HEIC files alongside the existing PDF/Excel/CSV.
- **Use cases**: Scan photos of receipts, screenshots of UPI transactions, credit card bills, or any financial document captured as an image.
- **Gemini Vision mode**: Images are sent as base64 inline_data to Gemini (vision), which performs OCR and extracts transactions automatically — no external OCR library needed.
- **Image preview**: When an image is uploaded, a live preview is displayed below the uploader before parsing.
- **Routing logic**: Image uploads always route through the AI parser (skip template import). PDF/Excel/CSV routing remains unchanged.
- **Investment parser**: Also updated to accept image formats for portfolio/broker statement photos.
- **Prompt updated**: Gemini prompt now explicitly instructs handling of photos/screenshots of statements, receipts, and bills.

### Fixed — UX: In-tab branding banners replaced with slim headers
- Removed all full-width image banners from Dashboard, Insights, and Academy tabs that forced unnecessary scrolling.
- Replaced with single-line (36px) gradient header bars — zero scroll overhead while maintaining brand presence.

## v1.8.1 (2026-09-12)
### Added — FinCompass Brand Identity
- **4 brand images generated** and saved to `/assets/`: `brand_hero.jpg` (16:9 compass), `brand_360.jpg` (orbital rings), `brand_ai.jpg` (AI insights portrait), `brand_journey.jpg` (life-stage journey).
- **Login screen**: Full-width `brand_hero.jpg` banner above auth form. Redesigned header to gradient gold/teal with compass emoji.
- **Sidebar**: Replaced generic rupee icon URL with local `brand_360.jpg` orbital image + gradient "FinCompass" wordmark.
- **Dashboard — First-login onboarding**: 3-column carousel on first visit (`login_count == 1`) showing all three brand images with feature captions (AI Insights · 360° View · Every Life Stage).
- **Dashboard — Returning user welcome** (visits 2–5): Two-column warm welcome banner with `brand_journey.jpg` thumbnail.
- **Insights & Analytics tab**: Slim `brand_ai.jpg` header strip with contextual tagline.
- **Financial Academy tab**: Full-width `brand_journey.jpg` + branded intro card before academy content.
- **Settings → new "ℹ️ About" tab**: Hero image + 2-column brand story (mission, key capabilities, 360 image) + full-width journey image footer.
- **Email (email_utils.py)**: Upgraded from plain-text to rich HTML. Includes inline base64 `brand_hero.jpg` header, gradient OTP card, branded footer with "AI-Powered · 360° Wealth View". Falls back gracefully if image not found. Keeps plain-text fallback for all email clients.

## v1.8.0 (2026-09-12)
### Changed — Wealth & Planning Tab: Complete UX Redesign
- **Removed 3-level tab nesting**: The old `Wealth & Planning → Budget & Wealth (wrapper) → Smart Advisor → inner tabs` structure has been eliminated entirely.
- **5 flat top-level tabs** now replace the previous 5 nested sub-tabs:
  - `💰 Net Worth Overview` — New dashboard showing assets-vs-liabilities bar chart, portfolio mix donut, goals progress preview, and 3 quick-action shortcut cards.
  - `🎯 Budget & Goals` — Combines budget allocator, budget performance, and savings goals (shown as 2-column progress cards instead of a buried expander). Savings goals now have inline ➕ contribution and ⚙️ manage via `st.popover`.
  - `📈 Investments` — Merged the old Holdings Tracker and SIP Planner into one tab. Added **AI Portfolio Review** button at the top (was previously buried at the bottom of a long scroll). Rebalance Advisor and Deploy New Money merged into a single toggled expander (eliminates one full tab). Distribution charts appear before the editable holdings grid.
  - `🏦 Debts & EMIs` — No functional change; form layout tightened. Pay/Edit/History consolidated into a single `st.expander` per loan.
  - `🧾 Tax Planner` — **Promoted from 3 levels deep to a top-level tab**. Previously: Wealth → Smart Advisor → Income & Tax Planner tab. Now directly accessible.
- **Net Worth KPI strip** added at the top of the entire tab (above all sub-tabs): Portfolio Value · Unrealised Gain/Loss · Total Debt · Net Worth · Savings Rate.
- **Target Allocation sliders moved inline** — no longer placed in `st.sidebar` (which breaks when sidebar is collapsed).
- **SIP planner retains link-to-portfolio toggle** and now shows the Blended CAGR metric.
- **Retirement Planner** remains in its own expander inside the Investments tab.


## v1.7.6 (2026-09-01)
### Fixed
- **AIS PDF parsing failure and syntax error** — Fixed a severe syntax corruption in `tax_engine.py` where `_parse_ais_json` and `_parse_ais_pdf` blocks were mangled together, causing the engine to fail.
- **AIS PDF missing capital gains** — Fixed a bug in `_parse_ais_pdf` where an early return statement prevented the engine from executing the fallback/legacy pattern matches (`_AIS_PDF_PATTERNS`), which caused it to incorrectly report that capital gains figures could not be found for certain PDF formats even when the data was present.
- **AIS PDF robust value extraction** — Enhanced the number extraction logic (`_first_amt`) and regex patterns in `_parse_ais_pdf` to be extremely resilient to tabular spacing and line breaks introduced by PDF parsers. It now skips small 'Count' values and correctly zeroes in on the actual transaction amount, even if the label and value are widely separated or broken across lines.
- **AIS PDF diagnostic mode** — When the AIS PDF parser still cannot find capital gains data, the UI now shows a **"Debug: Raw PDF text extracted"** expander that reveals exactly what text was extracted from the PDF. This makes it trivial to diagnose the exact textual format and fix the regex patterns.
- **`NameError: _parse_ais_zip`** — The `_parse_ais_zip` function was referenced in the parser dispatcher but never defined, causing a crash for all capital gains uploads. Added the full implementation: tries to open the ZIP, attempts to read an unencrypted JSON/PDF inside it, and if encrypted, returns a step-by-step decryption guide (PAN + DOB password).
### Added
- **Editable Capital Gains UI** — The parsed capital gains summary table (shown after uploading an ICICI, Anand Rathi, or Zerodha PDF) is now a fully interactive `st.data_editor` grid. Instead of silently calculating taxes, users can now manually adjust the extracted amounts to fix any categorization issues (e.g., reallocating Structured Products out of the slab rate bucket) before saving the figures.
- **AIS Passive Income Extraction** — The AIS JSON parser has been upgraded. In addition to extracting capital gains (SFT-017, SFT-018), it now explicitly extracts Salary (192), Dividend (SFT-014), Savings Bank Interest (SFT-016), Deposit Interest (SFT-015), and Rental Income (194I). These are presented in a dedicated interactive grid with an "Accept & Auto-fill" button that automatically injects them into your profile.
- **Built-in AIS Auto-Decryption** — Directly upload the encrypted AIS `.json` or `.zip` downloaded from the IT portal without needing the "Offline Utility". The app now provides a simple UI to enter your PAN and DOB, automatically performing secure on-the-fly PBKDF2-AES decryption to unlock and parse your file.
- **ICICI PDF Parser Upgrade** — Enhanced the ICICI Direct parser to support their new "Summary of Income and Tax Statements" format. It now precisely extracts LTCG, STCG for both Equity and Bonds directly from the summary table, and uniquely extracts Fixed Deposit and Corporate Bond **Interest**. Detected interest triggers a prominent UI alert prompting users to manually enter it in the Deductions & Passive Income section.
- **Anand Rathi Wealth PDF Support** — Added a dedicated parser (`_parse_anand_rathi_pdf`) to handle Anand Rathi Capital Gain and Loss Statement PDFs. It auto-detects the format and successfully extracts summary figures for Equity Mutual Funds, Debt Mutual Funds, Listed Equity, and Non-PP Structured Products (mapped to Other Capital Gains). Users can also manually force this format using the new "Anand Rathi PDF" option in the override dropdown.
### Fixed
- **Anand Rathi auto-detect failure** — Broadened the regex in the Anand Rathi auto-detect logic to look for domain markers (`@rathi.com`) rather than hardcoded client name strings, which caused legitimate Anand Rathi statements to fall back to the generic unrecognised PDF handler.

## v1.7.5 (2026-09-01)
### Fixed
- **AIS format not detected (again)** — Two bugs in the AIS PDF detection logic:
  1. `"ais"` (3-letter substring) was in the keyword list — too vague, missed real AIS PDFs and caused false-positives in other PDFs. Removed.
  2. The `AND` condition required both an AIS-phrase AND a PAN/AY marker in the same `or` group, but `"ay "` (with trailing space) missed common formats like `"AY:"` or `"AY\n"`. Fixed.
- **Detection rewrite**: Two-tier AIS PDF detection now used:
  - *Primary*: Single-condition match on highly specific phrases only found in AIS (`annual information statement`, `taxpayer information summary`, `sft information`, `tds / tcs information`, `incometax.gov.in`) — no false positives
  - *Secondary*: Broader IT dept markers (`income tax department`, `income-tax department`, `efiling.incometax`) combined with flexible PAN/AY identifiers (`pan `, `pan:`, `assessment year`, `form 26as`)
- Detection now reads **3 pages** (up from 2) to handle longer AIS PDFs
### Added
- **Manual format override** — New selectbox in Capital Gains → Upload tab: "Format override (if auto-detect is wrong)" lets user force AIS PDF / AIS JSON / AIS ZIP / ICICI / Zerodha / CAMS parsing without relying on auto-detection
- **Detected format badge** — UI now shows both the auto-detected format code AND the parser source (e.g., "Detected as: `ais_pdf` → parsed as: IT Dept AIS (PDF)") for full transparency
- **`detected_format` field in result** — `parse_capital_gains()` now stores the format hint in `result["detected_format"]` for UI diagnostics

## v1.7.4 (2026-09-01)
### Fixed
- **AIS "format not supported" error** — Completely rewrote the AIS parsing pipeline:
  - **`_parse_ais_json()`**: Now handles 3 real AIS JSON schema variants:
    - *Schema A* (`partBDetails[]` → category → data → transactions) — the actual IT portal export format
    - *Schema B* (`aisDetail.data[]`) — flat structure variant
    - *Schema C* (`capitalGains[]`) — legacy/simplified format (old behaviour)
    - Prefers `gainAmount`/`capitalGain` over `txnAmt` (sale proceeds) when available
    - Uses SFT codes (SFT-017=equity, SFT-018=MF) for asset classification
    - Considers `holdingPeriod`, `gainType`, description keywords for LTCG/STCG split
    - When only sale proceeds are found, shows an overestimate warning
    - On JSON parse failure: explains the encryption issue (password = PAN + DOB)
  - **NEW `_parse_ais_zip()`**: Detects encrypted AIS ZIP files, returns a clear step-by-step decryption guide instead of silently failing
  - **NEW `_parse_ais_pdf()`**: Parses AIS PDFs (downloadable from IT portal) for capital gains entries in 'Sale of Securities', 'Mutual Fund', 'Long/Short Term Capital Gains' sections. Warns that PDF shows sale proceeds, not net gains.
  - **NEW `_ais_classify()`**: Shared helper that maps description + SFT code → (asset bucket, is_ltcg)
- **Auto-detection expanded**:
  - ZIP files → `ais_zip` parser (encrypted AIS)
  - AIS PDF detection: looks for `annual information statement`, `taxpayer information summary`, `sft information` + PAN/AY markers
- **UI improvements** (Capital Gains → Upload tab):
  - File uploader now accepts `.zip` in addition to `.pdf` and `.json`
  - Updated instructions distinguish AIS PDF (no decrypt needed) vs AIS JSON (decrypt first)
  - New collapsible "ℹ️ About AIS files" info box explaining encryption, password format (PAN+DOB DDMMYYYY), AIS Offline Utility steps, and the sale-proceeds vs net-gains distinction

## v1.7.3 (2026-09-01)
### Fixed
- **ICICI Direct consolidated PDF: "Unrecognised format" error** — Completely rewrote `_parse_icici_pdf()` in `tax_engine.py` with 4 progressive extraction strategies:
  1. **Section-header scan** — matches `Short Term Capital Gain / equity`, `LTCG / Mutual Fund`, etc. (handles consolidated P&L reports)
  2. **Summary table scan** — matches `Net Short Term Gain / (Loss)`, `Total Long Term Gain`, `Net Gain (Short Term)` style summary rows
  3. **Row-level accumulation** — scans every line for holding-period markers (`Short`, `Long`, `STCG`, `LTCG`) + amounts; accumulates into correct bucket (equity, MF, debt)
  4. **Generic keyword scan** — last-resort fallback for any remaining STCG/LTCG references
  Each strategy is tried in order; stops as soon as at least one value is populated.
- **ICICI PDF auto-detection expanded** — Detection now reads **2 pages** (ICICI consolidated PDFs sometimes have their header on page 2), and recognises additional keywords: `icicidirect`, `capital gain report`, `profit & loss report`, `p&l report`, `equity capital gain`, `scrip wise`, `scrip-wise`.
- **Improved error message** — When ICICI PDF is detected but figures still aren't found, the error message now says "ICICI Direct PDF parsed but no STCG/LTCG figures found. Please verify the PDF is a Capital Gains / P&L statement, or enter figures manually below." — instead of the generic "Unrecognised format" message.

## v1.7.2 (2026-08-31)
### Added
- **Section E — Portfolio Rebalancing for Tax Efficiency** (Tax Planner tab):
  A new section appears after "Calculate Full Tax Liability" that analyses the user's **actual investment holdings** and generates **priority-ranked, quantified rebalancing recommendations** to reduce tax liability. Features:
  - **Summary banner**: Total potential saving across all moves (e.g. *"5 rebalancing moves identified · ~₹38,000/yr"*) with colour coding by urgency.
  - **Per-recommendation rich cards** showing:
    - 🔴/🟡/🟢 Priority badge + section tag (80C, LTCG Harvesting, Debt Rebalance, etc.)
    - *Current Portfolio* — what you currently hold and its tax problem
    - *Recommended Action* — specific, ₹-quantified action to take
    - *Legal Basis* — exact IT Act section (u/s 80C, 112A, 47(viic), etc.)
    - *Risk / Liquidity* — lock-in, market risk, and caveats
    - *Estimated Tax Saving* — computed using your actual marginal slab rate
  - **Portfolio-aware logic** (only shows a recommendation if the gap actually exists):
    - FD → Tax-Saver FD / ELSS shift (80C gap × marginal rate)
    - FD → Debt MF (eliminates annual TDS drag on compounding)
    - No ELSS detected → ELSS recommendation
    - No PPF detected → PPF EEE recommendation
    - No NPS Tier-1 → 80CCD(1B) ₹50K exclusive deduction
    - Taxable Equity LTCG > ₹1.25L → annual harvesting to reset cost base
    - Equity STCG present → hold > 12 months to convert 20% → 12.5%
    - SCSS > ₹5L → partial redirect to SGB (exempt redemption gain)
    - No health insurance → 80D ₹25K deduction (dual: tax + medical)
    - No SGB with large equity → gold diversification (exempt redemption)
    - FD/RD > 35% of portfolio → over-concentration warning
  - Sorts by estimated tax saving (highest first), then priority.
  - Deduplicates recommendations to avoid showing the same title twice.
  - Disclaimer note: algorithmic suggestions — consult CA/SEBI RIA.

- **New `compute_tax_saving_rebalance()` function** in `tax_engine.py`:
  Accepts `holdings_df`, `tax_result`, `deductions`, `tax_regime` and returns a list of structured recommendation dicts. Uses proper marginal rate estimation from taxable income slabs (New Regime FY 2025-26) with 4% cess. Handles empty portfolio gracefully.

## v1.7.1 (2026-08-31)
### Added
- **Advance Tax Fine Calculation (u/s 234B & 234C)** — The Advance Tax Instalment Schedule now uses the **current date** (real-time, not static) to compute penal interest:
  - **Section 234C (per-instalment interest)**: For each overdue instalment, calculates `1% × shortfall × months_overdue` (months rounded up to nearest full month per IT Act). The "Calc Basis (234C)" column shows the exact formula used.
  - **Section 234B (overall shortfall interest)**: If total advance tax paid < 90% of net liability by 31 Mar, computes `1% × deficit × months_since_1Apr`. Applies from 01 Apr 2026 onwards.
  - **Fine Summary Cards**: Three metric cards display Interest u/s 234C, Interest u/s 234B, and Total Penal Interest with a colour-coded breakdown box explaining the legal basis and Challan 280 payment instructions.
  - New helper `_months_overdue()` function correctly handles partial months (per IT Act, any part of a month = full month).
  - Table now shows "As of [today's date]" in caption for transparency.

### Changed
- **Advance Tax Schedule table** now includes two new columns: `Interest 234C` (computed fine per instalment) and `Calc Basis (234C)` (formula string).
- "No advance tax required" notice moved to standalone block that fires whenever schedule is empty and total tax > 0.

---

## v1.7.0 (2026-08-27)
### Added
- **`tax_engine.py` — New Standalone Tax Engine Module**:
  A comprehensive India tax computation engine for FY 2025-26, extracted from `investment_planner.py` and significantly enhanced.
  - **Passive Income Auto-Derivation** (`derive_investment_income`): Scans portfolio holdings and auto-computes annual passive income for RBI FRSB bonds (8.05% p.a., Jan/Jul payments), Sovereign Gold Bonds (2.5% p.a.), Fixed Deposits, Recurring Deposits, NSC, SCSS, PPF (exempt), and equity stock dividends via `yfinance`. PPF/NPS interest correctly marked as Exempt (green badge) and excluded from taxable income.
  - **Capital Gains Parser** (`parse_capital_gains`): Auto-detects and parses LTCG/STCG from uploaded documents — **Zerodha Tax P&L PDF**, **ICICI Direct Capital Gains PDF**, **CAMS/KFintech Consolidated Account Statement PDF**, **IT Dept AIS JSON** download, and a generic PDF fallback. Returns per-category breakdown (equity, equity MF, debt MF, property, other) with correct FY 2025-26 tax rates.
  - **Full Deduction Waterfall** (`compute_deductions`): Old Regime — 80C (PPF, ELSS, LIC, home loan principal, school fees, NSC interest, EPF, tax-saver FD, capped ₹1.5L), 80D (health insurance for self + parents, senior citizen limits ₹50K), 80CCD(1B) NPS (₹50K), 24(b) home loan interest (₹2L), HRA exemption (10(13A), least-of-three calculation, metro/non-metro), Professional Tax (₹2,400), 80TTA/80TTB (savings bank + SCSS interest). New Regime — Standard Deduction (₹75K) + NPS Employer 80CCD(2) + Professional Tax only.
  - **CG Tax Computation** (`compute_cg_tax`): Applies FY 2025-26 rates — Equity LTCG 12.5% above ₹1.25L exempt, Equity STCG 20%, Property LTCG 12.5% (no indexation). Debt MF/property STCG/other correctly added to slab income.
  - **Advance Tax Schedule** (`compute_advance_tax_schedule`): Computes FY 2025-26 quarterly instalments (15 Jun 15%, 15 Sep 45%, 15 Dec 75%, 15 Mar 100%). Shows days-remaining countdown, overdue/paid status. Only generates schedule when net liability > ₹10,000.
  - **Master Compute** (`compute_full_tax`): Combines income sources + passive income (with per-item override) + CG + full deductions → slab tax + CG tax → advance tax schedule + regime comparison + savings opportunities.
- **Database — `tax_deductions` Table**: Persists per-user per-FY deduction inputs (all 80C components, 80D, HRA details, NPS, home loan interest, professional tax, TDS deducted, advance paid). Upsert function with UNIQUE constraint on (username, family_id, financial_year).
- **Database — `capital_gains_entries` Table**: Persists uploaded/manual CG data per user per FY (10 CG categories + source + notes).
- **Database CRUD**: `upsert_tax_deductions`, `get_tax_deductions`, `upsert_capital_gains`, `get_capital_gains`.

### Changed
- **Tax Planner UI (app.py)** — Completely redesigned from a basic single-button calculator to a **4-section workbench** for India users:
  - **Section A — Deductions**: Collapsible form with all deduction inputs. Old Regime shows full 80C/80D/HRA/home loan fields; New Regime shows simplified view. Values auto-saved to DB.
  - **Section B — Passive Income**: Auto-scans portfolio holdings and shows derived income cards (color-coded by taxability). Each entry has an override number input. Refreshes on portfolio changes.
  - **Section C — Capital Gains**: Tabbed panel with Upload (PDF/JSON auto-detection), Manual Entry form, and Saved Data view. Parsed results shown in editable table before saving.
  - **Section D — Tax Summary**: Single "🧮 Calculate Full Tax Liability" button triggers `compute_full_tax`. Shows 5-column KPI row, tax breakdown card, CG tax detail table, income breakdown, deduction breakdown, advance tax instalment schedule, savings opportunities, and "Additional Information Needed" reference panel (Form 16, 26AS, FD interest certificates, home loan statement, rental income, foreign income, etc.).
- Non-India countries continue to use the existing `compute_tax_liability` flow unchanged.

## v1.6.2 (2026-08-26)
### Added
- **Income Sources — Inline Edit**: Each income source now has an ✏️ **Edit** button. Clicking it expands an inline edit form directly within the card, pre-populated with the current values (name, type, amount, frequency, notes). Saving calls `update_income_source()` and immediately refreshes the view. Cancelling reverts without changes.
### Changed
- **Income & Tax Planner — Card Grid UI**: Replaced the flat columnar list of income sources with a responsive **3-column card grid**. Each card displays a type icon (💼 🏠 📈 etc.), source name, income type, amount/frequency, monthly and annual equivalents, and optional notes. Actions (Edit / Delete) appear as full-width buttons below each card.
- **Add Income Source — Always Visible**: The "Add New Income Source" form is now persistently visible below the cards (no longer buried inside a collapsed expander).

## v1.6.1 (2026-08-26)
### Fixed
- **Income Deletion Bug in Income & Tax Planner**: Fixed a critical bug where clicking 🗑️ **Delete** on an income source could silently delete *any* income record — including ones that don't belong to the current user/family.
  - **Root Cause**: `delete_income_source` contained an unsafe fallback `DELETE FROM income_sources WHERE id = ?` with no ownership guard. When the primary query (scoped to `family_id`) returned 0 rows, the fallback fired unconditionally by primary key alone, bypassing all access control.
  - **Fix**: Removed the unconstrained fallback. The primary query already handles `NULL family_id` via `OR family_id IS NULL`, so the fallback was redundant and dangerous. If the scoped delete returns 0 rows, the function now correctly returns `False` (no record deleted), and the UI shows an appropriate error.
- **UI Error Feedback on Failed Delete (`app.py`)**: Restored missing `else` branch in the income delete button handler — the UI now displays a visible error message when a delete operation fails instead of silently doing nothing.

### Tests
- **`test_income_source_crud` (`test_app.py`)**: Added a comprehensive CRUD test suite for income sources covering add, fetch, scoped delete by family, unscoped delete (no family_id), and verifying that deleting a non-existent or already-deleted record returns `False`.
- **DB Isolation Fix (`test_app.py`)**: Added environment variable overrides (`TURSO_DATABASE_URL`, `TURSO_AUTH_TOKEN`) and a `get_turso_credentials` stub at test startup to ensure the test suite always runs against a local temp SQLite DB and never touches the production Turso cloud database.

## v1.6.0 (2026-08-26)
### Fixed
- **Income Deletion in Income & Tax Planner**: Fixed an issue where clicking delete on an income source in the Income & Tax Planner would display "Deleted!" but fail to remove the record from the database.
  - **Root Cause 1**: `LibSQLCursorWrapper` checked `res.rows_changed` which was not present on `libsql_client.result.ResultSet` (the attribute name is `rows_affected`). It defaulted to `1`, causing zero-row DML operations to report success falsely. Fixed to properly inspect `rows_affected` and default to `0` when no rows are modified.
  - **Root Cause 2**: `delete_income_source`, `delete_debt`, and `delete_savings_goal` failed to match rows when `family_id` was `None` (e.g. Super Admin / Global scope) or when rows had `NULL` `family_id`. Updated the SQL queries to handle `(family_id = ? OR family_id IS NULL)` with fallback deletion by primary key `id`.
  - Added unit test suite `test_income_source_crud` to prevent regressions.

## v1.5.9 (2026-08-21)
### Changed
- **Smart Advisor Context Input**: Added an optional text area in the "Smart Advisor & Tax Planner" tab. Users can now enter specific goals, life events, or questions (e.g., "I want to buy a house in 2 years") which are passed directly to the Gemini AI to generate highly personalized rebalancing and new money deployment advice.
- **Detailed Action Plan**: The Smart Advisor now automatically generates and displays a step-by-step roadmap detailing exactly *how* the specific goals will be achieved, complete with expected outcomes. This plan is now prominently displayed at the top of the results to avoid scrolling.
- **Trend Signals UI Tweak**: To save space and prioritize AI advice, the "Live Trend Signals" for equity holdings are now collapsed inside an expander by default.
- **Credit Card Bill Payments Ignored**: Instructed the AI statement parser to automatically skip credit card bill payments/settlements (typically appearing as "CR" entries for "Payment Received" or "Auto Debit"). These are debt settlements, not genuine income or expenses, and dropping them prevents double-counting. Also added a programmatic post-processing safety net to drop rows with payment-related keywords.
- **File Import Duplicate Detection**: Added a feature in the "File Import & Quick Add" tab to automatically flag newly imported transactions that match an existing record's Date and Amount, allowing you to uncheck and skip duplicates easily.
- **Bulk Duplicate Cleanup**: Added a new "🕵️ Detect Duplicates" sub-tab under "Edit & Delete Existing" to scan your entire database for redundant expense records (matching Date + Amount) and safely delete them in bulk.
## v1.5.8 (2026-08-19)
### Fixed
- **`StreamlitAPIException` on Statement Review (take 2)**: `DateColumn` in Streamlit on Python 3.14 rejects `object`-dtype columns of `datetime.date` objects even after `.dt.date` coercion. Fix: replaced `DateColumn` with `TextColumn("Date (YYYY-MM-DD)")` and store dates as ISO strings via `.dt.strftime("%Y-%m-%d")`. Also coerces `description`, `transaction_type`, `category` to clean strings to prevent any `SelectboxColumn` type errors.

## v1.5.7 (2026-08-19)
### Fixed
- **`StreamlitAPIException` on Statement Review (`st.data_editor`)**: `DateColumn` requires `datetime.date` objects but Gemini returns date strings (e.g. `"2026-01-01"`). Added type coercion in `app.py` before storing parsed data in session state: `date` column is coerced via `pd.to_datetime().dt.date` (invalid dates fall back to today), `amount` via `pd.to_numeric()` (invalid values default to `0.0`).

## v1.5.6 (2026-08-19)
### Fixed
- **Statement Parse 400 INVALID_ARGUMENT — Definitive Fix**: `inline_data` (base64 PDF upload) returns 400 for this API key tier regardless of model — even `gemini-3.5-flash-lite` fails with real-sized PDFs. Root cause: PDF multimodal via `inline_data` requires a higher-tier API key. **Fix**: `_call_gemini_rest` now pre-extracts all file content to plain text before calling the API (pdfplumber for PDFs: full text + structured table rows; pandas for Excel; UTF-8 decode for CSV). Text-only approach is model-agnostic, key-tier-agnostic, and confirmed working end-to-end with live API test.

## v1.5.5 (2026-08-19)
### Fixed
- **Gemini Model Migration (RCA)**: Root cause: This API key is a "new user" key — Google deprecated `gemini-2.5-flash` AND `gemini-2.5-flash-lite` for new-user keys (both return HTTP 404). Verified live via the models API that `gemini-3.5-flash` returns HTTP 200 for this key. All 10 AI call sites in `categorizer.py`, `statement_parser.py`, `ocr_engine.py`, `investment_planner.py`, and `example_stock_recommender.py` are now updated to `gemini-3.5-flash`.

## v1.5.4 (2026-08-18)
### Added
- **Smart Statement Import**: Added AI-powered Bank and Credit Card Statement Import. The system now uses Google Gemini Vision to read any unstructured Bank or Credit Card Statement (PDF, CSV, or Excel), intelligently extracts dates, descriptions, amounts, determines if it's an Income or Expense, and automatically categorizes it.
- **Unified Transaction Ledger**: Updated the `expenses` database table schema to include a `transaction_type` column to support both 'Expense' and 'Income' entries in the same place without breaking backward compatibility for existing expense charts.
- **Interactive Review UI**: Revamped the "File Import & Quick Add" section. When you upload a PDF or CSV statement, it will process it using AI and present an interactive spreadsheet (`st.data_editor`) for you to review and confirm the AI's predicted categories or amounts before saving to the database.

### Fixed
- **Mutual Fund display in Smart Advisor**: Fixed an issue where Mutual Funds (especially those tracked via AMFI scheme codes like "103819") would display "N/A" for their ticker and price because Yahoo Finance does not support AMFI codes. The Advisor now correctly identifies Mutual Funds, skips the Yahoo Finance technical trend check (which causes the N/A), calculates their current price directly from the portfolio's active NAV, and passes them to the AI for fundamental advice.
- **Enhanced Ticker Display**: Smart Advisor now combines the stock/fund code and the actual resolved name in the UI, displaying it as `103819 ("Fund Name")` for much better readability.
- **Personalized Mutual Fund Signals**: Instead of showing generic advice or returning API errors for mutual funds, the Smart Advisor now calculates a personalized performance signal (Strong Hold, Hold, Caution, Reduce) based directly on your Absolute Return % (unrealized gains) for that specific fund.
- **Blended Stock Analysis**: Expanded the personal return logic to individual stock holdings as well. Stock signals are now a powerful blend of your *Personal Return* (Absolute Return %) and *Technical Signals* (SMA crossovers and momentum from Yahoo Finance), giving you a holistic "Buy/Hold/Reduce" recommendation.
- **Grouped Portfolio Summary**: Added a brand new "Grouped Holdings Summary" section to the Active Investments tab. Your investments are now cleanly bucketed into Mutual Funds, Stocks, and Other Investments (EPFO, Real Estate, etc.) in expandable folders. Mutual funds are further broken down into separate tables for Large Cap, Mid Cap, Small Cap, and Multi Cap, displaying exact group totals and Unrealized Gains directly on the headers.
## v1.5.3 (2026-08-17)
### Added
- **Strict Stock Recommendation Logic**: Injected a highly structured, forensic-focused AI system prompt (`BASE_STOCK_SYSTEM_PROMPT`) into the Smart Advisor's core engine. The AI now acts as a Senior Equity Research Analyst & Quantitative Portfolio Strategist, enforcing strict forensic checks (avoiding high promoter pledge, auditor red flags, debt traps) and providing realistic valuation targets before making any recommendations for rebalancing or new money deployment. The prompt automatically adapts to the user's selected country.
## v1.5.2 (2026-08-17)
### Added
- **Full Portfolio Review**: The Smart Advisor now loops through all equity holdings in the portfolio (removed the previous 5-stock limit) to provide live Buy/Hold/Sell trend signals and strength scores for the entire equity portfolio.
- **Sector & Segment Analysis**: Integrated a portfolio-wide sector breakdown into the Smart Advisor. The Gemini AI engine now analyzes the current macroeconomic environment against the user's specific sector allocation and outputs actionable segment recommendations (which sectors to Buy, Hold, or Sell).
- **Progress UI Update**: Added a warning to the loading spinner in the Rebalance tab indicating that fetching live signals for all holdings may take 30-45 seconds.
## v1.5.1 (2026-08-17) — Hotfix
### Fixed
- **Turso connection fallback bug (critical)**: `get_connection()` was silently falling back to local SQLite on Streamlit Cloud because an `ImportError` on `libsql_experimental` was stored as the failure reason and blocked the `libsql_client` (HTTP mode) fallback from running. Fixed the fallback chain so `ImportError` on `libsql_experimental` is treated as "driver not installed, try next" and `libsql_client` is always attempted before giving up and falling back to SQLite. This caused the Streamlit Cloud deployment to read/write an empty local database instead of the Turso cloud DB, making all user data appear missing.

## v1.5.0 (2026-08-17)
### Added
- **Smart Investment Advisor (new sub-tab)**: Added a new "💡 Smart Advisor & Tax Planner" 5th sub-tab under Wealth & Planning with three inner tabs:
  - **🔄 Rebalance My Portfolio**: Computes current vs target asset allocation by risk profile (Conservative / Moderate / Aggressive), shows drift table with Buy/Hold/Reduce actions, fetches live yfinance trend signals (20-SMA vs 50-SMA Golden/Death Cross, 200-SMA position, 30-day momentum) for equity holdings, and generates Gemini AI-powered rebalancing recommendations with specific fund names.
  - **💰 Deploy New Money**: Accepts a lump-sum or SIP amount and generates categorised instrument suggestions (Equity, Debt, Gold, Tax-Saving) personalised by risk profile and country (India / US / UAE / UK / SG / Other), with Gemini AI narrative summary. Country selection is editable inline and synced to user profile.
  - **🧾 Income & Tax Planner**: Full income source manager (add/delete with frequency normalisation to monthly equivalent), income breakdown bar chart, and a country-aware tax liability calculator supporting India Old/New Regime (FY 2024-25 slabs, 87A rebate, 80C auto-detection from holdings, LTCG 12.5% check), US Single Filer (2024 brackets), and UAE/No-Tax countries. Surfaces personalised tax-saving opportunities.
- **Income Sources DB Table**: New `income_sources` table auto-migrated in `init_db()`. CRUD functions: `add_income_source`, `get_income_sources_df`, `delete_income_source`, `update_income_source`. Supports family/private visibility scope.
- **Advisory Disclaimer Banner**: Prominent amber warning on the new advisor tab clarifying all recommendations are informational only based on technical indicators.
- **`fetch_stock_trend_signal()`**: New function in `investment_planner.py` using yfinance to compute SMA crossover, long-term trend, and 30-day momentum signals. Returns signal label (Strong Buy / Buy / Hold / Reduce / Caution) with strength score 0–100.
- **`generate_rebalance_advice()`**, **`generate_new_money_advice()`**, **`compute_tax_liability()`**: Three new advisory engine functions with Gemini AI primary and rule-based fallback.
- **Country-editable inline**: Country of residence can now be updated directly from within the Advisor tab (synced to user profile) instead of only from Settings.

## v1.4.1 (2026-08-17)
### Added
- **Turso DB Health Check**: Added `check_turso_connection()` in `database.py` that probes the remote Turso database with a live `SELECT 1` query at startup (once per session).
- **Connection Warning Banner**: If Turso credentials are configured but the remote database is unreachable, a prominent red warning banner is shown at the top of the app on every page. The banner details the exact failure reason and informs the user that the app has fallen back to local SQLite (data will not sync to the cloud).

### Fixed
- **`get_connection()` exception handling**: Separated `ImportError`/`ModuleNotFoundError` from generic `Exception` so driver-missing errors are distinguished from network/auth failures.
- **Fallback reason capture**: `get_connection()` now records the failure reason in `_turso_fallback_reason` module variable instead of silently printing to stdout.
- **Import hygiene**: `check_turso_connection` is now properly exported from `database.py` and imported in `app.py`.

## v1.4.0 (2026-08-12)
- **Feature**: Added a "Find & Remove Duplicate Holdings" tool in the Active Investments tab! Users can now scan their portfolio for exact duplicates and safely delete the redundancies in one click.
- **Feature**: Added automatic AMFI code resolution for Mutual Funds! When importing investments from statements (like Anand Rathi) that only list numeric codes, the system now automatically fetches and saves the official human-readable fund name.
- **Feature**: Replaced raw numeric codes in the Active Investments tracker with their resolved AMFI names.
- **Feature**: Mapped AMFI resolved Mutual Fund sectors/categories directly into the 'Sector / Theme' column in the Active Investment portfolio.
- **Feature**: Implemented user-specific, history-based personal inflation rate logic in the **Personal Expense Predictor**. Users can seamlessly project future expenses weighted by their real category-level spending.
- **Feature**: Added an interactive override field for the inflation rate to let users model "what-if" projection scenarios.

## Newly Added Requirements
- Added **Goal-Based Savings** tracking under the Budget Planner for creating specific savings targets (e.g. Child's Education) with progress bars and contribution logging.
- Added **Debt Payoff Simulator** to the "Debt & Liabilities" tab with Snowflake simulation logic for Avalanche and Snowball payoff strategies.
- Added Portfolio Sync History to track historical portfolio growth over multiple time frames (Since Last Sync, Weekly, Monthly, Yearly).
- Implemented `portfolio_snapshots` table to automatically record total portfolio valuation when the user syncs live prices.
- Populated the `sector_segment` database column using Mutual Fund category metadata retrieved from the AMFI lookup tool.
- Added "Personal Expense Predictor" sub-tab under Inflation & CPI Analytics to project future expenses based on a dynamically calculated personalized inflation rate, weighted by the user's historical category spending.
- Added a toggle option in the "Investment & Wealth Planner" to explicitly use the "Networth" (Current Portfolio Valuation) from the Active Investments tab or allow the user to manually override it.
- Realigned the configuration inputs (Age, Networth Toggle, Networth Amount, Monthly Budget) in the "Investment & Wealth Planner" to render cleanly in a single horizontal row.
- Renamed "Monthly Budget" label in the Investment and Wealth Planner to "Monthly recurring Investments".
- Added support for factoring in multiple one-time expenses (like child's education or house downpayment) and additional ongoing monthly recurring expenses (like medical costs) directly into the Retirement Simulation model to dynamically reduce the final retirement corpus.

## [Unreleased]
### Added
- **Debt & Liabilities Management**: Added a new comprehensive module under "Wealth & Planning" to track active debts, loans, and liabilities. Users can now input their outstanding principal, interest rate, tenure, and monthly EMI.
- **Debt Auto-Sync**: The system now automatically synchronizes the Monthly EMI for new debts directly into the Category Budget Planner as a fixed expense.
- **Debt Portfolio & Payments**: Added a tracking view to monitor principal paid vs. outstanding, along with a dedicated "Log Payment" feature to record principal and interest payments over time.
- **Debt Dashboards**: Added a "Total Active Debt" consolidated KPI to the Main Dashboard and a detailed "Total Debt & Liabilities Overview" to the Debt tab.
- **Gemini AI Integration**: Universal statement parsing using `google-genai` for PDFs, Images, and CSVs.
- **Extended Profile**: Added new demographic and financial fields (Sex, Date of Birth, Address, City, State, Country, Income Range, Occupation, Marital Status, Risk Tolerance) to the database schema and created a comprehensive User Profile editor in the Settings & Admin tab.
- **Income-Driven Budgeting**: Added a "Monthly Expected Income" field to the Category Budget Planner. The "Insurance & Investments" budget is now dynamically locked to equal `Income - Sum(Other Expenses)`. Auto-allocation now strictly reserves 20% for Insurance & Investments, distributing the remainder proportionally to other expenses. Added a deficit warning if expenses exceed income.

### Fixed
- **Page Layout & Scrolling**: Fixed an issue where the top KPI dashboard blocks occupied the entire screen height when navigating to other tabs, eliminating the need for constant scrolling.
- **Profile Form**: Allowed Date of Birth field to select years going back to 1900.

### Changed
- **UI Navigation & Layout**: Consolidated the main dashboard KPIs (Household Expenses Overview and Personal Wealth & Profile) into two side-by-side structured container boxes (`.dashboard-box`) inside the Dashboard page overview tab rather than rendering them globally on every single page navigation.
- **Responsive Layout**: Designed custom CSS and media query rules for the consolidated boxes to stack vertically on mobile screens for optimal mobile navigation.
- **Statement Template**: Expanded the downloadable CSV template to include all 10 investment database fields for seamless non-AI ingestion.
- **API Key Persistence**: Added the ability to securely save the Gemini API key directly to the user profile in the database.
- **Portfolio Filters**: Added a multi-select filter for "Asset Class" in the Active Investment Portfolio detailed view.
- **Investment Schema Update**: Added `description` field for storing Stock Code / Name.
- **User Profile Updates**: Added `age` column to the user database schema for persistence and introduced a dedicated User Profile editor in the Settings & Admin tab to allow users to update it.

### Fixed
- **Dashboard Crash**: Fixed a `NameError` caused by missing expense dataframe initialization in the Dashboard view.
- **App Crash**: Fixed an `AttributeError` on `datetime.now()` caused by incorrect datetime module usage during dashboard initialization.
- **Authentication State**: Fixed a `KeyError` related to the `current_user` dictionary in session state.
- **Database Insertion**: Fixed parameter alignment `TypeError` in `insert_investment` after adding the description field.
- **Live Market Tracker**: Fixed `KeyError` when querying missing asset classes.
- **Retirement Simulator**: Fixed a `TypeError` when processing empty cells in the one-time expenses data editor.
- **Navigation Tabs Crash**: Fixed a `NameError` causing crashes by restoring missing sidebar navigation `elif` blocks for "Insights & Analytics", "Wealth & Planning", and "Settings & Admin" sections.
- **Admin Tab Crash**: Fixed a `NameError` for `tab_admin` in the Settings & Admin section by replacing the deprecated tab reference with proper role-based access control checks (`is_super_admin` / "Admin").
- **Settings & Admin Content**: Fixed an issue where the "Data Export" and "Admin" tabs were incorrectly rendering inside the "Wealth & Planning" section by adding the missing `elif nav_selection == "⚙️ Settings & Admin":` block.


### Changed
- **UI Navigation**: Renamed the "Budgeting & Targets" tab to "Budgeting & Investments" for clarity.
- **Sidebar Layout**: Moved the primary navigation menu to the absolute top of the sidebar. Moved the "Storage Engine" and "Sign Out" button to the bottom of the sidebar, below the navigation menu, and increased the Storage Engine font size by 2px.
- **Dashboard Layout**: Restructured the Top KPI dashboard into two cleanly aligned thematic rows (Household Expenses Overview and Personal Wealth & Profile), expanding the visible metrics to include dynamically calculated Networth and User Age.
- **Current Savings Auto-Fill**: The 'Current Total Savings / Corpus' field in the Wealth Planner now automatically fetches and calculates the sum of all your active investments in the portfolio tracker as the default value.

### Added
- **Retirement Planner Engine**: Added a new "Retirement Planner Simulation" module under the Wealth Planner tab. 
- **Dynamic Market Index Returns**: Integrated `yfinance` to allow users to fetch live historical data from major global indices (Nifty 50, BSE Sensex, S&P 500, NASDAQ) to compute the actual historical Average Annual Return (CAGR) dynamically for the last 5, 10, 15, or 20 years.
- **AI Retirement Advisory**: Integrated Gemini AI to cross-reference the user's projected retirement corpus with their *active* holdings portfolio, generating a tailored strategic withdrawal and rebalancing plan.
- Fixed an issue where the user's age was not persistently saving when updated from the Wealth Planner dashboard.

- **Defects Fixed:** Fixed UI issue where the 'Detect Duplicates' tab was hidden when there were no expenses in the currently selected Financial Year. The tab is now always visible and queries all financial years.

- **Newly Added Requirements:** Implemented a 'Smart Select' feature in the 'Detect Duplicates' tab that automatically pre-selects all redundant duplicates for deletion, saving the user from clicking them individually while safely keeping one original record.

## Password Recovery Updates
- **Feature**: Added a complete Forgot Password flow using either Email OTP or a Security Question.
- **Requirement**: Made Email setup mandatory for existing users upon login to ensure account recovery is always possible.
- **Profile Management**: Users can now update their Email Address and Security Question/Answer directly in their Profile Settings.

### Fixed
- **Portfolio Analytics**: Fixed an issue in the "Historical Growth (vs Live Market)" section where a decrease in portfolio value was incorrectly displayed in green instead of red.

### Fixed
- **AI Integration**: Fixed an issue where Gemini AI features (like Portfolio Suggestions) silently failed and fell back to rule-based generation due to an invalid model name (`gemini-3.5-flash-lite`). Updated all AI endpoints to correctly use `gemini-1.5-flash`.

- **Gemini AI Portfolio Review Enhancement**: 
  - Integrated User Profile (Age, Income, Risk Tolerance), Active Debts, and Savings Goals context into the AI engine.
  - Upgraded the AI model to `gemini-1.5-pro` for deeper financial reasoning.
  - Instructed the AI to adopt a SEBI RIA persona and strictly adhere to Indian tax codes.
  - Implemented Gemini Structured Outputs (JSON Schema via Pydantic) to ensure the AI's response perfectly maps to the UI, eliminating formatting crashes.

### Bug Fixes
- **Income Sources:** Fixed an issue where deleting an income source in "Personal View" mode would silently fail due to a missing family_id fallback.

### Fixed
- **Passive Income UI & Calculation**: Fixed a defect where duplicate portfolio investments (e.g. two EPF entries under the same bank) were displayed multiple times in the Tax Planner Section B. Entries are now correctly deduplicated and aggregated by source name and income type.
- **Tax Double Counting**: Fixed an issue where auto-derived passive income sources (like FRSB bonds or EPF entered in the Income Sources tab) were double-counted in both standard Gross Salary and Passive Income calculations. 
- **Keyword Matching**: Fixed an issue where an income source named 'Public Provident Fund' was incorrectly parsed as EPF instead of PPF due to keyword overlap.
- **FRSB Parsing**: Fixed an issue where FRSB bonds were not recognized by the income tax calculator if categorized under generic investment types like 'Alternative Asset'. The parser now checks the name and description fields for FRSB and other fixed-income keywords.

### Added
- **Financial Academy Module**: Added a new main navigation tab called "🎓 Financial Academy" targeted at beginner and medium competence users.
- **AI Assessment Engine**: Built a dynamic, conversational AI assessment (`academy_assessment.py`) using Gemini 1.5 Pro to evaluate users' financial competence (budgeting, debt, investments) and assign personalized personas.
- **Sandbox Simulator Interface**: Created the UI structure for an interactive Sandbox Mode to allow users to practice budgeting and rebalancing using simulated dummy data.
- **Curated Learning Library**: Added a "Library & Courses" sub-tab featuring recommended YouTube playlists, Coursera, and Udemy courses for continued financial education.

### Fixed
- **Admin User Creation**: Fixed a `TypeError` crash that occurred when an Admin attempted to register a new household member account while in the "Personal" view mode (where `family_id` was internally set to `None`). The new user now correctly inherits the Admin's family ID as a fallback.
- **Gemini API Model Access Error**: Fixed a 404 NOT_FOUND error in the Financial Academy assessment and Portfolio Review modules. An earlier model migration incorrectly downgraded models to `gemini-1.5-flash`, which is not available for new-user API keys. Upgraded all AI endpoints strictly to `gemini-3.5-flash`, which is verified to return HTTP 200 for these keys.
- **Batch User Deletion**: Upgraded the 'Delete User Account' functionality in the Admin panel to support selecting and deleting multiple users at once, streamlining user management.
- **Global Gemini API Key**: The application now seamlessly falls back to the super admin's Gemini API key across all GenAI features (Statement Parsing, Financial Academy, Portfolio Advisory) if a sub-user hasn't set their own key.
- **Financial Academy - Sandbox Simulator**: Phase 2 of the Financial Academy is now live. Activating "Sandbox Mode" conditionally mocks database reading and writing logic globally, replacing your real financial data with a dummy profile. Users will see guided missions (e.g., "Create a budget") across the Dashboard, Budgeting, and Investment tabs to safely practice wealth building.

### Added
- **Market Insights & Segment Strategy**: Added a dedicated tab in the Wealth & Planning section. Features real-time historical CAGR trends for Nifty 50, Midcap 150, S&P 500, and Gold using . Also includes a new AI Segment Advisor powered by Gemini that provides purely advisorial asset allocation strategies based on time horizon, investment goal, and macro market view.

### Added
- **Market Insights & Segment Strategy**: Added a dedicated tab in the Wealth & Planning section. Features real-time historical CAGR trends for Nifty 50, Midcap 150, S&P 500, and Gold using yfinance. Also includes a new AI Segment Advisor powered by Gemini that provides purely advisorial asset allocation strategies based on time horizon, investment goal, and macro market view.

### Changed
- **Login Screen UI**: Redesigned the login screen to a side-by-side layout (hero image on the left, login form on the right) so users no longer have to scroll down to sign in.

### Added
- **Market Insights Conversational UI**: Transformed the Market Insights & Segment Strategy tab into an interactive, conversational chat interface featuring an AI "investment strategist" persona powered by Gemini, replacing the static advisory form.

- Added exponential backoff retry logic and fallback models (`gemini-1.5-pro`, `gemini-1.5-flash`) to AI chat in case of 503/429 errors from `gemini-3.5-flash`.

- Provided AI Strategist chat with access to user's net worth, total portfolio, and investment splits.

- Applied exponential backoff and model fallback to bank statement PDF parser to fix 503 errors during uploads.

- Removed fallback to `gemini-1.5-flash` across all GenAI modules because new user API keys are restricted from accessing older 1.5 models (throws 404). Increased exponential backoff retries for `gemini-3.5-flash` to handle transient load instead.

- Fixed a `NameError` that crashed the app when saving AI-imported transactions to the database due to an out-of-scope file reference.

- Added an experimental IMAP Email Sync feature to automatically extract GPay and Amazon Pay transactions directly from email receipts.

- Moved IMAP configuration out of `secrets.toml` and directly into the **My Profile** settings UI under **API Configurations** for easier user access. Added database schema support for `imap_email` and `imap_app_password`.

- Fixed a logic bug preventing Password Recovery Settings (Email & Security Question) from saving in the database if the Security Answer was unchanged.

- Included 'ordered' keyword in email subject filtering to capture more Amazon/GPay receipts during IMAP sync.

- Added support for fetching and parsing PDF bank statements directly from emails during IMAP sync. Added a new Bank Statement PDF Password input in the UI to decrypt attachments.

- Added Advanced Investment Insights: Included Stop Loss and Target Profit triggers, Movers & Shakers widget to track relative momentum, and an AI-driven Optimization tool to suggest replacements for underperforming assets.

- Added Advanced Investment Insights (Part 2): Sector Concentration Alerts, Sector/Theme distribution charts, and Projected Annual Passive Income (Dividend) estimation.

- Fixed an issue where the AI Market Insights strategist did not have access to the user's detailed portfolio holdings, resulting in generic advice. The context prompt now includes a complete breakdown of specific assets, sectors, and their relative performance.

- Fixed missing tabulate dependency error in Streamlit Cloud by passing portfolio data to AI using CSV format instead of Markdown.

- Added 'Automated Investment Playbook' rules engine to the Investments tab to track automated Take Profit, Stop Loss, and Average Down thresholds.

- Sanitized IMAP email and app password input by stripping whitespace and removing spaces to ensure seamless login even when pasting 16-character codes with spaces.

- Fixed a credential persistence bug where `imap_email` and `imap_app_password` were omitted in `authenticate_user` queries, causing them to be lost from session state upon re-login.
- Added direct inline configuration and a dedicated 'Save Credentials' button inside the 'Sync from Email' expander, allowing users to enter, view, and save their Gmail address and 16-character App Password directly without navigating away.
- Added database persistence for Bank / Credit Card Statement PDF passwords (`pdf_password`) in user profile, auto-populating and auto-saving across both file uploads and email sync.
- Added an interactive 'Which Email ID & Password should I use?' quick guide directly inside the 'Sync from Email' expander with step-by-step instructions, link to Google App Passwords, and enhanced tooltips.
- Added a dedicated 'Retirement Vision & Lifestyle Goals' free-text context input to the Retirement Planner and updated the Gemini AI Advisory engine to generate personalized retirement roadmaps, asset glide paths, and SWP withdrawal strategies incorporating user-defined aspirations, relocation plans, and secondary income.
- Fixed a TypeError on Streamlit Cloud caused by stale in-memory module caching for `generate_ai_retirement_advisory` by adding `importlib.reload(investment_planner)`, supporting `*args, **kwargs` in the function signature, and implementing multi-tiered fallback invocation.
- Excluded illiquid real estate/property holdings from the retirement corpus and 4% Safe Withdrawal Rate (SWP) calculation to prevent distorted cash-flow projections, while deducting outstanding debt from starting savings for a debt-free post-retirement posture.
- Added a visual Net Investable Liquid Corpus breakdown banner and an Inflation-Adjusted Purchasing Power metric card (discounting future corpus and monthly SWP to today's purchasing power at 6% inflation).
- Upgraded the Gemini AI Retirement Advisory prompt to separate liquid portfolio strategy from real estate and explicitly advise on debt clearance and inflation hedges.
- Fixed a TypeError in `calculate_retirement_corpus` on Streamlit Cloud caused by stale in-memory module caching by adding `importlib.reload(investment_planner)` before calculation, making the function signature accept `*args, **kwargs`, and adding a resilient multi-tier fallback invocation with safe metric defaults.
- Added a Detailed Retirement Expense & Cash Flow Plan dropdown in the Retirement Planner offering four interactive views: Executive Summary & AI Advisory, Detailed Expense Plan & Inflation Surge, Milestone & Vision Expenses Breakdown, and Year-by-Year Cash Flow Trajectory.
- Implemented an Inflation Surge modeling engine displaying how living expenses compound exponentially (today vs. retirement vs. age 75/85) with an interactive Plotly area chart comparing escalating expenses against the 4% Safe Monthly SWP.
- Integrated scheduled one-time milestone expenses (with both today's value and future inflated value) and free-text lifestyle goals (travel, medical contingency, relocation, rental income) into year-by-year cash flow projections with CSV download.
- Added full database persistence for retirement plans via the `saved_retirement_plans` table, providing one-click "Save Last Run for Reference" and "Load Saved Run" capabilities across sessions.
- Fixed an ImportError in `app.py` on Streamlit Cloud caused by stale in-memory caching of the `database` module by adding automatic module reload detection and safe fallback persistence wrappers (`_safe_get_saved_plan`, `_safe_save_plan`, `_safe_delete_plan`).
