"""
Live Market Price Tracker for FinCompass (Indian Mutual Funds via AMFI + Stocks/ETFs via yfinance).

Supports both interactive on-demand refreshes and headless scheduled GitHub Actions cron runs:
  - Mutual Funds: Official AMFI NAVAll.txt (1 HTTP request for all ~12,000 Indian schemes)
    with Tier-1 ISIN match, Tier-2 Scheme Code match, and Tier-3 normalized name match.
  - Stocks & ETFs: Real NSE (.NS) / BSE (.BO) quotes via batched yfinance.download()
    with symbol deduplication across all users and 1-day change (prev_close_price).
  - Safety Guards: Never overwrites manual assets (FD/PPF/EPF/Real Estate) or zero-unit rows;
    flags anomalous >45% single-day jumps as 'Review' instead of blindly corrupting values.
  - User-Driven Cadence: Evaluates per-user stock/MF sync intervals & alert email schedules.
"""

from __future__ import annotations

import datetime
import re
from typing import Any, Callable, Dict, List, Optional, Tuple

import pandas as pd
import requests

AMFI_NAV_URL = "https://www.amfiindia.com/spages/NAVAll.txt"
IST_OFFSET = datetime.timedelta(hours=5, minutes=30)

# User-selectable sync & alert frequency catalogs (value -> display label)
STOCK_SYNC_FREQ_OPTIONS: Dict[str, str] = {
    "30m": "Every 30 mins (Market Hours: 9:30 AM – 4:00 PM IST)",
    "hourly": "Hourly (Market Hours: 9:30 AM – 4:00 PM IST)",
    "twice_daily": "Twice Daily (Midday & Market Close)",
    "daily": "Daily at Market Close (~4:00 PM IST)",
    "off": "Manual Only (Auto-Sync Off)",
}

MF_SYNC_FREQ_OPTIONS: Dict[str, str] = {
    "nightly": "Nightly (after AMFI NAV ~9:30 PM & 11:30 PM IST)",
    "weekly": "Weekly (Fridays after AMFI NAV)",
    "off": "Manual Only (Auto-Sync Off)",
}

ALERT_EMAIL_FREQ_OPTIONS: Dict[str, str] = {
    "off": "Off (In-App Alert Banner Only)",
    "immediate": "Immediate on Breach (max 1 email / holding / day)",
    "daily": "Daily Digest (Market Close ~4:00 PM IST)",
    "weekly": "Weekly Digest (Fridays)",
}

