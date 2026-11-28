"""
Shared, Uncluttered Smart Email Sync & Cross-Validation UI for FinCompass.

Mounted inside:
  - Transactions -> Import
  - Portfolio -> Add / Import Holdings (enabled only when Gmail IMAP is configured)

Keeps Home untouched and avoids adding any new top-level navigation pages.
"""

from typing import Any, Dict, List, Optional
import importlib
import pandas as pd
import streamlit as st

import database
import data_layer
import imap_sync
import reconciliation_engine
import statement_parser
import ui


_SYNC_PREVIEW_KEY = "_email_sync_preview"


def _ensure_fresh_sync_modules() -> None:
    """
    Self-heal stale module caches during Streamlit Cloud hot-reloads
    (zero overhead once modules already expose the latest API).
    """
    import pdf_password_resolver
    if not hasattr(statement_parser, "decrypt_pdf_bytes"):
        importlib.reload(statement_parser)
    if not hasattr(imap_sync, "is_imap_configured") or not hasattr(imap_sync, "fetch_financial_emails"):
        importlib.reload(imap_sync)
    if (
        not hasattr(database, "get_last_email_sync_info")
        or not hasattr(database, "apply_reconciled_investments")
        or not hasattr(database, "get_sender_pdf_formula")
    ):
        importlib.reload(database)
    if not hasattr(pdf_password_resolver, "resolve_and_decrypt_pdf"):
        importlib.reload(pdf_password_resolver)


def is_imap_configured(user_dict: Optional[Dict[str, Any]]) -> bool:
    """Return True only when both Gmail IMAP email and app password are saved."""
    if not user_dict:
        return False
    return bool(
        str(user_dict.get("imap_email") or "").strip()
        and str(user_dict.get("imap_app_password") or "").strip()
    )


