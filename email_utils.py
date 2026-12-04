import smtplib
import base64
import os
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart
import streamlit as st


def _get_hero_b64() -> str:
    """Return base64-encoded hero image for email header, or empty string if not found."""
    hero_path = os.path.join(os.path.dirname(__file__), "assets", "brand_hero.jpg")
    if os.path.exists(hero_path):
        with open(hero_path, "rb") as f:
            return base64.b64encode(f.read()).decode("utf-8")
    return ""


def _get_smtp_config():
    """Read SMTP configuration from st.secrets['smtp'] or environment variables (for headless cron jobs)."""
    try:
        if "smtp" in st.secrets:
            smtp_conf = st.secrets["smtp"]
            user = smtp_conf.get("username")
            pwd = smtp_conf.get("password")
            if user and pwd:
                return {
                    "server": smtp_conf.get("server", "smtp.gmail.com"),
                    "port": int(smtp_conf.get("port", 465)),
                    "username": user,
                    "password": pwd,
                }
    except Exception:
        pass

    env_user = os.environ.get("SMTP_USER") or os.environ.get("SMTP_USERNAME") or ""
    env_pwd = os.environ.get("SMTP_PASSWORD") or ""
    if env_user and env_pwd:
        return {
            "server": os.environ.get("SMTP_SERVER", "smtp.gmail.com"),
            "port": int(os.environ.get("SMTP_PORT", "465")),
            "username": env_user,
            "password": env_pwd,
        }
    return None


def is_smtp_configured() -> bool:
    """Return True if SMTP credentials are available via secrets or environment."""
    return _get_smtp_config() is not None


def _send_mime_message(msg: MIMEMultipart, smtp_cfg: dict) -> bool:
    smtp_server = smtp_cfg["server"]
    smtp_port = int(smtp_cfg["port"])
    sender_email = smtp_cfg["username"]
    sender_password = smtp_cfg["password"]
    if smtp_port == 465:
        with smtplib.SMTP_SSL(smtp_server, smtp_port, timeout=15) as server:
            server.login(sender_email, sender_password)
            server.send_message(msg)
    else:
        with smtplib.SMTP(smtp_server, smtp_port, timeout=15) as server:
            server.starttls()
            server.login(sender_email, sender_password)
            server.send_message(msg)
    return True


