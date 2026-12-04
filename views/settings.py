"""
Settings Page — More Section.
Single-level pill sub-navigation splitting the old monolithic profile form into focused panels:
  1. Profile      (Name, DOB/auto-calculated Age with role-based lock, Location, Risk Tolerance)
  2. Integrations (Gemini API Key, Gmail IMAP Email & App Password, Statement PDF Password)
  3. Security     (Change Password, Password Recovery Email & Security Question)
  4. Family       (Active Household name, Join Code, Members directory)
  5. Data         (Turso/SQLite storage status + Retry button, Full Backup link, About FinCompass)
"""

import datetime
import pandas as pd
import streamlit as st

from database import (
    update_user_profile,
    update_user_password,
    set_user_recovery_info,
    get_db_type,
    check_turso_connection,
    enable_turso,
    init_db,
)
import data_layer
import ui


def render() -> None:
    current_user, user_family_id, is_super_admin = ui.get_active_user()
    ui.render_mobile_quick_bar("settings")

    ui.render_page_header(
        "⚙️",
        "Settings",
        subtitle="Manage your personal profile, API integrations, account security, family workspace, and cloud sync.",
        accent="#94a3b8",
        badge=f"@{current_user['username']}",
        help_key="settings",
    )

    sub_opts = ["👤 Profile", "🔌 Integrations", "🔒 Security", "🏠 Family", "💾 Data"]
    default_sub = ui.consume_target_sub("settings", sub_opts, sub_opts[0])
    active_sub = ui.segmented_pills("Settings Section", sub_opts, key="set_sub_nav", default=default_sub)
    st.markdown("<div style='height:8px;'></div>", unsafe_allow_html=True)

    if active_sub == "👤 Profile":
        _render_profile(current_user, is_super_admin)
    elif active_sub == "🔌 Integrations":
        _render_integrations(current_user)
    elif active_sub == "🔒 Security":
        _render_security(current_user)
    elif active_sub == "🏠 Family":
        _render_family(current_user, user_family_id)
    else:
        _render_data_and_about(current_user)


