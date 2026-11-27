"""
100% Local-Only Auto PDF Password Resolver for FinCompass.

Reads the password mechanism described inside financial emails (e.g. HDFC, ICICI,
SBI, Axis, Kotak, CAMS, KFintech, NSDL, CDSL, Zerodha, Groww, BSE, NSE, AMCs)
and unlocks attached PDFs strictly locally in memory using `pypdf`.

Privacy guarantee:
  - User Name, DOB, PAN, and Mobile Last-4 NEVER leave the local Python process
    and are NEVER sent to Gemini or any external API.
  - Only abstract winning formulas (e.g. 'FIRST4_UPPER+DOB_DDMM', 'PAN_UPPER')
    are persisted per sender domain in `pdf_password_patterns`.
"""

import datetime
import io
import re
from typing import Any, Dict, List, Optional, Tuple

import database


# ---------------------------------------------------------------------------
# CURATED INDIAN FINANCIAL PDF PASSWORD FORMULAS (STAGE 2 LOCAL SWEEP)
# ---------------------------------------------------------------------------
STANDARD_INDIAN_FORMULAS: List[str] = [
    # Depositories, Brokers, Exchanges, CAS (PAN-based)
    "PAN_UPPER",
    "PAN_LOWER",
    # HDFC, ICICI, Axis, Kotak, SBI Card (First 4 letters of name + DOB)
    "FIRST4_UPPER+DOB_DDMM",
    "FIRST4_LOWER+DOB_DDMM",
    "FIRST4_TITLE+DOB_DDMM",
    "FIRST4_UPPER+DOB_DDMMYY",
    "FIRST4_LOWER+DOB_DDMMYY",
    "FIRST4_UPPER+DOB_DDMMYYYY",
    "FIRST4_LOWER+DOB_DDMMYYYY",
    "FIRST4_UPPER+DOB_YYYY",
    "FIRST4_LOWER+DOB_YYYY",
    "FIRST4_UPPER+DOB_MMDD",
    "FIRST4_LOWER+DOB_MMDD",
    # Space-preserving / first-word variants for short names
    "FIRST4_WORD_UPPER+DOB_DDMM",
    "FIRST4_WORD_LOWER+DOB_DDMM",
    "FIRST4_WORD_UPPER+DOB_DDMMYY",
    "FIRST4_WORD_LOWER+DOB_DDMMYY",
    "FIRST4_WORD_UPPER+DOB_DDMMYYYY",
    "FIRST4_WORD_LOWER+DOB_DDMMYYYY",
    # Full first name + DOB (some AMCs & banks)
    "FIRSTNAME_LOWER+DOB_DDMM",
    "FIRSTNAME_UPPER+DOB_DDMM",
    "FIRSTNAME_LOWER+DOB_DDMMYYYY",
    "FIRSTNAME_UPPER+DOB_DDMMYYYY",
    # Name + Mobile Last 4 (Axis / SBI / HDFC variants)
    "FIRST4_UPPER+MOBILE_LAST4",
    "FIRST4_LOWER+MOBILE_LAST4",
    "FIRST4_WORD_UPPER+MOBILE_LAST4",
    "FIRST4_WORD_LOWER+MOBILE_LAST4",
    "MOBILE_LAST4+DOB_DDMM",
    "DOB_DDMM+MOBILE_LAST4",
    # Pure DOB formats (SBI Bank, LIC, EPFO, Insurance)
    "DOB_DDMMYYYY",
    "DOB_DDMMYY",
    "DOB_YYYYMMDD",
    "DOB_DD-MM-YYYY",
    "DOB_DD/MM/YYYY",
    "DOB_DDMONYYYY_UPPER",
    "DOB_DDMONYY_UPPER",
    # PAN prefix/suffix combos & surname variants
    "PAN_FIRST4_UPPER+DOB_DDMM",
    "PAN_FIRST4_LOWER+DOB_DDMM",
    "PAN_FIRST4_UPPER+DOB_DDMMYYYY",
    "PAN_UPPER+DOB_DDMM",
    "FIRST4_UPPER+PAN_LAST4_UPPER",
    "LASTNAME4_UPPER+DOB_DDMM",
    "LASTNAME4_LOWER+DOB_DDMM",
    # First 3 / 5 letters + DOB
    "FIRST3_UPPER+DOB_DDMM",
    "FIRST3_LOWER+DOB_DDMM",
    "FIRST5_UPPER+DOB_DDMM",
    "FIRST5_LOWER+DOB_DDMM",
]

