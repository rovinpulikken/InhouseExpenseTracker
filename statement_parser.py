import pandas as pd
import io
import re
import pdfplumber
import mimetypes
import json
import datetime

def parse_icici_statement(file_bytes, filename):
    """
    Parses ICICI Direct Portfolio Statement (CSV, Excel, or PDF).
    Expected columns might include: 'Stock Symbol', 'Quantity', 'Average Price', 'Current Market Price', 'Value'
    Returns a list of dictionaries with standard keys.
    """
    try:
        if filename.lower().endswith('.csv'):
            df = pd.read_csv(io.BytesIO(file_bytes))
        elif filename.lower().endswith(('.xls', '.xlsx')):
            df = pd.read_excel(io.BytesIO(file_bytes))
        elif filename.lower().endswith('.pdf'):
            # Parse PDF using pdfplumber
            all_rows = []
            with pdfplumber.open(io.BytesIO(file_bytes)) as pdf:
                last_col_names = None
                for page in pdf.pages:
                    tables = page.extract_tables()
                    for table in tables:
                        if not table or len(table) < 2: continue
                        
                        # Check if this table looks like an investment holdings table
                        header = [str(c).lower().replace('\n', ' ') for c in table[0] if c]
                        
                        # If the table starts with recognized headers, grab them
                        if any('quantity' in h for h in header) and any('value' in h for h in header):
                            last_col_names = [str(c).replace('\n', ' ') for c in table[0]]
                            start_idx = 1
                        elif last_col_names:
                            # It's a continuation table on the next page
                            start_idx = 0
                        else:
                            continue
                            
                        for row in table[start_idx:]:
                            if not row or len(row) != len(last_col_names): continue
                            row_dict = dict(zip(last_col_names, row))
                            all_rows.append(row_dict)
            if not all_rows:
                return []
            df = pd.DataFrame(all_rows)
        else:
            raise Exception("Unsupported file format.")

        # Basic cleanup: remove unnamed columns and completely empty rows
        df = df.loc[:, ~df.columns.str.contains('^Unnamed')]
        df = df.dropna(how='all')
        
        parsed_data = []
        # Fallback heuristic if columns are completely unexpected
        col_mapping = {
            'symbol': next((c for c in df.columns if any(x in str(c).lower() for x in ['stock code', 'name', 'symbol', 'scheme', 'instrument', 'particular'])), None),
            'quantity': next((c for c in df.columns if any(x in str(c).lower() for x in ['quantity', 'qty', 'unit', 'balance'])), None),
            'avg_price': next((c for c in df.columns if any(x in str(c).lower() for x in ['average', 'avg price', 'cost'])), None),
            'total_cost': next((c for c in df.columns if 'total' in str(c).lower() and 'cost' in str(c).lower()), None),
            'cmp': next((c for c in df.columns if any(x in str(c).lower() for x in ['current value', 'cmp', 'market value'])), None),
            'category': next((c for c in df.columns if any(x in str(c).lower() for x in ['asset class', 'category', 'type'])), None),
            'platform': next((c for c in df.columns if any(x in str(c).lower() for x in ['platform', 'broker'])), None),
            'investment_amount': next((c for c in df.columns if any(x in str(c).lower() for x in ['invested amount', 'investment amount', 'amount'])), None),
            'year_invested': next((c for c in df.columns if any(x in str(c).lower() for x in ['year'])), None),
            'market_cap': next((c for c in df.columns if any(x in str(c).lower() for x in ['market cap'])), None),
            'sector_segment': next((c for c in df.columns if any(x in str(c).lower() for x in ['sector', 'theme'])), None)
        }

        for _, row in df.iterrows():
            # Skip rows where symbol or quantity is essentially null
            if not col_mapping['symbol'] or not col_mapping['quantity']: continue
            
            symbol_val = row.get(col_mapping['symbol'])
            if pd.isna(symbol_val): continue

            # Clean and parse quantity and price
            qty_val = str(row.get(col_mapping['quantity'], 0)).replace(',', '')
            avg_price_val = str(row.get(col_mapping['avg_price'], 0)).replace(',', '')
            total_cost_val = str(row.get(col_mapping['total_cost'], 0)).replace(',', '')
            cmp_val = str(row.get(col_mapping['cmp'], 0)).replace(',', '')
            
            try:
                qty = float(qty_val) if qty_val.strip() else 0.0
                curr_val = float(cmp_val) if cmp_val.strip() else 0.0
                
                avg_price = 0.0
                if col_mapping['avg_price']:
                    avg_price = float(avg_price_val) if avg_price_val.strip() else 0.0
                elif col_mapping['total_cost']:
                    tc = float(total_cost_val) if total_cost_val.strip() else 0.0
                    avg_price = (tc / qty) if qty > 0 else 0.0
                    
            except ValueError:
                continue

            # Skip header repeats or invalid rows
            if qty <= 0: continue

            # Determine Platform and Type
            platform = "ICICI Direct"
            asset_type = "Equity" # Default
            if col_mapping['category'] and not pd.isna(row.get(col_mapping['category'])):
                cat_val = str(row.get(col_mapping['category'])).lower()
                if 'mutual fund' in cat_val or 'mf' in cat_val:
                    asset_type = "Mutual Funds"
                elif 'bond' in cat_val or 'deposit' in cat_val or 'fd' in cat_val:
                    asset_type = "Deposits"
            
            # Simple fallback detection based on symbol name
            elif 'mf' in str(symbol_val).lower() or 'fund' in str(symbol_val).lower():
                asset_type = "Mutual Funds"

            parsed_data.append({
                "type": asset_type,
                "platform": str(row.get(col_mapping['platform'], platform)).strip() if col_mapping.get('platform') and pd.notna(row.get(col_mapping['platform'])) else platform,
                "amount": float(str(row.get(col_mapping['investment_amount'], 0)).replace(',','')) if col_mapping.get('investment_amount') and pd.notna(row.get(col_mapping['investment_amount'])) else round(qty * avg_price, 2),
                "year_invested": int(row.get(col_mapping['year_invested'], datetime.datetime.now().year)) if col_mapping.get('year_invested') and pd.notna(row.get(col_mapping['year_invested'])) else datetime.datetime.now().year,
                "units": round(qty, 4),
                "avg_buy_price": round(avg_price, 2),
                "current_value": round(qty * curr_val, 2) if col_mapping['cmp'] and not ('value' in str(col_mapping['cmp']).lower() and 'current' in str(col_mapping['cmp']).lower()) else curr_val,
                "market_cap": str(row.get(col_mapping['market_cap'], "Unknown")).strip() if col_mapping.get('market_cap') and pd.notna(row.get(col_mapping['market_cap'])) else "Unknown",
                "sector_segment": str(row.get(col_mapping['sector_segment'], "Unknown")).strip() if col_mapping.get('sector_segment') and pd.notna(row.get(col_mapping['sector_segment'])) else "Unknown",
                "name_or_symbol": str(symbol_val).strip()
            })

        return parsed_data
    except Exception as e:
        raise Exception(f"Failed to parse ICICI statement: {str(e)}")


