"""
Email Wealth Timeline & Growth Analyzer for FinCompass.

Transforms multi-year Gmail investment records (CAMS/KFintech CAS, NSDL/CDSL e-CAS,
AMC SIP allotments, BSE/NSE & broker contract notes, dividends, bonds, EPF/NPS) into:
  - Total Invested, Latest Portfolio Value, Net Growth (INR & %), Annualized XIRR/CAGR,
    and Total Dividends / Payouts
  - Monthly Cumulative Invested vs. Portfolio Valuation timeline (for growth charts)
  - Indian Financial Year (FY) contribution breakdown
  - Per-Holding and Per-Platform / AMC summary tables
  - Gemini-powered (or deterministic offline) Executive Wealth Narrative
"""

from __future__ import annotations

import datetime
import json
import math
from typing import Any, Dict, List, Optional, Tuple

import pandas as pd

from config import (
    format_inr,
    format_inr_short,
    get_indian_fy,
    normalize_indian_date_str,
    parse_indian_date,
)
import reconciliation_engine


def compute_xirr(
    cashflows: List[Tuple[datetime.date, float]],
    guess: float = 0.12,
) -> Optional[float]:
    """
    Compute annualized XIRR (as percentage, e.g. 14.8 for 14.8%) from dated cashflows:
      - Negative amounts = outflows (SIPs / buys / investments)
      - Positive amounts = inflows (redemptions / dividends / terminal valuation)
    Returns None if cashflows span < 30 days or lack both negative and positive flows.
    """
    clean = [(d, float(a)) for d, a in cashflows if isinstance(d, datetime.date) and a and not math.isnan(a)]
    if len(clean) < 2:
        return None
    has_neg = any(a < 0 for _, a in clean)
    has_pos = any(a > 0 for _, a in clean)
    if not (has_neg and has_pos):
        return None

    clean.sort(key=lambda x: x[0])
    d0 = clean[0][0]
    span_days = (clean[-1][0] - d0).days
    if span_days < 30:
        return None

    def _xnpv(rate: float) -> float:
        total = 0.0
        for dt, amt in clean:
            yrs = (dt - d0).days / 365.0
            total += amt / ((1.0 + rate) ** yrs)
        return total

    def _dxnpv(rate: float) -> float:
        total = 0.0
        for dt, amt in clean:
            yrs = (dt - d0).days / 365.0
            if yrs > 0:
                total -= yrs * amt / ((1.0 + rate) ** (yrs + 1.0))
        return total

    rate = guess
    for _ in range(60):
        if rate <= -0.99:
            rate = -0.95
        val = _xnpv(rate)
        deriv = _dxnpv(rate)
        if abs(deriv) < 1e-12:
            break
        nxt = rate - val / deriv
        if abs(nxt - rate) < 1e-6:
            rate = nxt
            break
        rate = max(-0.95, min(5.0, nxt))

    # Sanity check convergence
    if abs(_xnpv(rate)) > max(100.0, abs(sum(abs(a) for _, a in clean)) * 0.01):
        # Simple CAGR fallback when Newton didn't converge cleanly
        total_out = sum(-a for _, a in clean if a < 0)
        total_in = sum(a for _, a in clean if a > 0)
        if total_out > 0 and total_in > 0 and span_days >= 30:
            yrs = span_days / 365.0
            cagr = ((total_in / total_out) ** (1.0 / yrs) - 1.0) * 100.0
            return round(max(-95.0, min(300.0, cagr)), 2)
        return None

    return round(rate * 100.0, 2)


def _holding_key(item: Dict[str, Any]) -> str:
    isin = str(item.get("isin") or "").strip().upper()
    if isin and len(isin) == 12:
        return f"ISIN:{isin}"
    name = str(item.get("resolved_name") or item.get("name_or_symbol") or item.get("description") or "").strip()
    norm = reconciliation_engine.normalize_holding_name(name)
    return f"NAME:{norm or 'unknown'}"


