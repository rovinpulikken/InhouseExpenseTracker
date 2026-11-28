# FinCompass — Architecture & Design Document

> **Version:** `v1.21.0` · **Repository:** `InhouseExpenseTracker` (`FinCompass: Smart Financial Hub`)  
> **Stack:** Python · Streamlit (`st.navigation`, `@st.dialog`, `@st.cache_data`) · Turso LibSQL (Hrana v2) + Local SQLite · Plotly · Pandas · scikit-learn · Google Gemini API · `yfinance` · `pypdf` / `pdfplumber` · `openpyxl`

---

## 1. Executive Summary & Design Philosophy

**FinCompass** is a multi-household, mobile-first personal finance and wealth management platform tailored for Indian households. It unifies daily expense tracking, smart budgeting, multi-broker investment portfolio management, loan amortization, Indian income tax planning (Old vs. New Regime), retirement modeling, automated Gmail/IMAP financial ingestion, and executive reporting into a single web application.

### Core Architectural Principles
1. **Deterministic-First, AI-Assisted:** Financial calculations (tax slabs, capital gains, amortization, net worth, portfolio reconciliation, PDF password decryption) are 100% deterministic Python. LLMs (Gemini) are isolated strictly to unstructured extraction (statements/emails) and advisory Q&A.
2. **Human-in-the-Loop Financial Integrity:** No external ingestion (bank CSV, broker PDF, or IMAP email) ever mutates the database silently. All extracted records pass through a deterministic validation and reconciliation preview before atomic user confirmation.
3. **Zero-PII Privacy Boundary:** Sensitive personal identifiers (PAN, Date of Birth, Name, Mobile Last-4) used for auto-unlocking encrypted PDFs remain strictly inside the local Python process and are never sent to AI endpoints.
4. **Lazy Modular Execution:** Using `st.navigation` with lazy page dispatchers, only the active page module under `views/` executes per Streamlit rerun, backed by a TTL-cached read layer (`data_layer.py`) to keep page transitions sub-second.
5. **Graceful Cloud Resilience:** Remote Turso Cloud access uses a pooled Hrana v2 HTTP pipeline with automatic transient retries, query-vs-transport error separation, and time-bounded automatic fallback to local SQLite.

---

## 2. High-Level System Architecture

```mermaid
flowchart TD
    subgraph Client["Presentation Layer (Desktop & Mobile <= 768px)"]
        APP["app.py — Auth, Grouped st.navigation, Lazy Dispatch"]
        UI["ui.py — Design System, Top Quick-Bar, Scope Bar, Quick-Add Dialog"]
        VIEWS["views/ — 12 Modular Pages (Track, Analyze, Grow, Plan, More)"]
        ONB["onboarding.py — 4-Step Tour, Home Checklist, ? Guides, Directory"]
        ESUI["email_sync_ui.py — Unified Smart Email Sync & Review UI"]
    end

    subgraph Domain["Domain, Analytics & AI Engines"]
        IMAP["imap_sync.py — 2-Phase Header-First Scanner"]
        PDF["pdf_password_resolver.py — 100% Local 3-Stage PDF Unlocker"]
        PARSE["statement_parser.py — Gemini + Heuristic Parsers"]
        RECON["reconciliation_engine.py — 3-Tier Matching & Cross-Validation"]
        CAT["categorizer.py — Rule + TF-IDF ML Auto-Categorizer"]
        TAX["tax_engine.py — India Old/New Regime & Capital Gains"]
        ALGO["algo_advisor.py — Core-Satellite Regime & Action Engine"]
        INV["investment_planner.py — SIP, Rebalance, Retirement & AI Chat"]
        DEBT["debt_simulator.py — Snowball / Avalanche Amortization"]
        REP["reports_engine.py & financial_report.py — 6 On-Demand Reports"]
    end

    subgraph Data["Data Access & Caching Layer"]
        DL["data_layer.py — @st.cache_data(ttl=120) Facade & Sandbox Router"]
        SB["sandbox_data.py — Isolated Demo Datasets"]
        DB["database.py — 15-Table Schema, TursoPipelineClient & SQLite"]
    end

    subgraph External["External Services & Storage"]
        TURSO[("Turso Cloud LibSQL\n(/v2/pipeline)")]
        SQLITE[("Local SQLite Fallback\n(data/expenses.db)")]
        GMAIL["Gmail IMAP (993 SSL)"]
        GEMINI["Google Gemini REST API"]
        MKT["Yahoo Finance & AMFI NAV"]
        SMTP["SMTP Server (OTP Recovery)"]
    end

    APP --> UI & VIEWS & ONB
    VIEWS --> UI & ESUI & DL & REP & TAX & ALGO & INV & DEBT
    ESUI --> IMAP & RECON & DL
    IMAP --> PDF & PARSE
    RECON --> CAT
    DL --> DB & SB
    DB --> TURSO & SQLITE
    IMAP --> GMAIL
    PARSE & INV --> GEMINI
    ALGO & INV --> MKT
    APP --> SMTP
```