def parse_anand_rathi_statement(file_bytes, filename):
    """
    Parses Anand Rathi Wealth Statement (CSV or Excel).
    Similar heuristic extraction as ICICI, adjusted for typical Anand Rathi column names.
    """
    try:
        if filename.lower().endswith('.csv'):
            df = pd.read_csv(io.BytesIO(file_bytes))
        elif filename.lower().endswith(('.xls', '.xlsx')):
            df = pd.read_excel(io.BytesIO(file_bytes))
        elif filename.lower().endswith('.pdf'):
            all_rows = []
            with pdfplumber.open(io.BytesIO(file_bytes)) as pdf:
                last_col_names = None
                for page in pdf.pages:
                    tables = page.extract_tables()
                    for table in tables:
                        if not table or len(table) < 2: continue
                        
                        # Grab headers from the very first table we encounter
                        if not last_col_names:
                            last_col_names = [str(c).replace('\n', ' ') for c in table[0]]
                            start_idx = 1
                        else:
                            # Check if this table repeats the headers
                            current_headers = [str(c).replace('\n', ' ') for c in table[0]]
                            if current_headers == last_col_names:
                                start_idx = 1
                            else:
                                start_idx = 0
                                
                        for row in table[start_idx:]:
                            if not row or len(row) != len(last_col_names): continue
                            all_rows.append(dict(zip(last_col_names, row)))
            if not all_rows:
                return []
            df = pd.DataFrame(all_rows)
        else:
            raise Exception("Unsupported file format.")

        df = df.loc[:, ~df.columns.str.contains('^Unnamed')]
        df = df.dropna(how='all')

        parsed_data = []
        col_mapping = {
            'symbol': next((c for c in df.columns if any(x in str(c).lower() for x in ['stock code', 'name', 'symbol', 'scheme', 'instrument', 'particular'])), None),
            'quantity': next((c for c in df.columns if any(x in str(c).lower() for x in ['quantity', 'qty', 'unit', 'balance'])), None),
            'avg_price': next((c for c in df.columns if any(x in str(c).lower() for x in ['average', 'avg price', 'cost'])), None),
            'current_value': next((c for c in df.columns if any(x in str(c).lower() for x in ['current value', 'cmp', 'market value'])), None),
        }
        
        # If headers are missing, default to some standard if possible, else return empty
        if not col_mapping['symbol'] or not col_mapping['quantity']:
             return []

        for _, row in df.iterrows():
            symbol_val = row.get(col_mapping['symbol'])
            if pd.isna(symbol_val): continue

            qty_val = str(row.get(col_mapping['quantity'], 0)).replace(',', '')
            avg_price_val = str(row.get(col_mapping['avg_price'], 0)).replace(',', '')
            curr_val_str = str(row.get(col_mapping['current_value'], 0)).replace(',', '')

            try:
                qty = float(qty_val) if qty_val.strip() else 0.0
                avg_price = float(avg_price_val) if avg_price_val.strip() else 0.0
                curr_val = float(curr_val_str) if curr_val_str.strip() else 0.0
            except ValueError:
                continue

            if qty <= 0: continue

            platform = "Anand Rathi"
            asset_type = "Mutual Funds" # Often MF heavy, adjust based on name
            
            if 'equity' in str(symbol_val).lower():
                asset_type = "Equity"

            parsed_data.append({
                "type": asset_type,
                "platform": platform,
                "amount": round(qty * avg_price, 2) if avg_price > 0 else round(curr_val * 0.9, 2), # Fallback estimate
                "units": round(qty, 4),
                "avg_buy_price": round(avg_price, 2) if avg_price > 0 else 0.0,
                "current_value": round(curr_val, 2),
                "name_or_symbol": str(symbol_val).strip()
            })

        return parsed_data
    except Exception as e:
        raise Exception(f"Failed to parse Anand Rathi statement: {str(e)}")