def render_smart_email_sync(
    current_user: Dict[str, Any],
    user_family_id: Optional[int],
    view_mode: str = "Family",
    default_scope: str = "Both",
    key_prefix: str = "tx",
) -> None:
    """
    Render the compact 3-step Smart Email Sync & Cross-Validation workflow:
      Step 1: Scope + Window + Scan Inbox (reuses saved IMAP & PDF credentials)
      Step 2: Cross-Validated Preview (Investments + Expenses/SIP Tagging)
      Step 3: One-Click Apply (updates drifted holdings, adds new records, logs Message-IDs)
    """
    _ensure_fresh_sync_modules()

    if not is_imap_configured(current_user):
        st.info(
            "📩 **Email Sync is disabled** until Gmail IMAP is configured. "
            "Add your Gmail address, 16-character App Password, and Bank/CAS PDF passwords once in **Settings → Integrations**."
        )
        if st.button(
            "🔌 Configure Gmail IMAP in Settings →",
            use_container_width=True,
            key=f"{key_prefix}_go_imap_settings",
        ):
            ui.navigate_to("settings", sub_tab="🔌 Integrations")
        return

    imap_email = str(current_user.get("imap_email") or "").strip()
    imap_pwd = str(current_user.get("imap_app_password") or "").strip().replace(" ", "")
    bank_pdf_pwd = str(current_user.get("pdf_password") or "").strip()
    cas_pdf_pwd = str(current_user.get("cas_pdf_password") or "").strip()

    last_sync = database.get_last_email_sync_info(current_user["username"])
    sync_meta = (
        f"Last synced: {last_sync['last_synced']} ({last_sync['total_emails']} email(s) logged)"
        if last_sync
        else "No emails synced yet"
    )
    st.caption(f"Connected: **{imap_email}** · {sync_meta}")

    # Step 1: Compact 1-row scan controls
    scope_opts = ["🌐 Both", "📈 Investments", "💸 Expenses"]
    scope_default_map = {
        "both": "🌐 Both",
        "investments": "📈 Investments",
        "expenses": "💸 Expenses",
    }
    def_lbl = scope_default_map.get(default_scope.lower(), "🌐 Both")
    chosen_scope_lbl = ui.segmented_pills(
        "Email Sync Scope",
        scope_opts,
        key=f"{key_prefix}_esync_scope",
        default=def_lbl,
    )
    scope_val = (
        "investments"
        if "Investments" in chosen_scope_lbl
        else ("expenses" if "Expenses" in chosen_scope_lbl else "both")
    )

    c_win, c_opt, c_btn = st.columns([1.4, 1.3, 1.5], vertical_alignment="bottom")
    with c_win:
        window_lbl = st.selectbox(
            "Lookback Window",
            ["Last 7 days", "Last 30 days", "Last 90 days"],
            index=1,
            key=f"{key_prefix}_esync_win",
        )
        days_map = {"Last 7 days": 7, "Last 30 days": 30, "Last 90 days": 90}
        days_val = days_map[window_lbl]
    with c_opt:
        rescan_all = st.checkbox(
            "Rescan previously synced",
            value=False,
            key=f"{key_prefix}_esync_rescan",
            help="Re-check emails that were already processed in earlier syncs.",
        )
    with c_btn:
        scan_clicked = st.button(
            "🚀 Scan Inbox",
            type="primary",
            use_container_width=True,
            key=f"{key_prefix}_esync_run",
        )

    if scan_clicked:
        api_key = data_layer.get_gemini_api_key(current_user)
        ok_quota, quota_msg = data_layer.consume_ai_quota(current_user, action_type="email_sync")
        if not ok_quota:
            st.error(quota_msg)
            return
        if not api_key:
            st.error("Gemini API Key required for AI extraction. Add it in **Settings → Integrations**.")
            return
        data_layer.log_event(current_user, "email_sync", page_name=key_prefix)

        skip_ids = set() if rescan_all else database.get_processed_email_ids(current_user["username"])
        try:
            with st.spinner(f"Scanning inbox headers ({window_lbl.lower()})..."):
                fetch_res = imap_sync.fetch_financial_emails(
                    imap_username=imap_email,
                    imap_password=imap_pwd,
                    days=days_val,
                    scope=scope_val,
                    skip_message_ids=skip_ids,
                )
            matched_emails = fetch_res["emails"]
            if not matched_emails:
                skipped = fetch_res.get("skipped_synced", 0)
                if skipped > 0:
                    st.info(
                        f"All {skipped} financial email(s) from the {window_lbl.lower()} are already synced. "
                        f"Check **Rescan previously synced** if you want to re-validate them."
                    )
                else:
                    st.warning(f"No matching financial emails found in the {window_lbl.lower()}.")
                return

            with st.spinner(f"Extracting & validating {len(matched_emails)} financial email(s)..."):
                parsed = imap_sync.parse_financial_emails(
                    emails_list=matched_emails,
                    api_key=api_key,
                    pdf_password=bank_pdf_pwd,
                    cas_pdf_password=cas_pdf_pwd,
                    user_profile=current_user,
                )

                existing_inv_df = data_layer.get_user_investments_df(
                    username=current_user["username"] if view_mode != "Family" else None,
                    family_id=user_family_id,
                )
                existing_exp_df = data_layer.get_expenses_df(
                    fy="All FYs",
                    username=current_user["username"],
                    view_mode=view_mode,
                    family_id=user_family_id,
                    transaction_type="All",
                )

                inv_reconciled = reconciliation_engine.reconcile_investments(
                    extracted_items=parsed["investments"],
                    existing_inv_df=existing_inv_df,
                    existing_exp_df=existing_exp_df,
                    update_existing_default=True,
                )
                exp_reconciled = reconciliation_engine.reconcile_expenses(
                    extracted_exp_df=parsed["expenses_df"],
                    existing_exp_df=existing_exp_df,
                    investment_items=parsed["investments"],
                    existing_inv_df=existing_inv_df,
                )

            st.session_state[_SYNC_PREVIEW_KEY] = {
                "scanned_headers": fetch_res["scanned_headers"],
                "matched_emails": len(matched_emails),
                "skipped_synced": fetch_res["skipped_synced"],
                "raw_investments": parsed["investments"],
                "inv_reconciled": inv_reconciled,
                "exp_reconciled": exp_reconciled,
                "processed_emails": parsed["processed_emails"],
                "warnings": parsed["warnings"],
                "auto_unlocked_pdfs": int(parsed.get("auto_unlocked_pdfs") or 0),
                "locked_pdfs": list(parsed.get("locked_pdfs") or []),
                "policy_mode": "update_and_add",
            }
            st.toast(
                f"✅ Scanned {len(matched_emails)} email(s): "
                f"{inv_reconciled['summary']['total']} investment(s), {len(exp_reconciled)} transaction(s)."
            )
            st.rerun()
        except Exception as e:
            st.error(f"Email Sync Error: {e}")

    # Step 2 & 3: Clean Reconciliation Preview
    preview = st.session_state.get(_SYNC_PREVIEW_KEY)
    if preview:
        _render_reconciliation_preview(preview, current_user, user_family_id, view_mode, key_prefix)