---

## 3. Information Architecture & Mobile-First UI Design

### Grouped Navigation Structure ([app.py](app.py))
Navigation is organized into **4 functional zones + More**, exposed via Streamlit's grouped left sidebar (`st.navigation(..., position="sidebar")`) and mirrored by an always-visible **Top Quick-Navigation Bar** (`🏠 Home`, `💸 Transactions`, `🎯 Budgets`, `📊 Insights`, `📑 Reports`, `📈 Portfolio`, `➕ Add`) in [ui.py](ui.py):

| Zone | Page Module | Sub-Navigation Pills | Primary Purpose |
| :--- | :--- | :--- | :--- |
| **Track** | [views/home.py](views/home.py) | Single-scroll dashboard | Monthly cash flow KPIs, Quick Actions, Getting Started checklist, Needs Attention alerts, Spending Mix, Recent 5 cards, 6-Month Cash Flow, Net Worth & Health tile |
| **Track** | [views/transactions.py](views/transactions.py) | `📅 Ledger` · `📤 Import` · `🧹 Clean up` | Card-first ledger + inline edit toggle, CSV/Excel/PDF/Image import, Smart Email Sync (when IMAP configured), ML categorizer & duplicate cleaner |
| **Track** | [views/budgets.py](views/budgets.py) | `🎯 Budgets` · `🏆 Goals` | Over-budget-first progress view + single `st.data_editor` table with 3 presets (`50/30/20`, `Match Last FY`, `Cut 10%`), plus savings goals |
| **Analyze** | [views/insights.py](views/insights.py) | `📊 Overview` · `📈 Trends` · `🚨 Alerts` · `📉 Inflation` | Spend treemaps/pies, Monthly/Quarterly/Half-Yearly trends, surge anomaly alerts, personal CPI inflation |
| **Analyze** | [views/reports.py](views/reports.py) | `📄 Statements` · `🩺 Health Report` · `📦 Exports` | Central hub for 6 on-demand print-ready HTML/PDF & Excel reports + raw CSV data backups |
| **Grow** | [views/portfolio.py](views/portfolio.py) | `💼 Holdings` · `🥧 Allocation` · `🧭 Advisor` · `🎯 SIP Planner` | Grouped MF/Stocks/Other holdings, modal Add/Import/Email Sync, live price refresh, allocation drift, Algo + AI Strategist chat, SIP planner |
| **Grow** | [views/loans.py](views/loans.py) | `🏦 Active Loans` · `🔮 Payoff Simulator` | Liability balances, repayment logging, Snowball vs. Avalanche prepayment simulator |
| **Plan** | [views/tax_income.py](views/tax_income.py) | `💵 Income` · `📋 Deductions` · `📈 Capital Gains` · `🧮 Tax Summary` | Visual 4-step guided India tax workspace comparing Old vs. New Regime with advance tax schedules |
| **Plan** | [views/retirement.py](views/retirement.py) | Option A (Guided) / Option B (Natural Text) | FIRE corpus projection, inflation-adjusted lifestyle surge, milestones, 4% SWP, saved scenario runs |
| **More** | [views/academy.py](views/academy.py) | Learning Paths / Quizzes | Interactive financial literacy assessments and sandbox practice missions |
| **More** | [views/settings.py](views/settings.py) | `👤 Profile` · `🔌 Integrations` · `🔒 Security` · `🏠 Family` · `💾 Data` | Profile/DOB/onboarding controls, Gemini/IMAP/PAN/PDF passwords, password reset, Family Join Code, DB status |
| **More** | [views/admin.py](views/admin.py) | `👥 Users & Roles` · `🗄️ Raw DB Log` | Role-gated (Admin / Super Admin) user management and raw DB editor with column safeguards |