def build_email_wealth_summary(
    extracted_items: List[Dict[str, Any]],
    period_key: str = "1y",
    period_label: str = "Last 1 Year",
    focus_scope: str = "all",
    emails_scanned: int = 0,
    auto_unlocked_pdfs: int = 0,
    locked_pdfs: Optional[List[Dict[str, Any]]] = None,
    warnings: Optional[List[str]] = None,
    as_of_date: Optional[datetime.date] = None,
) -> Dict[str, Any]:
    """
    Aggregate raw investment records extracted from multi-year Gmail emails into
    KPIs, monthly growth timeline, FY contributions, holding/platform rollups,
    chronological event timeline, and XIRR.
    """
    today = as_of_date or datetime.date.today()
    _dedup_fn = getattr(reconciliation_engine, "_deduplicate_exchange_and_broker_items", None)
    deduped = _dedup_fn(extracted_items or []) if callable(_dedup_fn) else list(extracted_items or [])

    events: List[Dict[str, Any]] = []
    by_holding: Dict[str, Dict[str, Any]] = {}
    snapshots_by_month: Dict[str, Dict[str, Tuple[float, float]]] = {}  # month -> {hkey: (inv_cost, val)}
    monthly_inflow: Dict[str, float] = {}
    monthly_div: Dict[str, float] = {}
    fy_buckets: Dict[str, Dict[str, Any]] = {}
    xirr_flows: List[Tuple[datetime.date, float]] = []

    total_dividends = 0.0
    total_redemptions = 0.0
    sip_count = 0
    all_dates: List[datetime.date] = []

    for raw in deduped:
        if not isinstance(raw, dict):
            continue
        name = str(raw.get("resolved_name") or raw.get("name_or_symbol") or raw.get("description") or "").strip()
        if not name:
            continue
        asset_type = str(raw.get("type") or raw.get("investment_type") or "Mutual Funds").strip()
        platform = str(raw.get("platform") or "Generic Broker").strip()
        isin = str(raw.get("isin") or "").strip().upper()
        record_kind = str(raw.get("record_kind") or "snapshot").strip().lower()
        action = str(raw.get("action") or ("DIVIDEND" if record_kind == "dividend" else "HOLD")).strip().upper()
        amount = abs(float(raw.get("amount") or 0.0))
        curr_val = abs(float(raw.get("current_value") or 0.0))
        units = float(raw.get("units") or 0.0)
        dt = parse_indian_date(raw.get("trade_date") or raw.get("date")) or today
        dt_iso = dt.isoformat()
        mk = dt.strftime("%Y-%m")
        fy = get_indian_fy(dt)
        all_dates.append(dt)

        if amount <= 0 and curr_val <= 0:
            continue

        hkey = _holding_key(raw)
        if hkey not in by_holding:
            by_holding[hkey] = {
                "name": name,
                "asset_type": asset_type,
                "platform": platform,
                "isin": isin,
                "trade_invested": 0.0,
                "trade_redeemed": 0.0,
                "snapshot_invested": 0.0,
                "snapshot_value": 0.0,
                "snapshot_date": "",
                "latest_units": 0.0,
                "dividends": 0.0,
                "events_count": 0,
                "first_date": dt_iso,
                "last_date": dt_iso,
            }

        h = by_holding[hkey]
        h["events_count"] += 1
        if dt_iso < h["first_date"]:
            h["first_date"] = dt_iso
        if dt_iso > h["last_date"]:
            h["last_date"] = dt_iso
        if isin and not h["isin"]:
            h["isin"] = isin
        if len(name) > len(h["name"]):
            h["name"] = name

        fy_b = fy_buckets.setdefault(fy, {
            "fy": fy, "invested": 0.0, "redemptions": 0.0, "net_invested": 0.0, "dividends": 0.0, "events": 0
        })
        fy_b["events"] += 1

        if record_kind == "dividend" or action == "DIVIDEND":
            div_amt = amount or curr_val
            total_dividends += div_amt
            h["dividends"] += div_amt
            monthly_div[mk] = monthly_div.get(mk, 0.0) + div_amt
            fy_b["dividends"] += div_amt
            xirr_flows.append((dt, div_amt))
        elif record_kind == "snapshot" or action == "HOLD":
            snap_inv = amount if amount > 0 else curr_val
            snap_val = curr_val if curr_val > 0 else amount
            # Keep the chronologically latest snapshot as current holding valuation
            if not h["snapshot_date"] or dt_iso >= h["snapshot_date"]:
                h["snapshot_date"] = dt_iso
                h["snapshot_invested"] = snap_inv
                h["snapshot_value"] = snap_val
                if units > 0:
                    h["latest_units"] = units
            snapshots_by_month.setdefault(mk, {})[hkey] = (snap_inv, snap_val)
        elif action == "SELL":
            sell_amt = amount or curr_val
            total_redemptions += sell_amt
            h["trade_redeemed"] += sell_amt
            monthly_inflow[mk] = monthly_inflow.get(mk, 0.0) - sell_amt
            fy_b["redemptions"] += sell_amt
            xirr_flows.append((dt, sell_amt))
        else:
            # BUY or SIP cashflow
            buy_amt = amount or curr_val
            if action == "SIP":
                sip_count += 1
            h["trade_invested"] += buy_amt
            if units > 0 and not h["snapshot_date"]:
                h["latest_units"] += units
            monthly_inflow[mk] = monthly_inflow.get(mk, 0.0) + buy_amt
            fy_b["invested"] += buy_amt
            xirr_flows.append((dt, -buy_amt))

        events.append({
            "date": dt_iso,
            "action": action,
            "record_kind": record_kind,
            "name": name,
            "asset_type": asset_type,
            "platform": platform,
            "amount": round(amount, 2),
            "current_value": round(curr_val if curr_val > 0 else amount, 2),
            "units": round(units, 4),
            "source": str(raw.get("_source_file") or "Gmail"),
        })

    # Reconcile per-holding totals: prefer CAS snapshot cost/value when available, else net trade flows
    holdings_summary: List[Dict[str, Any]] = []
    platform_agg: Dict[str, Dict[str, Any]] = {}
    total_invested = 0.0
    latest_value = 0.0

    for h in by_holding.values():
        net_trade_cost = max(0.0, h["trade_invested"] - h["trade_redeemed"])
        if h["snapshot_date"]:
            h_inv = h["snapshot_invested"] if h["snapshot_invested"] > 0 else net_trade_cost
            h_val = h["snapshot_value"]
        else:
            h_inv = net_trade_cost
            h_val = net_trade_cost  # no snapshot yet -> value equals invested cost

        h_growth = h_val - h_inv
        h_growth_pct = ((h_growth / h_inv) * 100.0) if h_inv > 0 else 0.0

        total_invested += h_inv
        latest_value += h_val

        holdings_summary.append({
            "name": h["name"],
            "asset_type": h["asset_type"],
            "platform": h["platform"],
            "isin": h["isin"],
            "invested": round(h_inv, 2),
            "latest_value": round(h_val, 2),
            "growth": round(h_growth, 2),
            "growth_pct": round(h_growth_pct, 2),
            "dividends": round(h["dividends"], 2),
            "events_count": h["events_count"],
            "first_date": h["first_date"],
            "last_date": h["last_date"],
            "latest_units": round(h["latest_units"], 4),
        })

        p_key = h["platform"]
        p_rec = platform_agg.setdefault(p_key, {
            "platform": p_key, "invested": 0.0, "latest_value": 0.0, "holdings_count": 0
        })
        p_rec["invested"] += h_inv
        p_rec["latest_value"] += h_val
        p_rec["holdings_count"] += 1

    holdings_summary.sort(key=lambda x: x["latest_value"], reverse=True)

    platform_summary: List[Dict[str, Any]] = []
    for p in platform_agg.values():
        pg = p["latest_value"] - p["invested"]
        pg_pct = ((pg / p["invested"]) * 100.0) if p["invested"] > 0 else 0.0
        platform_summary.append({
            "platform": p["platform"],
            "invested": round(p["invested"], 2),
            "latest_value": round(p["latest_value"], 2),
            "growth": round(pg, 2),
            "growth_pct": round(pg_pct, 2),
            "holdings_count": p["holdings_count"],
        })
    platform_summary.sort(key=lambda x: x["latest_value"], reverse=True)

    # Monthly Growth Over Time Timeline
    all_months = sorted(set(monthly_inflow.keys()) | set(snapshots_by_month.keys()) | set(monthly_div.keys()))
    timeline: List[Dict[str, Any]] = []
    cum_trade_inflow = 0.0
    carry_snap_cost: Dict[str, float] = {}
    carry_snap_val: Dict[str, float] = {}

    for mk in all_months:
        inflow_m = monthly_inflow.get(mk, 0.0)
        cum_trade_inflow = max(0.0, cum_trade_inflow + inflow_m)
        if mk in snapshots_by_month:
            for hk, (sc, sv) in snapshots_by_month[mk].items():
                carry_snap_cost[hk] = sc
                carry_snap_val[hk] = sv

        snap_cost_tot = sum(carry_snap_cost.values())
        snap_val_tot = sum(carry_snap_val.values())

        # Combine snapshot holdings + trade-only holdings not covered by snapshots
        trade_only_cost = max(0.0, cum_trade_inflow - snap_cost_tot) if snap_cost_tot > 0 else cum_trade_inflow
        eff_invested = snap_cost_tot + trade_only_cost if snap_cost_tot > 0 else cum_trade_inflow
        eff_value = snap_val_tot + trade_only_cost if snap_val_tot > 0 else eff_invested

        try:
            lbl = datetime.datetime.strptime(mk, "%Y-%m").strftime("%b %Y")
        except Exception:
            lbl = mk

        timeline.append({
            "month_key": mk,
            "label": lbl,
            "inflow": round(inflow_m, 2),
            "cumulative_invested": round(eff_invested, 2),
            "portfolio_value": round(eff_value, 2),
            "dividends": round(monthly_div.get(mk, 0.0), 2),
        })

    # Ensure final timeline point aligns cleanly with latest reconciled total
    if timeline and (total_invested > 0 or latest_value > 0):
        timeline[-1]["cumulative_invested"] = round(total_invested, 2)
        timeline[-1]["portfolio_value"] = round(latest_value, 2)

    # FY Breakdown
    fy_summary = []
    for fy_k in sorted(fy_buckets.keys()):
        b = fy_buckets[fy_k]
        b["invested"] = round(b["invested"], 2)
        b["redemptions"] = round(b["redemptions"], 2)
        b["net_invested"] = round(b["invested"] - b["redemptions"], 2)
        b["dividends"] = round(b["dividends"], 2)
        fy_summary.append(b)

    # Compute XIRR (using trade cashflows + terminal latest_value; fallback to snapshot start -> latest)
    if latest_value > 0:
        if any(a < 0 for _, a in xirr_flows):
            xirr_flows.append((max(all_dates) if all_dates else today, latest_value))
        elif all_dates and total_invested > 0:
            xirr_flows = [(min(all_dates), -total_invested), (max(all_dates), latest_value)]
    xirr_pct = compute_xirr(xirr_flows)

    net_growth = latest_value - total_invested
    growth_pct = ((net_growth / total_invested) * 100.0) if total_invested > 0 else 0.0
    first_dt = min(all_dates).isoformat() if all_dates else ""
    last_dt = max(all_dates).isoformat() if all_dates else ""
    months_spanned = max(1, len(all_months))
    avg_monthly = total_invested / months_spanned if total_invested > 0 else 0.0

    events.sort(key=lambda x: x["date"], reverse=True)

    # Keep lightweight raw items (without binary blobs) so 1-click Sync to Portfolio works from cache
    clean_raw_items = []
    for item in deduped:
        clean_raw_items.append({
            k: v for k, v in item.items()
            if not isinstance(v, (bytes, bytearray))
        })

    report = {
        "period_key": period_key,
        "period_label": period_label,
        "focus_scope": focus_scope,
        "generated_at": datetime.datetime.utcnow().strftime("%Y-%m-%d %H:%M UTC"),
        "emails_scanned": int(emails_scanned or 0),
        "items_found": len(events),
        "auto_unlocked_pdfs": int(auto_unlocked_pdfs or 0),
        "locked_pdfs_count": len(locked_pdfs or []),
        "warnings": list(warnings or []),
        "kpis": {
            "total_invested": round(total_invested, 2),
            "latest_value": round(latest_value, 2),
            "net_growth": round(net_growth, 2),
            "growth_pct": round(growth_pct, 2),
            "xirr_pct": xirr_pct,
            "total_dividends": round(total_dividends, 2),
            "total_redemptions": round(total_redemptions, 2),
            "sip_count": sip_count,
            "avg_monthly_invested": round(avg_monthly, 2),
            "unique_holdings": len(holdings_summary),
            "unique_platforms": len(platform_summary),
            "first_date": first_dt,
            "last_date": last_dt,
        },
        "timeline": timeline,
        "fy_summary": fy_summary,
        "holdings_summary": holdings_summary,
        "platform_summary": platform_summary,
        "events": events,
        "raw_items": clean_raw_items,
    }
    report["narrative"] = build_deterministic_narrative(report)
    return report


