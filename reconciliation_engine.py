"""
Deterministic Cross-Validation & Reconciliation Engine for FinCompass.

Validates extracted email records (Investments + Expenses/Income) against
the user's existing Portfolio (`investments`) and Ledger (`expenses`) with
zero extra AI calls:
  1. 3-tier holding matching (ISIN/Folio -> Normalized Name -> Fuzzy Match)
  2. Holding drift detection with user-controllable Update vs Manual policy
  3. Cross-domain SIP / broker debit tagging under "Insurance & Investments"
     with explicit suggestion of which holding / bucket it counts under
  4. Dividend credit detection & Income ledger deduplication
  5. Non-destructive CAS audit warnings for stale/missing holdings
"""

import datetime
from difflib import SequenceMatcher
import re
from typing import Any, Dict, List, Optional, Tuple
import pandas as pd

from categorizer import auto_categorize_description


INVESTMENT_EXPENSE_CATEGORY = "Insurance & Investments"

BROKER_DEBIT_KEYWORDS = (
    # Exchanges & Clearing
    "indian clearing", "iccl", "bse star", "bsestar", "bse ", "nse ", "nsccl", "mfss",
    # Brokers & Wealth Platforms
    "zerodha", "coin", "groww", "upstox", "kuvera", "indmoney", "angel one",
    "angelone", "icici direct", "icicidirect", "hdfc sec", "hdfcsec",
    "paytm money", "smallcase", "motilal oswal", "anand rathi", "kotak sec",
    "5paisa", "dhan", "fyers", "geojit", "axisdirect", "sbisec", "scripbox",
    "etmoney", "dezerv", "fisdom", "nuvama", "sharekhan",
    # Depositories, RTAs & Mutual Fund Houses (AMCs)
    "mfcentral", "cams", "kfintech", "sip ", "mutual fund", "amc",
    "sbi mf", "sbimf", "hdfc mf", "hdfcfund", "icici pru", "nippon",
    "ppfas", "parag parikh", "quant mf", "quant mutual", "axis mf",
    "uti mf", "mirae asset", "dsp ", "kotak mf", "tata mf", "aditya birla",
    "canara robeco", "franklin", "invesco", "edelweiss", "bandhan",
    "sundaram", "hsbc mf", "whiteoak", "navi mf", "lic mf",
    # Bonds, Retirement & Investment-Linked Policies
    "rbi retail", "wint wealth", "goldenpi", "indiabonds", "stable money",
    "nps ", "protean", "ppf ", "epfo", "sgb", "lic ", "ulip",
)

_EXCHANGE_PLATFORMS = ("nse", "bse", "nsccl", "ncl", "iccl", "bsestar", "mfss", "mcx")

_NOISE_TOKENS = {
    "direct", "regular", "plan", "growth", "idcw", "dividend", "option",
    "reinvestment", "payout", "fund", "mutual", "scheme", "mf", "ltd",
    "limited", "india", "indian", "eq", "ns", "bo", "be", "the", "of",
    "and", "inc", "corp", "etf", "index", "gr", "dp", "rp",
}


def normalize_holding_name(name: str) -> str:
    """Normalize a stock/fund name for robust cross-source matching."""
    if not name:
        return ""
    s = str(name).lower()
    s = re.sub(r"\([^)]*\)", " ", s)
    s = re.sub(r"[^a-z0-9]+", " ", s)
    tokens = [t for t in s.split() if t and t not in _NOISE_TOKENS]
    return " ".join(tokens).strip()


def _name_similarity(a: str, b: str) -> float:
    na = normalize_holding_name(a)
    nb = normalize_holding_name(b)
    if not na or not nb:
        return 0.0
    if na == nb:
        return 1.0
    if na in nb or nb in na:
        shorter, longer = (na, nb) if len(na) <= len(nb) else (nb, na)
        if len(shorter) >= 4:
            return max(0.85, len(shorter) / max(len(longer), 1))
    # Token Jaccard + SequenceMatcher blend
    ta, tb = set(na.split()), set(nb.split())
    jacc = len(ta & tb) / max(len(ta | tb), 1)
    seq = SequenceMatcher(None, na, nb).ratio()
    return max(seq, 0.55 * seq + 0.45 * jacc)


