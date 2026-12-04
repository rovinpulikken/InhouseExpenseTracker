import datetime
from typing import Tuple, List, Optional

# Standard Expense Categories for Indian Households
EXPENSE_CATEGORIES = [
    "Groceries & Provisions",
    "Vegetables & Fruits",
    "Milk & Dairy",
    "Utilities (Electricity/Water/Gas)",
    "Rent & Housing",
    "Dining & Swiggy/Zomato",
    "Transportation & Fuel",
    "Healthcare & Medicines",
    "Education & Books",
    "Entertainment & OTT",
    "Shopping & Apparel",
    "Insurance & Investments",
    "Domestic Help & Services",
    "Maintenance & Repairs",
    "Miscellaneous"
]

# Debt & Liabilities Categories
DEBT_CATEGORIES = [
    "Housing Loan / Mortgage",
    "Loans for Investment",
    "Education / Student Loans",
    "Credit Card Debt",
    "Auto / Car Loans",
    "Personal Loans",
    "Buy Now, Pay Later",
    "Peer-to-Peer / Family Loans",
    "Tax Liabilities",
    "Overdraft / Line of Credit",
    "Other Debt / Liability"
]

# Append debt categories to standard expense categories so they appear in Budget Planner
EXPENSE_CATEGORIES.extend(DEBT_CATEGORIES)

# Logical grouping of categories for Budget & Goals display
CATEGORY_GROUPS = {
    "🥬 Food & Kitchen": [
        "Groceries & Provisions", "Vegetables & Fruits",
        "Milk & Dairy", "Dining & Swiggy/Zomato"
    ],
    "🏠 Home & Utilities": [
        "Rent & Housing", "Utilities (Electricity/Water/Gas)",
        "Domestic Help & Services", "Maintenance & Repairs"
    ],
    "🚗 Transport & Travel": ["Transportation & Fuel"],
    "🎓 Education & Growth": ["Education & Books"],
    "🏥 Health & Wellness": [
        "Healthcare & Medicines", "Insurance & Investments"
    ],
    "🎭 Lifestyle & Leisure": [
        "Entertainment & OTT", "Shopping & Apparel"
    ],
    "🗂 Other": ["Miscellaneous"],
    "💳 Debt & Liabilities": DEBT_CATEGORIES,
}

GROUP_COLOURS = {
    "🥬 Food & Kitchen": "#34d399",
    "🏠 Home & Utilities": "#38bdf8",
    "🚗 Transport & Travel": "#fbbf24",
    "🎓 Education & Growth": "#a78bfa",
    "🏥 Health & Wellness": "#f472b6",
    "🎭 Lifestyle & Leisure": "#fb923c",
    "🗂 Other": "#94a3b8",
    "💳 Debt & Liabilities": "#ef4444",
}


def get_indian_fy(dt: datetime.date) -> str:
    """
    Returns the Indian Financial Year string (e.g. 'FY 2024-25') for a given date.
    Indian FY starts on April 1st and ends on March 31st of the following calendar year.
    """
    if dt.month >= 4:
        start_year = dt.year
        end_year = dt.year + 1
    else:
        start_year = dt.year - 1
        end_year = dt.year

    return f"FY {start_year}-{str(end_year)[-2:]}"

def get_indian_quarter(dt: datetime.date) -> Tuple[str, str]:
    """
    Returns (Quarter_Code, Quarter_Label) for Indian Financial Year:
    Q1: Apr - Jun
    Q2: Jul - Sep
    Q3: Oct - Dec
    Q4: Jan - Mar
    """
    m = dt.month
    if 4 <= m <= 6:
        return ("Q1", "Q1 (Apr - Jun)")
    elif 7 <= m <= 9:
        return ("Q2", "Q2 (Jul - Sep)")
    elif 10 <= m <= 12:
        return ("Q3", "Q3 (Oct - Dec)")
    else:
        return ("Q4", "Q4 (Jan - Mar)")

def get_indian_half_year(dt: datetime.date) -> Tuple[str, str]:
    """
    Returns (Half_Code, Half_Label) for Indian Financial Year:
    H1: Apr - Sep
    H2: Oct - Mar
    """
    m = dt.month
    if 4 <= m <= 9:
        return ("H1", "H1 (Apr - Sep)")
    else:
        return ("H2", "H2 (Oct - Mar)")

def format_inr(amount: float) -> str:
    """
    Formats a numeric amount into Indian Currency notation (e.g. ₹ 1,50,000.00).
    """
    if amount is None:
        return "₹ 0.00"
    
    is_negative = amount < 0
    amount = abs(amount)
    
    s, *d = f"{amount:.2f}".split(".")
    r = []
    for i, c in enumerate(reversed(s)):
        if i == 3 or (i > 3 and (i - 3) % 2 == 0):
            r.append(",")
        r.append(c)
    
    formatted = "".join(reversed(r))
    dec = d[0] if d else "00"
    prefix = "-₹ " if is_negative else "₹ "
    return f"{prefix}{formatted}.{dec}"