def send_price_alert_email(
    to_email: str,
    full_name: str,
    alerts: list,
    digest_label: str = "Portfolio Price Alert",
) -> bool:
    """
    Send a branded HTML + plain-text stop-loss / target-profit alert email.
    Works both inside Streamlit and in headless GitHub Actions cron runs.
    """
    if not to_email or not alerts:
        return False
    smtp_cfg = _get_smtp_config()
    if not smtp_cfg:
        return False

    try:
        sender_email = smtp_cfg["username"]
        msg = MIMEMultipart("alternative")
        msg["From"] = f"FinCompass <{sender_email}>"
        msg["To"] = to_email
        msg["Subject"] = f"🧭 FinCompass — {digest_label} ({len(alerts)} holding{'s' if len(alerts) != 1 else ''})"

        plain_lines = [
            f"Hi {full_name or 'there'},",
            "",
            f"Your scheduled FinCompass live price sync detected {len(alerts)} portfolio alert(s):",
            "",
        ]
        html_rows = []
        for a in alerts:
            kind = a.get("alert_type", "alert")
            is_sl = kind == "stop_loss"
            badge = "🔴 STOP LOSS HIT" if is_sl else "🎯 TARGET PROFIT HIT"
            color = "#f87171" if is_sl else "#34d399"
            name = a.get("holding_name", "Holding")
            ret = float(a.get("returns_pct", 0.0))
            thresh = float(a.get("threshold_pct", 0.0))
            val = float(a.get("current_value", 0.0))
            plain_lines.append(
                f"  - [{badge}] {name}: Return {ret:+.1f}% (Limit {thresh:+.1f}%) | Current Value: Rs. {val:,.0f}"
            )
            html_rows.append(
                f"<tr>"
                f"<td style='padding:10px 12px;border-bottom:1px solid #334155;color:#f8fafc;font-weight:600;'>{name}</td>"
                f"<td style='padding:10px 12px;border-bottom:1px solid #334155;color:{color};font-weight:700;'>{badge}</td>"
                f"<td style='padding:10px 12px;border-bottom:1px solid #334155;color:{color};text-align:right;'>{ret:+.1f}%<br><span style='color:#94a3b8;font-size:11px;'>limit {thresh:+.1f}%</span></td>"
                f"<td style='padding:10px 12px;border-bottom:1px solid #334155;color:#e2e8f0;text-align:right;'>&#8377; {val:,.0f}</td>"
                f"</tr>"
            )

        plain_lines.extend([
            "",
            "You can adjust your sync and email alert frequency anytime under Settings -> Integrations in FinCompass.",
            "— FinCompass",
        ])
        plain_body = "\n".join(plain_lines)

        html_body = f"""<!DOCTYPE html>
<html><body style="margin:0;padding:0;background:#0f172a;font-family:'Segoe UI',Arial,sans-serif;">
  <table width="100%" cellpadding="0" cellspacing="0" style="background:#0f172a;padding:24px 12px;">
    <tr><td align="center">
      <table width="600" cellpadding="0" cellspacing="0" style="background:#1e293b;border-radius:14px;border:1px solid #334155;overflow:hidden;">
        <tr><td style="padding:20px 28px;background:linear-gradient(135deg,#0f172a,#1e3a5f);">
          <div style="font-size:1.35rem;font-weight:900;color:#38bdf8;">🧭 FinCompass · {digest_label}</div>
          <div style="color:#94a3b8;font-size:0.85rem;margin-top:4px;">Automated Market Alert for {full_name or 'your portfolio'}</div>
        </td></tr>
        <tr><td style="padding:20px 24px;">
          <table width="100%" cellpadding="0" cellspacing="0" style="border-collapse:collapse;font-size:13px;">
            <thead>
              <tr style="background:#0f172a;color:#94a3b8;text-align:left;">
                <th style="padding:8px 12px;">Holding</th>
                <th style="padding:8px 12px;">Alert</th>
                <th style="padding:8px 12px;text-align:right;">Return</th>
                <th style="padding:8px 12px;text-align:right;">Current Value</th>
              </tr>
            </thead>
            <tbody>{''.join(html_rows)}</tbody>
          </table>
          <p style="color:#94a3b8;font-size:12px;margin-top:18px;">
            Manage your live price sync cadence and alert email frequency anytime under <strong>Settings &rarr; Integrations</strong>.
          </p>
        </td></tr>
      </table>
    </td></tr>
  </table>
</body></html>"""

        msg.attach(MIMEText(plain_body, "plain"))
        msg.attach(MIMEText(html_body, "html"))
        return _send_mime_message(msg, smtp_cfg)
    except Exception as e:
        print(f"Failed to send price alert email: {e}")
        return False


