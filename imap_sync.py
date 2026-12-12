"""
Smart Header-First IMAP Email Scanner for FinCompass.

Discovers and extracts both:
  1. Investment emails & attachments (CAMS/KFintech CAS, NSDL/CDSL demat,
     Zerodha/Coin, Groww, Upstox, ICICI Direct, HDFC Sec, Angel One, Kuvera,
     INDmoney, AMC SIP allotments, contract notes, dividends, FD/NPS/EPF advices)
  2. Expense & Income emails & attachments (GPay, Amazon Pay, UPI alerts,
     bank debit/credit alerts, credit card statements)

Uses a 2-phase header-first fetch to avoid downloading non-financial emails
and skips already-reconciled Message-IDs logged in `email_sync_log`.
"""

import datetime
import email
from email.header import decode_header
from html.parser import HTMLParser
import imaplib
import re
from typing import Any, Dict, List, Optional, Set
import pandas as pd

from statement_parser import (
    parse_expense_statement_with_gemini,
    parse_investment_with_gemini,
)


# ---------------------------------------------------------------------------
# HTML -> CLEAN PLAIN TEXT (STDLIB ONLY)
# ---------------------------------------------------------------------------
class _HTMLTextExtractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self._chunks: List[str] = []
        self._skip_depth = 0

    def handle_starttag(self, tag: str, attrs) -> None:
        t = tag.lower()
        if t in ("script", "style", "head", "noscript"):
            self._skip_depth += 1
        elif t in ("br", "p", "div", "tr", "li", "h1", "h2", "h3", "h4"):
            self._chunks.append("\n")
        elif t in ("td", "th"):
            self._chunks.append(" | ")

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t in ("script", "style", "head", "noscript") and self._skip_depth > 0:
            self._skip_depth -= 1

    def handle_data(self, data: str) -> None:
        if self._skip_depth == 0 and data:
            self._chunks.append(data)

    def get_text(self) -> str:
        raw = "".join(self._chunks)
        raw = re.sub(r"[ \t]+", " ", raw)
        raw = re.sub(r"\n{3,}", "\n\n", raw)
        return raw.strip()


def extract_text_from_html(html_str: str) -> str:
    """Convert an HTML-only email body into clean readable text."""
    if not html_str:
        return ""
    parser = _HTMLTextExtractor()
    try:
        parser.feed(html_str)
        parser.close()
        return parser.get_text()
    except Exception:
        return re.sub(r"<[^>]+>", " ", html_str).strip()


def _decode_mime_header(raw_val: Optional[str]) -> str:
    if not raw_val:
        return ""
    parts = decode_header(raw_val)
    decoded = []
    for chunk, enc in parts:
        if isinstance(chunk, bytes):
            try:
                decoded.append(chunk.decode(enc or "utf-8", errors="ignore"))
            except Exception:
                decoded.append(chunk.decode("utf-8", errors="ignore"))
        else:
            decoded.append(str(chunk))
    return "".join(decoded).strip()


# ---------------------------------------------------------------------------
# FINANCIAL EMAIL CLASSIFIER (PURE & UNIT-TESTABLE)
# ---------------------------------------------------------------------------
INVESTMENT_SENDER_KEYWORDS = (
    # Exchanges & Clearing Corporations
    "bseindia", "bsestar", "bsealert", "iccl", "nseindia", "nse.co.in",
    "nsealert", "nsccl", "nseclearing", "mfss", "mcxindia", "msei",
    # Depositories & Mutual Fund / Stock RTAs
    "camsonline", "cams", "kfintech", "karvy", "nsdl", "cdsl", "mfcentral",
    "linkintime", "mufg", "bigshareonline", "alankit", "integratedindia",
    "cameoindia", "purvashare", "beetal", "datamatics", "mcsregistrars",
    # Brokers, Wealth Management Agencies, Private Banking & PMS/AIF Platforms
    "zerodha", "coin@", "groww", "upstox", "icicidirect", "icicisecurities",
    "icicipru", "iciciwealth", "icicibank", "hdfcsec", "hdfcwealth",
    "angelone", "angelbroking", "kotaksecurities", "kotakwealth", "kotakcherry",
    "kuvera", "indmoney", "paytmmoney", "smallcase", "motilaloswal",
    "anandrathi", "rathi.com", "arwealth", "anandrathiwealth",
    "sharekhan", "5paisa", "dhan.co", "fyers", "aliceblue", "geojit",
    "axisdirect", "axissecurities", "axiswealth", "sbisecurities", "sbiwealth",
    "iiflsecurities", "iiflwealth", "360.one", "nuvama", "edelweiss",
    "jmfinancial", "centrum", "askgroup", "askwealth", "avendus", "waterfield",
    "lgtwealth", "juliusbaer", "prabhudas", "plindia", "nirmalbang",
    "religare", "ventura", "choiceindia", "smcindia", "mastertrust", "emkay",
    "njwealth", "njindiaonline", "prudentcorporate", "fundsindia",
    "scripbox", "etmoney", "dezerv", "fisdom", "wealthy.in", "assetplus",
    "fintso", "mprofit", "valuefy", "vestedfinance", "interactivebrokers",
    "bajajbroking", "bajajfinserv", "bajajallianz", "sc.com", "hsbc.co.in",
    "pms", "wealth", "securities", "broking", "capital", "advisors", "advisory",
    # Indian Mutual Fund Houses (AMCs)
    "sbimf", "hdfcfund", "icicipruamc", "nipponindiaim", "ppfas", "axismf",
    "utimf", "miraeasset", "dspim", "kotakmf", "tatamutualfund",
    "adityabirlacapital", "abslamc", "birlasunlife", "quantmutual", "quantmf",
    "motilaloswalmf", "canararobeco", "franklintempleton", "ftindia",
    "invescomutualfund", "invesco", "edelweissmf", "bandhanmutual", "idfcmf",
    "pgimindiamf", "sundarammutual", "hsbcmf", "barodabnpparibasmf",
    "licmf", "unionmf", "mahindramanulife", "whiteoakamc", "whiteoak",
    "360.one", "iiflmf", "navimf", "zerodhafundhouse", "jmfinancialmf",
    "bajajamc", "samcomf", "njmutualfund", "oldbridgemf", "heliosmf",
    "quantumamc", "itimf", "trustmf", "growwmf", "shriramamc",
    "amc", "mutualfund",
    # Bonds, G-Secs, Gold, Retirement & Investment-Linked Insurance
    "rbiretaildirect", "rbi.org.in", "wintwealth", "goldenpi", "indiabonds",
    "jiraaf", "gripinvest", "altifi", "stablemoney", "mmtcpamp", "safegold",
    "epfindia", "npscra", "protean", "kfintechnps", "camsnps", "nsiindia",
    "licindia", "hdfclife", "iciciprulife", "sbilife", "maxlife", "tataaia",
    "carta.com", "qapita", "trica",
)