def build_deterministic_narrative(report: Dict[str, Any]) -> str:
    """Instant, zero-API-cost executive summary modeled after Gemini in Gmail."""
    k = report.get("kpis", {})
    tot_inv = float(k.get("total_invested") or 0.0)
    lat_val = float(k.get("latest_value") or 0.0)
    net_g = float(k.get("net_growth") or 0.0)
    g_pct = float(k.get("growth_pct") or 0.0)
    xirr = k.get("xirr_pct")
    divs = float(k.get("total_dividends") or 0.0)
    sips = int(k.get("sip_count") or 0)
    n_hold = int(k.get("unique_holdings") or 0)
    n_plat = int(k.get("unique_platforms") or 0)
    f_dt = k.get("first_date") or ""
    l_dt = k.get("last_date") or ""

    if n_hold == 0 and tot_inv == 0:
        return "No investment emails were detected in the selected window. Try expanding the period to **3 Years** or **All Time**."

    bullets = []
    span_txt = f" ({f_dt} → {l_dt})" if f_dt and l_dt else ""
    xirr_txt = f" (~**{xirr:+.1f}% p.a. XIRR**)" if xirr is not None else ""
    bullets.append(
        f"**Overall Wealth Summary{span_txt}:** Detected **{format_inr(tot_inv)}** invested across "
        f"**{n_hold} holding(s)** on **{n_plat} platform(s)**, valued at **{format_inr(lat_val)}** — "
        f"a net growth of **{'+' if net_g >= 0 else ''}{format_inr(net_g)} ({g_pct:+.1f}%)**{xirr_txt}."
    )

    hs = report.get("holdings_summary") or []
    if hs:
        top_grower = max(hs, key=lambda x: x.get("growth", 0.0))
        if top_grower.get("growth", 0.0) > 0:
            bullets.append(
                f"**Top Wealth Driver:** **{top_grower['name']}** ({top_grower['platform']}) grew by "
                f"**+{format_inr(top_grower['growth'])} ({top_grower['growth_pct']:+.1f}%)** "
                f"to **{format_inr(top_grower['latest_value'])}**."
            )

    ps = report.get("platform_summary") or []
    if ps:
        top_p = ps[0]
        share = (top_p["latest_value"] / lat_val * 100.0) if lat_val > 0 else 0.0
        bullets.append(
            f"**Primary Platform / AMC:** **{top_p['platform']}** holds **{share:.0f}%** of email-tracked value "
            f"({format_inr_short(top_p['latest_value'])} across {top_p['holdings_count']} holding(s))."
        )

    extras = []
    if sips > 0:
        extras.append(f"**{sips}** SIP installment confirmation(s)")
    if divs > 0:
        extras.append(f"**{format_inr(divs)}** in dividends/interest payouts")
    if extras:
        bullets.append(f"**Activity Highlights:** Found {' and '.join(extras)} across scanned emails.")

    return "\n".join(f"- {b}" for b in bullets)