def _call_gemini_rest(api_key, prompt_text, file_bytes=None, mime_type=None):
    """
    Calls the Gemini REST API using text-only parts.
    All file types are pre-converted to text before sending:
      - PDF: pdfplumber extracts raw text + structured table rows
      - Excel: pandas reads to string
      - CSV/text: UTF-8 decoded directly
    This avoids ALL inline_data / multimodal 400 errors regardless of key tier or model.
    """
    import requests
    import time

    parts = []

    # Image MIME types that must be sent as inline_data (vision mode)
    _IMAGE_MIMES = {'image/jpeg', 'image/png', 'image/webp', 'image/gif',
                    'image/bmp', 'image/tiff', 'image/heic', 'image/heif'}

    if file_bytes and mime_type:
        extracted_text = ''

        if mime_type in _IMAGE_MIMES:
            # Images go as inline_data — Gemini Vision handles OCR
            import base64
            b64 = base64.b64encode(file_bytes).decode('utf-8')
            parts.append({
                'inline_data': {
                    'mime_type': mime_type,
                    'data': b64
                }
            })
            extracted_text = None  # no text extraction for images

        elif 'pdf' in mime_type:
            # Extract all text and table data from the PDF using pdfplumber
            try:
                with pdfplumber.open(io.BytesIO(file_bytes)) as pdf:
                    sections = []
                    for page_num, page in enumerate(pdf.pages, 1):
                        # Raw text
                        raw = page.extract_text()
                        if raw and raw.strip():
                            sections.append(f"--- Page {page_num} ---\n{raw.strip()}")
                        # Structured tables (often more accurate for bank statements)
                        for table in (page.extract_tables() or []):
                            if table:
                                rows = [
                                    '\t'.join(str(c).strip() if c else '' for c in row)
                                    for row in table if any(c for c in row)
                                ]
                                if rows:
                                    sections.append('\n'.join(rows))
                    extracted_text = '\n\n'.join(sections)
            except Exception as e:
                extracted_text = f'[PDF extraction error: {e}]'

        elif mime_type in (
            'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
            'application/vnd.ms-excel'
        ):
            try:
                df = pd.read_excel(io.BytesIO(file_bytes))
                extracted_text = df.to_string(index=False)
            except Exception:
                extracted_text = file_bytes.decode('utf-8', errors='ignore')

        else:
            # CSV, plain text, or unknown
            extracted_text = file_bytes.decode('utf-8', errors='ignore')

        if extracted_text is not None and extracted_text.strip():
            # Cap at 60k chars to stay within token limits
            parts.append({'text': extracted_text[:60000]})

    parts.append({'text': prompt_text})

    payload = {
        'contents': [{
            'role': 'user',
            'parts': parts
        }]
    }

    models_to_try = ['gemini-3.5-flash']
    max_retries = 5
    last_error = None
    
    for model in models_to_try:
        url = f'https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={api_key}'
        for attempt in range(max_retries):
            try:
                response = requests.post(url, json=payload, timeout=120)
                if response.status_code == 200:
                    result = response.json()
                    raw_text = result['candidates'][0]['content']['parts'][0]['text'].strip()
                    # Strip markdown code fences if present
                    raw_text = re.sub(r'```json\s*', '', raw_text)
                    raw_text = re.sub(r'```\s*', '', raw_text)
                    return raw_text.strip()
                
                err_msg = f"{response.status_code} {response.reason}. {response.json()}"
                if response.status_code in [503, 429]:
                    if attempt < max_retries - 1:
                        time.sleep(2 ** attempt)
                        continue
                        
                last_error = Exception(err_msg)
                print(f"Model {model} failed on attempt {attempt+1}: {err_msg}")
                break # Try next model if retries exhausted or non-transient error
            except Exception as e:
                last_error = e
                err_str = str(e)
                print(f"Model {model} failed on attempt {attempt+1}: {err_str}")
                if "503" in err_str or "429" in err_str or "UNAVAILABLE" in err_str:
                    if attempt < max_retries - 1:
                        time.sleep(2 ** attempt)
                        continue
                break
                
    if last_error:
        raise last_error