INVESTMENT_SUBJECT_KEYWORDS = (
    # CAS / Demat / Exchange Statements & Trade Alerts
    "consolidated account statement", "cas statement", "e-cas", "ecas",
    "demat", "holding statement", "portfolio statement", "portfolio valuation",
    "contract note", "trade confirmation", "trade alert", "trades executed",
    "daily trade", "securities balance", "funds & securities",
    "funds and securities", "margin statement", "retention statement",
    "quarterly settlement", "running account settlement",
    "bse star mf", "nse mfss", "exchange trade", "order confirmation",
    # Mutual Fund / AMC Lifecycle
    "statement of account", "account statement - folio", "mutual fund",
    "folio", "sip allotment", "sip execution", "sip confirmation",
    "sip instalment", "sip installment", "units allotted", "allotment advice",
    "redemption confirmation", "switch confirmation", "stp confirmation",
    "swp confirmation", "nfo allotment", "purchase confirmation",
    "nav update", "fund value", "unit statement",
    # Dividends, Corporate Actions, Bonds, Deposits, Retirement & Wealth Agency Reports
    "dividend", "ipo allotment", "bonus shares", "stock split",
    "rights issue", "corporate action", "demat credit", "demat debit",
    "sovereign gold bond", "sgb", "rbi retail direct", "g-sec", "t-bill",
    "bond allotment", "coupon payment", "maturity proceeds",
    "fixed deposit advice", "fd advice", "fd renewal", "fd maturity",
    "interest certificate", "nps statement", "epf passbook", "ppf statement",
    "equity statement", "capital gain", "annual holding", "monthly holding",
    "ulip", "esop", "rsu vesting",
    # Private Wealth / Agency Portfolio Reports (Anand Rathi, ICICI Wealth, Nuvama, 360 ONE, PMS/AIF/MLD)
    "wealth report", "portfolio report", "portfolio review", "portfolio summary",
    "investment summary", "investment report", "investment statement",
    "valuation report", "valuation summary", "holding report", "performance report",
    "pms statement", "pms report", "aif statement", "aif report",
    "structured product", "market linked debenture", "mld ", " mld",
    "debenture", "ncd allotment", "xirr", "asset allocation",
    "transaction statement", "client portfolio", "family portfolio",
    "capital account statement", "wealth management", "anand rathi",
    "icici direct", "icici prudential", "icici securities", "icici wealth",
)

EXPENSE_SENDER_KEYWORDS = (
    "googlepay", "amazonpay", "phonepe", "paytm", "cred.club", "razorpay",
    "swiggy", "zomato", "uber", "ola", "bigbasket", "blinkit", "zepto",
    "hdfcbank", "icicibank", "sbi.co.in", "axisbank", "kotak", "idfcfirst",
    "indusind", "yesbank", "rblbank", "amex", "americanexpress", "citibank",
)

EXPENSE_SUBJECT_KEYWORDS = (
    "debited", "credited", "paid", "payment alert", "transaction alert",
    "upi transaction", "spent on", "credit card statement", "card statement",
    "account statement", "bank statement", "order confirmed", "ordered",
    "receipt for", "invoice", "bill payment", "e-statement", "estatement",
    "auto-debit", "autodebit", "emi", "salary credited",
)

PROMO_EXCLUSION_KEYWORDS = (
    "pre-approved", "pre approved", "apply now", "webinar", "newsletter",
    "offer expires", "limited time offer", "win cashback", "refer & earn",
    "refer and earn", "exclusive offer", "upgrade your card", "instant loan",
    "personal loan offer", "market outlook", "weekly wrap", "morning brief",
    "investor awareness", "nfo open", "subscribe now", "invest now",
)

SUPPORTED_ATTACHMENT_EXTS = (".pdf", ".csv", ".xlsx", ".xls")