_SALUTATION_RE = re.compile(r"^(?:mr|mrs|ms|miss|dr|shri|smt|prof)\.?\s+", re.IGNORECASE)


def extract_sender_domain(sender: str) -> str:
    """Extract normalized sender domain (e.g. 'hdfcbank.net') from a From header."""
    if not sender:
        return ""
    m = re.search(r"@([a-zA-Z0-9.-]+\.[a-zA-Z]{2,})", str(sender))
    if not m:
        return ""
    dom = m.group(1).lower().strip(".")
    # Collapse noisy mailer subdomains (e.g. mail.alerts.hdfcbank.net -> hdfcbank.net)
    parts = dom.split(".")
    if len(parts) >= 3 and parts[-2] not in ("co", "com", "org", "net", "gov", "ac"):
        return ".".join(parts[-2:])
    if len(parts) >= 4 and parts[-2] in ("co", "com", "org", "net", "gov", "ac"):
        return ".".join(parts[-3:])
    return dom


def extract_password_hint(email_body: str) -> str:
    """
    Locate and return the 1-3 sentence password instruction snippet from an email body.
    Returns '' if the email body contains no password instructions.
    """
    if not email_body:
        return ""
    text = re.sub(r"\r\n?", "\n", str(email_body))
    lines = [ln.strip() for ln in text.split("\n") if ln.strip()]

    hint_triggers = (
        "password", "passcode", "protected", "encrypted", "to open",
        "unlock", "combination of", "pdf is password", "statement password",
    )
    matched_indices: List[int] = []
    for i, ln in enumerate(lines):
        low = ln.lower()
        if any(t in low for t in hint_triggers):
            # Include current line and immediately following line (instructions often wrap)
            matched_indices.append(i)
            if i + 1 < len(lines) and len(lines[i + 1]) < 240:
                matched_indices.append(i + 1)

    if not matched_indices:
        return ""

    seen = set()
    snippet_lines = []
    for idx in matched_indices:
        if idx not in seen:
            seen.add(idx)
            snippet_lines.append(lines[idx])
        if sum(len(s) for s in snippet_lines) > 360:
            break

    snippet = " ".join(snippet_lines)
    snippet = re.sub(r"\s+", " ", snippet).strip()
    return snippet[:380]


def _extract_email_reference_ids(email_body: str) -> List[str]:
    """
    Extract explicit reference numbers mentioned in the email body (Folio No,
    Client ID, Customer ID, CRN, UCC, BO ID) in case the PDF password is one of them.
    """
    if not email_body:
        return []
    patterns = [
        r"(?:folio\s*(?:no|number|#)?|client\s*id|customer\s*id|crn|ucc|bo\s*id|demat\s*(?:account|id)|account\s*(?:no|number))\s*[:\-]?\s*([A-Za-z0-9/\-]{4,20})",
    ]
    found: List[str] = []
    for pat in patterns:
        for m in re.finditer(pat, email_body, flags=re.IGNORECASE):
            val = m.group(1).strip()
            if val and not val.isalpha() and val not in found:
                found.append(val)
                clean = re.sub(r"[^A-Za-z0-9]", "", val)
                if clean and clean != val and clean not in found:
                    found.append(clean)
    return found[:8]


def _parse_dob(dob_val: Any) -> Optional[datetime.date]:
    if not dob_val:
        return None
    if isinstance(dob_val, datetime.datetime):
        return dob_val.date()
    if isinstance(dob_val, datetime.date):
        return dob_val
    s = str(dob_val).strip()
    for fmt in ("%Y-%m-%d", "%d-%m-%Y", "%d/%m/%Y", "%Y/%m/%d", "%d %b %Y", "%d %B %Y"):
        try:
            return datetime.datetime.strptime(s, fmt).date()
        except ValueError:
            continue
    return None


