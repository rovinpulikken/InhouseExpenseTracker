"""
Admin Page — More Section (Role-Gated: Admin & Super Admin only).
Single-level pill sub-navigation:
  1. Users & Roles (Create member, update roles, delete accounts)
  2. Raw DB Log    (Full interactive inline database log & export)
"""

import pandas as pd
import streamlit as st

from config import EXPENSE_CATEGORIES
from database import create_user, update_user_role, delete_user
import data_layer
import ui


def render() -> None:
    current_user, user_family_id, is_super_admin = ui.get_active_user()
    ui.render_mobile_quick_bar("admin")

    if current_user.get("role") != "Admin" and not is_super_admin:
        st.error("⚠️ Administrator privileges are required to access this page.")
        return

    ui.render_page_header(
        "👑",
        "Admin Console",
        subtitle="Manage household member accounts, roles, and raw database records.",
        accent="#e11d48",
        badge="Super Admin" if is_super_admin else "Family Admin",
        help_key="admin",
    )

    sub_opts = ["👥 Users & Roles", "📊 Beta Insights", "⏱️ Sync Monitor", "🗄️ Raw DB Log"]
    default_sub = ui.consume_target_sub("admin", sub_opts, sub_opts[0])
    active_sub = ui.segmented_pills("Admin Section", sub_opts, key="adm_sub_nav", default=default_sub)
    st.markdown("<div style='height:8px;'></div>", unsafe_allow_html=True)

    if active_sub == "👥 Users & Roles":
        _render_users(current_user, user_family_id)
    elif active_sub == "📊 Beta Insights":
        _render_beta_insights()
    elif active_sub == "⏱️ Sync Monitor":
        _render_sync_monitor()
    else:
        _render_raw_db_log(current_user, user_family_id, is_super_admin)


def _render_users(current_user, user_family_id) -> None:
    st.markdown("##### ➕ Register New Household Member")
    with st.form("adm_create_user"):
        c1, c2, c3, c4 = st.columns([2, 2, 2, 1.4])
        c_user = c1.text_input("Username", placeholder="e.g. priya").strip().lower()
        c_name = c2.text_input("Full Name", placeholder="e.g. Priya Sharma").strip()
        c_pwd = c3.text_input("Initial Password", type="password")
        c_role = c4.selectbox("Role", ["Member", "Admin"])
        if st.form_submit_button("🚀 Create Account", type="primary", use_container_width=True):
            ok, msg = create_user(c_user, c_pwd, c_name, c_role, family_id=(user_family_id or current_user.get("family_id", 1)))
            if ok:
                data_layer.invalidate_data_cache()
                st.toast(f"✅ {msg}")
                st.rerun()
            else:
                st.error(msg)

    st.markdown("---")
    st.markdown("##### 👥 Member Directory")
    users = data_layer.cached_get_all_users(family_id=user_family_id)
    if users:
        st.dataframe(pd.DataFrame(users), use_container_width=True, hide_index=True)

        m1, m2 = st.columns(2)
        with m1:
            st.markdown("**🎭 Update User Role**")
            target_u = st.selectbox("Select User", [u["username"] for u in users], key="adm_role_u")
            new_r = st.selectbox("Assign Role", ["Member", "Admin"], key="adm_role_r")
            if st.button("Update Role", type="primary", use_container_width=True, key="adm_btn_role"):
                ok, msg = update_user_role(target_u, new_r)
                if ok:
                    data_layer.invalidate_data_cache()
                    st.toast(f"✅ {msg}")
                    st.rerun()
                else:
                    st.error(msg)
        with m2:
            st.markdown("**🗑️ Delete User Account(s)**")
            non_admin = [u["username"] for u in users if u["username"] != "admin"]
            if non_admin:
                targets = st.multiselect("Select Users to Delete", non_admin, key="adm_del_u")
                if st.button("🗑️ Delete Selected", use_container_width=True, disabled=not targets, key="adm_btn_del"):
                    del_ok = 0
                    for tu in targets:
                        ok, msg = delete_user(tu)
                        if ok:
                            del_ok += 1
                        else:
                            st.error(f"{tu}: {msg}")
                    if del_ok:
                        data_layer.invalidate_data_cache()
                        st.toast(f"🗑️ Deleted {del_ok} account(s).")
                        st.rerun()
            else:
                st.caption("No secondary users to delete.")