### Shared UI Patterns ([ui.py](ui.py) & [onboarding.py](onboarding.py))
- **Unified Scope Bar (`st.session_state["scope"]`):** Synchronizes `view` (`Family` / `Private` / `All`), `fy`, and `month` (`◀ ▶` arrows) across all pages from a single state object.
- **1-Tap Global Quick-Add (`@st.dialog`):** `open_add_transaction_dialog` is reachable from the top bar, sidebar, Home, and Ledger, with `Save` and `Save & Add Another`.
- **Responsive Design (`<= 768px`):** Native dark theme ([.streamlit/config.toml](.streamlit/config.toml)), 2-up responsive KPI grids, multi-column wrapping top bar, `44px` minimum button touch targets, and `3.6rem` / `3.3rem` top clearance below Streamlit's fixed header.
- **4-Layer Progressive Onboarding ([onboarding.py](onboarding.py)):** (1) First-login 4-step Welcome Tour dialog, (2) auto-checked 5-step Getting Started checklist on Home, (3) compact `❓ Guide` popover in every page header, and (4) searchable *"Where do I find...?"* Navigation Guide dialog.

---

## 4. Data Architecture & Entity-Relationship Model

FinCompass persists 15 relational tables initialized idempotently via `init_db()` in [database.py](database.py). All household data is scoped by `family_id`, while personal privacy is enforced via `visibility` (`Family` vs. `Private`) + `username`.

```mermaid
erDiagram
    families ||--o{ users : "contains"
    families ||--o{ expenses : "owns"
    families ||--o{ budgets : "sets"
    families ||--o{ investments : "holds"
    families ||--o{ debts : "owes"
    families ||--o{ savings_goals : "tracks"
    families ||--o{ income_sources : "earns"
    users ||--o{ email_sync_log : "logs_synced"
    users ||--o{ pdf_password_patterns : "learns_formula"
    users ||--o{ tax_deductions : "claims"
    users ||--o{ capital_gains_entries : "reports"
    users ||--o{ saved_retirement_plans : "saves"
    users ||--o{ portfolio_snapshots : "records"
    debts ||--o{ debt_payments : "amortizes"

    families {
        int id PK
        text family_code UK
        text family_name
    }
    users {
        int id PK
        text username UK
        text password_hash
        text role
        int family_id FK
        text dob
        text imap_email
        text pan_number
        text mobile_last4
        int onboarding_completed
    }
    expenses {
        int id PK
        date expense_date
        text financial_year
        text category
        real amount
        text transaction_type
        text visibility
        text username
        int family_id FK
    }
    investments {
        int id PK
        text username
        text platform
        text investment_type
        real investment_amount
        real current_value
        real units
        text isin
        text folio_number
        real stop_loss_pct
        real target_profit_pct
        int family_id FK
    }
    email_sync_log {
        int id PK
        text username
        text message_id UK
        text sync_scope
        int items_extracted
    }
    pdf_password_patterns {
        int id PK
        text username
        text sender_domain UK
        text formula
    }
```

### Complete 15-Table Inventory
| Domain | Tables |
| :--- | :--- |
| **Multi-Tenant Identity** | `families`, `users` (auth hashes, OTP recovery, DOB/profile, IMAP/Gemini/PDF/PAN credentials, onboarding flags) |
| **Cash Flow & Budgeting** | `expenses` (stores both `Expense` and `Income` with `financial_year`, `quarter`, `half_year`, `visibility`), `budgets`, `savings_goals` |
| **Wealth & Liabilities** | `investments` (with `isin`, `folio_number`, `stop_loss_pct`, `target_profit_pct`, `last_reconciled_at`), `portfolio_snapshots`, `debts`, `debt_payments` |
| **Tax & Retirement** | `income_sources`, `tax_deductions`, `capital_gains_entries`, `saved_retirement_plans` |
| **Email Sync & Security** | `email_sync_log` (`UNIQUE(username, message_id)`), `pdf_password_patterns` (`UNIQUE(username, sender_domain)` — abstract formula only) |

---

## 5. Cloud Database Resilience & Caching Layer

### Dual-Engine Persistence (`TursoPipelineClient` + SQLite Fallback)
In [database.py](database.py), legacy `libsql_client` `/v1/execute` calls were replaced with a pooled Hrana v2 HTTP client (`TursoPipelineClient`) targeting Turso's `/v2/pipeline` endpoint over `requests.Session` (with `urllib.request` fallback):