def decrypt_pdf_bytes(file_bytes, pdf_password="", extra_passwords=None):
    """
    Decrypt a password-protected PDF using one or more candidate passwords.
    Returns original bytes unchanged if the PDF is not encrypted.
    Raises ValueError if encrypted and none of the candidate passwords succeed.
    """
    import pypdf

    candidates = []
    for p in ([pdf_password] + list(extra_passwords or [])):
        p_str = str(p or "").strip()
        if p_str and p_str not in candidates:
            candidates.append(p_str)
    # Also try empty string for owner-only encrypted PDFs
    candidates.append("")

    try:
        reader = pypdf.PdfReader(io.BytesIO(file_bytes))
    except Exception:
        return file_bytes

    if not reader.is_encrypted:
        return file_bytes

    for pwd in candidates:
        try:
            res = reader.decrypt(pwd)
            if res != 0:
                writer = pypdf.PdfWriter()
                for page in reader.pages:
                    writer.add_page(page)
                out = io.BytesIO()
                writer.write(out)
                return out.getvalue()
        except Exception:
            continue

    raise ValueError("PDF is password-protected and could not be unlocked with your saved Bank or CAS PDF passwords.")


def _convert_excel_bytes_to_text(file_bytes: bytes, filename: str) -> bytes:
    """
    Convert .xlsx / .xls workbooks into clean plain-text CSV blocks (all sheets)
    because Gemini REST API inline_data rejects Office spreadsheet MIME types.
    """
    try:
        sheets = pd.read_excel(io.BytesIO(file_bytes), sheet_name=None)
        blocks = [f"=== EXCEL FILE: {filename} ==="]
        for s_name, s_df in (sheets or {}).items():
            if s_df is None or s_df.empty:
                continue
            s_df = s_df.dropna(how="all").dropna(axis=1, how="all")
            if s_df.empty:
                continue
            blocks.append(f"\n--- SHEET: {s_name} ---")
            blocks.append(s_df.head(500).to_csv(index=False))
        return "\n".join(blocks).encode("utf-8")
    except Exception:
        return file_bytes