# Curated NSE symbol aliases for common Indian stocks & ETFs
COMMON_NSE_ALIASES: Dict[str, str] = {
    "RELIANCE": "RELIANCE.NS",
    "RELIANCE INDUSTRIES": "RELIANCE.NS",
    "TCS": "TCS.NS",
    "TATA CONSULTANCY SERVICES": "TCS.NS",
    "HDFC BANK": "HDFCBANK.NS",
    "HDFCBANK": "HDFCBANK.NS",
    "ICICI BANK": "ICICIBANK.NS",
    "ICICIBANK": "ICICIBANK.NS",
    "INFOSYS": "INFY.NS",
    "INFY": "INFY.NS",
    "STATE BANK OF INDIA": "SBIN.NS",
    "SBI": "SBIN.NS",
    "SBIN": "SBIN.NS",
    "BHARTI AIRTEL": "BHARTIARTL.NS",
    "AIRTEL": "BHARTIARTL.NS",
    "ITC": "ITC.NS",
    "LARSEN & TOUBRO": "LT.NS",
    "LARSEN AND TOUBRO": "LT.NS",
    "L&T": "LT.NS",
    "KOTAK MAHINDRA BANK": "KOTAKBANK.NS",
    "KOTAK BANK": "KOTAKBANK.NS",
    "AXIS BANK": "AXISBANK.NS",
    "HINDUSTAN UNILEVER": "HINDUNILVR.NS",
    "HUL": "HINDUNILVR.NS",
    "BAJAJ FINANCE": "BAJFINANCE.NS",
    "BAJAJ FINSERV": "BAJAJFINSV.NS",
    "MARUTI SUZUKI": "MARUTI.NS",
    "MARUTI": "MARUTI.NS",
    "MAHINDRA & MAHINDRA": "M&M.NS",
    "M&M": "M&M.NS",
    "TATA MOTORS": "TATAMOTORS.NS",
    "TATA STEEL": "TATASTEEL.NS",
    "TATA POWER": "TATAPOWER.NS",
    "SUN PHARMA": "SUNPHARMA.NS",
    "SUN PHARMACEUTICAL": "SUNPHARMA.NS",
    "HCL TECHNOLOGIES": "HCLTECH.NS",
    "HCL TECH": "HCLTECH.NS",
    "WIPRO": "WIPRO.NS",
    "TECH MAHINDRA": "TECHM.NS",
    "TITAN": "TITAN.NS",
    "TITAN COMPANY": "TITAN.NS",
    "ASIAN PAINTS": "ASIANPAINT.NS",
    "ULTRATECH CEMENT": "ULTRACEMCO.NS",
    "NTPC": "NTPC.NS",
    "POWER GRID": "POWERGRID.NS",
    "ONGC": "ONGC.NS",
    "COAL INDIA": "COALINDIA.NS",
    "ADANI ENTERPRISES": "ADANIENT.NS",
    "ADANI PORTS": "ADANIPORTS.NS",
    "ZOMATO": "ETERNAL.NS",
    "ETERNAL": "ETERNAL.NS",
    "TRENT": "TRENT.NS",
    "BEL": "BEL.NS",
    "BHARAT ELECTRONICS": "BEL.NS",
    "HAL": "HAL.NS",
    "HINDUSTAN AERONAUTICS": "HAL.NS",
    "IRCTC": "IRCTC.NS",
    "DMART": "DMART.NS",
    "AVENUE SUPERMARTS": "DMART.NS",
    "BAJAJ AUTO": "BAJAJ-AUTO.NS",
    "CIPLA": "CIPLA.NS",
    "DR REDDY": "DRREDDY.NS",
    "DR REDDYS": "DRREDDY.NS",
    "DIVIS LAB": "DIVISLAB.NS",
    "NESTLE INDIA": "NESTLEIND.NS",
    "BRITANNIA": "BRITANNIA.NS",
    "PIDILITE": "PIDILITEIND.NS",
    "JIO FINANCIAL": "JIOFIN.NS",
    "JIOFIN": "JIOFIN.NS",
    "NIFTY BEES": "NIFTYBEES.NS",
    "NIFTYBEES": "NIFTYBEES.NS",
    "JUNIOR BEES": "JUNIORBEES.NS",
    "JUNIORBEES": "JUNIORBEES.NS",
    "BANK BEES": "BANKBEES.NS",
    "BANKBEES": "BANKBEES.NS",
    "GOLD BEES": "GOLDBEES.NS",
    "GOLDBEES": "GOLDBEES.NS",
    "SILVER BEES": "SILVERBEES.NS",
    "SILVERBEES": "SILVERBEES.NS",
    "IT BEES": "ITBEES.NS",
    "ITBEES": "ITBEES.NS",
    "LIQUID BEES": "LIQUIDBEES.NS",
    "LIQUIDBEES": "LIQUIDBEES.NS",
    "MON100": "MON100.NS",
    "MAFANG": "MAFANG.NS",
    # ICICI Direct 6-letter scrip codes -> official NSE tickers
    "ADAENT": "ADANIENT.NS",
    "ANARAT": "ANANDRATHI.NS",
    "ASHLEY": "ASHOKLEY.NS",
    "ASIPAI": "ASIANPAINT.NS",
    "ASTPOL": "ASTRAL.NS",
    "AXIBAN": "AXISBANK.NS",
    "BHAELE": "BEL.NS",
    "CADHEA": "ZYDUSLIFE.NS",
    "CANBAN": "CANBK.NS",
    "COALIN": "COALINDIA.NS",
    "COMAGE": "CAMS.NS",
    "DABIND": "DABUR.NS",
    "ENGIND": "ENGINERSIN.NS",
    "FEDBAN": "FEDERALBNK.NS",
    "GODCON": "GODREJCP.NS",
    "HDFBAN": "HDFCBANK.NS",
    "HINAER": "HAL.NS",
    "HINDAL": "HINDALCO.NS",
    "HINLEV": "HINDUNILVR.NS",
    "HYUMOT": "HYUNDAI.NS",
    "ICI150": "MIDCAPIETF.NS",
    "IDFBAN": "IDFCFIRSTB.NS",
    "INDOIL": "IOC.NS",
    "INDRAI": "IRCTC.NS",
    "INFTEC": "INFY.NS",
    "JSWENE": "JSWENERGY.NS",
    "KECIN": "KEC.NS",
    "LARTOU": "LT.NS",
    "LGELEC": "LGEINDIA.NS",
    "LIC": "LICI.NS",
    "LTFINA": "LTF.NS",
    "MAHMAH": "M&M.NS",
    "MOTNAS": "MON100.NS",
    "NAGCON": "NCC.NS",
    "NATPHA": "NATCOPHARM.NS",
    "NOVART": "NOVARTIND.NS",
    "NTPGRE": "NTPCGREEN.NS",
    "OILIND": "OIL.NS",
    "PETLNG": "PETRONET.NS",
    "PINLAB": "PINELABS.NS",
    "PNCINF": "PNCINFRA.NS",
    "POWGRI": "POWERGRID.NS",
    "PUNBAN": "PNB.NS",
    "RAICOR": "RAILTEL.NS",
    "RAIVIK": "RVNL.NS",
    "RELIND": "RELIANCE.NS",
    "STABAN": "SBIN.NS",
    "TATCAP": "TATACAP.NS",
    "TITIND": "TITAN.NS",
    "UJJSMA": "UJJIVANSFB.NS",
    "VEDLIM": "VEDL.NS",
}

_MANUAL_ASSET_KEYWORDS = (
    "deposit", "fd", "rd", "epf", "ppf", "nps", "kvp", "nsc",
    "real estate", "property", "startup", "ulip", "insurance",
    "bond", "g-sec", "sgb", "sovereign gold", "post office", "cash",
)


def _utc_now_naive() -> datetime.datetime:
    return datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)


def _safe_int(val: Any, default: int = 0) -> int:
    """Convert any scalar (including float NaN / pd.NA / None) safely to int."""
    if val is None:
        return default
    try:
        if pd.isna(val):
            return default
    except Exception:
        pass
    try:
        return int(float(val))
    except (ValueError, TypeError, OverflowError):
        return default