def _safe_date(val: Any) -> Optional[datetime.date]:
    if val is None or (isinstance(val, float) and pd.isna(val)):
        return None
    if isinstance(val, datetime.datetime):
        return val.date()
    if isinstance(val, datetime.date):
        return val
    s = str(val).strip()
    if not s:
        return None
    try:
        dt = pd.to_datetime(s, errors="coerce")
        if pd.notna(dt):
            return dt.date()
    except Exception:
        pass
    return None


def _match_holding(
    item: Dict[str, Any], existing_inv_df: Optional[pd.DataFrame]
) -> Tuple[Optional[Dict[str, Any]], str]:
    """
    3-tier deterministic match against existing_inv_df.
    Returns (matched_row_dict_or_None, match_reason).
    """
    if existing_inv_df is None or existing_inv_df.empty:
        return None, ""

    item_isin = str(item.get("isin") or "").strip().upper()
    item_folio = str(item.get("folio_number") or "").strip()
    item_name = str(item.get("resolved_name") or item.get("name_or_symbol") or "").strip()

    records = existing_inv_df.to_dict("records")

    # Tier 1: Exact ISIN or Folio match
    if item_isin and len(item_isin) >= 10:
        for r in records:
            r_isin = str(r.get("isin") or "").strip().upper()
            if r_isin and r_isin == item_isin:
                return r, "ISIN match"

    if item_folio and len(item_folio) >= 4:
        for r in records:
            r_folio = str(r.get("folio_number") or "").strip()
            if r_folio and r_folio == item_folio:
                # Confirm names aren't completely unrelated (same folio can hold multiple schemes)
                r_name = str(r.get("resolved_name") or r.get("description") or r.get("platform") or "")
                if _name_similarity(item_name, r_name) >= 0.55:
                    return r, "Folio + Name match"

    # Tier 2 & 3: Normalized exact or fuzzy name match
    best_row = None
    best_score = 0.0
    item_norm = normalize_holding_name(item_name)
    for r in records:
        candidates = [
            str(r.get("resolved_name") or ""),
            str(r.get("description") or ""),
            str(r.get("investment_name") or ""),
        ]
        score = max((_name_similarity(item_name, c) for c in candidates if c), default=0.0)
        if item_norm and any(normalize_holding_name(c) == item_norm for c in candidates if c):
            return r, "Exact name match"
        if score > best_score:
            best_score = score
            best_row = r

    if best_row is not None and best_score >= 0.78:
        return best_row, f"Fuzzy match ({int(best_score * 100)}%)"

    return None, ""


def _is_exchange_source(item: Dict[str, Any]) -> bool:
    plat = str(item.get("platform") or "").lower()
    src = str(item.get("_source_email") or item.get("_source_file") or "").lower()
    combined = f"{plat} {src}"
    return any(tok in combined for tok in _EXCHANGE_PLATFORMS)