def build_profile_tokens(user_dict: Optional[Dict[str, Any]]) -> Dict[str, str]:
    """Build local abstract token -> value lookup dictionary from user profile."""
    tokens: Dict[str, str] = {}
    if not user_dict:
        return tokens

    # Name tokens
    raw_name = str(user_dict.get("full_name") or "").strip()
    clean_name = _SALUTATION_RE.sub("", raw_name).strip()
    alpha_all = re.sub(r"[^A-Za-z]", "", clean_name)
    words = [re.sub(r"[^A-Za-z]", "", w) for w in clean_name.split()]
    words = [w for w in words if w]
    first_word = words[0] if words else alpha_all
    last_word = words[-1] if len(words) >= 2 else ""

    if alpha_all:
        f4 = alpha_all[:4]
        tokens["FIRST4_UPPER"] = f4.upper()
        tokens["FIRST4_LOWER"] = f4.lower()
        tokens["FIRST4_TITLE"] = f4.capitalize()
        tokens["FIRST3_UPPER"] = alpha_all[:3].upper()
        tokens["FIRST3_LOWER"] = alpha_all[:3].lower()
        tokens["FIRST5_UPPER"] = alpha_all[:5].upper()
        tokens["FIRST5_LOWER"] = alpha_all[:5].lower()

    if first_word:
        fw4 = first_word[:4]
        tokens["FIRST4_WORD_UPPER"] = fw4.upper()
        tokens["FIRST4_WORD_LOWER"] = fw4.lower()
        tokens["FIRSTNAME_UPPER"] = first_word.upper()
        tokens["FIRSTNAME_LOWER"] = first_word.lower()
        tokens["FIRSTNAME_TITLE"] = first_word.capitalize()

    if last_word:
        lw4 = last_word[:4]
        tokens["LASTNAME4_UPPER"] = lw4.upper()
        tokens["LASTNAME4_LOWER"] = lw4.lower()
        tokens["LASTNAME_UPPER"] = last_word.upper()
        tokens["LASTNAME_LOWER"] = last_word.lower()

    # DOB tokens
    dob = _parse_dob(user_dict.get("dob"))
    if dob:
        dd = f"{dob.day:02d}"
        mm = f"{dob.month:02d}"
        yy = f"{dob.year % 100:02d}"
        yyyy = f"{dob.year:04d}"
        mon = dob.strftime("%b")
        tokens["DOB_DDMM"] = f"{dd}{mm}"
        tokens["DOB_MMDD"] = f"{mm}{dd}"
        tokens["DOB_DDMMYY"] = f"{dd}{mm}{yy}"
        tokens["DOB_DDMMYYYY"] = f"{dd}{mm}{yyyy}"
        tokens["DOB_YYYYMMDD"] = f"{yyyy}{mm}{dd}"
        tokens["DOB_YYYY"] = yyyy
        tokens["DOB_YY"] = yy
        tokens["DOB_DD-MM-YYYY"] = f"{dd}-{mm}-{yyyy}"
        tokens["DOB_DD/MM/YYYY"] = f"{dd}/{mm}/{yyyy}"
        tokens["DOB_DDMON_UPPER"] = f"{dd}{mon.upper()}"
        tokens["DOB_DDMON_LOWER"] = f"{dd}{mon.lower()}"
        tokens["DOB_DDMONYY_UPPER"] = f"{dd}{mon.upper()}{yy}"
        tokens["DOB_DDMONYYYY_UPPER"] = f"{dd}{mon.upper()}{yyyy}"

    # PAN tokens
    pan = re.sub(r"[^A-Za-z0-9]", "", str(user_dict.get("pan_number") or "")).strip()
    if len(pan) >= 5:
        tokens["PAN_UPPER"] = pan.upper()
        tokens["PAN_LOWER"] = pan.lower()
        tokens["PAN_FIRST4_UPPER"] = pan[:4].upper()
        tokens["PAN_FIRST4_LOWER"] = pan[:4].lower()
        tokens["PAN_LAST4_UPPER"] = pan[-4:].upper()

    # Mobile last-4 tokens
    mob = re.sub(r"\D", "", str(user_dict.get("mobile_last4") or ""))
    if len(mob) >= 4:
        tokens["MOBILE_LAST4"] = mob[-4:]

    # Email prefix
    em = str(user_dict.get("imap_email") or user_dict.get("email") or "").strip()
    if "@" in em:
        pref = em.split("@")[0]
        tokens["EMAIL_PREFIX_LOWER"] = pref.lower()
        tokens["EMAIL_PREFIX_UPPER"] = pref.upper()

    return tokens