def _safe_float(val: Any, default: float = 0.0) -> float:
    """Convert any scalar (including float NaN / inf / pd.NA / None) safely to finite float."""
    if val is None:
        return default
    try:
        if pd.isna(val):
            return default
    except Exception:
        pass
    try:
        f = float(val)
        if pd.isna(f) or f in (float("inf"), float("-inf")):
            return default
        return f
    except (ValueError, TypeError):
        return default


def _now_ist(now_utc: Optional[datetime.datetime] = None) -> datetime.datetime:
    base = now_utc or _utc_now_naive()
    if base.tzinfo is not None:
        base = base.astimezone(datetime.timezone.utc).replace(tzinfo=None)
    return base + IST_OFFSET


def _parse_ts_utc(ts_val: Any) -> Optional[datetime.datetime]:
    if ts_val is None:
        return None
    if isinstance(ts_val, datetime.datetime):
        return ts_val.replace(tzinfo=None)
    s = str(ts_val).strip()
    if not s or s.lower() in ("none", "nat", "nan"):
        return None
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d"):
        try:
            return datetime.datetime.strptime(s[:19], fmt)
        except ValueError:
            continue
    try:
        dt = pd.to_datetime(s, errors="coerce")
        if pd.notna(dt):
            return dt.to_pydatetime().replace(tzinfo=None)
    except Exception:
        pass
    return None


def is_indian_market_open(now_utc: Optional[datetime.datetime] = None) -> bool:
    """Return True during NSE regular session (Mon–Fri, 09:15–15:30 IST)."""
    ist = _now_ist(now_utc)
    if ist.weekday() >= 5:
        return False
    mins = ist.hour * 60 + ist.minute
    return (9 * 60 + 15) <= mins <= (15 * 60 + 30)


def is_user_sync_due(
    freq: str,
    last_sync_at: Any,
    now_utc: Optional[datetime.datetime] = None,
    asset_kind: str = "stocks",
    force: bool = False,
) -> bool:
    """Determine if a user's holdings are due for scheduled live price sync."""
    freq_clean = (freq or ("hourly" if asset_kind == "stocks" else "nightly")).strip().lower()
    if freq_clean == "off":
        return False
    if force:
        return True

    now = (now_utc or _utc_now_naive()).replace(tzinfo=None)
    ist = now + IST_OFFSET
    last_dt = _parse_ts_utc(last_sync_at)
    if last_dt is None:
        return True

    elapsed_mins = (now - last_dt).total_seconds() / 60.0

    if asset_kind == "stocks":
        if freq_clean == "30m":
            return elapsed_mins >= 25
        if freq_clean == "hourly":
            return elapsed_mins >= 55
        if freq_clean == "twice_daily":
            return elapsed_mins >= 170
        if freq_clean == "daily":
            # Due after 15:30 IST if not yet synced today, or if > 20h elapsed
            last_ist = last_dt + IST_OFFSET
            if last_ist.date() < ist.date() and (ist.hour > 15 or (ist.hour == 15 and ist.minute >= 30)):
                return True
            return elapsed_mins >= 20 * 60
        return elapsed_mins >= 55

    # Mutual Funds
    if freq_clean == "nightly":
        return elapsed_mins >= 10 * 60
    if freq_clean == "weekly":
        if ist.weekday() == 4 and elapsed_mins >= 18 * 60:
            return True
        return elapsed_mins >= 6 * 24 * 60
    return elapsed_mins >= 10 * 60


def is_alert_email_due(
    alert_freq: str,
    last_alert_at: Any,
    now_utc: Optional[datetime.datetime] = None,
    alerts_count: int = 0,
) -> bool:
    """Determine if an alert email should be sent for this user given their configured cadence."""
    if alerts_count <= 0:
        return False
    af = (alert_freq or "off").strip().lower()
    if af == "off":
        return False
    if af == "immediate":
        return True

    now = (now_utc or _utc_now_naive()).replace(tzinfo=None)
    ist = now + IST_OFFSET
    last_dt = _parse_ts_utc(last_alert_at)

    if af == "daily":
        # Send daily digest once per day after 15:30 IST (market close) or if >22h elapsed
        if last_dt is not None:
            last_ist = last_dt + IST_OFFSET
            if last_ist.date() == ist.date():
                return False
        return (ist.hour > 15 or (ist.hour == 15 and ist.minute >= 30)) or (last_dt is None)

    if af == "weekly":
        # Send weekly digest on Fridays after 15:30 IST (or if > 6.5 days since last email)
        if last_dt is not None and (now - last_dt).total_seconds() < 5 * 24 * 3600:
            return False
        return (ist.weekday() == 4 and ist.hour >= 15) or (last_dt is None)

    return False


def _normalize_scheme_text(text: str) -> str:
    s = str(text or "").lower().strip()
    s = re.sub(r"[^a-z0-9\s]", " ", s)
    s = re.sub(r"\s+", " ", s).strip()
    return s