def _render_profile(current_user, is_super_admin: bool) -> None:
    today = datetime.date.today()
    dob_str = str(current_user.get("dob") or "").strip()
    is_dob_set = False
    if dob_str:
        try:
            parsed_dob = datetime.datetime.strptime(dob_str, "%Y-%m-%d").date()
            is_dob_set = True
        except Exception:
            parsed_dob = datetime.date(1990, 1, 1)
    else:
        cur_age = int(current_user.get("age", 35) or 35)
        parsed_dob = datetime.date(max(1900, today.year - cur_age), 1, 1)

    calc_age = max(0, today.year - parsed_dob.year - ((today.month, today.day) < (parsed_dob.month, parsed_dob.day)))
    is_admin_or_super = is_super_admin or current_user.get("role") in ("Admin", "Super Admin")
    can_edit_dob = is_admin_or_super or (not is_dob_set)

    with st.form("set_profile_form"):
        st.markdown("##### Basic Information")
        c1, c2 = st.columns(2)
        new_name = c1.text_input("Full Name", value=current_user.get("full_name", ""))
        new_dob = c2.date_input(
            "Date of Birth",
            value=parsed_dob,
            min_value=datetime.date(1900, 1, 1),
            max_value=today,
            disabled=not can_edit_dob,
            help="Editable by Admin/Super Admin." if is_admin_or_super else ("Locked once set." if is_dob_set else "Set your Date of Birth."),
        )
        c3, c4 = st.columns(2)
        c3.number_input("Age (Auto-Calculated)", min_value=0, max_value=120, value=calc_age, disabled=True)
        sex_opts = ["Not Specified", "Male", "Female", "Other"]
        cur_sex = current_user.get("sex", "Not Specified")
        new_sex = c4.selectbox("Sex", sex_opts, index=sex_opts.index(cur_sex) if cur_sex in sex_opts else 0)

        st.markdown("##### Location & Financial Profile")
        l1, l2, l3 = st.columns(3)
        new_city = l1.text_input("City", value=current_user.get("city", ""))
        new_state = l2.text_input("State", value=current_user.get("state", ""))
        new_country = l3.text_input("Country", value=current_user.get("country", "India"))
        new_addr = st.text_area("Address", value=current_user.get("address", ""), height=70)

        f1, f2, f3 = st.columns(3)
        inc_opts = ["Not Specified", "< ₹10L", "₹10L - ₹25L", "₹25L - ₹50L", "> ₹50L"]
        cur_inc = current_user.get("income_range", "Not Specified")
        new_inc = f1.selectbox("Annual Income Range", inc_opts, index=inc_opts.index(cur_inc) if cur_inc in inc_opts else 0)
        mar_opts = ["Not Specified", "Single", "Married", "Divorced", "Widowed"]
        cur_mar = current_user.get("marital_status", "Not Specified")
        new_mar = f2.selectbox("Marital Status", mar_opts, index=mar_opts.index(cur_mar) if cur_mar in mar_opts else 0)
        risk_opts = ["Conservative", "Moderate", "Aggressive"]
        cur_risk = current_user.get("risk_tolerance", "Moderate")
        new_risk = f3.selectbox("Risk Tolerance", risk_opts, index=risk_opts.index(cur_risk) if cur_risk in risk_opts else 1)
        new_occ = st.text_input("Occupation / Profession", value=current_user.get("occupation", ""))

        if st.form_submit_button("💾 Save Profile", type="primary", use_container_width=True):
            final_dob = new_dob.isoformat() if can_edit_dob else dob_str
            final_age = max(0, today.year - new_dob.year - ((today.month, today.day) < (new_dob.month, new_dob.day))) if can_edit_dob else calc_age
            payload = {
                "full_name": new_name, "age": final_age, "sex": new_sex, "dob": final_dob,
                "address": new_addr, "city": new_city, "state": new_state, "country": new_country,
                "income_range": new_inc, "occupation": new_occ, "marital_status": new_mar, "risk_tolerance": new_risk,
            }
            if update_user_profile(current_user["username"], payload):
                for k, v in payload.items():
                    st.session_state["user"][k] = v
                data_layer.invalidate_data_cache()
                st.toast("✅ Profile saved!")
                st.rerun()
            else:
                st.error("Failed to save profile.")

    st.markdown("<div style='height:8px;'></div>", unsafe_allow_html=True)
    with st.container(border=True):
        st.markdown("##### 🧭 Onboarding & Navigation Help")
        st.caption("Replay the interactive walkthrough, restore the Home Getting Started checklist, or explore with sample data.")
        oh1, oh2, oh3 = st.columns(3)
        with oh1:
            if st.button("🎬 Replay Welcome Tour", use_container_width=True, key="set_replay_tour"):
                st.session_state["_tour_step"] = 1
                st.session_state["_tour_keep_open"] = True
                st.rerun()
        with oh2:
            if st.button("🚀 Show Getting Started Checklist", use_container_width=True, key="set_restore_checklist"):
                import onboarding
                onboarding._mark_onboarding_state(current_user, checklist_dismissed=False)
                st.toast("✅ Getting Started checklist restored on Home!")
                ui.navigate_to("home")
        with oh3:
            in_sb = data_layer.is_sandbox_mode()
            if st.button(
                "🚪 Exit Sample Data" if in_sb else "🎮 Try Sample Data",
                use_container_width=True,
                key="set_toggle_sandbox",
            ):
                st.session_state["is_sandbox_mode"] = not in_sb
                data_layer.invalidate_data_cache()
                st.rerun()