def _deduplicate_exchange_and_broker_items(
    extracted_items: List[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    """
    Collapse duplicate trade confirmations when BOTH an exchange (NSE/BSE/ICCL/NCL)
    and a broker/AMC report the same trade on the same date (±1 day) for the same
    holding and units/amount. Preserves the richer broker/AMC record and marks it
    as exchange cross-verified.
    """
    if not extracted_items:
        return []

    deduped: List[Dict[str, Any]] = []
    for raw in extracted_items:
        item = dict(raw)
        kind = str(item.get("record_kind") or "snapshot").strip().lower()
        act = str(item.get("action") or "HOLD").strip().upper()
        if kind != "trade" and act not in ("BUY", "SELL", "SIP"):
            deduped.append(item)
            continue

        item_name = str(item.get("resolved_name") or item.get("name_or_symbol") or "")
        item_dt = _safe_date(item.get("trade_date"))
        item_amt = float(item.get("amount") or item.get("current_value") or 0.0)
        item_units = float(item.get("units") or 0.0)
        item_is_exch = _is_exchange_source(item)

        merged = False
        for existing in deduped:
            ex_kind = str(existing.get("record_kind") or "snapshot").strip().lower()
            ex_act = str(existing.get("action") or "HOLD").strip().upper()
            if ex_kind != "trade" and ex_act not in ("BUY", "SELL", "SIP"):
                continue
            if ex_act != act and not ({ex_act, act} <= {"BUY", "SIP"}):
                continue

            ex_name = str(existing.get("resolved_name") or existing.get("name_or_symbol") or "")
            if _name_similarity(item_name, ex_name) < 0.75:
                continue

            ex_dt = _safe_date(existing.get("trade_date"))
            if item_dt and ex_dt and abs((item_dt - ex_dt).days) > 1:
                continue

            ex_amt = float(existing.get("amount") or existing.get("current_value") or 0.0)
            ex_units = float(existing.get("units") or 0.0)
            amt_close = (item_amt > 0 and ex_amt > 0 and abs(item_amt - ex_amt) <= max(2.0, ex_amt * 0.015))
            units_close = (item_units > 0 and ex_units > 0 and abs(item_units - ex_units) <= 0.01)
            if not (amt_close or units_close):
                continue

            ex_is_exch = _is_exchange_source(existing)
            # Prefer non-exchange (broker/AMC) record for platform/ISIN/folio richness
            if ex_is_exch and not item_is_exch:
                exch_label = str(existing.get("platform") or "Exchange").upper()
                existing.update(item)
                existing["_exchange_verified"] = exch_label
            elif item_is_exch and not ex_is_exch:
                exch_label = str(item.get("platform") or "Exchange").upper()
                existing["_exchange_verified"] = exch_label
            else:
                # Merge any missing identifiers
                if not existing.get("isin") and item.get("isin"):
                    existing["isin"] = item["isin"]
                if not existing.get("folio_number") and item.get("folio_number"):
                    existing["folio_number"] = item["folio_number"]
            merged = True
            break

        if not merged:
            deduped.append(item)

    return deduped


# ---------------------------------------------------------------------------
# 1. INVESTMENT VALIDATION & RECONCILIATION
# ---------------------------------------------------------------------------
def reconcile_investments(
    extracted_items: List[Dict[str, Any]],
    existing_inv_df: Optional[pd.DataFrame],
    existing_exp_df: Optional[pd.DataFrame] = None,
    update_existing_default: bool = True,
) -> Dict[str, Any]:
    """
    Reconcile extracted email investment items against existing Portfolio & Expense ledger.

    Parameters
    ----------
    update_existing_default : bool
        When True, drifted holdings default to 'Update Existing'.
        When False, drifted holdings default to 'Skip (Keep Manual)' so only new holdings
        are added unless the user explicitly opts in per row.
    """
    rows: List[Dict[str, Any]] = []
    dividends: List[Dict[str, Any]] = []
    audit_alerts: List[Dict[str, Any]] = []
    matched_existing_ids: set = set()
    snapshot_count = 0

    cleaned_items = _deduplicate_exchange_and_broker_items(extracted_items or [])

    for idx, raw in enumerate(cleaned_items):
        name = str(raw.get("resolved_name") or raw.get("name_or_symbol") or raw.get("description") or "Unnamed Holding").strip()
        inv_type = str(raw.get("type") or raw.get("investment_type") or "Equity").strip()
        platform = str(raw.get("platform") or "Generic Broker").strip()
        record_kind = str(raw.get("record_kind") or "snapshot").strip().lower()
        trade_action = str(raw.get("action") or "HOLD").strip().upper()
        trade_date = str(raw.get("trade_date") or "").strip()
        isin = str(raw.get("isin") or "").strip().upper()
        folio = str(raw.get("folio_number") or "").strip()

        units = float(raw.get("units") or 0.0)
        avg_price = float(raw.get("avg_buy_price") or 0.0)
        amount = float(raw.get("amount") or 0.0)
        curr_val = float(raw.get("current_value") or 0.0)

        if curr_val <= 0 and amount > 0:
            curr_val = amount
        if amount <= 0 and units > 0 and avg_price > 0:
            amount = round(units * avg_price, 2)
        if avg_price <= 0 and units > 0 and amount > 0:
            avg_price = round(amount / units, 4)

        # Route dividends into dedicated Income suggestions (never overwrite holding balance)
        if record_kind == "dividend" or trade_action == "DIVIDEND":
            div_amt = amount if amount > 0 else curr_val
            if div_amt <= 0:
                continue
            already_logged = _is_income_already_logged(existing_exp_df, trade_date, div_amt)
            dividends.append({
                "include": not already_logged,
                "status": "🟢 Already Logged" if already_logged else "💰 New Dividend",
                "date": trade_date or datetime.date.today().isoformat(),
                "holding": name,
                "platform": platform,
                "amount": round(div_amt, 2),
                "category": "Dividends / Investment Income",
                "suggested_tag": f"Count under: Income → Dividends ({name})",
                "source": str(raw.get("_source_file") or "Email"),
            })
            continue

        if record_kind == "snapshot":
            snapshot_count += 1

        matched, match_reason = _match_holding(raw, existing_inv_df)

        if matched is not None:
            matched_id = int(matched["id"])
            matched_existing_ids.add(matched_id)
            ex_units = float(matched.get("units") or 0.0)
            ex_amt = float(matched.get("investment_amount") or 0.0)
            ex_val = float(matched.get("current_value") or 0.0)
            ex_name = str(matched.get("resolved_name") or matched.get("description") or matched.get("platform") or "")

            # For a BUY/SIP trade confirmation (not a full balance snapshot), compute cumulative new totals
            if record_kind == "trade" and trade_action in ("BUY", "SIP"):
                target_units = round(ex_units + units, 4) if units > 0 else ex_units
                target_amt = round(ex_amt + amount, 2) if amount > 0 else ex_amt
                target_val = round(ex_val + curr_val, 2) if curr_val > 0 else ex_val
            elif record_kind == "trade" and trade_action == "SELL":
                target_units = max(0.0, round(ex_units - units, 4)) if units > 0 else ex_units
                target_amt = max(0.0, round(ex_amt - amount, 2)) if amount > 0 else ex_amt
                target_val = max(0.0, round(ex_val - curr_val, 2)) if curr_val > 0 else ex_val
            else:
                target_units = units if units > 0 else ex_units
                target_amt = amount if amount > 0 else ex_amt
                target_val = curr_val if curr_val > 0 else ex_val

            units_diff = abs(target_units - ex_units)
            val_diff_pct = abs(target_val - ex_val) / max(ex_val, 1.0)
            amt_diff_pct = abs(target_amt - ex_amt) / max(ex_amt, 1.0)

            is_drifted = (units_diff > 0.01) or (val_diff_pct > 0.02) or (amt_diff_pct > 0.02)
            if is_drifted:
                status = "🟡 Update Needed"
                default_action = "Update Existing" if update_existing_default else "Skip (Keep Manual)"
            else:
                status = "🟢 Matched"
                default_action = "Skip (Synced)"

            in_app_summary = f"{ex_units:g}u · ₹{ex_val:,.0f}" if ex_units > 0 else f"₹{ex_val:,.0f}"
            from_email_summary = f"{target_units:g}u · ₹{target_val:,.0f}" if target_units > 0 else f"₹{target_val:,.0f}"
            delta_val = target_val - ex_val
            delta_str = f"{'+' if delta_val >= 0 else ''}₹{delta_val:,.0f}"
        else:
            matched_id = None
            ex_name = ""
            target_units = units
            target_amt = amount
            target_val = curr_val
            status = "🔵 New Holding"
            default_action = "Add as New"
            in_app_summary = "Not in Portfolio"
            from_email_summary = f"{units:g}u · ₹{curr_val:,.0f}" if units > 0 else f"₹{curr_val:,.0f}"
            delta_str = f"+₹{curr_val:,.0f}"

        # Cross-check trade against already-saved expenses in DB
        if record_kind == "trade" and trade_action in ("BUY", "SIP") and amount > 0:
            exp_hit = _find_matching_existing_expense(existing_exp_df, trade_date, amount)
            if exp_hit is not None:
                cur_cat = str(exp_hit.get("category") or "")
                if cur_cat != INVESTMENT_EXPENSE_CATEGORY:
                    audit_alerts.append({
                        "severity": "warning",
                        "kind": "expense_retag",
                        "message": (
                            f"SIP/Buy of ₹{amount:,.0f} ({name}) matches an existing expense on "
                            f"{exp_hit.get('expense_date')} currently categorized as '{cur_cat}'. "
                            f"Consider re-tagging it under '{INVESTMENT_EXPENSE_CATEGORY}' in Transactions → Ledger."
                        ),
                    })

        exch_ver = str(raw.get("_exchange_verified") or "").strip()
        final_match_reason = match_reason or "New"
        if exch_ver:
            final_match_reason = f"{final_match_reason} · ✅ Verified by {exch_ver}"

        rows.append({
            "idx": idx,
            "status": status,
            "action": default_action,
            "holding_name": name,
            "matched_holding": ex_name or "—",
            "match_reason": final_match_reason,
            "type": inv_type,
            "platform": platform,
            "record_kind": record_kind,
            "trade_action": trade_action,
            "trade_date": trade_date,
            "in_app": in_app_summary,
            "from_email": from_email_summary,
            "delta": delta_str,
            "matched_id": matched_id,
            "units": round(target_units, 4),
            "avg_buy_price": round(avg_price, 4),
            "amount": round(target_amt, 2),
            "current_value": round(target_val, 2),
            "isin": isin,
            "folio_number": folio,
            "resolved_name": str(raw.get("resolved_name") or ""),
            "sector_segment": str(raw.get("sector_segment") or "Unknown"),
            "source": str(raw.get("_source_file") or "Email"),
        })

    # Non-destructive CAS completeness check: if a full snapshot (>= 3 holdings) was parsed,
    # flag active holdings in Portfolio not present in this snapshot (for manual inspection only).
    if snapshot_count >= 3 and existing_inv_df is not None and not existing_inv_df.empty:
        for r in existing_inv_df.to_dict("records"):
            rid = int(r["id"])
            val = float(r.get("current_value") or 0.0)
            if rid not in matched_existing_ids and val > 0:
                h_name = str(r.get("resolved_name") or r.get("description") or r.get("platform") or "Holding")
                h_plat = str(r.get("platform") or "")
                audit_alerts.append({
                    "severity": "info",
                    "kind": "missing_in_snapshot",
                    "message": (
                        f"'{h_name}' ({h_plat}, ₹{val:,.0f}) is active in your Portfolio but was not in the "
                        f"scanned email statements. Left untouched — verify if held on another broker or redeemed."
                    ),
                })

    summary = {
        "total": len(rows),
        "matched": sum(1 for r in rows if r["status"].startswith("🟢")),
        "drift": sum(1 for r in rows if r["status"].startswith("🟡")),
        "new": sum(1 for r in rows if r["status"].startswith("🔵")),
        "dividends": len(dividends),
        "alerts": len(audit_alerts),
    }

    return {
        "rows": rows,
        "dividends": dividends,
        "audit_alerts": audit_alerts,
        "summary": summary,
    }


def _is_income_already_logged(
    existing_exp_df: Optional[pd.DataFrame], date_str: str, amount: float
) -> bool:
    if existing_exp_df is None or existing_exp_df.empty:
        return False
    target_dt = _safe_date(date_str)
    for r in existing_exp_df.to_dict("records"):
        if str(r.get("transaction_type") or "").strip().title() != "Income":
            continue
        r_amt = float(r.get("amount") or 0.0)
        if abs(r_amt - amount) > 1.5:
            continue
        if target_dt is None:
            return True
        r_dt = _safe_date(r.get("expense_date"))
        if r_dt and abs((r_dt - target_dt).days) <= 4:
            return True
    return False


def _find_matching_existing_expense(
    existing_exp_df: Optional[pd.DataFrame], date_str: str, amount: float
) -> Optional[Dict[str, Any]]:
    if existing_exp_df is None or existing_exp_df.empty or amount <= 0:
        return None
    target_dt = _safe_date(date_str)
    tol = max(1.0, amount * 0.01)
    for r in existing_exp_df.to_dict("records"):
        if str(r.get("transaction_type") or "Expense").strip().title() == "Income":
            continue
        r_amt = float(r.get("amount") or 0.0)
        if abs(r_amt - amount) > tol:
            continue
        r_dt = _safe_date(r.get("expense_date"))
        if target_dt is None or (r_dt and abs((r_dt - target_dt).days) <= 3):
            return r
    return None


# ---------------------------------------------------------------------------
# 2. EXPENSE VALIDATION + INVESTMENT DEBIT TAGGING SUGGESTIONS
# ---------------------------------------------------------------------------
def reconcile_expenses(
    extracted_exp_df: Optional[pd.DataFrame],
    existing_exp_df: Optional[pd.DataFrame],
    investment_items: Optional[List[Dict[str, Any]]] = None,
    existing_inv_df: Optional[pd.DataFrame] = None,
) -> pd.DataFrame:
    """
    Validate extracted expense/income rows against existing `expenses` AND
    cross-validate bank debits against detected/existing investments:
      - Exact/near duplicates -> 🟢 Already Recorded (import=False)
      - Same date + merchant, different amount -> 🟡 Amount Mismatch (import=True)
      - Broker / SIP debit matching an investment -> 📈 Investment / SIP:
        logged under "Insurance & Investments" WITH an explicit `suggested_tag`
        telling the user which holding / asset class it should be tagged to & counted under.
      - Standard new transaction -> 🔵 New (import=True)
    """
    if extracted_exp_df is None or extracted_exp_df.empty:
        return pd.DataFrame()

    df = extracted_exp_df.copy()
    inv_trades = [
        item for item in (investment_items or [])
        if str(item.get("action") or "").upper() in ("BUY", "SIP")
        or str(item.get("record_kind") or "").lower() == "trade"
    ]
    existing_records = existing_exp_df.to_dict("records") if (existing_exp_df is not None and not existing_exp_df.empty) else []

    statuses: List[str] = []
    imports: List[bool] = []
    dup_flags: List[bool] = []
    categories: List[str] = []
    tx_types: List[str] = []
    suggested_tags: List[str] = []

    for _, row in df.iterrows():
        dt = _safe_date(row.get("date"))
        amt = float(pd.to_numeric(row.get("amount"), errors="coerce") or 0.0)
        desc = str(row.get("description") or "").strip()
        desc_low = desc.lower()
        raw_cat = str(row.get("category") or "").strip()
        raw_type = str(row.get("transaction_type") or "Expense").strip().title()
        if raw_type not in ("Expense", "Income"):
            raw_type = "Expense"

        # 1. Duplicate / Amount-mismatch check vs existing ledger
        is_dup = False
        mismatch_note = ""
        for ex in existing_records:
            ex_dt = _safe_date(ex.get("expense_date"))
            ex_amt = float(ex.get("amount") or 0.0)
            ex_desc = str(ex.get("description") or "").strip()
            day_gap = abs((dt - ex_dt).days) if (dt and ex_dt) else 999
            if day_gap <= 2 and abs(amt - ex_amt) <= 1.0:
                is_dup = True
                break
            if day_gap <= 1 and desc and ex_desc:
                sim = SequenceMatcher(None, desc_low, ex_desc.lower()).ratio()
                if sim >= 0.72 and abs(amt - ex_amt) > 1.0:
                    mismatch_note = f"Existing entry on {ex_dt}: ₹{ex_amt:,.0f}"

        # 2. Investment / SIP debit detection & tagging suggestion
        matched_inv_trade = None
        if raw_type == "Expense" and amt > 0:
            tol = max(1.0, amt * 0.01)
            for tr in inv_trades:
                tr_amt = float(tr.get("amount") or tr.get("current_value") or 0.0)
                if tr_amt <= 0 or abs(tr_amt - amt) > tol:
                    continue
                tr_dt = _safe_date(tr.get("trade_date"))
                if dt is None or tr_dt is None or abs((dt - tr_dt).days) <= 3:
                    matched_inv_trade = tr
                    break

        is_broker_kw = raw_type == "Expense" and any(kw in desc_low for kw in BROKER_DEBIT_KEYWORDS)

        final_cat = raw_cat if raw_cat else (
            "Other Income" if raw_type == "Income" else auto_categorize_description(desc)
        )
        tag_suggestion = "Count under: Regular Spending" if raw_type == "Expense" else "Count under: Income"

        if matched_inv_trade is not None:
            inv_name = str(matched_inv_trade.get("resolved_name") or matched_inv_trade.get("name_or_symbol") or "Investment")
            inv_plat = str(matched_inv_trade.get("platform") or "Broker")
            inv_cls = str(matched_inv_trade.get("type") or "Mutual Funds")
            final_cat = INVESTMENT_EXPENSE_CATEGORY
            tag_suggestion = f"Tag to: {inv_name} ({inv_plat}) · Count under: {INVESTMENT_EXPENSE_CATEGORY} ({inv_cls})"
            status = "🟢 Already Recorded" if is_dup else "📈 Investment / SIP"
        elif is_broker_kw:
            # Try to suggest a matching existing Portfolio holding by broker/name
            hint_holding = _suggest_portfolio_target(desc_low, existing_inv_df)
            final_cat = INVESTMENT_EXPENSE_CATEGORY
            if hint_holding:
                tag_suggestion = f"Tag to: {hint_holding} · Count under: {INVESTMENT_EXPENSE_CATEGORY}"
            else:
                tag_suggestion = f"Tag to: Portfolio Investment · Count under: {INVESTMENT_EXPENSE_CATEGORY}"
            status = "🟢 Already Recorded" if is_dup else "📈 Investment / SIP"
        elif is_dup:
            status = "🟢 Already Recorded"
            tag_suggestion = "Already in Ledger (auto-skipped)"
        elif mismatch_note:
            status = "🟡 Amount Mismatch"
            tag_suggestion = f"Check vs {mismatch_note}"
        else:
            status = "🔵 New"

        statuses.append(status)
        imports.append(not is_dup)
        dup_flags.append(is_dup)
        categories.append(final_cat)
        tx_types.append(raw_type)
        suggested_tags.append(tag_suggestion)

    df["import"] = imports
    df["status"] = statuses
    df["duplicate_warning"] = dup_flags
    df["transaction_type"] = tx_types
    df["category"] = categories
    df["suggested_tag"] = suggested_tags
    if "_source_file" not in df.columns:
        df["_source_file"] = "IMAP Sync"

    ordered = [
        "import", "status", "date", "description", "amount",
        "transaction_type", "category", "suggested_tag", "_source_file", "duplicate_warning",
    ]
    existing_ordered = [c for c in ordered if c in df.columns]
    extra = [c for c in df.columns if c not in existing_ordered]
    return df[existing_ordered + extra]


def _suggest_portfolio_target(desc_low: str, existing_inv_df: Optional[pd.DataFrame]) -> str:
    if existing_inv_df is None or existing_inv_df.empty:
        return ""
    for r in existing_inv_df.to_dict("records"):
        h_name = str(r.get("resolved_name") or r.get("description") or "").strip()
        h_plat = str(r.get("platform") or "").strip()
        if h_name and normalize_holding_name(h_name) and normalize_holding_name(h_name) in normalize_holding_name(desc_low):
            return f"{h_name} ({h_plat})" if h_plat else h_name
        if h_plat and len(h_plat) >= 4 and h_plat.lower() in desc_low:
            return f"{h_plat} Portfolio"
    return ""