def parse_amfi_nav_text(raw_text: str) -> Dict[str, Any]:
    """
    Pure parser for AMFI NAVAll.txt format:
    Scheme Code;ISIN Div Payout/ISIN Growth;ISIN Div Reinvestment;Scheme Name;Net Asset Value;Date
    """
    by_isin: Dict[str, Dict[str, Any]] = {}
    by_code: Dict[str, Dict[str, Any]] = {}
    by_name: Dict[str, Dict[str, Any]] = {}
    entries: List[Dict[str, Any]] = []

    if not raw_text:
        return {"by_isin": by_isin, "by_code": by_code, "by_name": by_name, "entries": entries}

    for line in raw_text.splitlines():
        if ";" not in line:
            continue
        parts = [p.strip() for p in line.split(";")]
        if len(parts) < 5 or not parts[0].isdigit():
            continue
        code = parts[0]
        isin1 = parts[1].upper() if len(parts) > 1 and parts[1] not in ("-", "") else ""
        isin2 = parts[2].upper() if len(parts) > 2 and parts[2] not in ("-", "") else ""
        scheme_name = parts[3]
        nav_str = parts[4]
        nav_date_raw = parts[5] if len(parts) > 5 else ""

        try:
            nav = float(nav_str)
            if nav <= 0:
                continue
        except ValueError:
            continue

        # Normalize AMFI date (e.g. '04-Dec-2026' -> '2026-12-04')
        nav_date_iso = ""
        if nav_date_raw:
            try:
                from config import normalize_indian_date_str
                nav_date_iso = normalize_indian_date_str(nav_date_raw, fallback=nav_date_raw)
            except Exception:
                nav_date_iso = nav_date_raw

        entry = {
            "scheme_code": code,
            "isin": isin1 or isin2,
            "scheme_name": scheme_name,
            "nav": nav,
            "as_of": nav_date_iso,
            "source": "AMFI",
        }
        entries.append(entry)
        by_code[code] = entry
        if isin1 and len(isin1) == 12:
            by_isin[isin1] = entry
        if isin2 and len(isin2) == 12:
            by_isin[isin2] = entry
        norm_name = _normalize_scheme_text(scheme_name)
        if norm_name:
            by_name[norm_name] = entry

    return {"by_isin": by_isin, "by_code": by_code, "by_name": by_name, "entries": entries}


def fetch_amfi_nav_catalog(timeout: int = 15) -> Dict[str, Any]:
    """Fetch and parse the official AMFI NAVAll.txt feed (1 HTTP call)."""
    try:
        resp = requests.get(AMFI_NAV_URL, timeout=timeout, headers={"User-Agent": "FinCompass/1.0"})
        resp.raise_for_status()
        return parse_amfi_nav_text(resp.text)
    except Exception as e:
        print(f"Failed to fetch AMFI NAV catalog: {e}")
        return {"by_isin": {}, "by_code": {}, "by_name": {}, "entries": []}


def fetch_amfi_nav_data() -> Dict[str, float]:
    """Legacy wrapper returning {lowercase_scheme_name: nav}."""
    cat = fetch_amfi_nav_catalog()
    return {e["scheme_name"].lower(): e["nav"] for e in cat.get("entries", [])}