def classify_financial_email(sender: str, subject: str) -> Optional[str]:
    """
    Classify an email header into 'investment', 'expense', or None.
    Covers BSE, NSE, clearing corporations, depositories, RTAs, Indian AMCs,
    brokers, bond/FD/NPS/EPF providers, and bank/UPI/card expense alerts while
    filtering out promotional/newsletter noise.
    """
    s_low = (sender or "").lower()
    sub_low = (subject or "").lower()
    if not s_low and not sub_low:
        return None

    # Exclude obvious promotional/newsletter spam unless it clearly contains statement/confirmation
    strong_doc_signals = (
        "statement", "contract note", "allotment", "debited", "credited",
        "dividend", "confirmation", "receipt", "transaction alert", "trade alert",
        "trades executed", "securities balance", "cas", "passbook", "maturity",
    )
    if any(p in sub_low for p in PROMO_EXCLUSION_KEYWORDS) and not any(
        sig in sub_low for sig in strong_doc_signals
    ):
        return None

    inv_subj = any(k in sub_low for k in INVESTMENT_SUBJECT_KEYWORDS)
    inv_sender = any(k in s_low for k in INVESTMENT_SENDER_KEYWORDS)
    if inv_subj:
        return "investment"

    # Dedicated wealth agencies / depositories / RTAs: capture non-promo RM emails even with custom subjects
    dedicated_wealth_domains = (
        "rathi.com", "anandrathi", "arwealth",
        "icicidirect", "icicisecurities", "icicipruamc", "iciciwealth",
        "nuvama.com", "360.one", "iiflwealth", "motilaloswal",
        "njwealth", "njindiaonline", "dezerv", "camsonline", "kfintech",
        "nsdl", "cdsl", "mfcentral", "zerodha", "kuvera",
        "askgroup", "avendus", "waterfield", "lgtwealth", "centrum",
        "jmfinancial", "plindia", "sharekhan", "geojit", "hdfcsec",
        "kotaksecurities", "kotakwealth", "axisdirect", "sbisecurities",
    )
    if any(dom in s_low for dom in dedicated_wealth_domains):
        return "investment"

    if inv_sender and any(
        k in sub_low
        for k in (
            "statement", "order", "executed", "bought", "sold", "sip", "stp", "swp",
            "holding", "valuation", "summary", "credit", "allot", "redeem",
            "confirmation", "dividend", "nav", "fund", "demat", "folio",
            "trade", "balance", "settlement", "maturity", "interest", "premium",
            "passbook", "coupon", "bond", "ipo", "bonus", "split", "alert",
            "portfolio", "wealth", "investment", "report", "review", "pms", "aif",
            "mld", "structured", "debenture", "ncd", "xirr", "return", "growth",
            "capital", "equity", "mutual", "fixed deposit", "fd", "nps", "epf",
        )
    ):
        return "investment"

    exp_subj = any(k in sub_low for k in EXPENSE_SUBJECT_KEYWORDS)
    exp_sender = any(k in s_low for k in EXPENSE_SENDER_KEYWORDS)
    if exp_subj or (exp_sender and any(k in sub_low for k in ("alert", "rs.", "inr", "₹", "bill", "order"))):
        return "expense"

    return None


def is_imap_configured(user_dict: Optional[Dict[str, Any]]) -> bool:
    """Return True only when both Gmail IMAP email and app password are saved."""
    if not user_dict:
        return False
    return bool(
        str(user_dict.get("imap_email") or "").strip()
        and str(user_dict.get("imap_app_password") or "").strip()
    )