def _render_raw_db_log(current_user, user_family_id, is_super_admin: bool) -> None:
    scope = st.session_state.get("scope", {"view": "Family", "fy": "All FYs"})
    view_mode = scope.get("view", "Family")
    selected_fy = scope.get("fy", "All FYs")

    st.caption("Raw database records editor for administrators. Double-click cells to modify and click **Save All Edits**.")
    expenses_table = data_layer.get_expenses_df(
        fy=selected_fy, username=current_user["username"], view_mode=view_mode, family_id=user_family_id, transaction_type="All"
    )
    if expenses_table.empty:
        st.info("No records found for the active scope.")
        return

    if "expense_date" in expenses_table.columns:
        expenses_table["expense_date"] = pd.to_datetime(expenses_table["expense_date"], errors="coerce").dt.date

    desired_cols = ["id", "expense_date", "transaction_type", "category", "description", "amount", "financial_year", "quarter", "half_year", "visibility", "username"]
    if is_super_admin:
        desired_cols.append("family_id")
    desired_cols.append("source_note")
    cols_to_show = [c for c in desired_cols if c in expenses_table.columns]

    col_cfg = {
        "id": st.column_config.NumberColumn("ID", disabled=True),
        "expense_date": st.column_config.DateColumn("Date (DD/MM/YYYY)", format="DD/MM/YYYY", required=True),
        "transaction_type": st.column_config.SelectboxColumn("Type", options=["Expense", "Income"], required=True),
        "category": st.column_config.SelectboxColumn("Category", options=ui.ALL_TRANSACTION_CATEGORIES, required=True),
        "description": st.column_config.TextColumn("Description"),
        "amount": st.column_config.NumberColumn("Amount (₹)", min_value=0.0, format="₹ %.2f", required=True),
        "financial_year": st.column_config.TextColumn("FY", disabled=True),
        "quarter": st.column_config.TextColumn("Q", disabled=True),
        "half_year": st.column_config.TextColumn("H", disabled=True),
        "visibility": st.column_config.SelectboxColumn("Sharing", options=["Family", "Private"], required=True),
        "username": st.column_config.TextColumn("Logged By", disabled=True),
        "family_id": st.column_config.NumberColumn("Family ID", disabled=True),
        "source_note": st.column_config.TextColumn("Source", disabled=True),
    }

    edited_db = st.data_editor(
        expenses_table[cols_to_show],
        num_rows="dynamic",
        column_config={c: col_cfg[c] for c in cols_to_show if c in col_cfg},
        use_container_width=True,
        hide_index=True,
        key="adm_raw_db_editor",
    )
    a1, a2 = st.columns(2)
    with a1:
        if st.button("💾 Save All Database Edits", type="primary", use_container_width=True, key="adm_save_db"):
            cnt = data_layer.update_expenses_df(edited_db)
            st.toast(f"✅ Updated {cnt} record(s)!")
            st.rerun()
    with a2:
        st.download_button(
            "📥 Export Raw Table CSV",
            data=expenses_table.to_csv(index=False).encode("utf-8"),
            file_name=f"FinCompass_RawDB_{selected_fy.replace(' ', '_')}.csv",
            mime="text/csv",
            use_container_width=True,
        )