```mermaid
sequenceDiagram
    participant View as Page View
    participant DL as data_layer.py (@st.cache_data)
    participant DB as database.py (TursoPipelineClient)
    participant Turso as Turso Cloud (/v2/pipeline)
    participant Local as Local SQLite (data/expenses.db)

    View->>DL: get_expenses_df(fy, user, family_id)
    alt Sandbox Mode Active
        DL-->>View: sandbox_data mock DataFrame
    else Cache Hit (TTL <= 120s)
        DL-->>View: Cached DataFrame copy (0 DB calls)
    else Cache Miss
        DL->>DB: get_expenses_df(...)
        DB->>Turso: POST /v2/pipeline (pooled TLS, up to 3 retries)
        alt Turso OK
            Turso-->>DB: Typed JSON rows
            DB-->>DL: DataFrame
        else TursoTransportError (5xx / DNS / timeout)
            DB->>DB: disable_turso() for 60s cooldown
            DB->>Local: Execute query on fallback SQLite
            Local-->>DB: Fallback DataFrame
        else TursoQueryError (SQL error)
            DB-->>View: Propagate without disabling Turso
        end
        DL-->>View: Cached DataFrame copy
    end
```

### Key Performance & Reliability Safeguards
- **Write-Triggered Cache Invalidation:** Every write wrapper in [data_layer.py](data_layer.py) calls `invalidate_data_cache()` so mutations appear immediately while reads stay cached for 120s.
- **Batched Pipelines:** Bulk writes (`insert_expenses`, `batch_set_category_budgets`) execute inside a single `/v2/pipeline` HTTP request.
- **Process-Level Guards:** `_DB_INITIALIZED` and `_SEED_CHECKED` ensure schema DDL migrations and seed checks execute once per server process rather than per rerun.
- **Auto-Recovery Cooldown:** Network failures switch to local SQLite for 60 seconds (`_turso_disabled_until`) and auto-retry afterward, with an explicit `🔄 Retry Turso Cloud Connection` banner button in [app.py](app.py).
- **Hot-Reload Self-Healing:** `email_sync_ui._ensure_fresh_sync_modules()` detects and reloads stale `sys.modules` caches during live Streamlit Cloud git pulls.

---

## 6. Key Subsystem Designs

### 6.1 Smart Email Sync, Local PDF Unlock & Cross-Validation Pipeline

```mermaid
flowchart LR
    A["Phase 1: IMAP Header Scan\n(BODY.PEEK headers only)"] --> B["Skip synced Message-IDs\n(email_sync_log)"]
    B --> C["Classify Financial Email\n(BSE, NSE, 35+ AMCs, RTAs,\nBrokers, Banks, UPI)\nExclude Promo Spam"]
    C --> D["Phase 2: Fetch Full Body\n(Plain + HTML fallback)\n+ PDF/CSV/XLSX"]
    D --> E{"Encrypted PDF?"}
    E -->|"Yes"| F["pdf_password_resolver.py\n(100% Local, Zero PII to AI)\n0: Learned Formula + Saved\n1: Email Hint Rule Engine\n2: ~45 Indian Conventions"]
    F -->|"Unlocked"| G["Save Abstract Formula\nfor Sender Domain"]
    F -->|"Still Locked"| H["Inline Locked PDF Box\n(Shows Hint, No Re-scan)"]
    E -->|"No"| I["Gemini Extraction\n(statement_parser.py)"]
    G --> I
    I --> J["reconciliation_engine.py\n• Exchange vs Broker Dedup\n• 3-Tier Holding Match\n• Drift Policy Toggle\n• SIP -> Insurance & Investments\n  + Suggested Portfolio Tag"]
    J --> K["User Review & 1-Click Apply\n(Atomic DB Update + Sync Log)"]
```

#### Highlights
- **Broad Indian Coverage ([imap_sync.py](imap_sync.py)):** Covers BSE (`bseindia`, `bsestar`, `iccl`), NSE (`nseindia`, `nsccl`, `mfss`), NSDL/CDSL, CAMS/KFintech/MFCentral, 35+ Indian AMCs, stock registrars (Link Intime/MUFG, Bigshare, Cameo), RBI Retail Direct, bond platforms, EPFO/NPS, ULIPs, and all major brokers & banks.
- **Exchange-vs-Broker Cross-Verification ([reconciliation_engine.py](reconciliation_engine.py)):** Duplicate trade alerts from NSE/BSE and a broker on the same date (±1 day) are merged into one row retaining the broker's ISIN/details with a `✅ Verified by NSE/BSE` indicator.
- **User Control & Non-Destructive Audits:** Users toggle between *Update existing + add new* and *Add new only (keep existing manual)* and can override any row; updates preserve user-configured `stop_loss_pct`, `target_profit_pct`, `market_cap`, and `sector_segment`. Holdings missing from a full CAS snapshot trigger an informational audit alert rather than auto-deletion.
- **Uncluttered Gating:** Email Sync is enabled inside `Transactions → Import` and `Portfolio → Add / Import` **only** when Gmail IMAP is configured in `Settings → Integrations`. Manual PDF uploads explicitly prompt the user for the password.