# ---------------------------------------------------------------------------
# TWO-PHASE HEADER-FIRST IMAP FETCHER
# ---------------------------------------------------------------------------
def fetch_financial_emails(
    imap_username: str,
    imap_password: str,
    days: int = 30,
    scope: str = "both",
    skip_message_ids: Optional[Set[str]] = None,
    max_scan: int = 200,
    max_matched: int = 35,
) -> Dict[str, Any]:
    """
    Connects to Gmail IMAP and performs a fast 2-phase scan:
      Phase 1: Fetch headers only (FROM, SUBJECT, DATE, MESSAGE-ID) for recent emails.
      Phase 2: Download full RFC822 body & attachments ONLY for matched, unseen financial emails.

    Returns:
      {
        "emails": List[Dict],          # matched emails with email_kind='investment'|'expense'
        "scanned_headers": int,        # total headers inspected
        "skipped_synced": int,         # already-processed emails skipped
      }
    """
    if not imap_username or not imap_password:
        raise ValueError("IMAP email or app password is not configured in Settings → Integrations.")

    scope_norm = (scope or "both").strip().lower()
    skip_ids = set(skip_message_ids or set())

    server = "imap.gmail.com"
    port = 993
    imap_username = imap_username.strip()
    imap_password = imap_password.strip().replace(" ", "")

    mail = imaplib.IMAP4_SSL(server, port)
    try:
        mail.login(imap_username, imap_password)
        mail.select("inbox", readonly=True)

        date_since = (datetime.date.today() - datetime.timedelta(days=int(days))).strftime("%d-%b-%Y")
        status, messages = mail.search(None, f"(SINCE {date_since})")
        if status != "OK" or not messages or not messages[0]:
            return {"emails": [], "scanned_headers": 0, "skipped_synced": 0}

        email_ids = messages[0].split()[-max_scan:]
        matched_meta: List[Dict[str, Any]] = []
        skipped_synced = 0

        # Phase 1: Lightweight header-only scan
        for e_id in reversed(email_ids):
            if len(matched_meta) >= max_matched:
                break
            res, hdr_data = mail.fetch(
                e_id, "(BODY.PEEK[HEADER.FIELDS (FROM SUBJECT DATE MESSAGE-ID)])"
            )
            if res != "OK" or not hdr_data:
                continue
            raw_hdr = None
            for part in hdr_data:
                if isinstance(part, tuple) and len(part) > 1:
                    raw_hdr = part[1]
                    break
            if not raw_hdr:
                continue

            hdr_msg = email.message_from_bytes(raw_hdr)
            msg_id = str(hdr_msg.get("Message-ID") or "").strip()
            if not msg_id:
                msg_id = f"imap-{e_id.decode('utf-8', errors='ignore')}-{hdr_msg.get('Date', '')}"

            if msg_id in skip_ids:
                skipped_synced += 1
                continue

            sender = _decode_mime_header(hdr_msg.get("From", ""))
            subject = _decode_mime_header(hdr_msg.get("Subject", ""))
            kind = classify_financial_email(sender, subject)
            if not kind:
                continue
            if scope_norm == "investments" and kind != "investment":
                continue
            if scope_norm == "expenses" and kind != "expense":
                continue

            matched_meta.append({
                "e_id": e_id,
                "message_id": msg_id,
                "sender": sender,
                "subject": subject,
                "date": str(hdr_msg.get("Date") or ""),
                "email_kind": kind,
            })

        # Phase 2: Download full payload ONLY for matched emails
        results: List[Dict[str, Any]] = []
        for meta in matched_meta:
            res, msg_data = mail.fetch(meta["e_id"], "(BODY.PEEK[])")
            if res != "OK" or not msg_data:
                continue
            raw_body = None
            for part in msg_data:
                if isinstance(part, tuple) and len(part) > 1:
                    raw_body = part[1]
                    break
            if not raw_body:
                continue

            msg = email.message_from_bytes(raw_body)
            plain_body = ""
            html_body = ""
            attachments: List[Dict[str, Any]] = []

            if msg.is_multipart():
                for part in msg.walk():
                    ctype = (part.get_content_type() or "").lower()
                    cdisp = str(part.get("Content-Disposition") or "").lower()
                    fname = _decode_mime_header(part.get_filename())
                    fname_low = fname.lower()

                    is_supported_att = (
                        any(fname_low.endswith(ext) for ext in SUPPORTED_ATTACHMENT_EXTS)
                        or ctype in (
                            "application/pdf",
                            "text/csv",
                            "application/vnd.ms-excel",
                            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                        )
                    )
                    if is_supported_att:
                        payload = part.get_payload(decode=True)
                        if payload:
                            if not fname:
                                ext = ".pdf" if "pdf" in ctype else (".csv" if "csv" in ctype else ".xlsx")
                                fname = f"statement{ext}"
                            attachments.append({"filename": fname, "bytes": payload})
                    elif ctype == "text/plain" and "attachment" not in cdisp and not plain_body:
                        payload = part.get_payload(decode=True)
                        if payload:
                            charset = part.get_content_charset() or "utf-8"
                            plain_body = payload.decode(charset, errors="ignore")
                    elif ctype == "text/html" and "attachment" not in cdisp and not html_body:
                        payload = part.get_payload(decode=True)
                        if payload:
                            charset = part.get_content_charset() or "utf-8"
                            html_body = payload.decode(charset, errors="ignore")
            else:
                payload = msg.get_payload(decode=True)
                if payload:
                    charset = msg.get_content_charset() or "utf-8"
                    text = payload.decode(charset, errors="ignore")
                    if (msg.get_content_type() or "").lower() == "text/html":
                        html_body = text
                    else:
                        plain_body = text

            body_text = plain_body.strip() if plain_body.strip() else extract_text_from_html(html_body)
            # Cap very verbose email bodies so Gemini prompts stay fast and focused
            if len(body_text) > 12000:
                body_text = body_text[:12000]

            if body_text or attachments:
                results.append({
                    "message_id": meta["message_id"],
                    "subject": meta["subject"],
                    "sender": meta["sender"],
                    "date": meta["date"],
                    "email_kind": meta["email_kind"],
                    "body": body_text,
                    "attachments": attachments,
                    # Legacy key alias
                    "pdf_attachments": [a for a in attachments if a["filename"].lower().endswith(".pdf")],
                })

        return {
            "emails": results,
            "scanned_headers": len(email_ids),
            "skipped_synced": skipped_synced,
        }
    finally:
        try:
            mail.logout()
        except Exception:
            pass