def format_inr_short(amount: float) -> str:
    """
    Formats amount in Thousands (K) or Lakhs (L) for clean UI metrics.
    """
    if amount is None or amount == 0:
        return "₹ 0"
    
    abs_amt = abs(amount)
    sign = "-" if amount < 0 else ""
    
    if abs_amt >= 10000000: # 1 Crore
        return f"{sign}₹ {abs_amt/10000000:.2f} Cr"
    elif abs_amt >= 100000: # 1 Lakh
        return f"{sign}₹ {abs_amt/100000:.2f} L"
    elif abs_amt >= 1000: # 1 Thousand
        return f"{sign}₹ {abs_amt/1000:.1f} K"
    else:
        return f"{sign}₹ {abs_amt:.0f}"

def format_month_label(month_year_str: str) -> str:
    """
    Formats 'YYYY-MM' strings (e.g. '2024-05') into human-readable labels like 'May 2024 (2024-05)'.
    """
    if not month_year_str or not isinstance(month_year_str, str):
        return str(month_year_str)
    if "All" in month_year_str:
        return month_year_str
    try:
        dt = datetime.datetime.strptime(month_year_str.strip(), "%Y-%m")
        return f"{dt.strftime('%B %Y')} ({month_year_str.strip()})"
    except Exception:
        return month_year_str


def parse_indian_date(raw_date) -> Optional[datetime.date]:
    """
    Unambiguously parse transaction dates with Indian DD/MM/YYYY priority while
    preserving ISO YYYY-MM-DD strings strictly as Year-Month-Day across pandas 2.x/3.x.

    Examples:
      - '2026-10-12'   -> 2026-10-12 (12 Oct 2026, NEVER flipped to Dec 10)
      - '12/10/2026'   -> 2026-10-12 (12 Oct 2026, DD/MM/YYYY)
      - '12-10-2026'   -> 2026-10-12 (12 Oct 2026, DD-MM-YYYY)
      - '12.10.26'     -> 2026-10-12 (12 Oct 2026, DD.MM.YY)
      - '12 Oct 2026'  -> 2026-10-12
      - 'Oct 12, 2026' -> 2026-10-12
    """
    import re
    import pandas as pd

    if raw_date is None:
        return None
    if isinstance(raw_date, datetime.datetime):
        return raw_date.date()
    if isinstance(raw_date, datetime.date):
        return raw_date
    try:
        if pd.isna(raw_date):
            return None
    except Exception:
        pass

    s = str(raw_date).strip()
    if not s or s.lower() in ("nat", "nan", "none", "null"):
        return None

    # 1. Strict ISO YYYY-MM-DD / YYYY/MM/DD (with optional time component)
    m_iso = re.match(r"^(\d{4})[-/](\d{1,2})[-/](\d{1,2})(?:[T\s].*)?$", s)
    if m_iso:
        y, mo, d = int(m_iso.group(1)), int(m_iso.group(2)), int(m_iso.group(3))
        try:
            return datetime.date(y, mo, d)
        except ValueError:
            # Handle rare swapped YYYY-DD-MM if month > 12 and day <= 12
            if mo > 12 and d <= 12:
                try:
                    return datetime.date(y, d, mo)
                except ValueError:
                    pass
            return None

    # 2. Numeric DD/MM/YYYY, DD-MM-YYYY, DD.MM.YYYY, DD/MM/YY (Indian day-first!)
    m_dmy = re.match(r"^(\d{1,2})[/\-.](\d{1,2})[/\-.](\d{2}|\d{4})(?:[T\s].*)?$", s)
    if m_dmy:
        p1, p2, y = int(m_dmy.group(1)), int(m_dmy.group(2)), int(m_dmy.group(3))
        if y < 100:
            y = 2000 + y if y < 70 else 1900 + y
        # Indian standard: p1 = day, p2 = month
        if 1 <= p2 <= 12 and 1 <= p1 <= 31:
            try:
                return datetime.date(y, p2, p1)
            except ValueError:
                pass
        # Fallback if clearly US MM/DD/YYYY (e.g. 10/25/2026 where p2 > 12)
        if 1 <= p1 <= 12 and 1 <= p2 <= 31:
            try:
                return datetime.date(y, p1, p2)
            except ValueError:
                pass
        return None

    # 3. Named-month formats (strip ordinals like '12th Oct 2026' -> '12 Oct 2026')
    s_clean = re.sub(r"\b(\d{1,2})(?:st|nd|rd|th)\b", r"\1", s, flags=re.IGNORECASE)
    s_clean = re.sub(r"\s+", " ", s_clean).strip()
    for fmt in (
        "%d %b %Y", "%d-%b-%Y", "%d/%b/%Y",
        "%d %B %Y", "%d-%B-%Y", "%d/%B/%Y",
        "%d %b %y", "%d-%b-%y", "%d/%b/%y",
        "%d %B %y", "%d-%B-%y",
        "%b %d, %Y", "%b %d %Y",
        "%B %d, %Y", "%B %d %Y",
        "%d %b, %Y", "%d %B, %Y",
    ):
        try:
            return datetime.datetime.strptime(s_clean, fmt).date()
        except ValueError:
            continue

    # 4. Final fallback for RFC-2822 / exotic timestamps (day-first)
    try:
        dt = pd.to_datetime(s_clean, dayfirst=True, errors="coerce")
        if pd.notna(dt):
            return dt.date()
    except Exception:
        pass
    return None


def normalize_indian_date_str(raw_date, fallback: str = "") -> str:
    """Parse any Indian/ISO date string and return canonical 'YYYY-MM-DD' (or fallback)."""
    dt = parse_indian_date(raw_date)
    return dt.isoformat() if dt is not None else fallback