def _render_reconciliation_preview(
    preview: Dict[str, Any],
    current_user: Dict[str, Any],
    user_family_id: Optional[int],
    view_mode: str,
    key_prefix: str,
) -> None:
    st.markdown("---")
    inv_rec = preview["inv_reconciled"]
    inv_rows: List[Dict[str, Any]] = inv_rec["rows"]
    div_rows: List[Dict[str, Any]] = inv_rec["dividends"]
    alerts: List[Dict[str, Any]] = inv_rec["audit_alerts"]
    exp_df: pd.DataFrame = preview["exp_reconciled"]

    needs_review = (
        inv_rec["summary"]["drift"]
        + inv_rec["summary"]["new"]
        + inv_rec["summary"]["dividends"]
        + (int((exp_df["import"] == True).sum()) if not exp_df.empty and "import" in exp_df.columns else 0)
    )

    ui.render_kpi_grid(
        [
            {"label": "Emails Matched", "value": str(preview["matched_emails"]), "sub": f"{preview['scanned_headers']} headers scanned", "color": "#38bdf8"},
            {"label": "Investments", "value": str(inv_rec["summary"]["total"]), "sub": f"{inv_rec['summary']['drift']} drift · {inv_rec['summary']['new']} new", "color": "#34d399"},
            {"label": "Transactions", "value": str(len(exp_df)), "sub": f"{len(div_rows)} dividend(s)", "color": "#fbbf24"},
            {"label": "Items To Review", "value": str(needs_review), "sub": f"{len(alerts)} audit alert(s)", "color": "#c084fc"},
        ],
        cols=4,
    )

    for w in preview.get("warnings", []):
        st.warning(f"⚠️ {w}")

    auto_unlk = int(preview.get("auto_unlocked_pdfs") or 0)
    if auto_unlk > 0:
        st.caption(f"🔓 Auto-unlocked **{auto_unlk}** encrypted PDF(s) locally using each email's password mechanism.")

    # Stage 3: Compact inline manual unlock box ONLY if any PDF couldn't be unlocked locally
    locked_pdfs: List[Dict[str, Any]] = preview.get("locked_pdfs") or []
    if locked_pdfs:
        import pdf_password_resolver
        with st.container(border=True):
            st.markdown(f"##### 🔒 {len(locked_pdfs)} PDF(s) Need Your Password *(no inbox re-scan needed)*")
            for lidx, lp in enumerate(list(locked_pdfs)):
                st.markdown(f"**📄 {lp['filename']}** — _{lp.get('subject', '')}_")
                if lp.get("hint"):
                    st.caption(f"💡 Email hint: {lp['hint']}")
                lc1, lc2 = st.columns([2.4, 1.2], vertical_alignment="bottom")
                with lc1:
                    man_pwd = st.text_input(
                        "Enter PDF Password",
                        type="password",
                        key=f"{key_prefix}_locked_pwd_{lidx}_{lp['filename']}",
                        label_visibility="collapsed",
                        placeholder="Enter PDF password...",
                    )
                with lc2:
                    if st.button(
                        "🔓 Unlock & Parse",
                        key=f"{key_prefix}_locked_btn_{lidx}_{lp['filename']}",
                        use_container_width=True,
                        type="primary",
                    ):
                        if not man_pwd.strip():
                            st.warning("Enter the password first.")
                        else:
                            dec = pdf_password_resolver._try_decrypt_with_password(lp["bytes"], man_pwd.strip())
                            if dec is None:
                                st.error("Incorrect password for this PDF.")
                            else:
                                api_key = data_layer.get_gemini_api_key(current_user)
                                try:
                                    with st.spinner(f"Parsing unlocked {lp['filename']}..."):
                                        existing_inv_df = data_layer.get_user_investments_df(
                                            username=current_user["username"] if view_mode != "Family" else None,
                                            family_id=user_family_id,
                                        )
                                        existing_exp_df = data_layer.get_expenses_df(
                                            fy="All FYs",
                                            username=current_user["username"],
                                            view_mode=view_mode,
                                            family_id=user_family_id,
                                            transaction_type="All",
                                        )
                                        if lp.get("email_kind") == "investment":
                                            new_inv = statement_parser.parse_investment_with_gemini(dec, lp["filename"], api_key)
                                            for r_inv in new_inv:
                                                r_inv["_source_file"] = f"Email: {lp['filename']}"
                                                r_inv["_source_email"] = lp.get("subject", "")
                                            preview["raw_investments"] = list(preview.get("raw_investments") or []) + new_inv
                                            preview["inv_reconciled"] = reconciliation_engine.reconcile_investments(
                                                extracted_items=preview["raw_investments"],
                                                existing_inv_df=existing_inv_df,
                                                existing_exp_df=existing_exp_df,
                                                update_existing_default=(preview.get("policy_mode") != "add_only"),
                                            )
                                        else:
                                            new_exp = statement_parser.parse_expense_statement_with_gemini(dec, lp["filename"], api_key)
                                            if new_exp:
                                                new_exp_df = pd.DataFrame(new_exp)
                                                new_exp_df["_source_file"] = f"Email: {lp['filename']}"
                                                rec_new = reconciliation_engine.reconcile_expenses(
                                                    extracted_exp_df=new_exp_df,
                                                    existing_exp_df=existing_exp_df,
                                                    investment_items=preview.get("raw_investments"),
                                                    existing_inv_df=existing_inv_df,
                                                )
                                                cur_e = preview.get("exp_reconciled", pd.DataFrame())
                                                preview["exp_reconciled"] = pd.concat([cur_e, rec_new], ignore_index=True) if not cur_e.empty else rec_new

                                        preview["locked_pdfs"] = [x for x in locked_pdfs if x is not lp]
                                        preview["auto_unlocked_pdfs"] = auto_unlk + 1
                                        st.session_state[_SYNC_PREVIEW_KEY] = preview
                                        st.toast(f"🔓 Unlocked & parsed {lp['filename']}!")
                                        st.rerun()
                                except Exception as ex:
                                    st.error(f"Parse error after unlock: {ex}")

    has_inv = bool(inv_rows or div_rows or alerts)
    has_exp = not exp_df.empty

    if not has_inv and not has_exp:
        if not locked_pdfs:
            st.info("No actionable investment or expense items were extracted from the matched emails.")
            if st.button("🗑️ Clear Preview", key=f"{key_prefix}_clear_empty"):
                st.session_state.pop(_SYNC_PREVIEW_KEY, None)
                st.rerun()
        return

    # Show only tabs that actually have data (keeps UI uncluttered!)
    tab_opts = []
    if has_inv:
        tab_opts.append(f"📈 Investments ({len(inv_rows) + len(div_rows)})")
    if has_exp:
        tab_opts.append(f"💸 Expenses & Income ({len(exp_df)})")

    if len(tab_opts) > 1:
        active_tab = ui.segmented_pills("Review Bucket", tab_opts, key=f"{key_prefix}_rev_tab", default=tab_opts[0])
    else:
        active_tab = tab_opts[0]

    edited_inv_df = None
    edited_div_df = None
    edited_exp_df = None

    # ── TAB A: INVESTMENTS RECONCILIATION ────────────────────────────────
    if active_tab.startswith("📈"):
        # Decision #1: Explicit user toggle for updating drifted holdings vs adding new only
        policy_opts = ["🔄 Update existing + add new", "➕ Add new only (keep existing manual)"]
        cur_policy_lbl = policy_opts[0] if preview.get("policy_mode", "update_and_add") == "update_and_add" else policy_opts[1]
        chosen_policy = ui.segmented_pills(
            "Existing Holdings Policy",
            policy_opts,
            key=f"{key_prefix}_inv_policy",
            default=cur_policy_lbl,
        )
        want_update_default = chosen_policy.startswith("🔄")
        new_policy_key = "update_and_add" if want_update_default else "add_only"
        if new_policy_key != preview.get("policy_mode"):
            for r in inv_rows:
                if r["status"].startswith("🟡"):
                    r["action"] = "Update Existing" if want_update_default else "Skip (Keep Manual)"
            preview["policy_mode"] = new_policy_key
            st.session_state[_SYNC_PREVIEW_KEY] = preview

        if inv_rows:
            flt_opts = [
                f"All ({len(inv_rows)})",
                f"⚠️ Changes ({inv_rec['summary']['drift'] + inv_rec['summary']['new']})",
                f"🟢 Matched ({inv_rec['summary']['matched']})",
            ]
            flt = ui.segmented_pills("Filter Holdings", flt_opts, key=f"{key_prefix}_inv_flt", default=flt_opts[0])

            full_inv_df = pd.DataFrame(inv_rows)
            if flt.startswith("⚠️"):
                disp_df = full_inv_df[~full_inv_df["status"].str.startswith("🟢")].copy()
            elif flt.startswith("🟢"):
                disp_df = full_inv_df[full_inv_df["status"].str.startswith("🟢")].copy()
            else:
                disp_df = full_inv_df.copy()

            st.caption("Updating an existing holding syncs units, invested cost & current value while preserving your stop-loss & target alerts.")
            view_cols = [
                "status", "holding_name", "in_app", "from_email", "delta",
                "action", "platform", "type", "match_reason",
            ]
            edited_inv_df = st.data_editor(
                disp_df[view_cols],
                hide_index=True,
                use_container_width=True,
                column_config={
                    "status": st.column_config.TextColumn("Status", disabled=True),
                    "holding_name": st.column_config.TextColumn("Holding (Email)", disabled=True),
                    "in_app": st.column_config.TextColumn("In App", disabled=True),
                    "from_email": st.column_config.TextColumn("From Email", disabled=True),
                    "delta": st.column_config.TextColumn("Δ Value", disabled=True),
                    "action": st.column_config.SelectboxColumn(
                        "Action",
                        options=["Update Existing", "Add as New", "Skip (Keep Manual)", "Skip (Synced)"],
                        required=True,
                    ),
                    "platform": st.column_config.TextColumn("Platform"),
                    "type": st.column_config.TextColumn("Asset Type"),
                    "match_reason": st.column_config.TextColumn("Match", disabled=True),
                },
                key=f"{key_prefix}_inv_editor",
            )
            # Persist per-row user edits back onto preview rows
            for row_i, ed_row in edited_inv_df.iterrows():
                orig_idx = int(disp_df.loc[row_i, "idx"])
                for r in inv_rows:
                    if r["idx"] == orig_idx:
                        r["action"] = ed_row["action"]
                        r["platform"] = ed_row["platform"]
                        r["type"] = ed_row["type"]
                        break

        if div_rows:
            st.markdown("##### 💰 Dividend / Interest Credits Detected")
            st.caption("Optionally log detected payouts into Income (flows automatically into Tax & Income).")
            div_df = pd.DataFrame(div_rows)
            edited_div_df = st.data_editor(
                div_df[["include", "status", "date", "holding", "amount", "suggested_tag"]],
                hide_index=True,
                use_container_width=True,
                column_config={
                    "include": st.column_config.CheckboxColumn("Log as Income?", default=True),
                    "status": st.column_config.TextColumn("Status", disabled=True),
                    "date": st.column_config.TextColumn("Date"),
                    "holding": st.column_config.TextColumn("Source Holding"),
                    "amount": st.column_config.NumberColumn("Amount (₹)", format="₹%.2f"),
                    "suggested_tag": st.column_config.TextColumn("Count Under", disabled=True),
                },
                key=f"{key_prefix}_div_editor",
            )
            for i, ed_r in edited_div_df.iterrows():
                div_rows[i]["include"] = bool(ed_r["include"])
                div_rows[i]["date"] = str(ed_r["date"])
                div_rows[i]["amount"] = float(ed_r["amount"] or 0.0)

        if alerts:
            with st.expander(f"🚨 Cross-Check Audit Alerts ({len(alerts)})", expanded=True):
                for al in alerts:
                    if al.get("severity") == "warning":
                        st.warning(al["message"])
                    else:
                        st.info(al["message"])

    # ── TAB B: EXPENSES & INCOME VALIDATION ──────────────────────────────
    if active_tab.startswith("💸") and has_exp:
        st.caption(
            "SIP / broker debits are automatically categorized under **Insurance & Investments** with a suggested "
            "Portfolio tag showing where they should be counted. Already-recorded duplicates are unchecked automatically."
        )
        edited_exp_df = st.data_editor(
            exp_df,
            num_rows="dynamic",
            hide_index=True,
            use_container_width=True,
            column_config={
                "import": st.column_config.CheckboxColumn("Import?", default=True),
                "status": st.column_config.TextColumn("Status", disabled=True),
                "date": st.column_config.TextColumn("Date (YYYY-MM-DD)"),
                "description": st.column_config.TextColumn("Description"),
                "amount": st.column_config.NumberColumn("Amount (₹)", required=True),
                "transaction_type": st.column_config.SelectboxColumn("Type", options=["Expense", "Income"], required=True),
                "category": st.column_config.SelectboxColumn("Category", options=ui.ALL_TRANSACTION_CATEGORIES, required=True),
                "suggested_tag": st.column_config.TextColumn("Suggested Tag / Count Under", disabled=True),
                "_source_file": st.column_config.TextColumn("Source", disabled=True),
                "duplicate_warning": st.column_config.CheckboxColumn("Duplicate?", disabled=True),
            },
            key=f"{key_prefix}_exp_editor",
        )
        preview["exp_reconciled"] = edited_exp_df
        st.session_state[_SYNC_PREVIEW_KEY] = preview

    # ── STEP 3: ONE-CLICK APPLY ──────────────────────────────────────────
    st.markdown("<div style='height:8px;'></div>", unsafe_allow_html=True)
    act_inv_count = sum(1 for r in inv_rows if r.get("action") in ("Update Existing", "Add as New"))
    act_div_count = sum(1 for d in div_rows if d.get("include"))
    cur_exp_df = preview["exp_reconciled"]
    act_exp_count = int((cur_exp_df["import"] == True).sum()) if (not cur_exp_df.empty and "import" in cur_exp_df.columns) else 0
    total_apply = act_inv_count + act_div_count + act_exp_count

    b1, b2 = st.columns([2, 1])
    with b1:
        if st.button(
            f"💾 Apply Selected Changes ({total_apply})",
            type="primary",
            use_container_width=True,
            key=f"{key_prefix}_esync_apply",
        ):
            inv_actions = []
            for r in inv_rows:
                act = r.get("action", "")
                if act == "Update Existing" and r.get("matched_id"):
                    inv_actions.append({**r, "operation": "update"})
                elif act == "Add as New":
                    inv_actions.append({
                        **r,
                        "name_or_symbol": r["holding_name"],
                        "operation": "insert",
                    })

            inv_res = data_layer.apply_reconciled_investments(
                inv_actions,
                username=current_user["username"],
                family_id=user_family_id or 1,
            )

            tx_to_insert: List[Dict[str, Any]] = []
            if not cur_exp_df.empty:
                for rec in cur_exp_df.to_dict("records"):
                    if not rec.get("import", False):
                        continue
                    try:
                        amt_f = float(rec.get("amount") or 0.0)
                    except (ValueError, TypeError):
                        continue
                    if amt_f <= 0:
                        continue
                    tx_to_insert.append({
                        "date": str(rec.get("date") or "").strip(),
                        "description": str(rec.get("description") or "").strip() or "Email Transaction",
                        "amount": amt_f,
                        "category": str(rec.get("category") or "Miscellaneous"),
                        "transaction_type": str(rec.get("transaction_type") or "Expense"),
                        "visibility": view_mode if view_mode in ("Family", "Private") else "Family",
                    })

            for d in div_rows:
                if d.get("include") and float(d.get("amount") or 0.0) > 0:
                    tx_to_insert.append({
                        "date": str(d.get("date") or "").strip(),
                        "description": f"Dividend / Payout: {d.get('holding', 'Investment')}",
                        "amount": float(d["amount"]),
                        "category": "Dividends / Investment Income",
                        "transaction_type": "Income",
                        "visibility": view_mode if view_mode in ("Family", "Private") else "Family",
                    })

            tx_inserted = 0
            if tx_to_insert:
                tx_inserted = data_layer.insert_expenses(
                    tx_to_insert,
                    source="Smart Email Sync",
                    username=current_user["username"],
                    visibility=view_mode if view_mode in ("Family", "Private") else "Family",
                    family_id=user_family_id or 1,
                )

            database.log_synced_emails(
                current_user["username"],
                user_family_id or 1,
                preview.get("processed_emails", []),
            )

            st.session_state.pop(_SYNC_PREVIEW_KEY, None)
            st.toast(
                f"✅ Applied! Updated {inv_res['updated']} holding(s), "
                f"added {inv_res['inserted']} new holding(s), imported {tx_inserted} transaction(s)."
            )
            st.rerun()
    with b2:
        if st.button("🗑️ Clear Preview", use_container_width=True, key=f"{key_prefix}_esync_clear"):
            st.session_state.pop(_SYNC_PREVIEW_KEY, None)
            st.rerun()