def evaluate_formula(formula: str, tokens: Dict[str, str]) -> Optional[str]:
    """Evaluate an abstract formula like 'FIRST4_UPPER+DOB_DDMM' against local profile tokens."""
    if not formula:
        return None
    parts = [p.strip() for p in formula.split("+") if p.strip()]
    if not parts:
        return None
    out = []
    for p in parts:
        val = tokens.get(p)
        if not val:
            return None
        out.append(val)
    return "".join(out)


def parse_formulas_from_hint(hint_text: str) -> List[str]:
    """
    Local rule engine: inspect the email's password instruction text and return
    an ordered list of high-priority abstract formulas matching the described mechanism.
    """
    if not hint_text:
        return []
    low = hint_text.lower()
    formulas: List[str] = []

    def _add(f: str) -> None:
        if f and f not in formulas:
            formulas.append(f)

    wants_upper = any(k in low for k in ("upper", "capital", "caps", "block letter"))
    wants_lower = any(k in low for k in ("lower", "small letter"))
    case_order = (
        ["UPPER", "LOWER", "TITLE"]
        if wants_upper and not wants_lower
        else (["LOWER", "UPPER", "TITLE"] if wants_lower and not wants_upper else ["UPPER", "LOWER", "TITLE"])
    )

    mentions_pan = bool(re.search(r"\bpan\b|permanent account number", low))
    mentions_name = any(k in low for k in ("your name", "first 4", "first four", "first 3", "first 5", "surname", "last name", "name as per"))
    mentions_dob = any(k in low for k in ("date of birth", "dob", "birth date", "ddmmyyyy", "ddmmyy", "ddmm", "dd/mm", "dd-mm", "yyyymmdd", "ddmon", "birth year"))
    mentions_mobile = any(k in low for k in ("mobile", "phone number", "registered number", "last 4 digit", "last four digit"))

    # Identify preferred DOB format order from hint wording
    dob_tokens: List[str] = []
    if "ddmmyyyy" in low or "dd/mm/yyyy" in low or "dd-mm-yyyy" in low:
        if "dd-mm-yyyy" in low:
            dob_tokens.append("DOB_DD-MM-YYYY")
        if "dd/mm/yyyy" in low:
            dob_tokens.append("DOB_DD/MM/YYYY")
        dob_tokens.extend(["DOB_DDMMYYYY", "DOB_DDMMYY", "DOB_DDMM"])
    elif "ddmmyy" in low:
        dob_tokens.extend(["DOB_DDMMYY", "DOB_DDMMYYYY", "DOB_DDMM"])
    elif "yyyymmdd" in low:
        dob_tokens.extend(["DOB_YYYYMMDD", "DOB_DDMMYYYY"])
    elif "ddmon" in low or "dd-mon" in low:
        dob_tokens.extend(["DOB_DDMONYYYY_UPPER", "DOB_DDMONYY_UPPER", "DOB_DDMON_UPPER"])
    elif "mmdd" in low and "ddmm" not in low:
        dob_tokens.extend(["DOB_MMDD", "DOB_DDMM"])
    elif "year of birth" in low or "birth year" in low or "yyyy" in low:
        dob_tokens.extend(["DOB_YYYY", "DOB_DDMMYYYY", "DOB_DDMM"])
    else:
        dob_tokens.extend(["DOB_DDMM", "DOB_DDMMYY", "DOB_DDMMYYYY", "DOB_YYYY"])

    # Deduplicate dob_tokens preserving order
    dob_tokens = list(dict.fromkeys(dob_tokens))

    # Identify preferred Name token prefix from hint wording
    name_prefixes: List[str] = []
    if "surname" in low or "last name" in low:
        for c in case_order:
            if c in ("UPPER", "LOWER"):
                name_prefixes.append(f"LASTNAME4_{c}")
    if "first 3" in low or "first three" in low:
        for c in case_order:
            if c in ("UPPER", "LOWER"):
                name_prefixes.append(f"FIRST3_{c}")
    elif "first 5" in low or "first five" in low:
        for c in case_order:
            if c in ("UPPER", "LOWER"):
                name_prefixes.append(f"FIRST5_{c}")
    else:
        for c in case_order:
            name_prefixes.append(f"FIRST4_{c}")
            if c in ("UPPER", "LOWER"):
                name_prefixes.append(f"FIRST4_WORD_{c}")
        for c in case_order:
            name_prefixes.append(f"FIRSTNAME_{c}")

    # 1. PAN rules
    if mentions_pan:
        if mentions_dob and ("first 4" in low or "first four" in low):
            for dt in dob_tokens:
                _add(f"PAN_FIRST4_UPPER+{dt}")
                _add(f"PAN_FIRST4_LOWER+{dt}")
        if wants_lower and not wants_upper:
            _add("PAN_LOWER")
            _add("PAN_UPPER")
        else:
            _add("PAN_UPPER")
            _add("PAN_LOWER")
        if mentions_dob:
            for dt in dob_tokens[:2]:
                _add(f"PAN_UPPER+{dt}")
        if mentions_name:
            _add("FIRST4_UPPER+PAN_LAST4_UPPER")

    # 2. Name + DOB rules
    if mentions_name and mentions_dob:
        for np in name_prefixes:
            for dt in dob_tokens:
                _add(f"{np}+{dt}")

    # 3. Name + Mobile rules
    if mentions_name and mentions_mobile:
        for np in name_prefixes[:4]:
            _add(f"{np}+MOBILE_LAST4")

    # 4. Mobile + DOB rules
    if mentions_mobile and mentions_dob:
        for dt in dob_tokens[:3]:
            _add(f"MOBILE_LAST4+{dt}")
            _add(f"{dt}+MOBILE_LAST4")

    # 5. Pure DOB rules
    if mentions_dob and not mentions_name and not mentions_pan:
        for dt in dob_tokens:
            _add(dt)

    return formulas