### 6.2 Hybrid Reporting Architecture ([reports_engine.py](reports_engine.py) & [financial_report.py](financial_report.py))
- All 6 reports are generated **strictly on demand** (button-triggered, cached in `st.session_state` rather than rebuilt on every rerun):
  1. **Monthly Statement** (HTML/PDF + Excel)
  2. **FY Annual Summary** (HTML/PDF + Excel)
  3. **Portfolio Valuation Statement** (HTML/PDF + Excel)
  4. **Tax Liability Summary** (HTML/PDF)
  5. **Debt & Amortization Schedule** (HTML/PDF + Excel)
  6. **360° Financial Health Audit** (5-pillar 0–100 diagnostic score: Savings Rate, Emergency Runway, Debt Burden, Net Worth/Solvency, Diversification — customizable HTML/PDF + multi-tab `openpyxl` Excel)

### 6.3 Wealth, Tax & Advisory Engines
- **Algorithmic Portfolio Advisor ([algo_advisor.py](algo_advisor.py)):** Evaluates Nifty 50 / India VIX market regime (cached `@st.cache_data(ttl=3600)`) and applies Risk-Budgeted Core-Satellite rules to produce holding-level `HOLD / BUY / TRIM / REVIEW` recommendations.
- **India Tax Engine ([tax_engine.py](tax_engine.py)):** Computes Old vs. New Regime tax slabs, surcharge, 4% cess, Chapter VI-A deductions (80C, 80D, HRA, NPS 80CCD(1B)/(2)), STCG/LTCG schedules, advance tax installments, and TTL-cached passive dividend derivation.
- **Retirement & Debt Engines ([investment_planner.py](investment_planner.py), [debt_simulator.py](debt_simulator.py)):** Models guided (Option A) and natural-language milestone parsing (Option B) for retirement corpus & 4% SWP, alongside Snowball vs. Avalanche early-payoff simulations.

---

## 7. Security, Privacy & Governance Controls

| Control Area | Implementation |
| :--- | :--- |
| **Authentication & Recovery** | Salted password hashing (`hash_password` / `verify_password`), mandatory recovery email & hashed security answer, time-limited hashed OTP via [email_utils.py](email_utils.py) |
| **Multi-Tenant Isolation** | Every query filters by `family_id`; `Private` transactions are visible only to their owning `username`; Super Admin household switching is role-gated |
| **Secrets Hygiene** | `.streamlit/secrets.toml`, `*.env`, and `data/` are excluded via [.gitignore](.gitignore); API keys and IMAP/PDF/PAN fields use `type="password"` inputs |
| **Zero-PII PDF Unlocking** | [pdf_password_resolver.py](pdf_password_resolver.py) runs 100% locally; only abstract formula tokens (never plaintext PAN/DOB/passwords) are stored in `pdf_password_patterns` |
| **Sandbox Safety** | Sandbox mode is strictly gated on `st.session_state.get("is_sandbox_mode", False)` and intercepts all reads/writes in [data_layer.py](data_layer.py) so real records are never modified |

---

## 8. Codebase Module Map