def match_amfi_holding(row: Dict[str, Any], catalog: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """
    Match a mutual fund holding against the AMFI catalog:
      1. Exact ISIN (100% deterministic)
      2. Exact AMFI Scheme Code (ticker_symbol / description / platform)
      3. Normalized name exact match -> token-overlap match respecting Direct/Regular & Growth/IDCW
    """
    if not catalog or not catalog.get("entries"):
        return None

    # Tier 1: ISIN
    isin = str(row.get("isin") or "").strip().upper()
    if isin and isin in catalog["by_isin"]:
        return catalog["by_isin"][isin]

    # Tier 2: Scheme Code
    for cand_key in ("ticker_symbol", "description", "platform"):
        val = str(row.get(cand_key) or "").strip()
        if val.isdigit() and val in catalog["by_code"]:
            return catalog["by_code"][val]

    # Tier 3: Name match
    candidates = []
    for k in ("resolved_name", "description"):
        v = str(row.get(k) or "").strip()
        if v and not v.isdigit():
            candidates.append(v)

    for raw_name in candidates:
        norm = _normalize_scheme_text(raw_name)
        if not norm:
            continue
        if norm in catalog["by_name"]:
            return catalog["by_name"][norm]

        # Token overlap with Direct/Regular and Growth/IDCW preference
        want_regular = "regular" in norm
        want_idcw = any(w in norm for w in ("idcw", "dividend", "payout"))
        q_tokens = {t for t in norm.split() if len(t) > 1 and t not in ("fund", "plan", "option", "scheme", "mutual", "direct", "regular", "growth", "idcw")}
        if not q_tokens:
            continue

        best_entry = None
        best_score = 0.0
        for entry in catalog["entries"]:
            e_norm = _normalize_scheme_text(entry["scheme_name"])
            if want_regular != ("regular" in e_norm):
                continue
            e_is_idcw = any(w in e_norm for w in ("idcw", "dividend", "payout"))
            if want_idcw != e_is_idcw:
                continue
            e_tokens = {t for t in e_norm.split() if len(t) > 1 and t not in ("fund", "plan", "option", "scheme", "mutual", "direct", "regular", "growth", "idcw")}
            if not e_tokens:
                continue
            overlap = len(q_tokens & e_tokens)
            if overlap == 0:
                continue
            recall = overlap / len(q_tokens)
            precision = overlap / len(e_tokens)
            score = 0.65 * recall + 0.35 * precision
            if score > best_score:
                best_score = score
                best_entry = entry

        if best_entry is not None and best_score >= 0.68:
            return best_entry

    return None


def resolve_stock_ticker_candidates(row: Dict[str, Any]) -> List[str]:
    """Return ordered list of Yahoo Finance ticker candidates (.NS preferred, .BO fallback)."""
    saved = str(row.get("ticker_symbol") or "").strip().upper()
    if saved:
        if "." in saved:
            return [saved]
        return [f"{saved}.NS", f"{saved}.BO"]

    cands: List[str] = []
    for key in ("description", "resolved_name"):
        raw = str(row.get(key) or "").strip().upper()
        if not raw:
            continue
        # Strip common corporate suffixes
        cleaned = re.sub(r"\b(LIMITED|LTD|INDIA|PVT|PRIVATE|CORP|CORPORATION|EQ|BE)\b", "", raw)
        cleaned = re.sub(r"[^A-Z0-9&\-\.\s]", " ", cleaned)
        cleaned = re.sub(r"\s+", " ", cleaned).strip()
        if not cleaned:
            continue

        if cleaned in COMMON_NSE_ALIASES:
            t = COMMON_NSE_ALIASES[cleaned]
            if t not in cands:
                cands.append(t)
            continue

        # Direct ticker with exchange suffix already included
        if re.match(r"^[A-Z0-9&\-]{2,20}\.(NS|BO)$", cleaned):
            if cleaned not in cands:
                cands.append(cleaned)
            continue

        # Single-word ticker (e.g. 'TCS', 'INFY', 'HDFCBANK', 'NIFTYBEES')
        token = cleaned.split()[0]
        if re.match(r"^[A-Z0-9&\-]{2,20}$", token):
            for suf in (".NS", ".BO"):
                t = f"{token}{suf}"
                if t not in cands:
                    cands.append(t)

    return cands


def _search_yahoo_indian_ticker(query: str, timeout: int = 6) -> Optional[str]:
    """Resolve an ISIN or company name/code to an NSE (.NS) or BSE (.BO) symbol via Yahoo Search API."""
    q = str(query or "").strip()
    if not q or len(q) < 2:
        return None
    try:
        resp = requests.get(
            "https://query1.finance.yahoo.com/v1/finance/search",
            params={"q": q, "quotesCount": 6, "newsCount": 0},
            timeout=timeout,
            headers={"User-Agent": "Mozilla/5.0 (compatible; FinCompass/1.0)"},
        )
        if resp.status_code != 200:
            return None
        quotes = (resp.json() or {}).get("quotes") or []
        ns_hit = None
        bo_hit = None
        for item in quotes:
            sym = str(item.get("symbol") or "").strip().upper()
            qtype = str(item.get("quoteType") or "").strip().upper()
            if qtype and qtype not in ("EQUITY", "ETF", "MUTUALFUND"):
                continue
            if sym.endswith(".NS") and not ns_hit:
                ns_hit = sym
            elif sym.endswith(".BO") and not bo_hit:
                bo_hit = sym
        return ns_hit or bo_hit
    except Exception:
        return None


def _fetch_yahoo_chart_quote(ticker: str, timeout: int = 8) -> Optional[Dict[str, Any]]:
    """Lightweight direct Yahoo Finance v8 Chart fallback (works even if yfinance hits crumb limits)."""
    try:
        url = f"https://query1.finance.yahoo.com/v8/finance/chart/{ticker}?range=5d&interval=1d"
        resp = requests.get(
            url,
            timeout=timeout,
            headers={"User-Agent": "Mozilla/5.0 (compatible; FinCompass/1.0)"},
        )
        if resp.status_code != 200:
            return None
        payload = resp.json()
        results = (payload.get("chart") or {}).get("result") or []
        if not results:
            return None
        meta = results[0].get("meta") or {}
        price = float(meta.get("regularMarketPrice") or 0.0)
        prev_close = float(meta.get("chartPreviousClose") or meta.get("previousClose") or price)
        if price <= 0:
            closes = (((results[0].get("indicators") or {}).get("quote") or [{}])[0]).get("close") or []
            valid_c = [float(c) for c in closes if c is not None and float(c) > 0]
            if not valid_c:
                return None
            price = valid_c[-1]
            prev_close = valid_c[-2] if len(valid_c) >= 2 else price
        mkt_ts = meta.get("regularMarketTime")
        as_of_str = (
            datetime.datetime.utcfromtimestamp(int(mkt_ts)).strftime("%Y-%m-%d")
            if mkt_ts
            else datetime.date.today().isoformat()
        )
        src = "NSE" if ticker.endswith(".NS") else ("BSE" if ticker.endswith(".BO") else "Yahoo")
        return {
            "ticker": ticker,
            "price": round(price, 2),
            "prev_close": round(prev_close if prev_close > 0 else price, 2),
            "as_of": as_of_str,
            "source": src,
        }
    except Exception:
        return None


def fetch_stock_quotes_batch(tickers: List[str]) -> Dict[str, Dict[str, Any]]:
    """
    Fetch real closing / intraday prices and previous closes for a list of NSE/BSE tickers
    in batches using yfinance, with direct Yahoo Chart v8 fallback for any missed ticker.
    Returns {ticker: {price, prev_close, as_of, source}}.
    """
    unique = sorted({t.strip().upper() for t in tickers if t and str(t).strip()})
    if not unique:
        return {}

    quotes: Dict[str, Dict[str, Any]] = {}
    try:
        import yfinance as yf
    except ImportError:
        yf = None

    chunk_size = 40
    if yf is not None:
        for start in range(0, len(unique), chunk_size):
            chunk = unique[start : start + chunk_size]
            try:
                data = yf.download(
                    tickers=chunk,
                    period="5d",
                    interval="1d",
                    group_by="ticker" if len(chunk) > 1 else "column",
                    progress=False,
                    threads=True,
                    auto_adjust=False,
                )
                if data is None or data.empty:
                    continue

                for t in chunk:
                    try:
                        close_series = None
                        if len(chunk) == 1:
                            if "Close" in data.columns:
                                close_series = data["Close"]
                            elif isinstance(data.columns, pd.MultiIndex):
                                if "Close" in data.columns.get_level_values(0):
                                    close_series = data["Close"]
                                elif t in data.columns.get_level_values(0) and "Close" in data[t].columns:
                                    close_series = data[t]["Close"]
                        else:
                            if isinstance(data.columns, pd.MultiIndex):
                                lvl0 = data.columns.get_level_values(0)
                                lvl1 = data.columns.get_level_values(1)
                                if t in lvl0 and "Close" in data[t].columns:
                                    close_series = data[t]["Close"]
                                elif "Close" in lvl0 and t in lvl1:
                                    close_series = data["Close"][t]

                        if close_series is None:
                            continue
                        if isinstance(close_series, pd.DataFrame):
                            close_series = close_series.iloc[:, 0]
                        valid = close_series.dropna()
                        if valid.empty:
                            continue

                        latest_price = float(valid.iloc[-1])
                        if latest_price <= 0:
                            continue
                        prev_close = float(valid.iloc[-2]) if len(valid) >= 2 and float(valid.iloc[-2]) > 0 else latest_price
                        as_of_idx = valid.index[-1]
                        as_of_str = as_of_idx.strftime("%Y-%m-%d") if hasattr(as_of_idx, "strftime") else str(as_of_idx)[:10]
                        src = "NSE" if t.endswith(".NS") else ("BSE" if t.endswith(".BO") else "Yahoo")
                        quotes[t] = {
                            "ticker": t,
                            "price": round(latest_price, 2),
                            "prev_close": round(prev_close, 2),
                            "as_of": as_of_str,
                            "source": src,
                        }
                    except Exception:
                        continue
            except Exception as e:
                print(f"yfinance batch fetch warning ({len(chunk)} tickers): {e}")

    # Direct Yahoo Chart v8 fallback for any ticker missed by yfinance
    missing = [t for t in unique if t not in quotes]
    for t in missing[:30]:
        q = _fetch_yahoo_chart_quote(t)
        if q:
            quotes[t] = q

    return quotes


def test_single_stock_ticker(ticker: str) -> Optional[Dict[str, Any]]:
    """Validate and fetch live quote for a single NSE/BSE ticker (used in Fix Ticker UI)."""
    clean = str(ticker or "").strip().upper()
    if not clean:
        return None
    cands = [clean] if "." in clean else [f"{clean}.NS", f"{clean}.BO"]
    res = fetch_stock_quotes_batch(cands)
    for c in cands:
        if c in res:
            return res[c]
    return None


def classify_holding_asset(row: Dict[str, Any]) -> str:
    """Return 'mf', 'equity', or 'manual' for a holding row."""
    inv_type = str(row.get("investment_type") or "").strip().lower()
    if any(k in inv_type for k in ("mutual fund", "mf", "elss", "sip")):
        return "mf"
    if any(k in inv_type for k in _MANUAL_ASSET_KEYWORDS):
        return "manual"
    if any(k in inv_type for k in ("equity", "stock", "etf", "share")):
        return "equity"
    return "manual"


def evaluate_portfolio_alerts(portfolio_df: pd.DataFrame) -> List[Dict[str, Any]]:
    """Return all holdings that have breached their configured stop_loss_pct or target_profit_pct."""
    if portfolio_df is None or portfolio_df.empty:
        return []
    alerts: List[Dict[str, Any]] = []
    for _, row in portfolio_df.iterrows():
        inv_amt = _safe_float(row.get("investment_amount"), 0.0)
        curr_val = _safe_float(row.get("current_value"), 0.0)
        if inv_amt <= 0:
            continue
        ret_pct = round(((curr_val - inv_amt) / inv_amt) * 100.0, 2)
        sl = _safe_float(row.get("stop_loss_pct"), 0.0)
        tp = _safe_float(row.get("target_profit_pct"), 0.0)
        name = str(row.get("resolved_name") or row.get("description") or row.get("platform") or "Holding").strip()
        inv_id = _safe_int(row.get("id"), 0)
        fam_id = _safe_int(row.get("family_id"), 1)

        if sl < 0 and ret_pct <= sl:
            alerts.append({
                "investment_id": inv_id,
                "username": str(row.get("username") or ""),
                "family_id": fam_id,
                "holding_name": name,
                "alert_type": "stop_loss",
                "returns_pct": ret_pct,
                "threshold_pct": sl,
                "current_value": curr_val,
            })
        elif tp > 0 and ret_pct >= tp:
            alerts.append({
                "investment_id": inv_id,
                "username": str(row.get("username") or ""),
                "family_id": fam_id,
                "holding_name": name,
                "alert_type": "target_hit",
                "returns_pct": ret_pct,
                "threshold_pct": tp,
                "current_value": curr_val,
            })
    return alerts


def sync_holdings_live_prices(
    portfolio_df: pd.DataFrame,
    mode: str = "all",
    amfi_catalog: Optional[Dict[str, Any]] = None,
    stock_fetcher: Optional[Callable[[List[str]], Dict[str, Dict[str, Any]]]] = None,
) -> Tuple[pd.DataFrame, Dict[str, Any]]:
    """
    Sync live prices for all eligible Mutual Funds (AMFI) and Stocks/ETFs (yfinance)
    in `portfolio_df`.

    Parameters
    ----------
    mode : 'all' | 'stocks' | 'mf'
    amfi_catalog : optional pre-fetched AMFI catalog (for batching / unit tests)
    stock_fetcher : optional callable(tickers) -> quotes dict (for unit tests)
    """
    summary: Dict[str, Any] = {
        "total": 0,
        "updated": 0,
        "unmatched": 0,
        "manual": 0,
        "review": 0,
        "failed": 0,
        "updates": [],
        "alerts": [],
    }
    if portfolio_df is None or portfolio_df.empty:
        return (pd.DataFrame() if portfolio_df is None else portfolio_df.copy()), summary

    df = portfolio_df.copy()
    for col, default_val in (
        ("last_live_price", 0.0),
        ("prev_close_price", 0.0),
        ("ticker_symbol", ""),
        ("price_source", "Manual"),
        ("price_sync_status", ""),
        ("price_as_of", ""),
    ):
        if col not in df.columns:
            df[col] = default_val

    summary["total"] = len(df)
    want_mf = mode in ("all", "mf")
    want_stocks = mode in ("all", "stocks")

    mf_indices = []
    eq_indices = []
    for idx, row in df.iterrows():
        units = _safe_float(row.get("units"), 0.0)
        kind = classify_holding_asset(row.to_dict())
        if kind == "manual":
            summary["manual"] += 1
            if not str(row.get("price_source") or "").strip():
                df.at[idx, "price_source"] = "Manual"
            if not str(row.get("price_sync_status") or "").strip():
                df.at[idx, "price_sync_status"] = "Manual"
            continue
        if units <= 0:
            summary["manual"] += 1
            df.at[idx, "price_sync_status"] = "Needs Units"
            continue
        if kind == "mf" and want_mf:
            mf_indices.append(idx)
        elif kind == "equity" and want_stocks:
            eq_indices.append(idx)

    # 1. Mutual Funds (AMFI)
    if mf_indices:
        cat = amfi_catalog if amfi_catalog is not None else fetch_amfi_nav_catalog()
        for idx in mf_indices:
            row_dict = df.loc[idx].to_dict()
            units = _safe_float(row_dict.get("units"), 0.0)
            old_price = _safe_float(row_dict.get("last_live_price"), 0.0)
            match = match_amfi_holding(row_dict, cat)
            if not match:
                df.at[idx, "price_sync_status"] = "Needs Ticker"
                summary["unmatched"] += 1
                continue

            new_nav = float(match["nav"])
            new_val = round(units * new_nav, 2)
            if new_nav <= 0 or new_val <= 0:
                summary["failed"] += 1
                continue

            had_live_feed = str(row_dict.get("price_source") or "").strip() in ("AMFI", "NSE", "BSE", "Yahoo")
            # Sanity glitch guard: >45% single-day swing against a verified prior live NAV
            if had_live_feed and old_price > 0 and abs(new_nav - old_price) / old_price > 0.45:
                df.at[idx, "price_sync_status"] = "Review"
                summary["review"] += 1
                continue

            prev_nav = old_price if (had_live_feed and old_price > 0) else new_nav
            df.at[idx, "prev_close_price"] = round(prev_nav, 4)
            df.at[idx, "last_live_price"] = round(new_nav, 4)
            df.at[idx, "current_value"] = new_val
            df.at[idx, "ticker_symbol"] = str(match["scheme_code"])
            df.at[idx, "price_source"] = "AMFI"
            df.at[idx, "price_sync_status"] = "OK"
            df.at[idx, "price_as_of"] = str(match.get("as_of") or datetime.date.today().isoformat())
            summary["updated"] += 1

            if "id" in df.columns and pd.notna(df.at[idx, "id"]):
                summary["updates"].append({
                    "id": int(df.at[idx, "id"]),
                    "last_live_price": float(df.at[idx, "last_live_price"]),
                    "prev_close_price": float(df.at[idx, "prev_close_price"]),
                    "current_value": new_val,
                    "ticker_symbol": str(df.at[idx, "ticker_symbol"]),
                    "price_source": "AMFI",
                    "price_sync_status": "OK",
                    "price_as_of": str(df.at[idx, "price_as_of"]),
                })

    # 2. Stocks & ETFs (NSE / BSE via batched yfinance)
    if eq_indices:
        cand_map: Dict[Any, List[str]] = {}
        all_tickers: List[str] = []
        for idx in eq_indices:
            cands = resolve_stock_ticker_candidates(df.loc[idx].to_dict())
            cand_map[idx] = cands
            all_tickers.extend(cands)

        fetcher = stock_fetcher or fetch_stock_quotes_batch
        quotes = fetcher(all_tickers)

        # Auto-resolve unmatched broker codes via Yahoo Finance Search API (by ISIN first, then name)
        # Only runs in live mode (skipped when a custom stock_fetcher mock is injected for unit tests)
        if stock_fetcher is None:
            resolved_extra_tickers: List[str] = []
            for idx in eq_indices:
                if any(c in quotes for c in cand_map.get(idx, [])):
                    continue
                rd = df.loc[idx].to_dict()
                search_queries = []
                isin_q = str(rd.get("isin") or "").strip().upper()
                if len(isin_q) == 12:
                    search_queries.append(isin_q)
                for k in ("resolved_name", "description"):
                    v = str(rd.get(k) or "").strip()
                    if v and v not in search_queries:
                        search_queries.append(v)
                for sq in search_queries[:2]:
                    found_sym = _search_yahoo_indian_ticker(sq)
                    if found_sym:
                        cand_map[idx] = [found_sym] + cand_map.get(idx, [])
                        if found_sym not in quotes and found_sym not in resolved_extra_tickers:
                            resolved_extra_tickers.append(found_sym)
                        break
            if resolved_extra_tickers:
                quotes.update(fetch_stock_quotes_batch(resolved_extra_tickers))

        for idx in eq_indices:
            row_dict = df.loc[idx].to_dict()
            units = _safe_float(row_dict.get("units"), 0.0)
            old_price = _safe_float(row_dict.get("last_live_price"), 0.0)
            matched_q = None
            for cand in cand_map.get(idx, []):
                if cand in quotes:
                    matched_q = quotes[cand]
                    break

            if not matched_q:
                df.at[idx, "price_sync_status"] = "Needs Ticker"
                summary["unmatched"] += 1
                continue

            new_price = float(matched_q["price"])
            prev_close = float(matched_q.get("prev_close") or new_price)
            new_val = round(units * new_price, 2)
            if new_price <= 0 or new_val <= 0:
                summary["failed"] += 1
                continue

            had_live_feed = str(row_dict.get("price_source") or "").strip() in ("AMFI", "NSE", "BSE", "Yahoo")
            if had_live_feed and old_price > 0 and abs(new_price - old_price) / old_price > 0.45:
                df.at[idx, "price_sync_status"] = "Review"
                summary["review"] += 1
                continue

            df.at[idx, "last_live_price"] = round(new_price, 2)
            df.at[idx, "prev_close_price"] = round(prev_close, 2)
            df.at[idx, "current_value"] = new_val
            df.at[idx, "ticker_symbol"] = str(matched_q["ticker"])
            df.at[idx, "price_source"] = str(matched_q.get("source") or "NSE")
            df.at[idx, "price_sync_status"] = "OK"
            df.at[idx, "price_as_of"] = str(matched_q.get("as_of") or datetime.date.today().isoformat())
            summary["updated"] += 1

            if "id" in df.columns and pd.notna(df.at[idx, "id"]):
                summary["updates"].append({
                    "id": int(df.at[idx, "id"]),
                    "last_live_price": float(df.at[idx, "last_live_price"]),
                    "prev_close_price": float(df.at[idx, "prev_close_price"]),
                    "current_value": new_val,
                    "ticker_symbol": str(df.at[idx, "ticker_symbol"]),
                    "price_source": str(df.at[idx, "price_source"]),
                    "price_sync_status": "OK",
                    "price_as_of": str(df.at[idx, "price_as_of"]),
                })

    # Recompute derived P&L + 1D change columns
    inv_amt = pd.to_numeric(df["investment_amount"], errors="coerce").fillna(0.0)
    curr_v = pd.to_numeric(df["current_value"], errors="coerce").fillna(0.0)
    df["unrealized_gain"] = (curr_v - inv_amt).round(2)
    df["returns_pct"] = (((curr_v - inv_amt) / inv_amt) * 100.0).where(inv_amt > 0, 0.0).round(2)
    live_s = pd.to_numeric(df["last_live_price"], errors="coerce").fillna(0.0)
    prev_s = pd.to_numeric(df["prev_close_price"], errors="coerce").fillna(0.0)
    unit_s = pd.to_numeric(df["units"], errors="coerce").fillna(0.0)
    v1d = (live_s > 0) & (prev_s > 0) & (unit_s > 0)
    df["day_change_val"] = ((live_s - prev_s) * unit_s).where(v1d, 0.0).round(2)
    df["day_change_pct"] = (((live_s - prev_s) / prev_s) * 100.0).where(v1d, 0.0).round(2)

    summary["alerts"] = evaluate_portfolio_alerts(df)
    return df, summary


def update_portfolio_live_prices(portfolio_df: pd.DataFrame) -> pd.DataFrame:
    """Backward-compatible entry point returning updated DataFrame."""
    updated_df, _ = sync_holdings_live_prices(portfolio_df, mode="all")
    return updated_df