def _try_decrypt_with_password(pdf_bytes: bytes, password: str) -> Optional[bytes]:
    """
    Attempt to decrypt pdf_bytes with a single password; returns decrypted PDF bytes or None.
    Uses `pypdf` (in requirements.txt) when installed; returns None gracefully if unavailable.
    """
    try:
        import pypdf
        reader = pypdf.PdfReader(io.BytesIO(pdf_bytes))
        if not reader.is_encrypted:
            return pdf_bytes
        res = reader.decrypt(password)
        if res != 0:
            writer = pypdf.PdfWriter()
            for page in reader.pages:
                writer.add_page(page)
            out = io.BytesIO()
            writer.write(out)
            return out.getvalue()
        return None
    except ImportError:
        return None
    except Exception:
        return None


def is_pdf_encrypted(pdf_bytes: bytes) -> bool:
    """Return True if pdf_bytes represents an encrypted PDF."""
    try:
        import pypdf
        reader = pypdf.PdfReader(io.BytesIO(pdf_bytes))
        return bool(reader.is_encrypted)
    except ImportError:
        try:
            import pdfplumber
            with pdfplumber.open(io.BytesIO(pdf_bytes)) as _:
                return False
        except Exception as exc:
            return "password" in str(exc).lower() or "encrypt" in str(exc).lower()
    except Exception:
        return False