def generate_ai_wealth_narrative(report: Dict[str, Any], api_key: Optional[str] = None) -> str:
    """
    Use Gemini AI on anonymized aggregate metrics (zero PII/PAN/folios) to craft a
    Gemini-in-Gmail style executive wealth summary; gracefully falls back to deterministic summary.
    """
    fallback = build_deterministic_narrative(report)
    if not api_key or not str(api_key).strip():
        return fallback

    try:
        import statement_parser

        compact_payload = {
            "period": report.get("period_label"),
            "kpis": report.get("kpis"),
            "fy_summary": report.get("fy_summary", [])[:6],
            "top_holdings": [
                {
                    "name": h["name"],
                    "type": h["asset_type"],
                    "platform": h["platform"],
                    "invested": h["invested"],
                    "latest_value": h["latest_value"],
                    "growth_pct": h["growth_pct"],
                }
                for h in (report.get("holdings_summary") or [])[:10]
            ],
            "platforms": (report.get("platform_summary") or [])[:6],
        }

        prompt = (
            "You are FinCompass's wealth analyst. Write a concise, executive 4-bullet markdown summary "
            "of this Indian investor's Gmail-derived investment history (similar to Gemini summarizing "
            "investments in Gmail). Highlight: (1) total invested vs current value & growth/XIRR, "
            "(2) contribution pace across FYs/SIPs, (3) top-performing holdings & any concentration risk, "
            "and (4) one crisp actionable observation. Use Indian Rupee formatting (₹ / Lakhs / Crores). "
            "Do NOT return JSON — return 4 clean markdown bullet points only.\n\n"
            f"DATA:\n{json.dumps(compact_payload)}"
        )
        raw = statement_parser._call_gemini_rest(api_key, prompt)
        if raw and len(raw.strip()) > 40 and not raw.strip().startswith("{"):
            return raw.strip()
    except Exception:
        pass
    return fallback
