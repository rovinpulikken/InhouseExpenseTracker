#!/usr/bin/env python3
"""
Headless Live Price Sync & Alert Runner for FinCompass.

Designed to run via GitHub Actions cron (or locally / any server cron) against Turso Cloud DB:
  - Evaluates each user's configured `stock_sync_freq` and `mf_sync_freq`
  - Deduplicates tickers & AMFI NAV fetches across all due users (1 AMFI HTTP call + chunked yfinance)
  - Batch-updates `investments` live prices, `prev_close_price`, `current_value`, and `price_as_of`
  - Records daily `portfolio_snapshots` per updated family
  - Evaluates stop-loss / target-profit alerts and dispatches deduplicated alert emails per each user's
    `alert_email_freq` preference ('off' | 'immediate' | 'daily' | 'weekly')
  - Logs full execution telemetry to `price_sync_runs`

Usage:
  python scripts/sync_prices_job.py --mode stocks
  python scripts/sync_prices_job.py --mode mf
  python scripts/sync_prices_job.py --mode all --force
  python scripts/sync_prices_job.py --mode all --dry-run
"""

from __future__ import annotations

import argparse
import datetime
import os
import sys
import time
from typing import Any, Callable, Dict, List, Optional

# Ensure repo root is importable when invoked as `python scripts/sync_prices_job.py`
REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

import pandas as pd

import database
import email_utils
import live_market_tracker as lmt