def _render_integrations(current_user) -> None:
    st.markdown("#### 🔌 AI & Statement Integrations")
    st.caption("Configure your Gemini API key (optional during Beta), Gmail IMAP credentials, and PDF unlock details.")
    q_stat = data_layer.get_ai_quota_status(current_user)
    if q_stat["has_own_key"]:
        st.success("🔑 **Personal Gemini API Key Active** — Unlimited AI parsing & advisory enabled.")
    elif q_stat["using_platform_key"]:
        st.info(
            f"✨ **Free Beta Platform AI Active** — **{q_stat['used_today']} / {q_stat['daily_limit']}** AI actions used today "
            f"(**{q_stat['remaining']}** remaining). Adding your own Gemini key below is optional."
        )
    else:
        st.warning("No Gemini API key detected yet. Add your own free Google AI Studio key below to enable AI parsing.")
    with st.form("set_integrations_form"):
        api_key = st.text_input("Gemini API Key", value=current_user.get("gemini_api_key") or "", type="password", help="Used for AI statement parsing, portfolio optimization, and advisory.")
        imap_email = st.text_input("Gmail Address (IMAP Sync)", value=current_user.get("imap_email") or "", placeholder="your.email@gmail.com")
        imap_pwd = st.text_input("Google App Password (16 chars)", value=current_user.get("imap_app_password") or "", type="password", help="Create at myaccount.google.com/apppasswords.")
        st.markdown("##### 🔐 Auto PDF Unlock Profile *(100% local — never sent to AI)*")
        st.caption("Used locally with your Profile Name & DOB to unlock emailed bank, CAS & broker PDFs automatically.")
        a1, a2 = st.columns(2)
        with a1:
            pan_num = st.text_input(
                "PAN Number (optional, masked)",
                value=current_user.get("pan_number") or "",
                type="password",
                help="Unlocks NSDL, CDSL, Zerodha, Groww, BSE/NSE & CAMS PDFs locally.",
            )
        with a2:
            mob_l4 = st.text_input(
                "Mobile Last 4 Digits (optional)",
                value=current_user.get("mobile_last4") or "",
                type="password",
                max_chars=4,
                help="Unlocks bank/card PDFs that combine Name + Mobile Last 4.",
            )
        p1, p2 = st.columns(2)
        with p1:
            pdf_pwd = st.text_input("Fallback Bank/Card PDF Password", value=current_user.get("pdf_password") or "", type="password")
        with p2:
            cas_pdf_pwd = st.text_input(
                "Fallback CAS / Depository PDF Password",
                value=current_user.get("cas_pdf_password") or "",
                type="password",
                help="Optional fallback if a CAMS/NSDL PDF uses a custom password.",
            )
        if st.form_submit_button("💾 Save Integrations", type="primary", use_container_width=True):
            payload = {
                "gemini_api_key": api_key.strip(),
                "imap_email": imap_email.strip(),
                "imap_app_password": imap_pwd.strip().replace(" ", ""),
                "pdf_password": pdf_pwd.strip(),
                "cas_pdf_password": cas_pdf_pwd.strip(),
                "pan_number": pan_num.strip().upper(),
                "mobile_last4": "".join(ch for ch in mob_l4 if ch.isdigit())[-4:],
            }
            if update_user_profile(current_user["username"], payload):
                for k, v in payload.items():
                    st.session_state["user"][k] = v
                data_layer.invalidate_data_cache()
                st.toast("✅ Integration settings saved!")
                st.rerun()

    import database
    import email_sync_ui
    email_sync_ui._ensure_fresh_sync_modules()
    if email_sync_ui.is_imap_configured(current_user):
        sync_info = database.get_last_email_sync_info(current_user["username"]) if hasattr(database, "get_last_email_sync_info") else None
        pat_cnt = database.get_pdf_pattern_count(current_user["username"]) if hasattr(database, "get_pdf_pattern_count") else 0
        with st.container(border=True):
            st.markdown("##### 📩 Smart Email Sync Status")
            if sync_info:
                st.caption(
                    f"Last synced: **{sync_info['last_synced']}** · **{sync_info['total_emails']}** email(s) logged"
                    + (f" · **{pat_cnt}** learned PDF formula(s)" if pat_cnt > 0 else "")
                )
                b_l, b_r = st.columns(2)
                with b_l:
                    if st.button("🔄 Clear Email Sync History", key="set_clear_esync_log", use_container_width=True, help="Allows re-scanning previously processed emails."):
                        cleared = database.clear_email_sync_log(current_user["username"])
                        st.toast(f"Cleared {cleared} synced email record(s).")
                        st.rerun()
                with b_r:
                    if pat_cnt > 0 and st.button("🧹 Reset Learned PDF Formulas", key="set_clear_pdf_pat", use_container_width=True):
                        database.clear_pdf_password_patterns(current_user["username"])
                        st.toast("Cleared learned PDF password formulas.")
                        st.rerun()
            else:
                st.caption("Gmail IMAP is active! Open **Transactions → Import** or **Portfolio → Add / Import** to scan your inbox.")

    # Automated Live Price Sync & Alert Email Frequency (User-Controlled)
    st.markdown("<div style='height:8px;'></div>", unsafe_allow_html=True)
    with st.container(border=True):
        import live_market_tracker as lmt
        import email_utils

        st.markdown("##### ⏱️ Automated Live Price Sync & Alert Emails")
        st.caption(
            "Choose how often FinCompass automatically refreshes your **Stocks (NSE/BSE)** and **Mutual Fund NAVs (AMFI)** "
            "in the background, and how often Stop-Loss / Target Hit alerts should be emailed."
        )
        prefs = (
            database.get_user_price_sync_prefs(current_user["username"])
            if hasattr(database, "get_user_price_sync_prefs")
            else {"stock_sync_freq": "hourly", "mf_sync_freq": "nightly", "alert_email_freq": "off"}
        )

        stock_keys = list(lmt.STOCK_SYNC_FREQ_OPTIONS.keys())
        mf_keys = list(lmt.MF_SYNC_FREQ_OPTIONS.keys())
        alert_keys = list(lmt.ALERT_EMAIL_FREQ_OPTIONS.keys())

        cur_sf = prefs.get("stock_sync_freq", "hourly")
        cur_mf = prefs.get("mf_sync_freq", "nightly")
        cur_af = prefs.get("alert_email_freq", "off")

        with st.form("set_price_sync_prefs_form"):
            sp1, sp2 = st.columns(2)
            with sp1:
                sel_sf = st.selectbox(
                    "📊 Stocks Auto-Sync Frequency",
                    options=stock_keys,
                    index=stock_keys.index(cur_sf) if cur_sf in stock_keys else 1,
                    format_func=lambda k: lmt.STOCK_SYNC_FREQ_OPTIONS[k],
                    key="set_stock_sync_freq",
                )
            with sp2:
                sel_mf = st.selectbox(
                    "📈 Mutual Funds Auto-Sync Frequency",
                    options=mf_keys,
                    index=mf_keys.index(cur_mf) if cur_mf in mf_keys else 0,
                    format_func=lambda k: lmt.MF_SYNC_FREQ_OPTIONS[k],
                    key="set_mf_sync_freq",
                )

            sel_af = st.selectbox(
                "🔔 Stop-Loss / Target Alert Email Frequency",
                options=alert_keys,
                index=alert_keys.index(cur_af) if cur_af in alert_keys else 0,
                format_func=lambda k: lmt.ALERT_EMAIL_FREQ_OPTIONS[k],
                key="set_alert_email_freq",
                help="In-app Portfolio alert banners are always active whenever a holding crosses your Stop-Loss or Target %.",
            )

            if sel_af != "off" and not (current_user.get("email") or "").strip():
                st.warning("Add your Recovery Email in **Settings → Security** or **Profile** so alert emails have a destination.")
            elif sel_af != "off" and not email_utils.is_smtp_configured():
                st.caption("ℹ️ Note: In-app alerts work immediately; alert emails require SMTP secrets configured on the server / GitHub Actions.")

            if st.form_submit_button("💾 Save Sync & Alert Schedule", type="primary", use_container_width=True):
                if hasattr(database, "update_user_price_sync_prefs") and database.update_user_price_sync_prefs(
                    current_user["username"], sel_sf, sel_mf, sel_af
                ):
                    st.toast("✅ Live price sync & alert schedule saved!")
                    st.rerun()
                else:
                    st.error("Failed to save sync schedule.")

        last_s = prefs.get("last_stock_sync_at") or "Not yet synced"
        last_m = prefs.get("last_mf_sync_at") or "Not yet synced"
        st.caption(f"Last Stock Sync: **{last_s}** · Last MF NAV Sync: **{last_m}**")