def parse_investment_with_gemini(file_bytes, filename, api_key, pdf_password="", extra_passwords=None):
    """
    Parses any investment statement, CAS PDF, contract note, SIP allotment, Excel wealth report,
    or dividend email using Gemini REST API (no SDK dependency). Supports encrypted PDFs.
    """
    fl = filename.lower()
    if fl.endswith(('.xlsx', '.xls')):
        file_bytes = _convert_excel_bytes_to_text(file_bytes, filename)
        mime_type = 'text/plain'
    else:
        mime_type, _ = mimetypes.guess_type(filename)
        if not mime_type:
            if fl.endswith('.csv'):    mime_type = 'text/csv'
            elif fl.endswith('.txt'):  mime_type = 'text/plain'
            elif fl.endswith('.pdf'):  mime_type = 'application/pdf'
            elif fl.endswith(('.jpg', '.jpeg')): mime_type = 'image/jpeg'
            elif fl.endswith('.png'):  mime_type = 'image/png'
            elif fl.endswith('.webp'): mime_type = 'image/webp'
            elif fl.endswith('.bmp'):  mime_type = 'image/bmp'
            elif fl.endswith(('.tif', '.tiff')): mime_type = 'image/tiff'
            elif fl.endswith('.gif'):  mime_type = 'image/gif'
            elif fl.endswith('.heic'): mime_type = 'image/heic'
            else: mime_type = 'application/octet-stream'

    if fl.endswith('.pdf'):
        file_bytes = decrypt_pdf_bytes(file_bytes, pdf_password=pdf_password, extra_passwords=extra_passwords)

    prompt = """
You are an expert Indian financial AI assistant. Your task is to extract investment holdings, SIP/STP/SWP allotments, BSE/NSE daily trade alerts & funds/securities balance notices, broker contract notes, Mutual Fund AMC statements of account, Link Intime/RTA dividend or corporate action advices, RBI Retail Direct/SGB/bond advices, FD/NPS/EPF/ULIP statements from the provided document or email.
The document may be a CAS/NSDL/CDSL PDF, CSV, Excel file, email text, or image. Extract the data into a strict JSON list of dictionaries.

Each dictionary MUST have the following keys and data types:
- "name_or_symbol": (string) The name of the stock, mutual fund scheme, ETF, bond, FD, or asset.
- "type": (string) One of: "Equity", "Mutual Funds", "Deposits", "Gold / SGB", "NPS / EPF / PPF", "Bonds / G-Sec", "Structured Products / MLD", "PMS / AIF", "ULIP / Insurance", "Alternative Asset".
- "platform": (string) The wealth agency, exchange, broker, AMC, RTA, or bank (e.g. "Anand Rathi", "ICICI Direct", "ICICI Prudential", "ICICI Wealth", "Zerodha", "Groww", "CAMS", "KFintech", "NSDL", "CDSL", "NSE", "BSE", "Motilal Oswal", "Nuvama", "360 ONE", "Kotak Wealth", "HDFC Securities", "NJ Wealth", "SBI MF", "PPFAS", "RBI Retail Direct", "EPFO"). If unknown, use "Generic Broker".
- "record_kind": (string) One of:
    * "snapshot" — full holding balance from a CAS, Demat, or portfolio valuation statement
    * "trade" — a single BUY, SELL, or SIP allotment / redemption confirmation
    * "dividend" — a dividend or interest credit payout advice
- "action": (string) One of: "HOLD", "BUY", "SELL", "SIP", "DIVIDEND".
- "trade_date": (string) Relevant date or statement as-of date in "YYYY-MM-DD" format (empty string if unknown). IMPORTANT: Indian financial statements use DD/MM/YYYY or DD-MM-YYYY (Day FIRST, Month SECOND) — e.g. "12/10/2026" is 12 October 2026 -> output "2026-10-12" (NEVER "2026-12-10").
- "isin": (string) 12-character ISIN code (e.g. "INF879O01027") if present, else "".
- "folio_number": (string) Folio or account/demat number if present, else "".
- "amount": (float) Total invested amount / cost / trade value / dividend amount.
- "units": (float) Total quantity or units held (or units bought/allotted for trades).
- "avg_buy_price": (float) Average purchase price or NAV / execution price.
- "current_value": (float) TOTAL current market value (for snapshots: multiply units by NAV/CMP if only per-unit price is given; for trades: set equal to amount if current value is not listed).

Rules:
1. Return ONLY the JSON array. No markdown, no explanations.
2. If any numeric value is missing, use 0.0.
3. Clean all numbers (remove commas, currency symbols like ₹ or Rs.).
4. Skip promotional emails or zero-value summary header rows.
"""
    raw_text = _call_gemini_rest(api_key, prompt, file_bytes=file_bytes, mime_type=mime_type)
    parsed_json = json.loads(raw_text)
    if not isinstance(parsed_json, list):
        raise ValueError("Gemini did not return a valid JSON list.")
    from config import normalize_indian_date_str
    for item in parsed_json:
        if isinstance(item, dict) and item.get("trade_date"):
            norm = normalize_indian_date_str(item["trade_date"])
            if norm:
                item["trade_date"] = norm
    return parsed_json