def _render_beta_insights() -> None:
    import database
    cfg = data_layer.get_beta_config()
    summary = database.get_beta_usage_summary() if hasattr(database, "get_beta_usage_summary") else {
        "beta_users": 0, "active_7d": 0, "active_14d": 0, "events_df": pd.DataFrame(), "feedback_count": 0, "avg_rating": 0.0
    }
    max_u = cfg["max_users"]
    invite_status = "Invite Code Required" if cfg["invite_code"] else "Open (up to cap)"
    ui.render_kpi_grid(
        [
            {"label": "Beta Seats Used", "value": f"{summary['beta_users']} / {max_u}", "sub": invite_status, "color": "#38bdf8"},
            {"label": "Active (Last 7d)", "value": str(summary["active_7d"]), "sub": "Unique non-admin users", "color": "#34d399"},
            {"label": "Active (Last 14d)", "value": str(summary["active_14d"]), "sub": "Retention signal", "color": "#a855f7"},
            {"label": "Beta Feedback", "value": str(summary["feedback_count"]), "sub": f"Avg rating: {summary['avg_rating']}/5 ⭐", "color": "#fbbf24"},
        ],
        cols=4,
    )

    c1, c2 = st.columns([1, 1.3])
    with c1:
        st.markdown("##### 📈 Feature Adoption (Non-Admin Events)")
        ev_df = summary.get("events_df", pd.DataFrame())
        if ev_df is not None and not ev_df.empty:
            st.dataframe(ev_df, use_container_width=True, hide_index=True)
        else:
            st.caption("No beta usage events recorded yet.")

    with c2:
        st.markdown("##### 💬 Submitted Beta Feedback")
        fb_df = database.get_all_beta_feedback() if hasattr(database, "get_all_beta_feedback") else pd.DataFrame()
        if fb_df is not None and not fb_df.empty:
            st.dataframe(
                fb_df[["username", "rating", "category", "page_name", "message", "created_at"]],
                use_container_width=True,
                hide_index=True,
            )
        else:
            st.caption("No beta feedback submissions yet.")


def _render_sync_monitor() -> None:
    import database

    st.markdown("##### ⏱️ Live Market Price Sync Monitor (Cron & Manual)")
    runs_df = database.get_recent_price_sync_runs(limit=25) if hasattr(database, "get_recent_price_sync_runs") else pd.DataFrame()

    if runs_df.empty:
        st.info("No live price sync runs recorded yet. Click **🔄 Sync Live Prices** in Portfolio or enable the GitHub Actions cron workflow.")
    else:
        last_row = runs_df.iloc[0]
        last_status = str(last_row.get("status", "unknown")).upper()
        tot_upd = int(runs_df["updated_count"].sum())
        tot_alerts = int(runs_df["alerts_sent"].sum()) if "alerts_sent" in runs_df.columns else 0
        avg_ms = int(runs_df["duration_ms"].mean()) if "duration_ms" in runs_df.columns else 0

        ui.render_kpi_grid(
            [
                {"label": "Last Run Status", "value": last_status, "sub": str(last_row.get("run_type", "")), "color": "#34d399" if last_status == "SUCCESS" else "#fbbf24"},
                {"label": "Runs Logged", "value": str(len(runs_df)), "sub": f"Avg {avg_ms} ms / run", "color": "#38bdf8"},
                {"label": "Prices Updated", "value": str(tot_upd), "sub": "Across last 25 runs", "color": "#c084fc"},
                {"label": "Alert Emails Sent", "value": str(tot_alerts), "sub": "Stop-Loss / Target hits", "color": "#fbbf24"},
            ],
            cols=4,
        )
        st.dataframe(runs_df, use_container_width=True, hide_index=True)

    with st.expander("🛠️ GitHub Actions Cron Setup Checklist ($0/month)", expanded=False):
        st.markdown(
            """
            The scheduled workflow lives at `.github/workflows/sync_live_prices.yml` and runs:
            - **Stocks (NSE/BSE):** Every 30 mins, Mon–Fri `09:30–16:00 IST` (respects each user's chosen cadence)
            - **Mutual Funds (AMFI):** Twice nightly, Mon–Fri `21:30 & 23:30 IST`

            Add these **Repository Secrets** under **GitHub → Settings → Secrets and variables → Actions**:
            - `TURSO_DATABASE_URL` *(required)*
            - `TURSO_AUTH_TOKEN` *(required)*
            - `SMTP_SERVER`, `SMTP_PORT`, `SMTP_USER`, `SMTP_PASSWORD` *(optional — enables scheduled alert emails)*
            """
        )