def _render_security(current_user) -> None:
    c1, c2 = st.columns(2)
    with c1:
        st.markdown("##### 🔑 Change Password")
        with st.form("set_pwd_form"):
            p1 = st.text_input("New Password", type="password", help="Minimum 4 characters")
            p2 = st.text_input("Confirm New Password", type="password")
            if st.form_submit_button("💾 Update Password", type="primary", use_container_width=True):
                if p1 != p2:
                    st.error("Passwords do not match.")
                else:
                    ok, msg = update_user_password(current_user["username"], p1)
                    if ok:
                        st.toast("✅ Password updated!")
                    else:
                        st.error(msg)
    with c2:
        st.markdown("##### 🛡️ Recovery Email & Security Question")
        sq_opts = ["What was the name of your first pet?", "In what city were you born?", "What is your mother's maiden name?", "What high school did you attend?"]
        cur_sq = current_user.get("security_question", "")
        with st.form("set_rec_form"):
            r_email = st.text_input("Recovery Email", value=current_user.get("email") or "")
            r_sq = st.selectbox("Security Question", sq_opts, index=sq_opts.index(cur_sq) if cur_sq in sq_opts else 0)
            r_sa = st.text_input("New Security Answer (leave blank to keep existing)", type="password")
            if st.form_submit_button("💾 Save Recovery Settings", type="primary", use_container_width=True):
                if set_user_recovery_info(current_user["username"], r_email, r_sq, r_sa):
                    st.session_state["user"]["email"] = r_email
                    st.session_state["user"]["security_question"] = r_sq
                    st.toast("✅ Recovery info updated!")
                    st.rerun()

    st.markdown("<div style='height:8px;'></div>", unsafe_allow_html=True)
    import biometric_auth
    import database as _db
    with st.container(border=True):
        st.markdown("##### 🔐 Biometric / Passkey Login *(Face ID · Touch ID · Fingerprint)*")
        linked_sub = str(current_user.get("oidc_sub") or "").strip()
        linked_prov = str(current_user.get("oidc_provider") or "OIDC").upper()
        providers = biometric_auth.get_configured_oidc_providers()
        if linked_sub:
            st.success(f"✅ Biometric / Passkey Login is linked via **{linked_prov}**.")
            if st.button("🔓 Unlink Biometric Login", key="set_unlink_bio"):
                if _db.unlink_user_oidc(current_user["username"]):
                    st.session_state["user"]["oidc_sub"] = ""
                    st.session_state["user"]["oidc_provider"] = ""
                    st.toast("Biometric login unlinked. You can still sign in with username & password.")
                    st.rerun()
        elif providers:
            rec_em = str(current_user.get("email") or "").strip()
            st.caption(
                f"Tap below to verify with Face ID / Touch ID / Windows Hello. "
                f"Make sure your Recovery Email (`{rec_em or 'not set'}`) matches your Passkey account email for instant auto-linking."
            )
            for idx, prov in enumerate(providers):
                if st.button(prov["label"], key=f"set_link_bio_{idx}", type="primary", use_container_width=True):
                    biometric_auth.trigger_biometric_login(prov["key"])
        else:
            st.caption(
                "Biometric / Passkey login is ready in code and activates automatically once `[auth]` "
                "(Auth0 Passkeys or Google OIDC) is added to Streamlit Cloud Secrets."
            )