def identify_and_parse_statement(file_bytes, filename, api_key=None, pdf_password="", extra_passwords=None):
    """
    Attempts to identify the statement type and route to the correct parser.
    Uses Gemini API if the key is provided, falling back to heuristics.
    """
    parsed_data = None
    if api_key:
        try:
            parsed_data = parse_investment_with_gemini(
                file_bytes, filename, api_key,
                pdf_password=pdf_password, extra_passwords=extra_passwords,
            )
        except Exception as e:
            print(f"Gemini parsing failed: {e}. Falling back to heuristic parsers.")

    if not parsed_data:
        filename_lower = filename.lower()
        if 'icici' in filename_lower or 'idirect' in filename_lower:
            parsed_data = parse_icici_statement(file_bytes, filename)
        elif 'rathi' in filename_lower or 'anand' in filename_lower:
            parsed_data = parse_anand_rathi_statement(file_bytes, filename)
        else:
            # Generic fallback: try ICICI parser heuristics as a best effort
            try:
                parsed_data = parse_icici_statement(file_bytes, filename)
            except:
                parsed_data = parse_anand_rathi_statement(file_bytes, filename)

    # Post-processing: Programmatically verify and fix `current_value` calculation
    if parsed_data:
        for item in parsed_data:
            val = float(item.get("current_value", 0.0))
            avg_price = float(item.get("avg_buy_price", 0.0))
            units = float(item.get("units", 0.0))
            
            # If the current_value is suspiciously close to the unit average buy price (and units > 1),
            # the parser likely extracted the Current Market Price (per unit) instead of the total value.
            if val > 0 and units > 1 and avg_price > 0:
                # If val is within 100x of avg_price, but total investment is much larger, it's a unit price.
                if 0.05 * avg_price < val < 20.0 * avg_price: 
                    # It's highly likely to be the CMP per unit. Multiply by units to get total value.
                    item["current_value"] = round(val * units, 2)
                    
    return parsed_data