# ---------------------------------------------------------------------------
# UNIFIED AI EXTRACTION (INVESTMENTS + EXPENSES)
# ---------------------------------------------------------------------------
def parse_financial_emails(
    emails_list: List[Dict[str, Any]],
    api_key: str,
    pdf_password: str = "",
    cas_pdf_password: str = "",
    user_profile: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """
    Routes classified financial emails to investment and/or expense AI parsers.
    Automatically unlocks encrypted PDF attachments locally using each email's
    password mechanism (Name+DOB, PAN, Mobile, learned sender formula) via
    `pdf_password_resolver` without ever sending user PII to Gemini.
    """
    import pdf_password_resolver

    inv_items: List[Dict[str, Any]] = []
    exp_items: List[Dict[str, Any]] = []
    warnings: List[str] = []
    processed_emails: List[Dict[str, Any]] = []
    locked_pdfs: List[Dict[str, Any]] = []
    auto_unlocked_pdfs = 0

    if not emails_list:
        return {
            "investments": [],
            "expenses_df": pd.DataFrame(),
            "processed_emails": [],
            "warnings": [],
            "auto_unlocked_pdfs": 0,
            "locked_pdfs": [],
        }

    inv_emails = [e for e in emails_list if e.get("email_kind") == "investment"]
    exp_emails = [e for e in emails_list if e.get("email_kind") != "investment"]

    def _prepare_attachment(att: Dict[str, Any], email_obj: Dict[str, Any], kind: str) -> Optional[bytes]:
        nonlocal auto_unlocked_pdfs
        raw_bytes = att["bytes"]
        fname = att["filename"]
        if not fname.lower().endswith(".pdf"):
            return raw_bytes

        dec_bytes, meta = pdf_password_resolver.resolve_and_decrypt_pdf(
            pdf_bytes=raw_bytes,
            email_body=email_obj.get("body", ""),
            sender=email_obj.get("sender", ""),
            user_dict=user_profile,
            filename=fname,
            extra_passwords=[cas_pdf_password, pdf_password],
            learn_pattern=True,
        )
        if dec_bytes is None:
            locked_pdfs.append({
                "filename": fname,
                "bytes": raw_bytes,
                "email_kind": kind,
                "subject": email_obj.get("subject", "")[:90],
                "sender": email_obj.get("sender", ""),
                "sender_domain": meta.get("sender_domain", ""),
                "hint": meta.get("hint", ""),
                "message_id": email_obj.get("message_id", ""),
            })
            return None
        if meta.get("was_encrypted"):
            auto_unlocked_pdfs += 1
        return dec_bytes

    # 1. Investment emails — attachments first (CAS/Demat/Contract PDFs/CSVs), then body text
    inv_text_blocks: List[str] = []
    for idx, e in enumerate(inv_emails):
        email_extracted = 0
        atts = e.get("attachments") or e.get("pdf_attachments") or []
        for att in atts:
            try:
                clean_bytes = _prepare_attachment(att, e, "investment")
                if clean_bytes is None:
                    continue
                parsed = parse_investment_with_gemini(
                    file_bytes=clean_bytes,
                    filename=att["filename"],
                    api_key=api_key,
                )
                if parsed:
                    for row in parsed:
                        row["_source_email"] = e.get("subject", "")[:80]
                        row["_source_file"] = f"Email: {att['filename']}"
                        row["_message_id"] = e.get("message_id", "")
                    inv_items.extend(parsed)
                    email_extracted += len(parsed)
            except Exception as ex:
                warnings.append(f"Investment attachment '{att['filename']}' ({e.get('subject', '')[:45]}): {ex}")

        if e.get("body") and (not atts or email_extracted == 0):
            inv_text_blocks.append(
                f"--- INVESTMENT EMAIL {idx + 1} ---\n"
                f"Date: {e.get('date', '')}\nSender: {e.get('sender', '')}\n"
                f"Subject: {e.get('subject', '')}\nBody:\n{e['body']}\n"
            )
        processed_emails.append({
            "message_id": e.get("message_id", ""),
            "date": e.get("date", ""),
            "sender": e.get("sender", ""),
            "subject": e.get("subject", ""),
            "email_kind": "investment",
            "items_extracted": email_extracted,
        })

    if inv_text_blocks:
        combined_inv = "\n".join(inv_text_blocks)
        try:
            parsed_inv_txt = parse_investment_with_gemini(
                file_bytes=combined_inv.encode("utf-8"),
                filename="investment_emails.txt",
                api_key=api_key,
            )
            if parsed_inv_txt:
                for row in parsed_inv_txt:
                    row.setdefault("_source_file", "Email Body (Investment)")
                inv_items.extend(parsed_inv_txt)
        except Exception as ex:
            warnings.append(f"Investment email text parsing failed: {ex}")

    # Enrich AMFI numeric scheme codes if any
    if inv_items:
        try:
            import amfi_lookup
            for row in inv_items:
                cand = row.get("name_or_symbol") or row.get("platform")
                if cand and str(cand).strip().isdigit():
                    res = amfi_lookup.resolve_amfi_code(str(cand).strip())
                    if res:
                        row["resolved_name"] = res.get("name", "")
                        if not row.get("sector_segment"):
                            row["sector_segment"] = res.get("category", "")
        except Exception:
            pass

    # 2. Expense / Income emails — body text batch + attachments
    exp_text_blocks: List[str] = []
    for idx, e in enumerate(exp_emails):
        email_extracted = 0
        atts = e.get("attachments") or e.get("pdf_attachments") or []
        for att in atts:
            try:
                clean_bytes = _prepare_attachment(att, e, "expense")
                if clean_bytes is None:
                    continue
                parsed_att = parse_expense_statement_with_gemini(
                    file_bytes=clean_bytes,
                    filename=att["filename"],
                    api_key=api_key,
                )
                if parsed_att:
                    for row in parsed_att:
                        row["_source_file"] = f"Email: {att['filename']}"
                    exp_items.extend(parsed_att)
                    email_extracted += len(parsed_att)
            except Exception as ex:
                warnings.append(f"Bank/Card attachment '{att['filename']}': {ex}")

        if e.get("body"):
            exp_text_blocks.append(
                f"--- EMAIL {idx + 1} ---\n"
                f"Date: {e.get('date', '')}\nSender: {e.get('sender', '')}\n"
                f"Subject: {e.get('subject', '')}\nBody:\n{e['body']}\n"
            )
        processed_emails.append({
            "message_id": e.get("message_id", ""),
            "date": e.get("date", ""),
            "sender": e.get("sender", ""),
            "subject": e.get("subject", ""),
            "email_kind": "expense",
            "items_extracted": email_extracted,
        })

    if exp_text_blocks:
        combined_exp = "\n".join(exp_text_blocks)
        try:
            parsed_exp_txt = parse_expense_statement_with_gemini(
                file_bytes=combined_exp.encode("utf-8"),
                filename="email_sync.csv",
                api_key=api_key,
            )
            if parsed_exp_txt:
                for row in parsed_exp_txt:
                    row.setdefault("_source_file", "IMAP Sync")
                exp_items.extend(parsed_exp_txt)
        except Exception as ex:
            warnings.append(f"Expense email text parsing failed: {ex}")

    exp_df = pd.DataFrame(exp_items)
    if not exp_df.empty and "_source_file" not in exp_df.columns:
        exp_df["_source_file"] = "IMAP Sync"

    return {
        "investments": inv_items,
        "expenses_df": exp_df,
        "processed_emails": processed_emails,
        "warnings": warnings,
        "auto_unlocked_pdfs": auto_unlocked_pdfs,
        "locked_pdfs": locked_pdfs,
    }


# ---------------------------------------------------------------------------
# MULTI-YEAR HISTORICAL GMAIL INVESTMENT SEARCH (SERVER-SIDE X-GM-RAW)
# ---------------------------------------------------------------------------
HISTORICAL_PERIOD_DAYS: Dict[str, int] = {
    "6m": 185,
    "1y": 366,
    "3y": 1096,
    "5y": 1826,
    "all": 3650,
}

HISTORICAL_PERIOD_LABELS: Dict[str, str] = {
    "6m": "Last 6 Months",
    "1y": "Last 1 Year",
    "3y": "Last 3 Years",
    "5y": "Last 5 Years",
    "all": "All Time (Up to 10 Years)",
}

HISTORICAL_FOCUS_LABELS: Dict[str, str] = {
    "all": "All Investments & Wealth Agencies",
    "wealth_agencies": "Wealth Agencies (Anand Rathi, ICICI, Nuvama, 360 ONE, PMS/MLD)",
    "mf_cas": "Mutual Funds & CAS",
    "stocks": "Stocks, Demat & Brokers",
    "dividends_bonds": "Dividends, Bonds, FDs, EPF & NPS",
}


def build_gmail_investment_queries(
    period_key: str = "1y",
    focus_scope: str = "all",
    custom_agencies: str = "",
) -> List[str]:
    """
    Build one or more fast Gmail server-side `X-GM-RAW` search queries covering
    Indian investment emails across Inbox, Archived, and Labels — including
    wealth management agencies (Anand Rathi, ICICI, Motilal Oswal, Nuvama,
    360 ONE, Kotak, HDFC, Axis, SBI, NJ Wealth, PMS/AIF/MLDs) plus AMCs,
    depositories, exchanges, and brokers.
    """
    scope = (focus_scope or "all").strip().lower()
    exclusions = '-"NFO launch" -"webinar" -"refer and earn"'

    pk = (period_key or "1y").strip().lower()
    time_clause = {
        "6m": "newer_than:6m",
        "1y": "newer_than:1y",
        "3y": "newer_than:3y",
        "5y": "newer_than:5y",
    }.get(pk, "")

    def _wrap(terms: str) -> str:
        return " ".join(p for p in (terms, exclusions, time_clause) if p).strip()

    # If the user entered specific agencies/senders (e.g. "Anand Rathi, ICICI, Nuvama")
    custom_clean = [a.strip() for a in str(custom_agencies or "").split(",") if a.strip()]
    if custom_clean:
        quoted = []
        for a in custom_clean:
            clean_a = a.replace('"', "").strip()
            if " " in clean_a:
                quoted.append(f'"{clean_a}"')
            else:
                quoted.append(clean_a)
            # Helpful domain aliases for well-known Indian wealth agencies
            low_a = clean_a.lower()
            if "anand" in low_a or "rathi" in low_a:
                quoted.extend(["from:rathi.com", "rathi.com", '"Anand Rathi"', "anandrathi", "arwealth"])
            elif "icici" in low_a:
                quoted.extend(["from:icicidirect.com", "from:icicisecurities.com", "from:icicipruamc.com", "icicidirect", "icicipru", "icicisecurities", "icicibank"])
        uniq_q = list(dict.fromkeys(quoted))
        return [_wrap(f"({' OR '.join(uniq_q)})")]

    q_wealth_agencies = _wrap(
        '(from:rathi.com OR "Anand Rathi" OR anandrathi OR arwealth '
        'OR from:icicidirect.com OR from:icicisecurities.com OR from:icicipruamc.com OR "ICICI Direct" OR "ICICI Prudential" OR "ICICI Securities" OR "ICICI Wealth" '
        'OR "Motilal Oswal" OR Nuvama OR Edelweiss OR "360 ONE" OR IIFL OR "Kotak Wealth" OR "Kotak Securities" '
        'OR "HDFC Securities" OR "Axis Direct" OR "SBI Securities" OR "JM Financial" OR Centrum OR Avendus '
        'OR "NJ Wealth" OR FundsIndia OR Scripbox OR Dezerv OR Sharekhan OR Geojit OR "Prabhudas Lilladher" '
        'OR "Wealth Report" OR "Portfolio Report" OR "Portfolio Review" OR "Structured Product" OR MLD OR PMS OR AIF)'
    )
    q_core_mf_brokers = _wrap(
        '(CAMS OR KFintech OR NSDL OR CDSL OR "Consolidated Account Statement" OR eCAS '
        'OR Zerodha OR Groww OR Upstox OR "Angel One" OR Coin OR Kuvera OR INDmoney OR "Paytm Money" '
        'OR MFCentral OR "Contract Note" OR "Trade Confirmation" OR "Mutual Fund" OR SIP OR allotment OR redemption)'
    )
    q_div_bonds = _wrap(
        '(dividend OR "interest payout" OR "RBI Retail Direct" OR SGB OR "Sovereign Gold" '
        'OR EPFO OR "Provident Fund" OR NPS OR "Wint Wealth" OR GoldenPi OR "Link Intime" OR MUFG '
        'OR "Fixed Deposit" OR "FD Advice" OR "Maturity Proceeds" OR "Capital Gain" OR LIC OR "HDFC Life" OR "ICICI Pru Life")'
    )

    if scope == "wealth_agencies":
        return [q_wealth_agencies]
    if scope == "mf_cas":
        return [_wrap(
            '(CAMS OR KFintech OR "Consolidated Account Statement" OR eCAS OR "Mutual Fund" '
            'OR SIP OR allotment OR redemption OR NAV OR "Account Statement" OR Coin OR Kuvera OR MFCentral OR "NJ Wealth" OR "ICICI Prudential")'
        )]
    if scope == "stocks":
        return [_wrap(
            '(Zerodha OR Groww OR "ICICI Direct" OR "ICICI Securities" OR "HDFC Securities" OR Upstox OR "Angel One" '
            'OR "Kotak Securities" OR "Motilal Oswal" OR "Anand Rathi" OR Sharekhan OR Geojit OR Dhan OR Fyers '
            'OR NSDL OR CDSL OR "Contract Note" OR "Trade Confirmation" OR NSE OR BSE OR Demat OR "Holding Statement")'
        )]
    if scope == "dividends_bonds":
        return [q_div_bonds]

    # Default 'all': run all 3 focused server-side queries and union the matching email IDs
    return [q_wealth_agencies, q_core_mf_brokers, q_div_bonds]


def build_gmail_investment_query(period_key: str = "1y", focus_scope: str = "all", custom_agencies: str = "") -> str:
    """Single-query convenience wrapper returning the primary Gmail X-GM-RAW query."""
    return " OR ".join(build_gmail_investment_queries(period_key=period_key, focus_scope=focus_scope, custom_agencies=custom_agencies))


def _select_evenly_spaced_ids(email_ids: List[bytes], limit: int) -> List[bytes]:
    """
    When a multi-year Gmail search matches more emails than `limit`, keep the
    most recent emails PLUS an evenly-spaced spread across the entire history
    so growth-over-time charts reflect the full period.
    """
    if len(email_ids) <= limit:
        return list(email_ids)
    recent_quota = max(10, limit // 2)
    hist_quota = max(0, limit - recent_quota)
    recent_part = email_ids[-recent_quota:]
    older_pool = email_ids[:-recent_quota]
    if hist_quota <= 0 or not older_pool:
        return recent_part
    if len(older_pool) <= hist_quota:
        return older_pool + recent_part
    step = (len(older_pool) - 1) / max(hist_quota - 1, 1)
    sampled_older = [older_pool[int(round(i * step))] for i in range(hist_quota)]
    # Preserve chronological order without duplicates
    seen = set()
    merged = []
    for eid in sampled_older + recent_part:
        if eid not in seen:
            seen.add(eid)
            merged.append(eid)
    return merged


def fetch_historical_investment_emails(
    imap_username: str,
    imap_password: str,
    period_key: str = "1y",
    focus_scope: str = "all",
    max_emails: int = 80,
    custom_agencies: str = "",
) -> Dict[str, Any]:
    """
    Multi-year investment email fetcher powered by Gmail's server-side `X-GM-RAW`
    search across `[Gmail]/All Mail` (Inbox + Archived + Labels), covering wealth
    management agencies (Anand Rathi, ICICI, Nuvama, 360 ONE, Motilal Oswal, etc.),
    AMCs, brokers, depositories, and RTAs, with standard IMAP `SINCE` fallback.
    """
    if not imap_username or not imap_password:
        raise ValueError("IMAP email or app password is not configured in Settings → Integrations.")

    days = HISTORICAL_PERIOD_DAYS.get((period_key or "1y").lower(), 366)
    gm_queries = build_gmail_investment_queries(
        period_key=period_key, focus_scope=focus_scope, custom_agencies=custom_agencies
    )
    custom_terms = [t.strip().lower() for t in str(custom_agencies or "").split(",") if t.strip()]

    mail = imaplib.IMAP4_SSL("imap.gmail.com", 993)
    try:
        mail.login(imap_username.strip(), imap_password.strip().replace(" ", ""))

        # Prefer '[Gmail]/All Mail' so archived statements & labeled CAS PDFs are included
        selected_folder = "inbox"
        for candidate_box in ('"[Gmail]/All Mail"', '"[Google Mail]/All Mail"', "INBOX"):
            try:
                st_sel, _ = mail.select(candidate_box, readonly=True)
                if st_sel == "OK":
                    selected_folder = candidate_box
                    break
            except Exception:
                continue

        # Fast server-side Gmail search via X-GM-RAW (union across focused sub-queries)
        seen_raw = set()
        raw_ids: List[bytes] = []
        used_gm_raw = False
        for gq in gm_queries:
            try:
                # Escape inner double quotes cleanly for IMAP quoted string
                esc_q = gq.replace("\\", "\\\\").replace('"', '\\"')
                st_s, msg_nums = mail.search(None, "X-GM-RAW", f'"{esc_q}"')
                if st_s == "OK":
                    used_gm_raw = True
                    if msg_nums and msg_nums[0]:
                        for eid in msg_nums[0].split():
                            if eid not in seen_raw:
                                seen_raw.add(eid)
                                raw_ids.append(eid)
            except Exception:
                continue

        # Sort chronologically by IMAP sequence number
        raw_ids.sort(key=lambda x: int(x) if x.isdigit() else 0)

        if not raw_ids and not used_gm_raw:
            date_since = (datetime.date.today() - datetime.timedelta(days=days)).strftime("%d-%b-%Y")
            st_s, msg_nums = mail.search(None, f"(SINCE {date_since})")
            if st_s == "OK" and msg_nums and msg_nums[0]:
                raw_ids = msg_nums[0].split()[-400:]

        total_candidates = len(raw_ids)
        if not raw_ids:
            return {
                "emails": [],
                "scanned_headers": 0,
                "total_candidates": 0,
                "folder": selected_folder,
                "used_gm_raw": used_gm_raw,
            }

        # Filter by lightweight headers first, prioritizing wealth agencies + CAS + broker emails
        inspected_pool = _select_evenly_spaced_ids(raw_ids, max(max_emails * 3, 200))
        matched_meta: List[Dict[str, Any]] = []
        for e_id in inspected_pool:
            res, hdr_data = mail.fetch(
                e_id, "(BODY.PEEK[HEADER.FIELDS (FROM SUBJECT DATE MESSAGE-ID)])"
            )
            if res != "OK" or not hdr_data:
                continue
            raw_hdr = None
            for part in hdr_data:
                if isinstance(part, tuple) and len(part) > 1:
                    raw_hdr = part[1]
                    break
            if not raw_hdr:
                continue

            hdr_msg = email.message_from_bytes(raw_hdr)
            sender = _decode_mime_header(hdr_msg.get("From", ""))
            subject = _decode_mime_header(hdr_msg.get("Subject", ""))
            kind = classify_financial_email(sender, subject)

            # If user explicitly filtered for specific agencies (e.g. "Anand Rathi, ICICI"),
            # accept non-promo emails matching those agency names even with custom RM subjects
            if kind != "investment" and custom_terms:
                combined_hdr = f"{sender} {subject}".lower()
                is_promo = any(p in subject.lower() for p in PROMO_EXCLUSION_KEYWORDS)
                if not is_promo and any(ct in combined_hdr for ct in custom_terms):
                    kind = "investment"

            if kind != "investment":
                continue

            msg_id = str(hdr_msg.get("Message-ID") or "").strip() or f"imap-hist-{e_id.decode('utf-8', errors='ignore')}"
            matched_meta.append({
                "e_id": e_id,
                "message_id": msg_id,
                "sender": sender,
                "subject": subject,
                "date": str(hdr_msg.get("Date") or ""),
                "email_kind": "investment",
            })

        # Keep evenly spaced matched emails across the full period up to max_emails
        if len(matched_meta) > max_emails:
            keep_ids = set(_select_evenly_spaced_ids([m["e_id"] for m in matched_meta], max_emails))
            matched_meta = [m for m in matched_meta if m["e_id"] in keep_ids]

        # Download full payloads for matched investment emails
        results: List[Dict[str, Any]] = []
        for meta in matched_meta:
            res, msg_data = mail.fetch(meta["e_id"], "(BODY.PEEK[])")
            if res != "OK" or not msg_data:
                continue
            raw_body = None
            for part in msg_data:
                if isinstance(part, tuple) and len(part) > 1:
                    raw_body = part[1]
                    break
            if not raw_body:
                continue

            msg = email.message_from_bytes(raw_body)
            plain_body = ""
            html_body = ""
            attachments: List[Dict[str, Any]] = []

            if msg.is_multipart():
                for part in msg.walk():
                    ctype = (part.get_content_type() or "").lower()
                    cdisp = str(part.get("Content-Disposition") or "").lower()
                    fname = _decode_mime_header(part.get_filename())
                    fname_low = fname.lower()
                    is_supported_att = (
                        any(fname_low.endswith(ext) for ext in SUPPORTED_ATTACHMENT_EXTS)
                        or ctype in (
                            "application/pdf",
                            "text/csv",
                            "application/vnd.ms-excel",
                            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                        )
                    )
                    if is_supported_att:
                        payload = part.get_payload(decode=True)
                        if payload:
                            if not fname:
                                ext = ".pdf" if "pdf" in ctype else (".csv" if "csv" in ctype else ".xlsx")
                                fname = f"statement{ext}"
                            attachments.append({
                                "filename": fname,
                                "bytes": payload,
                                "content_type": ctype,
                            })
                    elif ctype == "text/plain" and "attachment" not in cdisp:
                        payload = part.get_payload(decode=True)
                        if payload:
                            plain_body += payload.decode(errors="ignore")
                    elif ctype == "text/html" and "attachment" not in cdisp and not plain_body:
                        payload = part.get_payload(decode=True)
                        if payload:
                            html_body += payload.decode(errors="ignore")
            else:
                payload = msg.get_payload(decode=True)
                if payload:
                    if (msg.get_content_type() or "").lower() == "text/html":
                        html_body = payload.decode(errors="ignore")
                    else:
                        plain_body = payload.decode(errors="ignore")

            body_text = plain_body.strip() if plain_body.strip() else extract_text_from_html(html_body)
            results.append({
                "message_id": meta["message_id"],
                "date": meta["date"],
                "sender": meta["sender"],
                "subject": meta["subject"],
                "email_kind": "investment",
                "body": body_text[:4500],
                "attachments": attachments,
                "pdf_attachments": [a for a in attachments if a["filename"].lower().endswith(".pdf")],
            })

        return {
            "emails": results,
            "scanned_headers": len(inspected_pool),
            "total_candidates": total_candidates,
            "folder": selected_folder,
            "used_gm_raw": used_gm_raw,
        }
    finally:
        try:
            mail.logout()
        except Exception:
            pass


# ---------------------------------------------------------------------------
# BACKWARDS-COMPATIBLE WRAPPERS
# ---------------------------------------------------------------------------
def fetch_recent_transaction_emails(imap_username, imap_password, days=3):
    res = fetch_financial_emails(imap_username, imap_password, days=days, scope="expenses")
    return res["emails"]


def parse_emails_to_dataframe(emails_list, api_key, pdf_password=""):
    res = parse_financial_emails(emails_list, api_key=api_key, pdf_password=pdf_password)
    return res["expenses_df"]