def send_otp_email(to_email: str, otp_code: str) -> bool:
    """
    Sends a branded HTML OTP email using standard smtplib.
    Requires st.secrets["smtp"] configuration.
    """
    try:
        if "smtp" not in st.secrets:
            print("Error: SMTP secrets not configured in .streamlit/secrets.toml")
            return False

        smtp_conf = st.secrets["smtp"]
        smtp_server = smtp_conf.get("server", "smtp.gmail.com")
        smtp_port = smtp_conf.get("port", 465)
        sender_email = smtp_conf.get("username")
        sender_password = smtp_conf.get("password")

        if not sender_email or not sender_password:
            print("Error: SMTP credentials missing")
            return False

        msg = MIMEMultipart("alternative")
        msg["From"] = f"FinCompass <{sender_email}>"
        msg["To"] = to_email
        msg["Subject"] = "🧭 FinCompass — Your Password Recovery OTP"

        # ── Plain text fallback ─────────────────────────────────────────────
        plain_body = f"""Hello,

You have requested to reset your FinCompass password.
Your One-Time Password (OTP) is: {otp_code}

This code will expire in 10 minutes.
If you did not request a password reset, please ignore this email.

Regards,
The FinCompass Team
"""

        # ── Rich HTML version ───────────────────────────────────────────────
        hero_b64 = _get_hero_b64()
        hero_html = (
            f'<img src="data:image/jpeg;base64,{hero_b64}" '
            f'style="width:100%;max-height:220px;object-fit:cover;border-radius:12px 12px 0 0;" alt="FinCompass" />'
            if hero_b64 else
            '<div style="background:linear-gradient(135deg,#0f172a,#1e293b);height:80px;'
            'border-radius:12px 12px 0 0;display:flex;align-items:center;justify-content:center;'
            'font-size:1.8rem;font-weight:900;color:#38bdf8;">🧭 FinCompass</div>'
        )

        html_body = f"""<!DOCTYPE html>
<html>
<head><meta charset="UTF-8"><meta name="viewport" content="width=device-width,initial-scale=1.0"></head>
<body style="margin:0;padding:0;background:#0f172a;font-family:'Segoe UI',Arial,sans-serif;">
  <table width="100%" cellpadding="0" cellspacing="0" style="background:#0f172a;padding:32px 16px;">
    <tr><td align="center">
      <table width="560" cellpadding="0" cellspacing="0"
             style="background:#1e293b;border-radius:16px;overflow:hidden;
                    border:1px solid #334155;box-shadow:0 20px 60px rgba(0,0,0,0.5);">
        <tr><td>{hero_html}</td></tr>
        <tr>
          <td style="padding:20px 32px 8px;text-align:center;">
            <div style="font-size:1.8rem;font-weight:900;color:#38bdf8;">🧭 FinCompass</div>
            <div style="color:#64748b;font-size:0.85rem;margin-top:2px;">Smart Financial Hub</div>
          </td>
        </tr>
        <tr><td style="padding:0 32px;"><hr style="border:none;border-top:1px solid #334155;margin:12px 0;"></td></tr>
        <tr>
          <td style="padding:16px 32px 24px;">
            <p style="color:#94a3b8;font-size:0.95rem;margin:0 0 20px;">
              Hi there! You requested a password reset for your FinCompass account.
              Use the OTP below to proceed. It expires in <strong style="color:#fbbf24;">10 minutes</strong>.
            </p>
            <div style="background:linear-gradient(135deg,#0f172a,#1e3a5f);
                        border:2px solid #38bdf8;border-radius:12px;
                        padding:24px;text-align:center;margin-bottom:24px;">
              <div style="color:#94a3b8;font-size:0.8rem;text-transform:uppercase;
                          letter-spacing:2px;margin-bottom:8px;">Your One-Time Password</div>
              <div style="font-size:2.8rem;font-weight:900;letter-spacing:10px;
                          color:#38bdf8;font-family:monospace;">{otp_code}</div>
            </div>
            <p style="color:#64748b;font-size:0.82rem;margin:0;">
              If you did not request this, you can safely ignore this email.
              Your password will not change unless you use the OTP above.
            </p>
          </td>
        </tr>
        <tr>
          <td style="background:#0f172a;padding:16px 32px;text-align:center;
                     border-top:1px solid #1e293b;border-radius:0 0 16px 16px;">
            <div style="color:#475569;font-size:0.75rem;">
              &copy; 2026 FinCompass &nbsp;&middot;&nbsp; Smart Financial Hub &nbsp;&middot;&nbsp;
              <span style="color:#38bdf8;">AI-Powered &nbsp;&middot;&nbsp; 360&deg; Wealth View</span>
            </div>
          </td>
        </tr>
      </table>
    </td></tr>
  </table>
</body>
</html>"""

        msg.attach(MIMEText(plain_body, "plain"))
        msg.attach(MIMEText(html_body, "html"))

        if smtp_port == 465:
            with smtplib.SMTP_SSL(smtp_server, smtp_port) as server:
                server.login(sender_email, sender_password)
                server.send_message(msg)
        else:
            with smtplib.SMTP(smtp_server, smtp_port) as server:
                server.starttls()
                server.login(sender_email, sender_password)
                server.send_message(msg)

        return True

    except Exception as e:
        print(f"Failed to send email OTP: {e}")
        return False