def parse_expense_statement_with_gemini(file_bytes, filename, api_key, pdf_password="", extra_passwords=None):
    """
    Parses unstructured bank/credit card statements into Expense/Income records using Gemini REST API.
    CR entries that are credit card bill payments/settlements are excluded — they are debt settlements,
    not expenses or income, and must not be double-counted.
    """
    # Determine MIME type (convert Excel workbooks to text/plain so Gemini REST API accepts them)
    fl = filename.lower()
    if fl.endswith(('.xlsx', '.xls')):
        file_bytes = _convert_excel_bytes_to_text(file_bytes, filename)
        mime_type = 'text/plain'
    else:
        mime_type, _ = mimetypes.guess_type(filename)
        if not mime_type:
            if fl.endswith('.csv'):    mime_type = 'text/csv'
            elif fl.endswith('.txt'):  mime_type = 'text/plain'
            elif fl.endswith('.pdf'):  mime_type = 'application/pdf'
            elif fl.endswith(('.jpg', '.jpeg')): mime_type = 'image/jpeg'
            elif fl.endswith('.png'):  mime_type = 'image/png'
            elif fl.endswith('.webp'): mime_type = 'image/webp'
            elif fl.endswith('.bmp'):  mime_type = 'image/bmp'
            elif fl.endswith(('.tif', '.tiff')): mime_type = 'image/tiff'
            elif fl.endswith('.gif'):  mime_type = 'image/gif'
            elif fl.endswith('.heic'): mime_type = 'image/heic'
            else: mime_type = 'application/octet-stream'

    if fl.endswith('.pdf'):
        file_bytes = decrypt_pdf_bytes(file_bytes, pdf_password=pdf_password, extra_passwords=extra_passwords)

    prompt = """
You are an expert financial AI assistant. Your task is to extract transactions from the provided bank or credit card statement.
The document may be a PDF, CSV, Excel file, or a PHOTO / SCREENSHOT of a statement, receipt, or bill.
If given an image, use OCR to read all visible text and extract the transactions.

Each dictionary MUST have the following keys:
- "date": (string) Transaction date strictly converted to "YYYY-MM-DD" format. CRITICAL INDIAN DATE FORMAT RULE: Indian bank statements, credit card bills, UPI screenshots, and receipts use DD/MM/YYYY or DD-MM-YYYY (DAY FIRST, MONTH SECOND). For example, "12/10/2026" or "12-10-26" means 12 October 2026 -> output "2026-10-12" (NOT "2026-12-10"). Always check the statement period/header dates if shown to confirm DD/MM/YYYY order.
- "description": (string) Cleaned transaction description. Keep the merchant name, remove transaction IDs.
- "amount": (float) The transaction amount as a positive number.
- "transaction_type": (string) MUST be either "Expense" or "Income".
- "category": (string) One of: "Dining & Swiggy/Zomato", "Groceries & Provisions", "Transportation & Fuel", "Shopping & Apparel", "Utilities (Electricity/Water/Gas)", "Rent & Housing", "Healthcare & Medical", "Salary", "Refund", "Interest Income", "Miscellaneous".

CRITICAL RULES — read carefully:
1. Return ONLY the JSON array. No markdown, no explanations.
2. Amounts must be clean positive floats (no commas or currency symbols).
3. SKIP any transaction that is a credit card bill payment or settlement.
   These appear as "CR" (credit) entries with descriptions like:
   "Payment received", "Bill payment", "Credit card payment", "Payment - thank you",
   "Auto debit", "NEFT payment", "UPI payment to card", or any CR entry that clears dues.
   These are NOT expenses or income — they are debt settlements. Do NOT include them.
4. DR (Debit) entries = money spent = "Expense".
5. Genuine CR (Credit) entries that are real income = "Income":
   salary credits, refunds from merchants, interest credited, cashback.
"""
    raw_text = _call_gemini_rest(api_key, prompt, file_bytes=file_bytes, mime_type=mime_type)
    parsed_json = json.loads(raw_text)
    if not isinstance(parsed_json, list):
        raise ValueError("Gemini did not return a valid JSON list.")

    # Post-processing safety net: drop any CR-payment rows Gemini may have still included.
    # These are characterised by payment-like keywords in the description.
    PAYMENT_KEYWORDS = (
        'payment received', 'bill payment', 'credit card payment', 'payment - thank you',
        'payment thank you', 'auto debit', 'autopay', 'neft payment', 'payment to card',
        'card payment', 'outstanding payment', 'min amt due', 'minimum due',
        'total amount due', 'amount due',
    )
    from config import normalize_indian_date_str
    filtered = []
    for row in parsed_json:
        desc = str(row.get('description', '')).lower().strip()
        # Drop rows whose description matches a known credit card payment pattern
        if any(kw in desc for kw in PAYMENT_KEYWORDS):
            continue
        if isinstance(row, dict) and row.get("date"):
            norm_dt = normalize_indian_date_str(row["date"])
            if norm_dt:
                row["date"] = norm_dt
        filtered.append(row)

    return filtered