def _render_family(current_user, user_family_id) -> None:
    fam_name = current_user.get("family_name", "Primary Household")
    fam_code = current_user.get("family_code", "PRIMARY-1001")
    st.markdown(
        f"""
        <div class="fc-card" style="border-left: 4px solid #38bdf8;">
            <div style="font-size:1.05rem; font-weight:700; color:#f8fafc;">🏠 {fam_name}</div>
            <div style="margin-top:6px; color:#94a3b8; font-size:0.88rem;">
                Family Join Code: <code style="color:#fbbf24; font-size:1rem; padding:3px 8px;">{fam_code}</code>
            </div>
            <div style="margin-top:4px; color:#64748b; font-size:0.78rem;">Share this join code with household members so they can join your shared workspace.</div>
        </div>
        """,
        unsafe_allow_html=True,
    )
    users = data_layer.cached_get_all_users(family_id=user_family_id)
    if users:
        st.markdown("##### 👥 Household Members")
        st.dataframe(pd.DataFrame(users)[["username", "full_name", "role"]], use_container_width=True, hide_index=True)


def _render_data_and_about(current_user) -> None:
    st.markdown("#### 🌐 Cloud Database & Storage Status")
    db_type = get_db_type()
    if "Turso" in db_type and "fallback" not in db_type.lower():
        st.success(f"✅ Connected to **{db_type}** — your records sync to the cloud automatically.")
    else:
        st.warning(f"💻 Currently running on **{db_type}**.")

    c1, c2 = st.columns(2)
    with c1:
        if st.button("🔄 Test / Reconnect Turso Cloud", type="primary", use_container_width=True, key="set_retry_turso"):
            enable_turso()
            ok, err = check_turso_connection(force_probe=True)
            st.session_state["_turso_ok"] = ok
            st.session_state["_turso_err"] = err
            if ok:
                init_db(force=True)
                data_layer.invalidate_data_cache()
                st.toast("✅ Reconnected to Turso Cloud!")
            else:
                st.error(f"Turso unreachable: {err}")
            st.rerun()
    with c2:
        if st.button("📦 Go to Reports & Data Exports", use_container_width=True, key="set_go_exports"):
            ui.navigate_to("reports", sub_tab="📦 Exports")

    st.markdown("---")
    with st.expander("⚠️ Delete My Account & All Personal Data"):
        uname = str(current_user.get("username") or "").strip().lower()
        if uname == "admin":
            st.info("The built-in Super Admin account cannot be self-deleted.")
        else:
            st.warning(
                "This permanently deletes your login account and **all personal records** "
                "(expenses, investments, income sources, tax deductions, retirement plans, email sync logs, and saved PDF patterns). "
                "Export your CSV backups from **Reports → Exports** first if needed."
            )
            confirm_in = st.text_input(
                f"Type your username (`{uname}`) to confirm permanent deletion:",
                key="set_del_acct_confirm",
            ).strip().lower()
            if st.button(
                "🗑️ Permanently Delete My Account & Data",
                use_container_width=True,
                key="set_del_acct_btn",
                disabled=(confirm_in != uname),
            ):
                import database
                ok, msg, _ = database.delete_user_account_and_data(uname)
                if ok:
                    data_layer.invalidate_data_cache()
                    st.session_state.clear()
                    st.success(msg)
                    st.rerun()
                else:
                    st.error(msg)

    st.markdown("---")
    st.markdown("#### ℹ️ About FinCompass")
    st.caption(
        "FinCompass: Smart Financial Hub (Private Beta) — Mobile-first Household Expense Tracker, "
        "Portfolio Analyzer, Retirement & India Tax Planner. Sensitive credentials are encrypted at rest; "
        "outputs are for personal tracking and educational purposes, not SEBI-registered investment advice."
    )