def run_scheduled_price_sync(
    mode: str = "all",
    force: bool = False,
    dry_run: bool = False,
    now_utc: Optional[datetime.datetime] = None,
    amfi_catalog: Optional[Dict[str, Any]] = None,
    stock_fetcher: Optional[Callable[[List[str]], Dict[str, Dict[str, Any]]]] = None,
    email_sender: Optional[Callable[..., bool]] = None,
) -> Dict[str, Any]:
    """
    Execute one scheduled sync pass across all due users.
    Accepts optional injected `amfi_catalog`, `stock_fetcher`, `email_sender`, and `now_utc`
    for deterministic unit testing.
    """
    t0 = time.perf_counter()
    now = (now_utc or datetime.datetime.now(datetime.timezone.utc)).replace(tzinfo=None)
    database.init_db()

    all_users = database.get_all_users_sync_prefs()
    due_stock_users = set()
    due_mf_users = set()
    user_meta: Dict[str, Dict[str, Any]] = {}

    for u in all_users:
        uname = str(u["username"]).strip().lower()
        user_meta[uname] = u
        if mode in ("all", "stocks") and lmt.is_user_sync_due(
            u["stock_sync_freq"], u["last_stock_sync_at"], now_utc=now, asset_kind="stocks", force=force
        ):
            due_stock_users.add(uname)
        if mode in ("all", "mf") and lmt.is_user_sync_due(
            u["mf_sync_freq"], u["last_mf_sync_at"], now_utc=now, asset_kind="mf", force=force
        ):
            due_mf_users.add(uname)

    due_any_users = due_stock_users | due_mf_users
    if not due_any_users:
        dur_ms = int((time.perf_counter() - t0) * 1000)
        res = {
            "status": "skipped",
            "mode": mode,
            "due_users": 0,
            "total_holdings": 0,
            "updated": 0,
            "unmatched": 0,
            "failed": 0,
            "alerts_detected": 0,
            "alerts_sent": 0,
            "duration_ms": dur_ms,
            "notes": "No users due for sync on this tick.",
        }
        if not dry_run:
            database.record_price_sync_run(
                run_type=f"cron_{mode}",
                status="skipped",
                duration_ms=dur_ms,
                notes=res["notes"],
            )
        return res

    # Load all holdings across the database and filter to holdings whose owner is due for that asset class
    all_inv_df = database.get_user_investments_df(username=None, family_id=0)
    if all_inv_df is None or all_inv_df.empty:
        dur_ms = int((time.perf_counter() - t0) * 1000)
        res = {
            "status": "success",
            "mode": mode,
            "due_users": len(due_any_users),
            "total_holdings": 0,
            "updated": 0,
            "unmatched": 0,
            "failed": 0,
            "alerts_detected": 0,
            "alerts_sent": 0,
            "duration_ms": dur_ms,
            "notes": "No investment holdings found.",
        }
        if not dry_run:
            database.record_price_sync_run(run_type=f"cron_{mode}", status="success", duration_ms=dur_ms, notes=res["notes"])
        return res

    eligible_idx = []
    for idx, row in all_inv_df.iterrows():
        owner = str(row.get("username") or "").strip().lower()
        kind = lmt.classify_holding_asset(row.to_dict())
        if kind == "equity" and owner in due_stock_users:
            eligible_idx.append(idx)
        elif kind == "mf" and owner in due_mf_users:
            eligible_idx.append(idx)

    eligible_df = all_inv_df.loc[eligible_idx].copy() if eligible_idx else pd.DataFrame()

    updated_df, summary = lmt.sync_holdings_live_prices(
        eligible_df,
        mode=mode,
        amfi_catalog=amfi_catalog,
        stock_fetcher=stock_fetcher,
    )

    # Persist price updates & family snapshots
    families_to_snap = set()
    if not dry_run and summary["updates"]:
        database.apply_live_price_updates(summary["updates"])
        for _, r in updated_df.iterrows():
            if r.get("price_sync_status") == "OK":
                families_to_snap.add(lmt._safe_int(r.get("family_id"), 1))

    if not dry_run:
        for fid in families_to_snap:
            fam_df = database.get_user_investments_df(username=None, family_id=fid)
            if not fam_df.empty:
                database.record_portfolio_snapshot(fid, float(fam_df["current_value"].sum()))

        for uname in due_stock_users:
            database.mark_user_price_synced(uname, "stocks")
        for uname in due_mf_users:
            database.mark_user_price_synced(uname, "mf")

    # Evaluate Stop-Loss / Target alerts per user & send emails per each user's alert_email_freq
    all_alerts = summary.get("alerts", [])
    alerts_by_user: Dict[str, List[Dict[str, Any]]] = {}
    for a in all_alerts:
        owner = str(a.get("username") or "").strip().lower()
        if owner:
            alerts_by_user.setdefault(owner, []).append(a)

    send_fn = email_sender or email_utils.send_price_alert_email
    alerts_sent = 0
    for uname, user_alerts in alerts_by_user.items():
        u = user_meta.get(uname)
        if not u or not u.get("email"):
            continue
        af = u.get("alert_email_freq", "off")
        if not lmt.is_alert_email_due(af, u.get("last_alert_email_at"), now_utc=now, alerts_count=len(user_alerts)):
            continue

        # Deduplicate per holding/day for 'immediate' mode
        to_send = []
        for a in user_alerts:
            if af == "immediate" and database.was_price_alert_sent_today(uname, a["investment_id"], a["alert_type"]):
                continue
            to_send.append(a)

        if not to_send:
            continue

        digest_lbl = {
            "immediate": "Immediate Price Alert",
            "daily": "Daily Portfolio Alert Digest",
            "weekly": "Weekly Portfolio Alert Digest",
        }.get(af, "Portfolio Price Alert")

        if dry_run:
            alerts_sent += len(to_send)
        else:
            ok_mail = send_fn(
                to_email=u["email"],
                full_name=u.get("full_name") or uname,
                alerts=to_send,
                digest_label=digest_lbl,
            )
            if ok_mail:
                for a in to_send:
                    database.log_price_alert(
                        username=uname,
                        family_id=lmt._safe_int(u.get("family_id"), 1),
                        investment_id=lmt._safe_int(a.get("investment_id"), 0),
                        alert_type=a["alert_type"],
                        holding_name=a["holding_name"],
                        returns_pct=a["returns_pct"],
                        threshold_pct=a["threshold_pct"],
                        sent_via="email",
                    )
                database.mark_user_alert_email_sent(uname)
                alerts_sent += len(to_send)

    dur_ms = int((time.perf_counter() - t0) * 1000)
    status = "success" if summary["failed"] == 0 else "partial"
    notes = (
        f"due_users={len(due_any_users)} | updated={summary['updated']} | "
        f"unmatched={summary['unmatched']} | review={summary['review']} | alerts_sent={alerts_sent}"
        + (" [DRY RUN]" if dry_run else "")
    )
    if not dry_run:
        database.record_price_sync_run(
            run_type=f"cron_{mode}",
            status=status,
            total_holdings=len(eligible_df),
            updated_count=summary["updated"],
            unmatched_count=summary["unmatched"],
            failed_count=summary["failed"],
            alerts_sent=alerts_sent,
            duration_ms=dur_ms,
            notes=notes,
        )

    return {
        "status": status,
        "mode": mode,
        "due_users": len(due_any_users),
        "total_holdings": len(eligible_df),
        "updated": summary["updated"],
        "unmatched": summary["unmatched"],
        "review": summary["review"],
        "failed": summary["failed"],
        "alerts_detected": len(all_alerts),
        "alerts_sent": alerts_sent,
        "duration_ms": dur_ms,
        "notes": notes,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="FinCompass Scheduled Live Price Sync & Alert Job")
    parser.add_argument("--mode", choices=["stocks", "mf", "all"], default="all")
    parser.add_argument("--force", action="store_true", help="Ignore per-user interval cooldowns and sync all non-off users")
    parser.add_argument("--dry-run", action="store_true", help="Fetch prices & evaluate alerts without writing to DB or sending emails")
    parser.add_argument("--require-turso", action="store_true", help="Fail immediately if TURSO_DATABASE_URL / TURSO_AUTH_TOKEN are missing")
    args = parser.parse_args()

    turso_url, turso_token = database.get_turso_credentials()
    print(f"[FinCompass Price Sync] Starting mode={args.mode} force={args.force} dry_run={args.dry_run} db={database.get_db_type()}")
    if args.require_turso and (not turso_url or not turso_token):
        print(
            "[FinCompass Price Sync] ERROR: TURSO_DATABASE_URL and TURSO_AUTH_TOKEN must be set "
            "as GitHub Repository Secrets under Settings -> Secrets and variables -> Actions."
        )
        return 1

    result = run_scheduled_price_sync(mode=args.mode, force=args.force, dry_run=args.dry_run)
    print(f"[FinCompass Price Sync] {result}")
    if args.require_turso and getattr(database, "_turso_disabled", False):
        print(f"[FinCompass Price Sync] ERROR: Turso connection failed ({getattr(database, '_turso_fallback_reason', 'unknown')}).")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