| Module | Lines | Responsibility |
| :--- | ---: | :--- |
| [app.py](app.py) | 532 | Entrypoint, auth & recovery screens, Turso status banner, grouped `st.navigation`, lazy page dispatch |
| [ui.py](ui.py) | 894 | Mobile-first CSS, Top Quick-Nav bar, Scope Bar, KPI grids, transaction cards, `navigate_to`, Quick-Add `@st.dialog` |
| [views/](views) (12 modules) | 3,901 | Modular domain pages (`home`, `transactions`, `budgets`, `insights`, `reports`, `portfolio`, `loans`, `tax_income`, `retirement`, `academy`, `settings`, `admin`) |
| [database.py](database.py) | 3,877 | 15-table schema migrations, `TursoPipelineClient` (Hrana v2), SQLite fallback, CRUD & reconciliation persistence |
| [data_layer.py](data_layer.py) | 369 | `@st.cache_data(ttl=120)` cached read facade, write-triggered invalidation, sandbox routing |
| [onboarding.py](onboarding.py) | 769 | 4-step Welcome Tour, live Home Getting Started checklist, 12 page `❓ Guide` popovers, searchable intent directory |
| [imap_sync.py](imap_sync.py) | 644 | 2-phase header-first IMAP scanner, BSE/NSE/AMC/RTA/bank classifier, HTML-to-text extractor, AI routing |
| [pdf_password_resolver.py](pdf_password_resolver.py) | 554 | 100% local 3-stage PDF unlocker, email hint rule parser, ~45 Indian conventions, sender formula learning |
| [reconciliation_engine.py](reconciliation_engine.py) | 631 | 3-tier holding matcher, exchange-vs-broker dedup, drift policy, SIP debit tagging, CAS audit alerts |
| [email_sync_ui.py](email_sync_ui.py) | 599 | Shared uncluttered Smart Email Sync UI, reconciliation review editors, inline locked-PDF unlocker |
| [statement_parser.py](statement_parser.py) | 567 | Gemini REST + heuristic ICICI/Anand Rathi parsers, shared `decrypt_pdf_bytes` |
| [tax_engine.py](tax_engine.py) | 2,243 | India Old/New Regime tax engine, deductions, capital gains, advance tax, cached dividend derivation |
| [investment_planner.py](investment_planner.py) | 2,047 | SIP planning, rebalancing, retirement Option A/B parser, benchmark trends, AI strategist chat |
| [financial_report.py](financial_report.py) | 1,285 | 5-pillar Financial Health scoring engine and customisable HTML/Excel executive audit report |
| [reports_engine.py](reports_engine.py) | 510 | Shared on-demand generators for Monthly, FY, Portfolio, Tax, and Debt HTML/Excel reports |
| [algo_advisor.py](algo_advisor.py) | 510 | Market regime detector (`@st.cache_data(ttl=3600)`) and Core-Satellite holding action engine |
| [categorizer.py](categorizer.py) | 342 | Keyword + TF-IDF / Naive Bayes auto-categorizer trained on user history |
| [financial_academy.py](financial_academy.py) | 233 | Interactive literacy assessment, coaching paths, and fallback engine |
| [live_market_tracker.py](live_market_tracker.py) & [amfi_lookup.py](amfi_lookup.py) | 160 | Live equity (`yfinance`) and AMFI mutual fund scheme/NAV resolution |
| [debt_simulator.py](debt_simulator.py) | 80 | Loan amortization and Snowball vs. Avalanche prepayment simulator |

---

## 9. Testing, Verification & Release Governance

- **Automated Unit & Integration Suite ([test_app.py](test_app.py)):** 30 comprehensive suites covering auth, multi-family isolation, visibility scoping, ML categorization, Turso Hrana v2 encoding/fallback/cooldown, reports generation, onboarding state, BSE/NSE/AMC email classification, reconciliation & alert preservation, and 100% local PDF password resolution.
- **UI Regression Verification (`Streamlit AppTest`):** All 12 view modules and 34 view/sub-pill states are verified programmatically in both real SQLite and Sandbox modes to catch missing columns, session-state bugs, or widget regressions before push.
- **Release Governance ([.agents/AGENTS.md](.agents/AGENTS.md)):** Every git commit updates [RELEASE_NOTES.md](RELEASE_NOTES.md) with newly added capabilities and defects fixed.

---

## 10. Potential Future Architectural Evolution

1. **Encryption at Rest for Sensitive Profile Columns:** Wrap `pan_number`, `imap_app_password`, and fallback PDF passwords with Fernet (`cryptography` is already in [requirements.txt](requirements.txt)) keyed from Streamlit Secrets.
2. **Read-Only Tool-Calling AI Copilot:** Layer a cross-domain runtime agent over the existing deterministic engines (`tax_engine`, `debt_simulator`, `algo_advisor`, `financial_report`) to answer multi-module *"what-if"* questions while keeping all writes human-approved.
3. **Scheduled Background Sync Worker:** Run the 2-phase header-first IMAP scanner on a scheduled cadence (e.g., nightly) to pre-stage reconciliation drafts for 1-click morning review.