def resolve_and_decrypt_pdf(
    pdf_bytes: bytes,
    email_body: str = "",
    sender: str = "",
    user_dict: Optional[Dict[str, Any]] = None,
    filename: str = "statement.pdf",
    extra_passwords: Optional[List[str]] = None,
    learn_pattern: bool = True,
) -> Tuple[Optional[bytes], Dict[str, Any]]:
    """
    100% local 3-stage PDF password resolver for emailed financial statements:
      Stage 0: Learned sender formula + saved Bank/CAS passwords + empty password
      Stage 1: Local rule parser over the email body's password instruction hint
               (+ explicit Folio/Client/Customer IDs extracted from email body)
      Stage 2: Curated Indian standard financial PDF password sweep (~45 combos)

    Returns (decrypted_bytes_or_None, metadata_dict).
    """
    sender_domain = extract_sender_domain(sender)
    hint = extract_password_hint(email_body)

    if not is_pdf_encrypted(pdf_bytes):
        return pdf_bytes, {
            "was_encrypted": False,
            "unlocked": True,
            "stage": "unencrypted",
            "formula": None,
            "hint": hint,
            "sender_domain": sender_domain,
            "filename": filename,
        }

    tokens = build_profile_tokens(user_dict)
    username = str((user_dict or {}).get("username") or "").strip().lower()
    tried_passwords: set = set()

    def _attempt(pwd: Optional[str], stage: str, formula: Optional[str] = None) -> Optional[Tuple[bytes, Dict[str, Any]]]:
        if pwd is None:
            return None
        if pwd in tried_passwords:
            return None
        tried_passwords.add(pwd)
        dec = _try_decrypt_with_password(pdf_bytes, pwd)
        if dec is not None:
            if learn_pattern and formula and username and sender_domain and hasattr(database, "save_sender_pdf_formula"):
                database.save_sender_pdf_formula(username, sender_domain, formula)
            return dec, {
                "was_encrypted": True,
                "unlocked": True,
                "stage": stage,
                "formula": formula,
                "hint": hint,
                "sender_domain": sender_domain,
                "filename": filename,
            }
        return None

    # ── Stage 0: Learned sender formula + saved fallback passwords ─────────
    if username and sender_domain and hasattr(database, "get_sender_pdf_formula"):
        learned = database.get_sender_pdf_formula(username, sender_domain)
        if learned:
            hit = _attempt(evaluate_formula(learned, tokens), stage="learned_pattern", formula=learned)
            if hit:
                return hit

    saved_pwds: List[str] = []
    if user_dict:
        for k in ("cas_pdf_password", "pdf_password"):
            v = str(user_dict.get(k) or "").strip()
            if v:
                saved_pwds.append(v)
    for p in (extra_passwords or []):
        v = str(p or "").strip()
        if v:
            saved_pwds.append(v)
    saved_pwds.append("")  # Owner-only encrypted PDFs

    for p in saved_pwds:
        hit = _attempt(p, stage="saved_password", formula=None)
        if hit:
            return hit

    # ── Stage 1: Local email-instruction rule engine ───────────────────────
    hint_formulas = parse_formulas_from_hint(hint)
    for f in hint_formulas:
        hit = _attempt(evaluate_formula(f, tokens), stage="email_hint_rule", formula=f)
        if hit:
            return hit

    # If the hint mentions folio / client / customer ID / account number, try IDs from email body
    if hint and any(k in hint.lower() for k in ("folio", "client id", "customer id", "crn", "ucc", "account", "bo id")):
        for ref_id in _extract_email_reference_ids(email_body):
            for variant in (ref_id, ref_id.upper(), ref_id.lower()):
                hit = _attempt(variant, stage="email_reference_id", formula=None)
                if hit:
                    return hit

    # ── Stage 2: Curated Indian standard financial pattern sweep ───────────
    for f in STANDARD_INDIAN_FORMULAS:
        hit = _attempt(evaluate_formula(f, tokens), stage="indian_standard_sweep", formula=f)
        if hit:
            return hit

    # Still locked -> return structured info for inline manual unlock prompt (Stage 3)
    return None, {
        "was_encrypted": True,
        "unlocked": False,
        "stage": "locked",
        "formula": None,
        "hint": hint,
        "sender_domain": sender_domain,
        "filename": filename,
    }
