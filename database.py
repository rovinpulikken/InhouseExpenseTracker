import os
import sqlite3
import datetime
import hashlib
import secrets
import re
import base64
import json
import math
import threading
import time
import urllib.parse
import urllib.request
import urllib.error
from typing import List, Dict, Any, Optional, Tuple
import pandas as pd
from config import get_indian_fy, get_indian_quarter, EXPENSE_CATEGORIES
from crypto_utils import encrypt_secret, decrypt_secret

SENSITIVE_USER_FIELDS = ("gemini_api_key", "imap_app_password", "pdf_password", "cas_pdf_password", "pan_number")

DB_DIR = os.path.join(os.path.dirname(__file__), "data")
DB_PATH = os.path.join(DB_DIR, "expenses.db")


class TursoTransportError(Exception):
    """Raised on Turso network, HTTP 5xx/4xx, auth, or malformed-envelope failures."""


class TursoQueryError(Exception):
    """Raised on SQL-level errors cleanly reported by Turso (should not disable Turso globally)."""


class TursoResultSet:
    """Lightweight ResultSet compatible with LibSQLCursorWrapper."""

    def __init__(
        self,
        columns: Tuple[str, ...],
        rows: List[Tuple[Any, ...]],
        rows_affected: int = 0,
        last_insert_rowid: Optional[int] = None,
    ):
        self.columns = columns
        self.rows = rows
        self.rows_affected = rows_affected
        self.last_insert_rowid = last_insert_rowid


def _encode_hrana_arg(val: Any) -> Dict[str, Any]:
    """Encode a Python/pandas/numpy parameter into a Hrana v2 JSON value."""
    if val is None:
        return {"type": "null"}
    # Unwrap numpy/pandas scalar types safely
    if hasattr(val, "item") and not isinstance(val, (bytes, bytearray, str)):
        try:
            val = val.item()
        except Exception:
            pass
    try:
        if pd.isna(val):
            return {"type": "null"}
    except Exception:
        pass
    if isinstance(val, bool):
        return {"type": "integer", "value": "1" if val else "0"}
    if isinstance(val, int):
        return {"type": "integer", "value": str(val)}
    if isinstance(val, float):
        if math.isnan(val) or math.isinf(val):
            return {"type": "null"}
        return {"type": "float", "value": val}
    if isinstance(val, (datetime.datetime, datetime.date)):
        return {"type": "text", "value": val.isoformat()}
    if isinstance(val, (bytes, bytearray, memoryview)):
        return {"type": "blob", "base64": base64.b64encode(bytes(val)).decode("ascii")}
    return {"type": "text", "value": str(val)}


def _decode_hrana_value(cell: Any) -> Any:
    """Decode a Hrana v2 JSON cell into a native Python scalar."""
    if not isinstance(cell, dict):
        return cell
    vtype = cell.get("type")
    if vtype == "null" or vtype is None:
        return None
    if vtype == "integer":
        return int(cell["value"])
    if vtype == "float":
        return float(cell["value"])
    if vtype == "text":
        return str(cell["value"])
    if vtype == "blob":
        return base64.b64decode(cell.get("base64", ""))
    return cell.get("value")


def _format_turso_error(exc: Exception) -> str:
    """Return a clear, user-readable message for Turso connection/API errors."""
    if isinstance(exc, KeyError) and exc.args == ("result",):
        return "Turso HTTP API returned a response missing 'result' (unexpected API payload)"
    msg = str(exc).strip()
    return msg if msg else repr(exc)


_TURSO_SESSIONS_LOCK = threading.Lock()
_TURSO_SESSIONS: Dict[Tuple[str, str], Any] = {}


def _get_pooled_requests_session(base_url: str, auth_token: str):
    """Return a thread-safe pooled requests.Session if requests is installed, else None."""
    try:
        import requests
    except ImportError:
        return None
    key = (base_url, auth_token)
    with _TURSO_SESSIONS_LOCK:
        sess = _TURSO_SESSIONS.get(key)
        if sess is None:
            sess = requests.Session()
            sess.headers.update({
                "Authorization": f"Bearer {auth_token}",
                "Content-Type": "application/json",
            })
            _TURSO_SESSIONS[key] = sess
        return sess


class TursoPipelineClient:
    """
    Stateless Hrana-over-HTTP (/v2/pipeline) client for Turso Cloud.
    Avoids legacy /v1/execute bugs (e.g. KeyError: 'result' on HTTP 200 error JSON)
    and reuses a persistent requests.Session pool instead of spawning per-query threads.
    """

    def __init__(self, url: str, auth_token: Optional[str] = None, timeout: Tuple[float, float] = (5.0, 20.0)):
        parsed = urllib.parse.urlparse(url.strip())
        scheme = parsed.scheme or "https"
        if scheme == "libsql":
            scheme = "http" if "tls=0" in parsed.query else "https"
        elif scheme == "wss":
            scheme = "https"
        elif scheme == "ws":
            scheme = "http"

        tok = auth_token
        if not tok and parsed.query:
            for k, v in urllib.parse.parse_qsl(parsed.query):
                if k == "authToken" and v:
                    tok = v
                    break

        path = parsed.path.rstrip("/")
        self.base_url = urllib.parse.urlunparse((scheme, parsed.netloc, path, "", "", "")).rstrip("/")
        self.pipeline_url = f"{self.base_url}/v2/pipeline"
        self.auth_token = tok or ""
        self.timeout = timeout

    @staticmethod
    def _build_stmt(sql: str, params: Any = ()) -> Dict[str, Any]:
        stmt: Dict[str, Any] = {"sql": sql, "want_rows": True}
        if isinstance(params, dict):
            stmt["named_args"] = [
                {"name": str(k).lstrip(":@$"), "value": _encode_hrana_arg(v)}
                for k, v in params.items()
            ]
        elif params:
            stmt["args"] = [_encode_hrana_arg(v) for v in params]
        return stmt

    def _post_pipeline(self, requests_list: List[Dict[str, Any]]) -> Dict[str, Any]:
        payload = {"requests": requests_list}
        sess = _get_pooled_requests_session(self.base_url, self.auth_token)
        if sess is not None:
            try:
                resp = sess.post(self.pipeline_url, json=payload, timeout=self.timeout)
            except Exception as e:
                raise TursoTransportError(f"Connection failed: {e}") from e
            status = resp.status_code
            raw_text = resp.text
        else:
            req = urllib.request.Request(
                self.pipeline_url,
                data=json.dumps(payload).encode("utf-8"),
                headers={
                    "Authorization": f"Bearer {self.auth_token}",
                    "Content-Type": "application/json",
                },
                method="POST",
            )
            try:
                with urllib.request.urlopen(req, timeout=self.timeout[1]) as resp:
                    status = resp.status
                    raw_text = resp.read().decode("utf-8", errors="replace")
            except urllib.error.HTTPError as e:
                status = e.code
                raw_text = e.read().decode("utf-8", errors="replace")
            except Exception as e:
                raise TursoTransportError(f"Connection failed: {e}") from e

        if status < 200 or status >= 300:
            detail = raw_text[:300]
            try:
                err_json = json.loads(raw_text)
                if isinstance(err_json, dict):
                    detail = err_json.get("error") or err_json.get("message") or detail
            except Exception:
                pass
            raise TursoTransportError(f"Server returned HTTP status {status}: {detail}")

        try:
            data = json.loads(raw_text)
        except Exception as e:
            raise TursoTransportError(f"Invalid JSON from Turso: {raw_text[:200]}") from e

        if not isinstance(data, dict) or "results" not in data:
            if isinstance(data, dict):
                err_msg = data.get("error") or data.get("message")
                if err_msg:
                    raise TursoTransportError(f"Turso API error: {err_msg}")
            raise TursoTransportError(f"Unexpected Turso pipeline payload: {raw_text[:200]}")

        return data

    @staticmethod
    def _parse_step_result(res_item: Dict[str, Any]) -> TursoResultSet:
        rtype = res_item.get("type")
        if rtype == "error":
            err = res_item.get("error") or {}
            msg = err.get("message", "Unknown Turso SQL error")
            code = err.get("code") or "UNKNOWN"
            combined = f"{code}: {msg}"
            low = combined.lower()
            if any(k in low for k in ["busy", "locked", "unavailable", "timeout", "500", "502", "503", "504", "429", "gateway", "stream"]):
                raise TursoTransportError(combined)
            raise TursoQueryError(combined)

        if rtype != "ok":
            raise TursoTransportError(f"Unexpected Turso step status: {res_item!r}")

        response = res_item.get("response") or {}
        exec_res = response.get("result")
        if not isinstance(exec_res, dict):
            raise TursoTransportError(f"Turso execute response missing 'result': {res_item!r}")

        cols = tuple((c.get("name") or "") for c in exec_res.get("cols", []))
        rows = [
            tuple(_decode_hrana_value(cell) for cell in row)
            for row in exec_res.get("rows", [])
        ]
        affected = exec_res.get("affected_row_count")
        rows_affected = int(affected) if affected is not None else len(rows)
        last_id_raw = exec_res.get("last_insert_rowid")
        last_insert_rowid = int(last_id_raw) if last_id_raw is not None else None
        return TursoResultSet(cols, rows, rows_affected=rows_affected, last_insert_rowid=last_insert_rowid)

    def execute(self, sql: str, params: Any = ()) -> TursoResultSet:
        data = self._post_pipeline([
            {"type": "execute", "stmt": self._build_stmt(sql, params)},
            {"type": "close"},
        ])
        results = data.get("results") or []
        if not results:
            raise TursoTransportError("Turso pipeline returned empty results")
        return self._parse_step_result(results[0])

    def execute_many(self, sql: str, seq_of_params: List[Any]) -> List[TursoResultSet]:
        all_results: List[TursoResultSet] = []
        chunk_size = 200
        params_list = list(seq_of_params)
        for i in range(0, len(params_list), chunk_size):
            chunk = params_list[i:i + chunk_size]
            reqs = [{"type": "execute", "stmt": self._build_stmt(sql, p)} for p in chunk]
            reqs.append({"type": "close"})
            data = self._post_pipeline(reqs)
            step_results = (data.get("results") or [])[:len(chunk)]
            for item in step_results:
                all_results.append(self._parse_step_result(item))
        return all_results

    def close(self) -> None:
        # Shared pooled session stays open across short-lived connection wrappers.
        pass


class LibSQLCursorWrapper:
    def __init__(self, client):
        self.client = client
        self._rows = []
        self._idx = 0
        self.description = None
        self.lastrowid = None
        self.rowcount = -1

    def execute(self, sql, params=()):
        if isinstance(params, (tuple, set)):
            params = list(params)

        # Automatic retry with exponential backoff for transient Turso cloud errors
        max_retries = 3
        for attempt in range(max_retries):
            try:
                res = self.client.execute(sql, params)
                break
            except TursoQueryError:
                # SQL-level error (e.g. constraint/syntax) — propagate without disabling Turso
                raise
            except Exception as e:
                err_str = str(e).lower()
                is_keyerror_result = isinstance(e, KeyError) and e.args == ("result",)
                is_transient = is_keyerror_result or any(
                    k in err_str
                    for k in [
                        "500", "502", "503", "504", "429", "server_error",
                        "timeout", "temporarily", "unavailable", "connection",
                        "busy", "locked", "reset", "broken pipe", "eof",
                        "remotedisconnected", "gateway",
                    ]
                )
                if is_transient and attempt < max_retries - 1:
                    time.sleep(0.4 * (attempt + 1))
                    continue
                # If non-transient transport failure or all retries exhausted, fall back to local SQLite
                disable_turso(_format_turso_error(e))
                raise
        if hasattr(res, 'columns') and res.columns:
            self.description = [(col, None, None, None, None, None, None) for col in res.columns]
        else:
            self.description = None
        if hasattr(res, 'rows'):
            self._rows = [r._tuple if hasattr(r, '_tuple') else (tuple(r) if isinstance(r, (list, tuple)) else r) for r in res.rows]
        else:
            self._rows = []
        self._idx = 0
        if hasattr(res, 'last_insert_rowid'):
            self.lastrowid = res.last_insert_rowid
        self.rowcount = getattr(res, 'rows_affected', getattr(res, 'rows_changed', len(self._rows) if self._rows else 0))
        return self

    def fetchall(self):
        rows = self._rows[self._idx:]
        self._idx = len(self._rows)
        return rows

    def fetchone(self):
        if self._idx < len(self._rows):
            r = self._rows[self._idx]
            self._idx += 1
            return r
        return None

    def fetchmany(self, size=1):
        rows = self._rows[self._idx:self._idx+size]
        self._idx += len(rows)
        return rows

    def close(self):
        pass

    def executemany(self, sql, seq_of_params=()):
        params_list = [list(p) if isinstance(p, (tuple, set)) else p for p in seq_of_params]
        if not params_list:
            return self
        if hasattr(self.client, "execute_many"):
            max_retries = 3
            for attempt in range(max_retries):
                try:
                    results = self.client.execute_many(sql, params_list)
                    self.rowcount = sum(getattr(r, "rows_affected", 0) for r in results)
                    self.lastrowid = results[-1].last_insert_rowid if results else None
                    self._rows = []
                    self._idx = 0
                    return self
                except TursoQueryError:
                    raise
                except Exception as e:
                    err_str = str(e).lower()
                    is_transient = any(
                        k in err_str
                        for k in [
                            "500", "502", "503", "504", "429", "server_error",
                            "timeout", "temporarily", "unavailable", "connection",
                            "busy", "locked", "reset", "broken pipe", "eof",
                            "remotedisconnected", "gateway",
                        ]
                    )
                    if is_transient and attempt < max_retries - 1:
                        time.sleep(0.4 * (attempt + 1))
                        continue
                    disable_turso(_format_turso_error(e))
                    raise
        for params in params_list:
            self.execute(sql, params)
        return self

    def __iter__(self):
        return self

    def __next__(self):
        row = self.fetchone()
        if row is None:
            raise StopIteration
        return row

class LibSQLConnectionWrapper:
    def __init__(self, client):
        self.client = client
        self.row_factory = None

    def cursor(self):
        return LibSQLCursorWrapper(self.client)

    def execute(self, sql, params=()):
        cur = self.cursor()
        cur.execute(sql, params)
        return cur

    def commit(self):
        pass

    def close(self):
        try:
            self.client.close()
        except Exception:
            pass

def get_turso_credentials() -> Tuple[Optional[str], Optional[str]]:
    url = os.environ.get("TURSO_DATABASE_URL")
    token = os.environ.get("TURSO_AUTH_TOKEN")
    if not url or not token:
        try:
            import streamlit as st
            if not url:
                url = st.secrets.get("TURSO_DATABASE_URL")
            if not token:
                token = st.secrets.get("TURSO_AUTH_TOKEN")
        except Exception:
            pass
    if url and ("your-db-name" in url or "your-turso" in url):
        url = None
    if token and ("your-turso" in token or "your-auth-token" in token):
        token = None
    return url, token

def get_db_type() -> str:
    if _turso_disabled and time.monotonic() < _turso_disabled_until:
        return "Local SQLite Database (Turso fallback)"
    turso_url, turso_token = get_turso_credentials()
    if turso_url and turso_token:
        try:
            import libsql_experimental
            return "Turso Cloud Database"
        except (ImportError, ModuleNotFoundError):
            return "Turso Cloud Database (HTTP v2)"
    return "Local SQLite Database"

# Stores the last Turso connection failure reason and fallback status (with cooldown auto-recovery)
_turso_fallback_reason: Optional[str] = None
_turso_disabled: bool = False
_turso_disabled_until: float = 0.0
_TURSO_COOLDOWN_SECONDS: float = 60.0


def disable_turso(reason: str):
    global _turso_disabled, _turso_fallback_reason, _turso_disabled_until
    _turso_disabled = True
    _turso_fallback_reason = reason
    _turso_disabled_until = time.monotonic() + _TURSO_COOLDOWN_SECONDS
    print(f"[Turso Engine] Turso disabled for current session, fallback to local SQLite: {reason}")


def enable_turso():
    global _turso_disabled, _turso_fallback_reason, _turso_disabled_until
    _turso_disabled = False
    _turso_fallback_reason = None
    _turso_disabled_until = 0.0


def get_connection():
    global _turso_fallback_reason, _turso_disabled

    # During cooldown after a failure, use local SQLite; automatically retry once cooldown expires
    if _turso_disabled:
        if time.monotonic() < _turso_disabled_until:
            os.makedirs(DB_DIR, exist_ok=True)
            conn = sqlite3.connect(DB_PATH)
            conn.row_factory = sqlite3.Row
            return conn
        enable_turso()

    turso_url, turso_token = get_turso_credentials()

    if turso_url and turso_token:
        # --- Attempt 1: libsql_experimental (native, fastest if installed) ---
        try:
            import libsql_experimental as libsql
            conn = libsql.connect(database=turso_url, auth_token=turso_token)
            return conn
        except (ImportError, ModuleNotFoundError):
            pass  # driver not installed — use HTTP v2 pipeline below
        except Exception as e:
            _turso_fallback_reason = str(e)

        # --- Attempt 2: Turso Hrana HTTP /v2/pipeline (pooled, works on Streamlit Cloud) ---
        try:
            client = TursoPipelineClient(url=turso_url, auth_token=turso_token)
            return LibSQLConnectionWrapper(client)
        except Exception as e:
            err_msg = _format_turso_error(e)
            disable_turso(err_msg)

        if _turso_fallback_reason:
            print(f"Turso connection failed, falling back to SQLite: {_turso_fallback_reason}")

    os.makedirs(DB_DIR, exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def check_turso_connection(force_probe: bool = False) -> Tuple[bool, Optional[str]]:
    """
    Probe the Turso remote database with a lightweight query.

    Returns:
        (True, None)           — Turso is reachable and responding.
        (False, reason: str)   — Turso is NOT reachable; reason explains why.
                                 Returns (False, None) when Turso is not configured
                                 (i.e. app intentionally uses local SQLite).
    """
    global _turso_disabled, _turso_fallback_reason
    if force_probe:
        enable_turso()
    elif _turso_disabled and _turso_fallback_reason:
        if time.monotonic() < _turso_disabled_until:
            return False, _turso_fallback_reason
        enable_turso()

    turso_url, turso_token = get_turso_credentials()
    if not turso_url or not turso_token:
        # Not configured — this is intentional, not an error
        return False, None

    # Try libsql_experimental first if installed
    try:
        import libsql_experimental as libsql
        conn = libsql.connect(database=turso_url, auth_token=turso_token)
        try:
            conn.execute("SELECT 1")
        finally:
            try:
                conn.close()
            except Exception:
                pass
        enable_turso()
        return True, None
    except (ImportError, ModuleNotFoundError):
        pass  # fall through to HTTP v2 pipeline
    except Exception as e:
        return False, _format_turso_error(e)

    # Probe via Turso Hrana HTTP /v2/pipeline
    wrapper = None
    try:
        client = TursoPipelineClient(url=turso_url, auth_token=turso_token)
        wrapper = LibSQLConnectionWrapper(client)
        wrapper.execute("SELECT 1")
        enable_turso()
        return True, None
    except Exception as e:
        err_msg = _format_turso_error(e)
        disable_turso(err_msg)
        return False, err_msg
    finally:
        if wrapper is not None:
            wrapper.close()

# ----------------------------------------------------
# PASSWORD HASHING HELPERS
# ----------------------------------------------------
def hash_password(password: str, salt: Optional[str] = None) -> str:
    if not salt:
        salt = secrets.token_hex(16)
    key = hashlib.pbkdf2_hmac('sha256', password.encode('utf-8'), salt.encode('utf-8'), 100000)
    return f"{salt}${key.hex()}"

def verify_password(stored_password_hash: str, password_attempt: str) -> bool:
    try:
        if not stored_password_hash or "$" not in stored_password_hash:
            return False
        salt, key_hex = stored_password_hash.split("$", 1)
        attempt_key = hashlib.pbkdf2_hmac('sha256', password_attempt.encode('utf-8'), salt.encode('utf-8'), 100000).hex()
        return secrets.compare_digest(key_hex, attempt_key)
    except Exception:
        return False

# ----------------------------------------------------
# DB INITIALIZATION & MIGRATIONS
# ----------------------------------------------------
_DB_INITIALIZED: bool = False
_SEED_CHECKED: bool = False

def _run_db_migrations(cursor):
    # 1. Families Table
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS families (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            family_code TEXT UNIQUE NOT NULL,
            family_name TEXT NOT NULL,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)
    
    # Seed default family if empty
    cursor.execute("SELECT COUNT(*) FROM families")
    fam_cnt = cursor.fetchone()[0]
    if fam_cnt == 0:
        cursor.execute("""
            INSERT INTO families (id, family_code, family_name)
            VALUES (1, 'PRIMARY-1001', 'Primary Household')
        """)

    # 2. Users Table
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            username TEXT UNIQUE NOT NULL,
            password_hash TEXT NOT NULL,
            full_name TEXT,
            role TEXT NOT NULL DEFAULT 'Member',
            family_id INTEGER DEFAULT 1,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)
    cursor.execute("PRAGMA table_info(users)")
    u_cols = [row[1] for row in cursor.fetchall()]
    if "family_id" not in u_cols:
        cursor.execute("ALTER TABLE users ADD COLUMN family_id INTEGER DEFAULT 1")
    if "gemini_api_key" not in u_cols:
        cursor.execute("ALTER TABLE users ADD COLUMN gemini_api_key TEXT")
    if "imap_email" not in u_cols:
        cursor.execute("ALTER TABLE users ADD COLUMN imap_email TEXT")
    if "imap_app_password" not in u_cols:
        cursor.execute("ALTER TABLE users ADD COLUMN imap_app_password TEXT")
    if "pdf_password" not in u_cols:
        cursor.execute("ALTER TABLE users ADD COLUMN pdf_password TEXT DEFAULT ''")
    if "cas_pdf_password" not in u_cols:
        cursor.execute("ALTER TABLE users ADD COLUMN cas_pdf_password TEXT DEFAULT ''")
    if "pan_number" not in u_cols:
        cursor.execute("ALTER TABLE users ADD COLUMN pan_number TEXT DEFAULT ''")
    if "mobile_last4" not in u_cols:
        cursor.execute("ALTER TABLE users ADD COLUMN mobile_last4 TEXT DEFAULT ''")
    if "oidc_sub" not in u_cols:
        cursor.execute("ALTER TABLE users ADD COLUMN oidc_sub TEXT DEFAULT ''")
    if "oidc_provider" not in u_cols:
        cursor.execute("ALTER TABLE users ADD COLUMN oidc_provider TEXT DEFAULT ''")
    if "age" not in u_cols:
        cursor.execute("ALTER TABLE users ADD COLUMN age INTEGER DEFAULT 35")
    if "sex" not in u_cols:
        cursor.execute("ALTER TABLE users ADD COLUMN sex TEXT DEFAULT ''")
        cursor.execute("ALTER TABLE users ADD COLUMN dob TEXT DEFAULT ''")
        cursor.execute("ALTER TABLE users ADD COLUMN address TEXT DEFAULT ''")
        cursor.execute("ALTER TABLE users ADD COLUMN city TEXT DEFAULT ''")
        cursor.execute("ALTER TABLE users ADD COLUMN state TEXT DEFAULT ''")
        cursor.execute("ALTER TABLE users ADD COLUMN country TEXT DEFAULT 'India'")
        cursor.execute("ALTER TABLE users ADD COLUMN income_range TEXT DEFAULT ''")
        cursor.execute("ALTER TABLE users ADD COLUMN occupation TEXT DEFAULT ''")
    if "marital_status" not in u_cols:
        cursor.execute("ALTER TABLE users ADD COLUMN marital_status TEXT DEFAULT ''")
    if "risk_tolerance" not in u_cols:
        cursor.execute("ALTER TABLE users ADD COLUMN risk_tolerance TEXT DEFAULT 'Moderate'")
    if "email" not in u_cols:
        cursor.execute("ALTER TABLE users ADD COLUMN email TEXT")
    if "security_question" not in u_cols:
        cursor.execute("ALTER TABLE users ADD COLUMN security_question TEXT")
    if "security_answer_hash" not in u_cols:
        cursor.execute("ALTER TABLE users ADD COLUMN security_answer_hash TEXT")
    if "otp_hash" not in u_cols:
        cursor.execute("ALTER TABLE users ADD COLUMN otp_hash TEXT")
    if "otp_expiry" not in u_cols:
        cursor.execute("ALTER TABLE users ADD COLUMN otp_expiry TIMESTAMP")
    if "onboarding_completed" not in u_cols:
        cursor.execute("ALTER TABLE users ADD COLUMN onboarding_completed INTEGER DEFAULT 0")
    if "onboarding_checklist_dismissed" not in u_cols:
        cursor.execute("ALTER TABLE users ADD COLUMN onboarding_checklist_dismissed INTEGER DEFAULT 0")
    if "stock_sync_freq" not in u_cols:
        cursor.execute("ALTER TABLE users ADD COLUMN stock_sync_freq TEXT DEFAULT 'hourly'")
    if "mf_sync_freq" not in u_cols:
        cursor.execute("ALTER TABLE users ADD COLUMN mf_sync_freq TEXT DEFAULT 'nightly'")
    if "alert_email_freq" not in u_cols:
        cursor.execute("ALTER TABLE users ADD COLUMN alert_email_freq TEXT DEFAULT 'off'")
    if "last_stock_sync_at" not in u_cols:
        cursor.execute("ALTER TABLE users ADD COLUMN last_stock_sync_at TIMESTAMP")
    if "last_mf_sync_at" not in u_cols:
        cursor.execute("ALTER TABLE users ADD COLUMN last_mf_sync_at TIMESTAMP")
    if "last_alert_email_at" not in u_cols:
        cursor.execute("ALTER TABLE users ADD COLUMN last_alert_email_at TIMESTAMP")
    # 3. Expenses Table
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS expenses (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            expense_date DATE NOT NULL,
            financial_year TEXT NOT NULL,
            quarter TEXT NOT NULL,
            half_year TEXT DEFAULT 'H1',
            category TEXT NOT NULL,
            description TEXT,
            amount REAL NOT NULL,
            source_note TEXT DEFAULT 'Manual',
            username TEXT DEFAULT 'admin',
            visibility TEXT DEFAULT 'Family',
            family_id INTEGER DEFAULT 1,
            transaction_type TEXT DEFAULT 'Expense',
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)
    cursor.execute("PRAGMA table_info(expenses)")
    e_cols = [row[1] for row in cursor.fetchall()]
    if "source_note" not in e_cols:
        cursor.execute("ALTER TABLE expenses ADD COLUMN source_note TEXT DEFAULT 'Manual'")
    if "half_year" not in e_cols:
        cursor.execute("ALTER TABLE expenses ADD COLUMN half_year TEXT DEFAULT 'H1'")
    if "transaction_type" not in e_cols:
        cursor.execute("ALTER TABLE expenses ADD COLUMN transaction_type TEXT DEFAULT 'Expense'")
    if "username" not in e_cols:
        cursor.execute("ALTER TABLE expenses ADD COLUMN username TEXT DEFAULT 'admin'")
    if "visibility" not in e_cols:
        cursor.execute("ALTER TABLE expenses ADD COLUMN visibility TEXT DEFAULT 'Family'")
    if "family_id" not in e_cols:
        cursor.execute("ALTER TABLE expenses ADD COLUMN family_id INTEGER DEFAULT 1")
    
    # 4. Budgets Table
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS budgets (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            financial_year TEXT NOT NULL,
            category TEXT NOT NULL,
            monthly_limit REAL DEFAULT 0.0,
            annual_limit REAL DEFAULT 0.0,
            family_id INTEGER DEFAULT 1
        )
    """)
    cursor.execute("PRAGMA table_info(budgets)")
    b_cols = [row[1] for row in cursor.fetchall()]
    if "family_id" not in b_cols:
        cursor.execute("ALTER TABLE budgets ADD COLUMN family_id INTEGER DEFAULT 1")
    
    # 5. Active Investments Holdings Table
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS investments (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            username TEXT NOT NULL,
            platform TEXT NOT NULL,
            investment_type TEXT NOT NULL,
            investment_amount REAL NOT NULL,
            year_invested INTEGER NOT NULL,
            current_value REAL NOT NULL,
            family_id INTEGER DEFAULT 1,
            units REAL DEFAULT 0.0,
            avg_buy_price REAL DEFAULT 0.0,
            market_cap TEXT DEFAULT 'Unknown',
            sector_segment TEXT DEFAULT 'Unknown',
            last_live_price REAL DEFAULT 0.0,
            last_updated_at TIMESTAMP,
            stop_loss_pct REAL DEFAULT 0.0,
            target_profit_pct REAL DEFAULT 0.0,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)
    cursor.execute("PRAGMA table_info(investments)")
    i_cols = [row[1] for row in cursor.fetchall()]
    if "family_id" not in i_cols:
        cursor.execute("ALTER TABLE investments ADD COLUMN family_id INTEGER DEFAULT 1")
    if "units" not in i_cols:
        cursor.execute("ALTER TABLE investments ADD COLUMN units REAL DEFAULT 0.0")
        cursor.execute("ALTER TABLE investments ADD COLUMN avg_buy_price REAL DEFAULT 0.0")
        cursor.execute("ALTER TABLE investments ADD COLUMN market_cap TEXT DEFAULT 'Unknown'")
        cursor.execute("ALTER TABLE investments ADD COLUMN sector_segment TEXT DEFAULT 'Unknown'")
        cursor.execute("ALTER TABLE investments ADD COLUMN last_live_price REAL DEFAULT 0.0")
        cursor.execute("ALTER TABLE investments ADD COLUMN last_updated_at TIMESTAMP")
    if "description" not in i_cols:
        cursor.execute("ALTER TABLE investments ADD COLUMN description TEXT DEFAULT ''")
    if "resolved_name" not in i_cols:
        cursor.execute("ALTER TABLE investments ADD COLUMN resolved_name TEXT DEFAULT ''")
    if "stop_loss_pct" not in i_cols:
        cursor.execute("ALTER TABLE investments ADD COLUMN stop_loss_pct REAL DEFAULT 0.0")
    if "target_profit_pct" not in i_cols:
        cursor.execute("ALTER TABLE investments ADD COLUMN target_profit_pct REAL DEFAULT 0.0")
    if "isin" not in i_cols:
        cursor.execute("ALTER TABLE investments ADD COLUMN isin TEXT DEFAULT ''")
    if "folio_number" not in i_cols:
        cursor.execute("ALTER TABLE investments ADD COLUMN folio_number TEXT DEFAULT ''")
    if "last_reconciled_at" not in i_cols:
        cursor.execute("ALTER TABLE investments ADD COLUMN last_reconciled_at TIMESTAMP")
    if "ticker_symbol" not in i_cols:
        cursor.execute("ALTER TABLE investments ADD COLUMN ticker_symbol TEXT DEFAULT ''")
    if "prev_close_price" not in i_cols:
        cursor.execute("ALTER TABLE investments ADD COLUMN prev_close_price REAL DEFAULT 0.0")
    if "price_source" not in i_cols:
        cursor.execute("ALTER TABLE investments ADD COLUMN price_source TEXT DEFAULT 'Manual'")
    if "price_sync_status" not in i_cols:
        cursor.execute("ALTER TABLE investments ADD COLUMN price_sync_status TEXT DEFAULT ''")
    if "price_as_of" not in i_cols:
        cursor.execute("ALTER TABLE investments ADD COLUMN price_as_of TEXT DEFAULT ''")

    # 5a. Price Sync Audit Runs Table (tracks automated cron + manual live price refreshes)
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS price_sync_runs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            run_type TEXT NOT NULL DEFAULT 'manual',
            started_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            finished_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            status TEXT DEFAULT 'success',
            total_holdings INTEGER DEFAULT 0,
            updated_count INTEGER DEFAULT 0,
            unmatched_count INTEGER DEFAULT 0,
            failed_count INTEGER DEFAULT 0,
            alerts_sent INTEGER DEFAULT 0,
            duration_ms INTEGER DEFAULT 0,
            notes TEXT DEFAULT ''
        )
    """)

    # 5a2. Price Alert Log Table (deduplicates stop-loss / target alert emails per holding/day)
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS price_alert_log (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            username TEXT NOT NULL,
            family_id INTEGER DEFAULT 1,
            investment_id INTEGER NOT NULL,
            alert_type TEXT NOT NULL,
            holding_name TEXT DEFAULT '',
            returns_pct REAL DEFAULT 0.0,
            threshold_pct REAL DEFAULT 0.0,
            sent_via TEXT DEFAULT 'email',
            sent_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)

    # 5a3. Cached Email Wealth Timeline & Growth Reports (per user)
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS email_wealth_reports (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            username TEXT NOT NULL,
            family_id INTEGER DEFAULT 1,
            period_key TEXT DEFAULT '1y',
            focus_scope TEXT DEFAULT 'all',
            report_json TEXT NOT NULL,
            emails_scanned INTEGER DEFAULT 0,
            items_found INTEGER DEFAULT 0,
            generated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)

    # 5b. Email Sync Log Table (prevents re-scanning already-reconciled emails)
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS email_sync_log (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            username TEXT NOT NULL,
            family_id INTEGER DEFAULT 1,
            message_id TEXT NOT NULL,
            email_date TEXT DEFAULT '',
            sender TEXT DEFAULT '',
            subject TEXT DEFAULT '',
            sync_scope TEXT DEFAULT 'both',
            items_extracted INTEGER DEFAULT 0,
            synced_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            UNIQUE(username, message_id)
        )
    """)

    # 5c. Learned PDF Password Formula Patterns (abstract formula per sender domain)
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS pdf_password_patterns (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            username TEXT NOT NULL,
            sender_domain TEXT NOT NULL,
            formula TEXT NOT NULL,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            UNIQUE(username, sender_domain)
        )
    """)

    # 5d. Beta AI Quota, Feedback & Usage Telemetry Tables
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS ai_usage_log (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            username TEXT NOT NULL,
            action_type TEXT DEFAULT 'general',
            used_date TEXT NOT NULL,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS beta_feedback (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            username TEXT NOT NULL,
            family_id INTEGER DEFAULT 1,
            page_name TEXT DEFAULT '',
            rating INTEGER DEFAULT 5,
            category TEXT DEFAULT 'General',
            message TEXT NOT NULL,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS event_log (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            username TEXT NOT NULL,
            family_id INTEGER DEFAULT 1,
            event_name TEXT NOT NULL,
            page_name TEXT DEFAULT '',
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)
        
    # 6. Debts Table
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS debts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            debt_name TEXT NOT NULL,
            debt_category TEXT NOT NULL,
            total_principal REAL NOT NULL,
            outstanding_principal REAL NOT NULL,
            interest_rate REAL NOT NULL,
            monthly_emi REAL NOT NULL,
            tenure_months INTEGER,
            start_date DATE,
            family_id INTEGER DEFAULT 1,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)
    
    # 7. Debt Payments Table
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS debt_payments (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            debt_id INTEGER NOT NULL,
            payment_date DATE NOT NULL,
            principal_paid REAL NOT NULL,
            interest_paid REAL NOT NULL,
            family_id INTEGER DEFAULT 1,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY(debt_id) REFERENCES debts(id)
        )
    """)

    # 8. Portfolio Snapshots Table
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS portfolio_snapshots (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            family_id INTEGER NOT NULL,
            snapshot_time TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            total_value REAL NOT NULL
        )
    """)
    
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS savings_goals (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            family_id INTEGER NOT NULL DEFAULT 1,
            goal_name TEXT NOT NULL,
            target_amount REAL NOT NULL,
            current_saved REAL NOT NULL DEFAULT 0.0,
            target_date DATE,
            monthly_contribution REAL NOT NULL DEFAULT 0.0,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)

    # 9. Income Sources Table
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS income_sources (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            username TEXT NOT NULL,
            family_id INTEGER DEFAULT 1,
            source_name TEXT NOT NULL,
            income_type TEXT NOT NULL DEFAULT 'Salary',
            amount REAL NOT NULL DEFAULT 0.0,
            frequency TEXT NOT NULL DEFAULT 'Monthly',
            effective_from DATE,
            notes TEXT DEFAULT '',
            visibility TEXT DEFAULT 'Family',
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)

    # 10. Tax Deductions Table (India — per user per FY)
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS tax_deductions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            username TEXT NOT NULL,
            family_id INTEGER DEFAULT 1,
            financial_year TEXT NOT NULL DEFAULT '2025-26',
            ppf_contribution REAL DEFAULT 0,
            elss_investment REAL DEFAULT 0,
            lic_premium REAL DEFAULT 0,
            home_loan_principal REAL DEFAULT 0,
            school_fees REAL DEFAULT 0,
            nsc_interest_reinvested REAL DEFAULT 0,
            epf_contribution REAL DEFAULT 0,
            tax_saver_fd REAL DEFAULT 0,
            health_ins_self REAL DEFAULT 0,
            health_ins_parents REAL DEFAULT 0,
            parents_senior INTEGER DEFAULT 0,
            nps_80ccd_1b REAL DEFAULT 0,
            nps_employer_80ccd2 REAL DEFAULT 0,
            home_loan_interest REAL DEFAULT 0,
            hra_basic_salary REAL DEFAULT 0,
            hra_received REAL DEFAULT 0,
            rent_paid REAL DEFAULT 0,
            metro_city INTEGER DEFAULT 1,
            professional_tax REAL DEFAULT 0,
            savings_bank_interest REAL DEFAULT 0,
            scss_interest REAL DEFAULT 0,
            tds_deducted REAL DEFAULT 0,
            advance_paid REAL DEFAULT 0,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            UNIQUE(username, family_id, financial_year)
        )
    """)

    # 11. Capital Gains Entries Table (per user per FY)
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS capital_gains_entries (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            username TEXT NOT NULL,
            family_id INTEGER DEFAULT 1,
            financial_year TEXT NOT NULL DEFAULT '2025-26',
            equity_ltcg REAL DEFAULT 0,
            equity_stcg REAL DEFAULT 0,
            equity_mf_ltcg REAL DEFAULT 0,
            equity_mf_stcg REAL DEFAULT 0,
            debt_mf_ltcg REAL DEFAULT 0,
            debt_mf_stcg REAL DEFAULT 0,
            property_ltcg REAL DEFAULT 0,
            property_stcg REAL DEFAULT 0,
            other_ltcg REAL DEFAULT 0,
            other_stcg REAL DEFAULT 0,
            source TEXT DEFAULT 'Manual',
            notes TEXT DEFAULT '',
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            UNIQUE(username, family_id, financial_year)
        )
    """)

    # 12. Saved Retirement Plans Table (per user and plan name, defaults to 'Last Run')
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS saved_retirement_plans (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            username TEXT NOT NULL,
            family_id INTEGER DEFAULT 1,
            plan_name TEXT DEFAULT 'Last Run',
            plan_data_json TEXT NOT NULL,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            UNIQUE(username, family_id, plan_name)
        )
    """)

    # Seed default admin if users table is empty
    cursor.execute("SELECT COUNT(*) FROM users")
    user_cnt = cursor.fetchone()[0]
    if user_cnt == 0:
        admin_hash = hash_password("admin1234")
        cursor.execute("""
            INSERT INTO users (username, password_hash, full_name, role, family_id)
            VALUES (?, ?, ?, ?, ?)
        """, ("admin", admin_hash, "Administrator", "Admin", 1))
def init_db(force: bool = False):
    global _DB_INITIALIZED, _SEED_CHECKED
    if force:
        _SEED_CHECKED = False
    if _DB_INITIALIZED and not force:
        return

    conn = get_connection()
    is_turso = not isinstance(conn, sqlite3.Connection)
    try:
        cursor = conn.cursor()
        _run_db_migrations(cursor)
        conn.commit()
        conn.close()
        _DB_INITIALIZED = True
    except Exception as e:
        try:
            conn.close()
        except Exception:
            pass

        if is_turso:
            err_msg = _format_turso_error(e)
            print(f"[Database Init] Turso schema migration failed ({err_msg}). Falling back to local SQLite.")
            disable_turso(f"Turso initialization error: {err_msg}")
            
            # Immediately run migrations on local SQLite so the application starts up cleanly
            local_conn = sqlite3.connect(DB_PATH)
            local_conn.row_factory = sqlite3.Row
            local_cursor = local_conn.cursor()
            _run_db_migrations(local_cursor)
            local_conn.commit()
            local_conn.close()
            _DB_INITIALIZED = True
        else:
            raise

# ----------------------------------------------------
# MULTI-FAMILY WORKSPACE MANAGEMENT
# ----------------------------------------------------
def generate_family_code(family_name: str) -> str:
    clean_prefix = re.sub(r'[^A-Za-z0-9]', '', family_name).upper()[:8]
    if not clean_prefix:
        clean_prefix = "HOUSEHOLD"
    rand_suffix = secrets.token_hex(2).upper()
    return f"FAM-{clean_prefix}-{rand_suffix}"

def create_family(family_name: str, admin_username: str, password: str, full_name: str, email: str = "", security_question: str = "", security_answer: str = "") -> Tuple[bool, str, Optional[Dict[str, Any]]]:
    family_name_clean = family_name.strip()
    if not family_name_clean:
        return False, "Family name cannot be empty.", None

    username_clean = admin_username.strip().lower()
    if not username_clean:
        return False, "Admin username cannot be empty.", None
    if len(password) < 4:
        return False, "Password must be at least 4 characters long.", None

    conn = get_connection()
    cursor = conn.cursor()

    cursor.execute("SELECT COUNT(*) FROM users WHERE username = ?", (username_clean,))
    if cursor.fetchone()[0] > 0:
        conn.close()
        return False, f"Username '{username_clean}' is already taken. Please choose another username.", None

    family_code = generate_family_code(family_name_clean)
    cursor.execute("""
        INSERT INTO families (family_code, family_name)
        VALUES (?, ?)
    """, (family_code, family_name_clean))
    family_id = cursor.lastrowid

    pwd_hash = hash_password(password)
    ans_hash = hash_password(security_answer.strip().lower()) if security_answer else None
    
    cursor.execute("""
        INSERT INTO users (username, password_hash, full_name, role, family_id, email, security_question, security_answer_hash)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
    """, (username_clean, pwd_hash, full_name.strip(), "Admin", family_id, 
          email.strip().lower() if email else None, 
          security_question.strip() if security_question else None, 
          ans_hash))
    user_id = cursor.lastrowid

    conn.commit()
    conn.close()

    user_info = {
        "id": user_id,
        "username": username_clean,
        "full_name": full_name.strip(),
        "role": "Admin",
        "family_id": family_id,
        "family_name": family_name_clean,
        "family_code": family_code,
        "email": email.strip().lower() if email else None,
        "security_question": security_question.strip() if security_question else None,
        "onboarding_completed": 0,
        "onboarding_checklist_dismissed": 0,
    }
    return True, f"Family '{family_name_clean}' created successfully!", user_info

def get_family_by_code(family_code: str) -> Optional[Dict[str, Any]]:
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute("SELECT id, family_code, family_name, created_at FROM families WHERE UPPER(family_code) = ?", (family_code.strip().upper(),))
    row = cursor.fetchone()
    conn.close()
    if row:
        return dict(row) if isinstance(row, sqlite3.Row) else {
            "id": row[0], "family_code": row[1], "family_name": row[2], "created_at": row[3]
        }
    return None

def get_all_families() -> List[Dict[str, Any]]:
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute("SELECT id, family_code, family_name, created_at FROM families ORDER BY id ASC")
    rows = cursor.fetchall()
    conn.close()
    fams = []
    for r in rows:
        if isinstance(r, sqlite3.Row):
            fams.append(dict(r))
        else:
            fams.append({"id": r[0], "family_code": r[1], "family_name": r[2], "created_at": r[3]})
    return fams

def join_family_by_code(family_code: str, username: str, password: str, full_name: str, role: str = "Member", email: str = "", security_question: str = "", security_answer: str = "") -> Tuple[bool, str, Optional[Dict[str, Any]]]:
    fam = get_family_by_code(family_code)
    if not fam:
        return False, f"Invalid Family Code '{family_code}'. Please verify code with your Family Admin.", None

    username_clean = username.strip().lower()
    if not username_clean:
        return False, "Username cannot be empty.", None
    if len(password) < 4:
        return False, "Password must be at least 4 characters long.", None

    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute("SELECT COUNT(*) FROM users WHERE username = ?", (username_clean,))
    if cursor.fetchone()[0] > 0:
        conn.close()
        return False, f"Username '{username_clean}' is already taken.", None

    pwd_hash = hash_password(password)
    ans_hash = hash_password(security_answer.strip().lower()) if security_answer else None
    
    cursor.execute("""
        INSERT INTO users (username, password_hash, full_name, role, family_id, email, security_question, security_answer_hash)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
    """, (username_clean, pwd_hash, full_name.strip(), role, fam["id"],
          email.strip().lower() if email else None, 
          security_question.strip() if security_question else None, 
          ans_hash))
    user_id = cursor.lastrowid
    conn.commit()
    conn.close()

    user_info = {
        "id": user_id,
        "username": username_clean,
        "full_name": full_name.strip(),
        "role": role,
        "family_id": fam["id"],
        "family_name": fam["family_name"],
        "family_code": fam["family_code"],
        "email": email.strip().lower() if email else None,
        "security_question": security_question.strip() if security_question else None,
        "onboarding_completed": 0,
        "onboarding_checklist_dismissed": 0,
    }
    return True, f"Successfully joined '{fam['family_name']}'!", user_info

# ----------------------------------------------------
# PASSWORD RECOVERY & OTP MANAGEMENT
# ----------------------------------------------------
def set_user_recovery_info(username: str, email: str, question: str, answer: str) -> bool:
    try:
        conn = get_connection()
        cursor = conn.cursor()
        if answer:
            ans_hash = hash_password(answer.strip().lower())
            cursor.execute("""
                UPDATE users 
                SET email = ?, security_question = ?, security_answer_hash = ? 
                WHERE username = ?
            """, (email.strip().lower() if email else None, question.strip() if question else None, ans_hash, username.strip().lower()))
        else:
            cursor.execute("""
                UPDATE users 
                SET email = ?, security_question = ? 
                WHERE username = ?
            """, (email.strip().lower() if email else None, question.strip() if question else None, username.strip().lower()))
        conn.commit()
        conn.close()
        return True
    except Exception as e:
        print(f"Error setting recovery info: {e}")
        return False

def get_user_recovery_info(username: str) -> Optional[Dict[str, Any]]:
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute("""
        SELECT email, security_question, security_answer_hash 
        FROM users WHERE username = ?
    """, (username.strip().lower(),))
    row = cursor.fetchone()
    conn.close()
    if row:
        return {"email": row[0], "security_question": row[1], "security_answer_hash": row[2]}
    return None

def verify_security_answer(username: str, answer_attempt: str) -> bool:
    info = get_user_recovery_info(username)
    if not info or not info["security_answer_hash"]:
        return False
    return verify_password(info["security_answer_hash"], answer_attempt.strip().lower())

def set_recovery_otp(username: str, otp: str, expiry_minutes: int = 10) -> bool:
    try:
        otp_hash = hash_password(otp.strip())
        expiry_time = (datetime.datetime.now() + datetime.timedelta(minutes=expiry_minutes)).strftime('%Y-%m-%d %H:%M:%S')
        conn = get_connection()
        cursor = conn.cursor()
        cursor.execute("UPDATE users SET otp_hash = ?, otp_expiry = ? WHERE username = ?", 
                       (otp_hash, expiry_time, username.strip().lower()))
        conn.commit()
        conn.close()
        return True
    except Exception as e:
        print(f"Error setting OTP: {e}")
        return False

def verify_recovery_otp(username: str, otp_attempt: str) -> bool:
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute("SELECT otp_hash, otp_expiry FROM users WHERE username = ?", (username.strip().lower(),))
    row = cursor.fetchone()
    conn.close()
    
    if not row or not row[0] or not row[1]:
        return False
    
    otp_hash = row[0]
    expiry_str = row[1]
    
    try:
        expiry = datetime.datetime.strptime(expiry_str, '%Y-%m-%d %H:%M:%S')
        if datetime.datetime.now() > expiry:
            return False
    except ValueError:
        return False
        
    return verify_password(otp_hash, otp_attempt.strip())

def clear_recovery_otp(username: str) -> bool:
    try:
        conn = get_connection()
        cursor = conn.cursor()
        cursor.execute("UPDATE users SET otp_hash = NULL, otp_expiry = NULL WHERE username = ?", 
                       (username.strip().lower(),))
        conn.commit()
        conn.close()
        return True
    except:
        return False

# ----------------------------------------------------
# USER AUTHENTICATION & MANAGEMENT
# ----------------------------------------------------
def authenticate_user(username: str, password_attempt: str) -> Optional[Dict[str, Any]]:
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute("""
        SELECT u.id, u.username, u.password_hash, u.full_name, u.role, u.family_id, f.family_name, f.family_code, 
               u.gemini_api_key, u.age, u.sex, u.dob, u.address, u.city, u.state, u.country, u.income_range, 
               u.occupation, u.marital_status, u.risk_tolerance, u.email, u.security_question,
               u.imap_email, u.imap_app_password, u.pdf_password,
               u.onboarding_completed, u.onboarding_checklist_dismissed, u.cas_pdf_password,
               u.pan_number, u.mobile_last4, u.oidc_sub, u.oidc_provider
        FROM users u
        LEFT JOIN families f ON u.family_id = f.id
        WHERE u.username = ?
    """, (username.strip().lower(),))
    row = cursor.fetchone()
    conn.close()
    
    if not row:
        return None
        
    if isinstance(row, sqlite3.Row):
        user_dict = dict(row)
        user_dict["onboarding_completed"] = int(user_dict.get("onboarding_completed") or 0)
        user_dict["onboarding_checklist_dismissed"] = int(user_dict.get("onboarding_checklist_dismissed") or 0)
        user_dict["cas_pdf_password"] = user_dict.get("cas_pdf_password") or ""
        user_dict["pan_number"] = user_dict.get("pan_number") or ""
        user_dict["mobile_last4"] = user_dict.get("mobile_last4") or ""
        user_dict["oidc_sub"] = user_dict.get("oidc_sub") or ""
        user_dict["oidc_provider"] = user_dict.get("oidc_provider") or ""
    else:
        user_dict = {
            "id": row[0], "username": row[1], "password_hash": row[2], "full_name": row[3], "role": row[4],
            "family_id": row[5] or 1, "family_name": row[6] or "Primary Household", "family_code": row[7] or "PRIMARY-1001", 
            "gemini_api_key": row[8], "age": row[9] if row[9] is not None else 35,
            "sex": row[10], "dob": row[11], "address": row[12], "city": row[13], "state": row[14], 
            "country": row[15], "income_range": row[16], "occupation": row[17], "marital_status": row[18], "risk_tolerance": row[19],
            "email": row[20], "security_question": row[21],
            "imap_email": row[22] or "", "imap_app_password": row[23] or "", "pdf_password": row[24] or "",
            "onboarding_completed": int(row[25] or 0) if len(row) > 25 else 0,
            "onboarding_checklist_dismissed": int(row[26] or 0) if len(row) > 26 else 0,
            "cas_pdf_password": (row[27] or "") if len(row) > 27 else "",
            "pan_number": (row[28] or "") if len(row) > 28 else "",
            "mobile_last4": (row[29] or "") if len(row) > 29 else "",
            "oidc_sub": (row[30] or "") if len(row) > 30 else "",
            "oidc_provider": (row[31] or "") if len(row) > 31 else "",
        }
    
    if verify_password(user_dict["password_hash"], password_attempt):
        user_dict.pop("password_hash", None)
        for _sf in SENSITIVE_USER_FIELDS:
            if _sf in user_dict and user_dict[_sf]:
                user_dict[_sf] = decrypt_secret(user_dict[_sf])
        return user_dict
    return None


def update_user_onboarding_state(
    username: str,
    tour_completed: Optional[bool] = None,
    checklist_dismissed: Optional[bool] = None,
) -> bool:
    """Persist first-time onboarding tour and Home checklist dismissal flags."""
    try:
        fields = []
        params: List[Any] = []
        if tour_completed is not None:
            fields.append("onboarding_completed = ?")
            params.append(1 if tour_completed else 0)
        if checklist_dismissed is not None:
            fields.append("onboarding_checklist_dismissed = ?")
            params.append(1 if checklist_dismissed else 0)
        if not fields:
            return False
        params.append(username.strip().lower())
        conn = get_connection()
        cursor = conn.cursor()
        cursor.execute(f"UPDATE users SET {', '.join(fields)} WHERE username = ?", tuple(params))
        conn.commit()
        conn.close()
        return True
    except Exception as e:
        print(f"Error updating onboarding state for {username}: {e}")
        return False

def update_user_gemini_key(username: str, api_key: str) -> bool:
    try:
        conn = get_connection()
        cursor = conn.cursor()
        cursor.execute("UPDATE users SET gemini_api_key = ? WHERE username = ?", (encrypt_secret(api_key.strip()), username.strip().lower()))
        conn.commit()
        conn.close()
        return True
    except Exception as e:
        print(f"Error updating API key for user {username}: {e}")
        return False

def update_user_age(username: str, age: int) -> bool:
    try:
        conn = get_connection()
        cursor = conn.cursor()
        cursor.execute("UPDATE users SET age = ? WHERE username = ?", (age, username.strip().lower()))
        conn.commit()
        conn.close()
        return True
    except Exception as e:
        print(f"Error updating age for user {username}: {e}")
        return False

def update_user_profile(username: str, profile_data: dict) -> bool:
    try:
        conn = get_connection()
        cursor = conn.cursor()
        
        update_fields = []
        params = []
        for key, value in profile_data.items():
            if key in ["full_name", "email", "age", "sex", "dob", "address", "city", "state", "country", "income_range", "occupation", "marital_status", "risk_tolerance", "gemini_api_key", "imap_email", "imap_app_password", "pdf_password", "cas_pdf_password", "pan_number", "mobile_last4"]:
                update_fields.append(f"{key} = ?")
                params.append(encrypt_secret(value) if key in SENSITIVE_USER_FIELDS else value)
                
        if not update_fields:
            return False
            
        params.append(username.strip().lower())
        query = f"UPDATE users SET {', '.join(update_fields)} WHERE username = ?"
        
        cursor.execute(query, tuple(params))
        conn.commit()
        conn.close()
        return True
    except Exception as e:
        print(f"Error updating profile for user {username}: {e}")
        return False

def create_user(username: str, password: str, full_name: str, role: str = "Member", family_id: int = 1) -> Tuple[bool, str]:
    username_clean = username.strip().lower()
    if not username_clean:
        return False, "Username cannot be empty."
    if len(password) < 4:
        return False, "Password must be at least 4 characters long."
        
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute("SELECT COUNT(*) FROM users WHERE username = ?", (username_clean,))
    if cursor.fetchone()[0] > 0:
        conn.close()
        return False, f"User '{username_clean}' already exists."
        
    pwd_hash = hash_password(password)
    cursor.execute("""
        INSERT INTO users (username, password_hash, full_name, role, family_id)
        VALUES (?, ?, ?, ?, ?)
    """, (username_clean, pwd_hash, full_name.strip(), role, int(family_id) if family_id is not None else 1))
    conn.commit()
    conn.close()
    return True, f"User '{username_clean}' created successfully!"

def update_user_password(username: str, new_password: str) -> Tuple[bool, str]:
    if len(new_password) < 4:
        return False, "Password must be at least 4 characters long."
        
    conn = get_connection()
    cursor = conn.cursor()
    pwd_hash = hash_password(new_password)
    cursor.execute("UPDATE users SET password_hash = ? WHERE username = ?", (pwd_hash, username.strip().lower()))
    updated = cursor.rowcount > 0
    conn.commit()
    conn.close()
    if updated:
        return True, "Password updated successfully!"
    return False, "User not found."

def update_user_role(username: str, new_role: str) -> Tuple[bool, str]:
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute("UPDATE users SET role = ? WHERE username = ?", (new_role, username.strip().lower()))
    updated = cursor.rowcount > 0
    conn.commit()
    conn.close()
    if updated:
        return True, f"Role for '{username}' updated to '{new_role}'."
    return False, "User not found."

def get_all_users(family_id: Optional[int] = 1) -> List[Dict[str, Any]]:
    conn = get_connection()
    cursor = conn.cursor()
    if family_id is None or family_id == 0:
        cursor.execute("""
            SELECT u.id, u.username, u.full_name, u.role, u.family_id, f.family_name, u.created_at
            FROM users u
            LEFT JOIN families f ON u.family_id = f.id
            ORDER BY u.family_id ASC, u.username ASC
        """)
    else:
        cursor.execute("""
            SELECT u.id, u.username, u.full_name, u.role, u.family_id, f.family_name, u.created_at
            FROM users u
            LEFT JOIN families f ON u.family_id = f.id
            WHERE u.family_id = ?
            ORDER BY u.username ASC
        """, (int(family_id),))
    rows = cursor.fetchall()
    conn.close()
    users = []
    for r in rows:
        if isinstance(r, sqlite3.Row):
            users.append(dict(r))
        else:
            users.append({
                "id": r[0], "username": r[1], "full_name": r[2], "role": r[3],
                "family_id": r[4], "family_name": r[5] or "Primary Household", "created_at": r[6]
            })
    return users

def delete_user(username: str) -> Tuple[bool, str]:
    if username.strip().lower() == "admin":
        return False, "Default admin account cannot be deleted."
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute("DELETE FROM users WHERE username = ?", (username.strip().lower(),))
    deleted = cursor.rowcount > 0
    conn.commit()
    conn.close()
    if deleted:
        return True, f"User '{username}' deleted successfully."
    return False, "User not found."

# ----------------------------------------------------
# EXPENSE MANAGEMENT & DATA ACCESS
# ----------------------------------------------------
def _build_visibility_clause(username: Optional[str] = None, view_mode: str = "Family", family_id: Optional[int] = 1) -> Tuple[str, List[Any]]:
    """
    Constructs SQL clause based on view mode and family_id:
    - If family_id is None or 0 (Super Admin All-Families Mode): No family_id filter.
    - Otherwise: Appends AND family_id = ?
    """
    user_clean = (username or "admin").strip().lower()
    
    if family_id is None or family_id == 0:
        if view_mode == "Private":
            return " AND (username = ? AND visibility = 'Private')", [user_clean]
        elif view_mode == "Family":
            return " AND (visibility = 'Family' OR username = ? OR username IS NULL)", [user_clean]
        else: # All Accessible or SuperAdmin
            return "", []
    else:
        fam_id = int(family_id)
        if view_mode == "Private":
            return " AND family_id = ? AND (username = ? AND visibility = 'Private')", [fam_id, user_clean]
        elif view_mode == "Family":
            return " AND family_id = ? AND (visibility = 'Family' OR username = ? OR username IS NULL)", [fam_id, user_clean]
        else: # All Accessible
            return " AND family_id = ? AND (visibility = 'Family' OR username = ? OR username IS NULL)", [fam_id, user_clean]

def insert_expenses(
    expense_rows: List[Dict[str, Any]], 
    source: str = "Manual",
    username: str = "admin",
    visibility: str = "Family",
    family_id: int = 1
) -> int:
    from config import get_indian_half_year, parse_indian_date
    conn = get_connection()
    cursor = conn.cursor()
    user_clean = username.strip().lower()
    fam_id = int(family_id) if family_id else 1
    rows_to_insert = []

    for row in expense_rows:
        raw_date = row.get("date")
        if raw_date is None or pd.isna(raw_date) or str(raw_date).strip() == "":
            continue

        dt = parse_indian_date(raw_date)
        if dt is None:
            continue

        fy = get_indian_fy(dt)
        q_code, _ = get_indian_quarter(dt)
        h_code, _ = get_indian_half_year(dt)
        cat = row.get("category", "Miscellaneous")
        desc = row.get("description", "")
        row_vis = row.get("visibility", visibility)

        raw_amt = row.get("amount")
        if raw_amt is None or pd.isna(raw_amt):
            continue

        try:
            if isinstance(raw_amt, str):
                raw_amt = raw_amt.replace("₹", "").replace("Rs", "").replace("INR", "").replace(",", "").strip()
            amt = float(raw_amt)
            if math.isnan(amt) or math.isinf(amt) or amt <= 0:
                continue
        except (ValueError, TypeError):
            continue

        t_type = row.get("transaction_type", "Expense")
        row_source = row.get("_source_file")
        actual_source = f"AI Import ({row_source})" if row_source else source

        rows_to_insert.append(
            (dt.isoformat(), fy, q_code, h_code, cat, str(desc), amt, actual_source, user_clean, row_vis, fam_id, t_type)
        )

    if rows_to_insert:
        cursor.executemany("""
            INSERT INTO expenses (expense_date, financial_year, quarter, half_year, category, description, amount, source_note, username, visibility, family_id, transaction_type)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, rows_to_insert)

    conn.commit()
    conn.close()
    return len(rows_to_insert)

def get_expenses_df(
    fy: Optional[str] = None, 
    category: Optional[str] = None,
    username: Optional[str] = None,
    view_mode: str = "Family",
    family_id: Optional[int] = 1,
    transaction_type: Optional[str] = "Expense"
) -> pd.DataFrame:
    conn = get_connection()
    if transaction_type and transaction_type != "All":
        query = "SELECT * FROM expenses WHERE transaction_type = ?"
        params = [transaction_type]
    else:
        query = "SELECT * FROM expenses WHERE 1=1"
        params = []
    
    if (username == "admin" or view_mode == "SuperAdmin") and (family_id is None or family_id == 0):
        # Super Admin viewing entire database across all families
        pass
    else:
        vis_clause, vis_params = _build_visibility_clause(username, view_mode, family_id)
        query += vis_clause
        params.extend(vis_params)
    
    if fy and fy != "All FYs":
        query += " AND financial_year = ?"
        params.append(fy)
    if category and category != "All Categories":
        query += " AND category = ?"
        params.append(category)
        
    query += " ORDER BY expense_date DESC"
    df = pd.read_sql_query(query, conn, params=params)
    conn.close()
    
    if not df.empty and "expense_date" in df.columns:
        df["expense_date"] = pd.to_datetime(df["expense_date"])
        df["Month_Year"] = df["expense_date"].dt.strftime("%b %Y")
        df["Month_Key"] = df["expense_date"].dt.strftime("%Y-%m")
        df["Year"] = df["expense_date"].dt.year
    return df

def get_all_financial_years(username: Optional[str] = None, view_mode: str = "Family", family_id: int = 1) -> List[str]:
    conn = get_connection()
    cursor = conn.cursor()
    query = "SELECT DISTINCT financial_year FROM expenses WHERE 1=1"
    vis_clause, vis_params = _build_visibility_clause(username, view_mode, family_id)
    query += vis_clause + " ORDER BY financial_year DESC"
    cursor.execute(query, vis_params)
    fys = [row[0] for row in cursor.fetchall()]
    conn.close()
    
    current_fy = get_indian_fy(datetime.date.today())
    if current_fy not in fys:
        fys.insert(0, current_fy)
    return fys

def get_category_breakdown(fy: Optional[str] = None, username: Optional[str] = None, view_mode: str = "Family", family_id: int = 1, transaction_type: str = "Expense") -> pd.DataFrame:
    conn = get_connection()
    query = """
        SELECT category, SUM(amount) as Total_Amount, COUNT(*) as Transaction_Count, AVG(amount) as Avg_Amount
        FROM expenses
        WHERE transaction_type = ?
    """
    params = [transaction_type]
    vis_clause, vis_params = _build_visibility_clause(username, view_mode, family_id)
    query += vis_clause
    params.extend(vis_params)
    
    if fy and fy != "All FYs":
        query += " AND financial_year = ?"
        params.append(fy)
        
    query += " GROUP BY category ORDER BY Total_Amount DESC"
    df = pd.read_sql_query(query, conn, params=params)
    conn.close()
    return df

def get_monthly_trend_df(fy: Optional[str] = None, username: Optional[str] = None, view_mode: str = "Family", family_id: int = 1) -> pd.DataFrame:
    conn = get_connection()
    query = """
        SELECT strftime('%Y-%m', expense_date) as YearMonth, financial_year, category, SUM(amount) as Monthly_Total
        FROM expenses
        WHERE 1=1
    """
    params = []
    vis_clause, vis_params = _build_visibility_clause(username, view_mode, family_id)
    query += vis_clause
    params.extend(vis_params)
    
    if fy and fy != "All FYs":
        query += " AND financial_year = ?"
        params.append(fy)
        
    query += " GROUP BY YearMonth, category ORDER BY YearMonth ASC"
    df = pd.read_sql_query(query, conn, params=params)
    conn.close()
    return df

def get_quarterly_trend_df(fy: Optional[str] = None, username: Optional[str] = None, view_mode: str = "Family", family_id: int = 1) -> pd.DataFrame:
    conn = get_connection()
    query = """
        SELECT financial_year, quarter, category, SUM(amount) as Quarterly_Total
        FROM expenses
        WHERE 1=1
    """
    params = []
    vis_clause, vis_params = _build_visibility_clause(username, view_mode, family_id)
    query += vis_clause
    params.extend(vis_params)
    
    if fy and fy != "All FYs":
        query += " AND financial_year = ?"
        params.append(fy)
        
    query += " GROUP BY financial_year, quarter, category ORDER BY financial_year ASC, quarter ASC"
    df = pd.read_sql_query(query, conn, params=params)
    conn.close()
    return df

def get_period_surge_analytics(
    timeframe_type: str = "Month-wise",
    selected_period: Optional[str] = None,
    fy: Optional[str] = None,
    username: Optional[str] = None,
    view_mode: str = "Family",
    family_id: int = 1
) -> Tuple[pd.DataFrame, List[str]]:
    """
    Computes period spend vs historical baseline average per category for any timeframe:
    - timeframe_type: 'Month-wise', 'Quarter-wise', 'Half Year-wise', 'Financial Year'
    - selected_period: e.g. '2024-05', 'Q1', 'H1', 'FY 2024-25'
    Returns (surge_df, available_periods_list).
    """
    all_df = get_expenses_df(fy=None, username=username, view_mode=view_mode, family_id=family_id)
    if all_df.empty:
        return pd.DataFrame(), []

    all_df["expense_date"] = pd.to_datetime(all_df["expense_date"])
    all_df["Month_Year"] = all_df["expense_date"].dt.strftime("%Y-%m")

    # Determine grouping column based on timeframe_type
    if timeframe_type == "Month-wise":
        period_col = "Month_Year"
    elif timeframe_type == "Quarter-wise":
        period_col = "quarter"
    elif timeframe_type == "Half Year-wise":
        period_col = "half_year"
    else:
        period_col = "financial_year"

    # Filter by FY if specified and not 'All FYs'
    filtered_df = all_df.copy()
    if fy and fy != "All FYs":
        filtered_df = filtered_df[filtered_df["financial_year"] == fy]

    if filtered_df.empty:
        return pd.DataFrame(), []

    available_periods = sorted(filtered_df[period_col].dropna().unique().tolist(), reverse=True)
    if not available_periods:
        return pd.DataFrame(), []

    target_period = selected_period if (selected_period and selected_period in available_periods) else available_periods[0]

    # Selected period dataframe
    period_df = filtered_df[filtered_df[period_col] == target_period]
    period_cat_spend = period_df.groupby("category")["amount"].sum().reset_index()
    period_cat_spend.rename(columns={"amount": "Period_Spend"}, inplace=True)

    # Historical baseline average per category
    period_summary = filtered_df.groupby([period_col, "category"])["amount"].sum().reset_index()
    hist_baseline = period_summary[period_summary[period_col] != target_period].groupby("category")["amount"].mean().reset_index()
    if hist_baseline.empty:
        hist_baseline = period_summary.groupby("category")["amount"].mean().reset_index()
    hist_baseline.rename(columns={"amount": "Baseline_Avg"}, inplace=True)

    # Master Category DataFrame
    cat_df = pd.DataFrame({"category": EXPENSE_CATEGORIES})
    merged = pd.merge(cat_df, period_cat_spend, on="category", how="left").fillna(0.0)
    merged = pd.merge(merged, hist_baseline, on="category", how="left").fillna(0.0)

    merged["Period_Spend"] = merged["Period_Spend"].astype(float)
    merged["Baseline_Avg"] = merged["Baseline_Avg"].astype(float)
    merged["Surge_Amount"] = (merged["Period_Spend"] - merged["Baseline_Avg"]).astype(float)

    baseline_s = merged["Baseline_Avg"]
    surge_pct = ((merged["Period_Spend"] - baseline_s) / baseline_s) * 100.0
    merged["Surge_%"] = surge_pct.where(baseline_s > 0, 0.0).astype(float)

    # Anomaly Flag: Surge >= 15% AND Surge Amount > 500
    merged["Is_Anomaly"] = (merged["Surge_%"] >= 15.0) & (merged["Surge_Amount"] > 500.0)

    # Sort by Surge_% descending
    merged = merged.sort_values(by="Surge_%", ascending=False).reset_index(drop=True)

    return merged, available_periods

def get_surge_categories(fy: str, username: Optional[str] = None, view_mode: str = "Family", family_id: int = 1) -> pd.DataFrame:
    df = get_expenses_df(fy=fy, username=username, view_mode=view_mode, family_id=family_id)
    if df.empty:
        return pd.DataFrame()
        
    category_summary = df.groupby("category")["amount"].agg(
        Total="sum", Count="count", Avg_Txn="mean", Max_Txn="max"
    ).reset_index()
    
    latest_month = df["Month_Year"].iloc[0] if not df.empty else None
    
    recent_month_df = df[df["Month_Year"] == latest_month].groupby("category")["amount"].sum().reset_index()
    recent_month_df.rename(columns={"amount": "Latest_Month_Spend"}, inplace=True)
    
    prev_months_df = df[df["Month_Year"] != latest_month].groupby("category")["amount"].mean().reset_index()
    prev_months_df.rename(columns={"amount": "Hist_Monthly_Avg"}, inplace=True)
    
    merged = pd.merge(category_summary, recent_month_df, on="category", how="left").fillna(0.0)
    merged = pd.merge(merged, prev_months_df, on="category", how="left").fillna(0.0)
    
    hist_avg = merged["Hist_Monthly_Avg"].astype(float)
    latest_spend = merged["Latest_Month_Spend"].astype(float)
    surge_series = ((latest_spend - hist_avg) / hist_avg) * 100.0
    merged["Surge_%"] = surge_series.where(hist_avg > 0, 0.0).astype(float)
    
    merged = merged.sort_values(by="Surge_%", ascending=False)
    return merged

def set_category_budget(fy: str, category: str, monthly_limit: float, annual_limit: float, family_id: int = 1):
    conn = get_connection()
    cursor = conn.cursor()
    fam_id = int(family_id) if family_id else 1
    cursor.execute("DELETE FROM budgets WHERE financial_year = ? AND category = ? AND family_id = ?", (fy, category, fam_id))
    cursor.execute("""
        INSERT INTO budgets (financial_year, category, monthly_limit, annual_limit, family_id)
        VALUES (?, ?, ?, ?, ?)
    """, (fy, category, monthly_limit, annual_limit, fam_id))
    conn.commit()
    conn.close()

def batch_set_category_budgets(fy: str, budget_records: List[Dict[str, Any]], family_id: int = 1) -> int:
    """
    Saves multiple category budget targets for a given financial year in a batch transaction.
    """
    if not budget_records:
        return 0
    conn = get_connection()
    cursor = conn.cursor()
    fam_id = int(family_id) if family_id else 1

    # Remove old budgets for this FY & family_id to cleanly save new allocations
    cursor.execute("DELETE FROM budgets WHERE financial_year = ? AND family_id = ?", (fy, fam_id))

    rows_to_insert = []
    for r in budget_records:
        cat = r.get("category")
        m_limit = float(r.get("monthly_limit", 0.0))
        a_limit = float(r.get("annual_limit", m_limit * 12))
        if cat and cat in EXPENSE_CATEGORIES:
            rows_to_insert.append((fy, cat, m_limit, a_limit, fam_id))

    if rows_to_insert:
        cursor.executemany("""
            INSERT INTO budgets (financial_year, category, monthly_limit, annual_limit, family_id)
            VALUES (?, ?, ?, ?, ?)
        """, rows_to_insert)

    conn.commit()
    conn.close()
    return len(rows_to_insert)

def get_category_budget(fy: str, category: str, family_id: int = 1) -> pd.DataFrame:
    """
    Returns the budget record for a specific category in a financial year.
    """
    conn = get_connection()
    fam_id = int(family_id) if family_id else 1
    query = "SELECT category, monthly_limit, annual_limit FROM budgets WHERE financial_year = ? AND category = ? AND family_id = ?"
    df = pd.read_sql_query(query, conn, params=[fy, category, fam_id])
    conn.close()
    return df


def get_suggested_budgets(fy: str, username: Optional[str] = None, view_mode: str = "Family", target_total_monthly: Optional[float] = None, family_id: Optional[int] = 1) -> pd.DataFrame:
    """
    Calculates historical average monthly spending per category and optional proportional allocation for target monthly budget.
    """
    df = get_expenses_df(fy=None, username=username, view_mode=view_mode, family_id=family_id)
    conn = get_connection()
    if family_id is None or family_id == 0:
        b_df = pd.read_sql_query("SELECT category, monthly_limit, annual_limit FROM budgets WHERE financial_year = ?", conn, params=[fy])
    else:
        b_df = pd.read_sql_query("SELECT category, monthly_limit, annual_limit FROM budgets WHERE financial_year = ? AND family_id = ?", conn, params=[fy, int(family_id)])
    conn.close()

    cat_df = pd.DataFrame({"category": EXPENSE_CATEGORIES})
    
    if df.empty:
        merged = pd.merge(cat_df, b_df, on="category", how="left").fillna(0.0)
        merged["hist_monthly_avg"] = 0.0
        merged["suggested_monthly"] = merged["monthly_limit"].apply(lambda x: float(x) if float(x) > 0 else 10000.0)
        merged["annual_limit"] = merged["suggested_monthly"] * 12.0
        return merged

    # Compute true historical average by dividing total sum per category by total active months
    total_months = df["Month_Year"].nunique()
    if total_months == 0:
        total_months = 1
    
    hist_sum = df.groupby("category")["amount"].sum().reset_index()
    hist_sum["hist_monthly_avg"] = hist_sum["amount"] / float(total_months)
    hist_avg = hist_sum[["category", "hist_monthly_avg"]]

    merged = pd.merge(cat_df, hist_avg, on="category", how="left").fillna(0.0)
    merged = pd.merge(merged, b_df, on="category", how="left").fillna(0.0)

    total_hist_avg = float(merged["hist_monthly_avg"].sum())

    if target_total_monthly and target_total_monthly > 0 and total_hist_avg > 0:
        merged["suggested_monthly"] = (merged["hist_monthly_avg"] / total_hist_avg) * float(target_total_monthly)
    else:
        merged["suggested_monthly"] = merged["hist_monthly_avg"]

    merged["suggested_monthly"] = merged["suggested_monthly"].round(2)
    merged["annual_limit"] = (merged["suggested_monthly"] * 12.0).round(2)

    return merged

def get_budget_status(fy: str, username: Optional[str] = None, view_mode: str = "Family", family_id: Optional[int] = 1) -> pd.DataFrame:
    conn = get_connection()
    if family_id is None or family_id == 0:
        b_df = pd.read_sql_query("SELECT category, monthly_limit, annual_limit FROM budgets WHERE financial_year = ?", conn, params=[fy])
    else:
        b_df = pd.read_sql_query("SELECT category, monthly_limit, annual_limit FROM budgets WHERE financial_year = ? AND family_id = ?", conn, params=[fy, int(family_id)])
    conn.close()
    
    e_df = get_category_breakdown(fy=fy, username=username, view_mode=view_mode, family_id=family_id)
    
    cat_df = pd.DataFrame({"category": EXPENSE_CATEGORIES})
    merged = pd.merge(cat_df, b_df, on="category", how="left").fillna(0.0)
    
    if e_df.empty or "Total_Amount" not in e_df.columns:
        merged["Actual_Spent"] = 0.0
    else:
        merged = pd.merge(merged, e_df[["category", "Total_Amount"]], on="category", how="left").fillna(0.0)
        merged.rename(columns={"Total_Amount": "Actual_Spent"}, inplace=True)
    
    annual_limit = merged["annual_limit"].astype(float)
    monthly_limit = merged["monthly_limit"].astype(float)
    annual_budget = annual_limit.copy()
    annual_budget = annual_budget.where(annual_budget > 0, monthly_limit * 12.0)
    
    merged["Annual_Budget"] = annual_budget.astype(float)
    merged["Actual_Spent"] = merged["Actual_Spent"].astype(float)
    merged["Remaining"] = (merged["Annual_Budget"] - merged["Actual_Spent"]).astype(float)
    
    utilization_series = (merged["Actual_Spent"] / merged["Annual_Budget"]) * 100.0
    merged["Utilization_%"] = utilization_series.where(merged["Annual_Budget"] > 0, 0.0).astype(float)
    
    return merged

def delete_expense(expense_id: int):
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute("DELETE FROM expenses WHERE id = ?", (expense_id,))
    conn.commit()
    conn.close()

def seed_sample_data_if_empty():
    """Seeds realistic sample data for Indian Financial Year testing if database is empty."""
    global _SEED_CHECKED
    if _SEED_CHECKED:
        return
    try:
        conn = get_connection()
        cursor = conn.cursor()
        cursor.execute("SELECT COUNT(*) FROM expenses")
        count = cursor.fetchone()[0]
        conn.close()
        
        if count > 0:
            _SEED_CHECKED = True
            return
            
        sample_records = [
            {"date": "2024-04-05", "category": "Groceries & Provisions", "description": "Monthly D-Mart provisions", "amount": 12500.00, "visibility": "Family"},
            {"date": "2024-04-10", "category": "Utilities (Electricity/Water/Gas)", "description": "Electricity & Gas Bill", "amount": 3400.00, "visibility": "Family"},
            {"date": "2024-04-15", "category": "Rent & Housing", "description": "Flat House Rent", "amount": 28000.00, "visibility": "Family"},
            {"date": "2024-04-20", "category": "Dining & Swiggy/Zomato", "description": "Weekend family dining", "amount": 4200.00, "visibility": "Family"},
            {"date": "2024-04-25", "category": "Transportation & Fuel", "description": "Car petrol refilling", "amount": 6500.00, "visibility": "Family"},
            {"date": "2024-05-02", "category": "Groceries & Provisions", "description": "Monthly ration & snacks", "amount": 13200.00, "visibility": "Family"},
            {"date": "2024-05-12", "category": "Healthcare & Medicines", "description": "Apollo pharmacy medicines", "amount": 4800.00, "visibility": "Family"},
            {"date": "2024-05-18", "category": "Domestic Help & Services", "description": "Maid & Cook salary", "amount": 9500.00, "visibility": "Family"},
            {"date": "2024-05-28", "category": "Shopping & Apparel", "description": "Summer clothing purchase", "amount": 8400.00, "visibility": "Private"},
            {"date": "2024-06-04", "category": "Groceries & Provisions", "description": "Vegetables & groceries", "amount": 14100.00, "visibility": "Family"},
            {"date": "2024-06-15", "category": "Rent & Housing", "description": "Flat Rent", "amount": 28000.00, "visibility": "Family"},
            {"date": "2024-06-22", "category": "Utilities (Electricity/Water/Gas)", "description": "Summer AC electricity bill", "amount": 6200.00, "visibility": "Family"},
            {"date": "2025-04-05", "category": "Groceries & Provisions", "description": "Monthly Provisions", "amount": 14800.00, "visibility": "Family"},
            {"date": "2025-04-12", "category": "Rent & Housing", "description": "Flat Rent (Revised)", "amount": 30000.00, "visibility": "Family"},
            {"date": "2025-05-10", "category": "Healthcare & Medicines", "description": "Annual health checkups", "amount": 12000.00, "visibility": "Family"},
            {"date": "2025-06-15", "category": "Utilities (Electricity/Water/Gas)", "description": "AC Electricity peak bill", "amount": 7800.00, "visibility": "Family"}
        ]
        
        insert_expenses(sample_records, source="Sample Seeder", username="admin", visibility="Family")
        _SEED_CHECKED = True
    except Exception as e:
        print(f"[Seed] Sample data seeding skipped or failed ({e})")

def get_cumulative_metrics(fy: Optional[str] = None, username: Optional[str] = None, view_mode: str = "Family", family_id: Optional[int] = 1) -> Dict[str, float]:
    df = get_expenses_df(fy=fy, username=username, view_mode=view_mode, family_id=family_id)
    if df.empty:
        return {"YTD": 0.0, "QTD": 0.0, "H1": 0.0, "H2": 0.0}
        
    ytd_total = float(df["amount"].sum())
    h1_total = float(df[df["half_year"] == "H1"]["amount"].sum()) if "half_year" in df.columns else 0.0
    h2_total = float(df[df["half_year"] == "H2"]["amount"].sum()) if "half_year" in df.columns else 0.0
    
    today = datetime.date.today()
    curr_q, _ = get_indian_quarter(today)
    qtd_total = float(df[df["quarter"] == curr_q]["amount"].sum())
    
    return {
        "YTD": ytd_total,
        "QTD": qtd_total,
        "H1": h1_total,
        "H2": h2_total
    }

def delete_month_expenses(month_year_label: str) -> int:
    conn = get_connection()
    cursor = conn.cursor()
    try:
        dt = datetime.datetime.strptime(month_year_label, "%b %Y")
        ym = dt.strftime("%Y-%m")
    except Exception:
        ym = month_year_label
        
    cursor.execute("""
        DELETE FROM expenses 
        WHERE strftime('%Y-%m', expense_date) = ? 
           OR expense_date LIKE ?
    """, (ym, f"{ym}%"))
    
    deleted_count = cursor.rowcount
    conn.commit()
    conn.close()
    return deleted_count

def update_expenses_df(updated_df: pd.DataFrame) -> int:
    from config import get_indian_half_year
    conn = get_connection()
    cursor = conn.cursor()
    updated_count = 0
    
    for _, row in updated_df.iterrows():
        exp_id = row.get("id")
        if not exp_id or pd.isna(exp_id):
            continue
            
        raw_date = row.get("expense_date") or row.get("date")
        if raw_date is None or pd.isna(raw_date):
            continue
            
        from config import parse_indian_date
        dt = parse_indian_date(raw_date)
        if dt is None:
            continue
            
        fy = get_indian_fy(dt)
        q_code, _ = get_indian_quarter(dt)
        h_code, _ = get_indian_half_year(dt)
        cat = row.get("category", "Miscellaneous")
        desc = str(row.get("description", ""))
        vis = str(row.get("visibility", "Family"))
        
        try:
            amt = float(row.get("amount", 0.0))
        except (ValueError, TypeError):
            continue
            
        t_type = row.get("transaction_type", "Expense")
        if pd.isna(t_type) or not str(t_type).strip():
            t_type = "Expense"
        else:
            t_type = str(t_type).strip().title()
            if t_type not in ["Expense", "Income"]:
                t_type = "Expense"

        cursor.execute("""
            UPDATE expenses
            SET expense_date = ?,
                financial_year = ?,
                quarter = ?,
                half_year = ?,
                category = ?,
                description = ?,
                amount = ?,
                visibility = ?,
                transaction_type = ?
            WHERE id = ?
        """, (dt.isoformat(), fy, q_code, h_code, cat, desc, amt, vis, t_type, int(exp_id)))
        updated_count += 1
        
    conn.commit()
    conn.close()
    return updated_count

def delete_multiple_expenses(id_list: List[int]) -> int:
    if not id_list:
        return 0
    conn = get_connection()
    cursor = conn.cursor()
    placeholders = ",".join(["?"] * len(id_list))
    cursor.execute(f"DELETE FROM expenses WHERE id IN ({placeholders})", id_list)
    cnt = cursor.rowcount
    conn.commit()
    conn.close()
    return cnt

# ----------------------------------------------------
# ACTIVE INVESTMENT HOLDINGS CRUD
# ----------------------------------------------------
def insert_investment(
    username: str,
    platform: str,
    investment_type: str,
    investment_amount: float,
    year_invested: int,
    current_value: float,
    family_id: int = 1,
    units: float = 0.0,
    avg_buy_price: float = 0.0,
    market_cap: str = "Unknown",
    sector_segment: str = "Unknown",
    last_live_price: float = 0.0,
    description: str = "",
    resolved_name: str = "",
    stop_loss_pct: float = 0.0,
    target_profit_pct: float = 0.0
) -> int:
    conn = get_connection()
    cursor = conn.cursor()
    fid = int(family_id) if family_id is not None else None
    cursor.execute("""
        INSERT INTO investments (username, platform, investment_type, investment_amount, year_invested, current_value, family_id, units, avg_buy_price, market_cap, sector_segment, last_live_price, description, resolved_name, stop_loss_pct, target_profit_pct, last_updated_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
    """, (username, platform, investment_type, float(investment_amount), int(year_invested), float(current_value), fid, float(units), float(avg_buy_price), market_cap, sector_segment, float(last_live_price), description, resolved_name, float(stop_loss_pct), float(target_profit_pct)))
    inv_id = cursor.lastrowid
    conn.commit()
    conn.close()
    return inv_id

def batch_insert_investments(investments_list: List[Dict[str, Any]], username: str, family_id: int = 1) -> int:
    if not investments_list:
        return 0
    conn = get_connection()
    cursor = conn.cursor()
    count = 0
    fid = int(family_id) if family_id is not None else None
    for inv in investments_list:
        _u_val = float(inv.get("units", 0.0) or 0.0)
        _c_val = float(inv.get("current_value", inv.get("amount", 0.0)) or 0.0)
        _init_unit_px = round(_c_val / _u_val, 4) if _u_val > 0 and _c_val > 0 else 0.0
        cursor.execute("""
            INSERT INTO investments (username, platform, investment_type, investment_amount, year_invested, current_value, family_id, units, avg_buy_price, market_cap, sector_segment, last_live_price, last_updated_at, description, resolved_name, stop_loss_pct, target_profit_pct, isin, folio_number, last_reconciled_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
        """, (
            username, 
            inv.get("platform", "Unknown"), 
            inv.get("type", "Equity"), 
            float(inv.get("amount", 0.0)), 
            int(inv.get("year_invested", datetime.datetime.now().year)), 
            _c_val, 
            fid,
            _u_val,
            float(inv.get("avg_buy_price", 0.0)),
            inv.get("market_cap", "Unknown"),
            inv.get("sector_segment", "Unknown"),
            _init_unit_px,
            inv.get("name_or_symbol", inv.get("platform", "Unknown")),
            inv.get("resolved_name", ""),
            float(inv.get("stop_loss_pct", 0.0)),
            float(inv.get("target_profit_pct", 0.0)),
            str(inv.get("isin", "") or "").strip().upper(),
            str(inv.get("folio_number", "") or "").strip(),
        ))
        count += 1
    conn.commit()
    conn.close()
    return count

def get_user_investments_df(username: Optional[str] = None, family_id: Optional[int] = 1) -> pd.DataFrame:
    conn = get_connection()
    query = (
        "SELECT id, username, platform, investment_type, investment_amount, year_invested, "
        "current_value, family_id, units, avg_buy_price, market_cap, sector_segment, "
        "last_live_price, last_updated_at, created_at, description, resolved_name, "
        "stop_loss_pct, target_profit_pct, isin, folio_number, last_reconciled_at, "
        "ticker_symbol, prev_close_price, price_source, price_sync_status, price_as_of "
        "FROM investments"
    )
    params = []
    if family_id is not None and family_id != 0:
        query += " WHERE family_id = ?"
        params.append(int(family_id))
        if username:
            query += " AND username = ?"
            params.append(username)
    else:
        if username and username != "admin":
            query += " WHERE username = ?"
            params.append(username)
    query += " ORDER BY current_value DESC"
    df = pd.read_sql_query(query, conn, params=params)
    conn.close()
    if not df.empty:
        df["investment_amount"] = df["investment_amount"].astype(float)
        df["current_value"] = df["current_value"].astype(float)
        df["unrealized_gain"] = (df["current_value"] - df["investment_amount"]).astype(float)
        amt = df["investment_amount"]
        returns_pct = ((df["current_value"] - amt) / amt) * 100.0
        df["returns_pct"] = returns_pct.where(amt > 0, 0.0).round(2)

        # Compute 1-day P&L where live & previous close prices are available
        _live = pd.to_numeric(df.get("last_live_price", 0.0), errors="coerce").fillna(0.0)
        _prev = pd.to_numeric(df.get("prev_close_price", 0.0), errors="coerce").fillna(0.0)
        _units = pd.to_numeric(df.get("units", 0.0), errors="coerce").fillna(0.0)
        _valid_1d = (_live > 0) & (_prev > 0) & (_units > 0)
        df["day_change_val"] = ((_live - _prev) * _units).where(_valid_1d, 0.0).round(2)
        df["day_change_pct"] = (((_live - _prev) / _prev) * 100.0).where(_valid_1d, 0.0).round(2)

        # If description is missing for legacy entries, fill with platform
        if "description" not in df.columns:
            df["description"] = df["platform"]
        else:
            df["description"] = df["description"].fillna(df["platform"])
        for _tc in ("ticker_symbol", "price_source", "price_sync_status", "price_as_of"):
            if _tc in df.columns:
                df[_tc] = df[_tc].fillna("")
    return df

def update_investments_df(df: pd.DataFrame) -> int:
    if df.empty:
        return 0
    conn = get_connection()
    cursor = conn.cursor()
    updated_count = 0
    for idx, row in df.iterrows():
        inv_id = row.get("id")
        if not inv_id or pd.isna(inv_id):
            continue
        platform = str(row.get("platform", "Other"))
        inv_type = str(row.get("investment_type", "Other"))
        
        try:
            inv_amt = float(row.get("investment_amount", 0.0))
            yr = int(row.get("year_invested", 2024))
            curr_val = float(row.get("current_value", inv_amt))
            units = float(row.get("units", 0.0))
            avg_buy_price = float(row.get("avg_buy_price", 0.0))
            market_cap = str(row.get("market_cap", "Unknown"))
            sector_segment = str(row.get("sector_segment", "Unknown"))
            last_live_price = float(row.get("last_live_price", 0.0) or 0.0)
            prev_close_price = float(row.get("prev_close_price", 0.0) or 0.0)
            description = str(row.get("description", platform))
            resolved_name = str(row.get("resolved_name", ""))
            stop_loss_pct = float(row.get("stop_loss_pct", 0.0) or 0.0)
            target_profit_pct = float(row.get("target_profit_pct", 0.0) or 0.0)
            ticker_symbol = str(row.get("ticker_symbol", "") or "").strip()
            price_source = str(row.get("price_source", "") or "Manual").strip()
            price_sync_status = str(row.get("price_sync_status", "") or "").strip()
            price_as_of = str(row.get("price_as_of", "") or "").strip()
        except (ValueError, TypeError):
            continue

        cursor.execute("""
            UPDATE investments
            SET platform = ?,
                investment_type = ?,
                investment_amount = ?,
                year_invested = ?,
                current_value = ?,
                units = ?,
                avg_buy_price = ?,
                market_cap = ?,
                sector_segment = ?,
                last_live_price = ?,
                prev_close_price = ?,
                description = ?,
                resolved_name = ?,
                stop_loss_pct = ?,
                target_profit_pct = ?,
                ticker_symbol = ?,
                price_source = ?,
                price_sync_status = ?,
                price_as_of = ?,
                last_updated_at = CURRENT_TIMESTAMP
            WHERE id = ?
        """, (
            platform, inv_type, inv_amt, yr, curr_val, units, avg_buy_price,
            market_cap, sector_segment, last_live_price, prev_close_price,
            description, resolved_name, stop_loss_pct, target_profit_pct,
            ticker_symbol, price_source, price_sync_status, price_as_of,
            int(inv_id),
        ))
        updated_count += 1

    conn.commit()
    conn.close()
    return updated_count

def delete_investment(investment_id: int) -> bool:
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute("DELETE FROM investments WHERE id = ?", (int(investment_id),))
    conn.commit()
    conn.close()
    return True

def delete_all_investments(username: Optional[str] = None, family_id: Optional[int] = 1) -> int:
    conn = get_connection()
    cursor = conn.cursor()
    
    if family_id is not None and family_id != 0:
        if username:
            cursor.execute("DELETE FROM investments WHERE family_id = ? AND username = ?", (int(family_id), username))
        else:
            cursor.execute("DELETE FROM investments WHERE family_id = ?", (int(family_id),))
    else:
        if username and username != "admin":
            cursor.execute("DELETE FROM investments WHERE username = ?", (username,))
        else:
            # admin superuser fallback (unlikely to hit this without a family_id, but for safety)
            cursor.execute("DELETE FROM investments")
            
    deleted_count = cursor.rowcount
    conn.commit()
    conn.close()
    return deleted_count

def find_duplicate_investments(username: Optional[str] = None, family_id: Optional[int] = 1) -> List[List[Dict[str, Any]]]:
    """
    Finds groups of exact duplicate investments.
    Returns a list of groups (lists), where each group contains dictionaries of the identical rows.
    The first element in each group can be considered the 'original', and the rest as 'duplicates' to delete.
    """
    conn = get_connection()
    conn.row_factory = sqlite3.Row
    cursor = conn.cursor()
    
    query = "SELECT * FROM investments"
    params = []
    if family_id is not None and family_id != 0:
        query += " WHERE family_id = ?"
        params.append(int(family_id))
        if username:
            query += " AND username = ?"
            params.append(username)
    else:
        if username and username != "admin":
            query += " WHERE username = ?"
            params.append(username)
            
    cursor.execute(query, params)
    
    columns = [col[0] for col in cursor.description] if cursor.description else []
    
    rows = cursor.fetchall()
    conn.close()
    
    # Group by all fields except id, created_at, last_updated_at
    groups = {}
    for row in rows:
        if isinstance(row, dict):
            r_dict = row
        elif hasattr(row, "keys"):
            r_dict = dict(row)
        else:
            r_dict = dict(zip(columns, row))
        # Create a tuple of the fields that must match exactly
        key = (
            r_dict.get("username"),
            r_dict.get("family_id"),
            r_dict.get("platform"),
            r_dict.get("investment_type"),
            float(r_dict.get("investment_amount", 0.0)),
            int(r_dict.get("year_invested", 0)),
            float(r_dict.get("current_value", 0.0)),
            float(r_dict.get("units", 0.0)),
            float(r_dict.get("avg_buy_price", 0.0)),
            r_dict.get("description", ""),
            r_dict.get("resolved_name", "")
        )
        if key not in groups:
            groups[key] = []
        groups[key].append(r_dict)
        
    duplicate_groups = [g for g in groups.values() if len(g) > 1]
    return duplicate_groups

def delete_duplicate_investments(duplicate_ids: List[int]) -> int:
    """
    Deletes the specific investment IDs provided in the list.
    """
    if not duplicate_ids:
        return 0
        
    conn = get_connection()
    cursor = conn.cursor()
    
    placeholders = ",".join(["?"] * len(duplicate_ids))
    query = f"DELETE FROM investments WHERE id IN ({placeholders})"
    
    cursor.execute(query, duplicate_ids)
    deleted_count = cursor.rowcount
    conn.commit()
    conn.close()
    return deleted_count

# ----------------------------------------------------
# DEBT & LIABILITIES MANAGEMENT
# ----------------------------------------------------
def add_debt(debt_name: str, debt_category: str, total_principal: float, outstanding_principal: float, interest_rate: float, monthly_emi: float, tenure_months: int, start_date: str, family_id: int) -> int:
    conn = get_connection()
    cursor = conn.cursor()
    fam_id = int(family_id) if family_id else 1
    cursor.execute("""
        INSERT INTO debts (debt_name, debt_category, total_principal, outstanding_principal, interest_rate, monthly_emi, tenure_months, start_date, family_id)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
    """, (debt_name, debt_category, total_principal, outstanding_principal, interest_rate, monthly_emi, tenure_months, start_date, fam_id))
    debt_id = cursor.lastrowid
    conn.commit()
    conn.close()
    return debt_id

def get_debts(family_id: int) -> pd.DataFrame:
    conn = get_connection()
    fam_id = int(family_id) if family_id else 1
    df = pd.read_sql_query("""
        SELECT * FROM debts WHERE family_id = ? ORDER BY created_at DESC
    """, conn, params=(fam_id,))
    conn.close()
    return df

def get_debt_by_id(debt_id: int) -> Optional[Dict[str, Any]]:
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute("SELECT * FROM debts WHERE id = ?", (int(debt_id),))
    row = cursor.fetchone()
    conn.close()
    if row:
        return dict(row)
    return None

def update_debt(debt_id: int, debt_name: str, debt_category: str, total_principal: float, outstanding_principal: float, interest_rate: float, monthly_emi: float, tenure_months: int, start_date: str, family_id: int) -> bool:
    conn = get_connection()
    cursor = conn.cursor()
    fam_id = int(family_id) if family_id else 1
    cursor.execute("""
        UPDATE debts 
        SET debt_name=?, debt_category=?, total_principal=?, outstanding_principal=?, interest_rate=?, monthly_emi=?, tenure_months=?, start_date=?
        WHERE id=? AND family_id=?
    """, (debt_name, debt_category, total_principal, outstanding_principal, interest_rate, monthly_emi, tenure_months, start_date, int(debt_id), fam_id))
    conn.commit()
    rows_affected = cursor.rowcount
    conn.close()
    return rows_affected > 0

def delete_debt(debt_id: int, family_id: Optional[int] = None) -> bool:
    conn = get_connection()
    cursor = conn.cursor()
    if family_id is not None:
        cursor.execute("DELETE FROM debt_payments WHERE debt_id = ? AND (family_id = ? OR family_id IS NULL)", (int(debt_id), int(family_id)))
        cursor.execute("DELETE FROM debts WHERE id = ? AND (family_id = ? OR family_id IS NULL)", (int(debt_id), int(family_id)))
        if cursor.rowcount == 0:
            cursor.execute("DELETE FROM debt_payments WHERE debt_id = ?", (int(debt_id),))
            cursor.execute("DELETE FROM debts WHERE id = ?", (int(debt_id),))
    else:
        cursor.execute("DELETE FROM debt_payments WHERE debt_id = ?", (int(debt_id),))
        cursor.execute("DELETE FROM debts WHERE id = ?", (int(debt_id),))
    conn.commit()
    rows_affected = cursor.rowcount
    conn.close()
    return rows_affected > 0


def add_debt_payment(debt_id: int, payment_date: str, principal_paid: float, interest_paid: float, family_id: int) -> bool:
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute("""
        INSERT INTO debt_payments (debt_id, payment_date, principal_paid, interest_paid, family_id)
        VALUES (?, ?, ?, ?, ?)
    """, (debt_id, payment_date, principal_paid, interest_paid, family_id))
    
    # Also update the outstanding principal on the debt table
    cursor.execute("""
        UPDATE debts 
        SET outstanding_principal = outstanding_principal - ?
        WHERE id = ?
    """, (principal_paid, debt_id))
    
    conn.commit()
    conn.close()
    return True

def get_debt_payments(debt_id: int) -> pd.DataFrame:
    conn = get_connection()
    df = pd.read_sql_query("""
        SELECT * FROM debt_payments WHERE debt_id = ? ORDER BY payment_date DESC
    """, conn, params=(debt_id,))
    conn.close()
    return df

# ----------------------------------------------------
# PORTFOLIO SNAPSHOTS
# ----------------------------------------------------

def record_portfolio_snapshot(family_id: int, total_value: float) -> bool:
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute("""
        INSERT INTO portfolio_snapshots (family_id, total_value, snapshot_time)
        VALUES (?, ?, CURRENT_TIMESTAMP)
    """, (int(family_id) if family_id else 1, float(total_value)))
    conn.commit()
    conn.close()
    return True

def get_portfolio_snapshots_deltas(family_id: int, current_value: float) -> Dict[str, Dict[str, float]]:
    conn = get_connection()
    fam_id = int(family_id) if family_id else 1
    
    # Get all snapshots for the family ordered by time descending
    df = pd.read_sql_query("""
        SELECT snapshot_time, total_value 
        FROM portfolio_snapshots 
        WHERE family_id = ? 
        ORDER BY snapshot_time DESC
    """, conn, params=(fam_id,))
    conn.close()
    
    deltas = {
        "previous_sync": {"value": 0.0, "percent": 0.0},
        "weekly": {"value": 0.0, "percent": 0.0},
        "monthly": {"value": 0.0, "percent": 0.0},
        "yearly": {"value": 0.0, "percent": 0.0},
    }
    
    if df.empty:
        return deltas
        
    df['snapshot_time'] = pd.to_datetime(df['snapshot_time'])
    now = datetime.datetime.now()
    
    def calculate_delta(past_value: float) -> Dict[str, float]:
        if past_value == 0:
            return {"value": current_value, "percent": 100.0 if current_value > 0 else 0.0}
        diff = current_value - past_value
        return {"value": diff, "percent": (diff / past_value) * 100.0}
        
    # Previous Sync (most recent snapshot before current execution context if it exists, or just the very last one)
    # The last snapshot might just be the one we JUST took. 
    # But wait, we should find the one *before* the current sync if possible.
    # We will just take the first row as previous sync if it's older than 1 minute, otherwise the second row.
    prev_sync_val = None
    for _, row in df.iterrows():
        if (now - row['snapshot_time']).total_seconds() > 60:
            prev_sync_val = row['total_value']
            break
    if prev_sync_val is None and len(df) > 1:
        prev_sync_val = df.iloc[1]['total_value']
    
    if prev_sync_val is not None:
        deltas["previous_sync"] = calculate_delta(prev_sync_val)
        
    # Weekly (closest to 7 days ago, but strictly <= 7 days ago or nearest)
    target_weekly = now - datetime.timedelta(days=7)
    target_monthly = now - datetime.timedelta(days=30)
    target_yearly = now - datetime.timedelta(days=365)
    
    def get_closest_value_before(target_date):
        # Filter for dates older than target_date
        older_df = df[df['snapshot_time'] <= target_date]
        if not older_df.empty:
            return older_df.iloc[0]['total_value']
        # If no older date exists, take the oldest one we have
        return df.iloc[-1]['total_value']
        
    deltas["weekly"] = calculate_delta(get_closest_value_before(target_weekly))
    deltas["monthly"] = calculate_delta(get_closest_value_before(target_monthly))
    deltas["yearly"] = calculate_delta(get_closest_value_before(target_yearly))
    
    return deltas

# ----------------------------------------------------
# INCOME SOURCES CRUD
# ----------------------------------------------------

INCOME_TYPES = [
    "Salary / Regular Employment",
    "Business / Self-Employment",
    "Freelance / Consulting",
    "Rental Income",
    "Dividends / Investment Income",
    "Pension / Annuity",
    "Capital Gains",
    "Agricultural Income",
    "Gifts / Inheritance",
    "Other"
]

FREQUENCY_OPTIONS = ["Monthly", "Quarterly", "Half-Yearly", "Annual", "One-Time"]

def _monthly_equivalent(amount: float, frequency: str) -> float:
    """Normalise any income frequency to a monthly equivalent."""
    freq_map = {
        "Monthly": 1.0,
        "Quarterly": 3.0,
        "Half-Yearly": 6.0,
        "Annual": 12.0,
        "One-Time": 12.0  # spread over a year for planning purposes
    }
    divisor = freq_map.get(frequency, 1.0)
    return round(amount / divisor, 2)

def add_income_source(
    username: str,
    family_id: int,
    source_name: str,
    income_type: str,
    amount: float,
    frequency: str = "Monthly",
    effective_from: Optional[str] = None,
    notes: str = "",
    visibility: str = "Family"
) -> int:
    """Insert a new income source row. Returns the new row id."""
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute("""
        INSERT INTO income_sources
            (username, family_id, source_name, income_type, amount, frequency, effective_from, notes, visibility)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
    """, (username, family_id, source_name, income_type, float(amount),
           frequency, effective_from, notes, visibility))
    conn.commit()
    new_id = cursor.lastrowid or 0
    conn.close()
    return int(new_id)

def get_income_sources_df(
    username: str,
    family_id: Optional[int] = None,
    view_mode: str = "Family"
) -> pd.DataFrame:
    """Fetch income sources as a DataFrame."""
    conn = get_connection()
    cursor = conn.cursor()
    if view_mode == "Family" and family_id is not None:
        cursor.execute("""
            SELECT id, username, family_id, source_name, income_type, amount,
                   frequency, effective_from, notes, visibility, created_at
            FROM income_sources
            WHERE family_id = ?
            ORDER BY created_at DESC
        """, (family_id,))
    elif view_mode == "Private":
        cursor.execute("""
            SELECT id, username, family_id, source_name, income_type, amount,
                   frequency, effective_from, notes, visibility, created_at
            FROM income_sources
            WHERE username = ?
            ORDER BY created_at DESC
        """, (username,))
    else:  # All
        cursor.execute("""
            SELECT id, username, family_id, source_name, income_type, amount,
                   frequency, effective_from, notes, visibility, created_at
            FROM income_sources
            WHERE family_id = ? OR username = ?
            ORDER BY created_at DESC
        """, (family_id, username))

    rows = cursor.fetchall()
    cols = ["id", "username", "family_id", "source_name", "income_type", "amount",
            "frequency", "effective_from", "notes", "visibility", "created_at"]
    conn.close()
    if not rows:
        return pd.DataFrame(columns=cols)
    df = pd.DataFrame([dict(zip(cols, r)) for r in rows])
    df["monthly_equivalent"] = df.apply(
        lambda r: _monthly_equivalent(float(r["amount"]), r["frequency"]), axis=1
    )
    return df

def delete_income_source(income_id: int, family_id: Optional[int] = None) -> bool:
    """Delete an income source by id.

    Only deletes the record if it belongs to the given family_id (or has no
    family_id assigned). The unconstrained fallback has been removed to prevent
    accidental deletion of income sources that do not belong to the caller.
    """
    try:
        conn = get_connection()
        cursor = conn.cursor()
        if family_id is not None:
            # Restrict deletion to records that actually belong to this family.
            # The OR family_id IS NULL handles legacy rows with no family assigned.
            cursor.execute(
                "DELETE FROM income_sources WHERE id = ? AND (family_id = ? OR family_id IS NULL)",
                (int(income_id), int(family_id))
            )
        else:
            # No family context — only delete by id (single-user scenario).
            cursor.execute(
                "DELETE FROM income_sources WHERE id = ?",
                (int(income_id),)
            )
        rows_affected = cursor.rowcount
        conn.commit()
        conn.close()
        return rows_affected > 0
    except Exception:
        return False

def update_income_source(income_id: int, **kwargs) -> bool:
    """Update selected fields on an income source row."""
    allowed = {"source_name", "income_type", "amount", "frequency",
               "effective_from", "notes", "visibility"}
    fields = {k: v for k, v in kwargs.items() if k in allowed}
    if not fields:
        return False
    try:
        conn = get_connection()
        cursor = conn.cursor()
        set_clause = ", ".join(f"{k} = ?" for k in fields)
        values = list(fields.values()) + [income_id]
        cursor.execute(f"UPDATE income_sources SET {set_clause} WHERE id = ?", values)
        conn.commit()
        conn.close()
        return True
    except Exception:
        return False

# ==========================================
# SAVINGS GOALS FUNCTIONS
# ==========================================

def add_savings_goal(family_id: int, goal_name: str, target_amount: float, target_date: str, monthly_contribution: float) -> bool:
    conn = get_connection()
    cursor = conn.cursor()
    fam_id = int(family_id) if family_id else 1
    cursor.execute("""
        INSERT INTO savings_goals (family_id, goal_name, target_amount, target_date, monthly_contribution)
        VALUES (?, ?, ?, ?, ?)
    """, (fam_id, goal_name, float(target_amount), target_date, float(monthly_contribution)))
    conn.commit()
    conn.close()
    return True

def get_savings_goals(family_id: int) -> pd.DataFrame:
    conn = get_connection()
    fam_id = int(family_id) if family_id else 1
    df = pd.read_sql_query("""
        SELECT * FROM savings_goals 
        WHERE family_id = ? 
        ORDER BY created_at ASC
    """, conn, params=(fam_id,))
    conn.close()
    return df

def delete_savings_goal(goal_id: int, family_id: Optional[int] = None) -> bool:
    conn = get_connection()
    cursor = conn.cursor()
    if family_id is not None:
        cursor.execute("DELETE FROM savings_goals WHERE id = ? AND (family_id = ? OR family_id IS NULL)", (int(goal_id), int(family_id)))
        if cursor.rowcount == 0:
            cursor.execute("DELETE FROM savings_goals WHERE id = ?", (int(goal_id),))
    else:
        cursor.execute("DELETE FROM savings_goals WHERE id = ?", (int(goal_id),))
    rows_affected = cursor.rowcount
    conn.commit()
    conn.close()
    return rows_affected > 0

def add_goal_contribution(goal_id: int, family_id: int, amount: float) -> bool:
    conn = get_connection()
    cursor = conn.cursor()
    fam_id = int(family_id) if family_id else 1
    cursor.execute("""
        UPDATE savings_goals 
        SET current_saved = current_saved + ?
        WHERE id = ? AND family_id = ?
    """, (float(amount), int(goal_id), fam_id))
    rows_affected = cursor.rowcount
    conn.commit()
    conn.close()
    return rows_affected > 0

# ──────────────────────────────────────────────────────────────────────────────
# TAX DEDUCTIONS CRUD
# ──────────────────────────────────────────────────────────────────────────────

def upsert_tax_deductions(username: str, family_id: int, financial_year: str,
                           deductions: dict) -> bool:
    """
    Upsert (insert or replace) tax deduction data for a given user and FY.
    Returns True on success.
    """
    conn = get_connection()
    cursor = conn.cursor()
    fid = family_id or 1
    cols = [
        "ppf_contribution", "elss_investment", "lic_premium", "home_loan_principal",
        "school_fees", "nsc_interest_reinvested", "epf_contribution", "tax_saver_fd",
        "health_ins_self", "health_ins_parents", "parents_senior", "nps_80ccd_1b",
        "nps_employer_80ccd2", "home_loan_interest", "hra_basic_salary", "hra_received",
        "rent_paid", "metro_city", "professional_tax", "savings_bank_interest",
        "scss_interest", "tds_deducted", "advance_paid",
    ]
    set_clause = ", ".join([f"{c} = ?" for c in cols])
    set_clause += ", updated_at = CURRENT_TIMESTAMP"
    vals = [float(deductions.get(c, 0)) for c in cols]
    try:
        cursor.execute(
            f"""INSERT INTO tax_deductions (username, family_id, financial_year, {', '.join(cols)})
                VALUES (?, ?, ?, {', '.join(['?']*len(cols))})
                ON CONFLICT(username, family_id, financial_year)
                DO UPDATE SET {set_clause}""",
            [username, fid, financial_year] + vals + vals
        )
        conn.commit()
        return True
    except Exception as e:
        print(f"upsert_tax_deductions error: {e}")
        return False
    finally:
        conn.close()

    conn = get_connection()
    cursor = conn.cursor()
    fid = int(family_id or 1)
    to_insert: List[Dict[str, Any]] = []
    try:
        for item in actions:
            op = str(item.get("operation") or "skip").lower()
            if op == "update" and item.get("matched_id"):
                inv_id = int(item["matched_id"])
                new_units = float(item.get("units") or 0.0)
                new_amount = float(item.get("amount") or 0.0)
                new_val = float(item.get("current_value") or 0.0)
                new_avg = float(item.get("avg_buy_price") or 0.0)
                if new_avg <= 0 and new_units > 0 and new_amount > 0:
                    new_avg = round(new_amount / new_units, 4)
                isin = str(item.get("isin") or "").strip().upper()
                folio = str(item.get("folio_number") or "").strip()
                resolved_name = str(item.get("resolved_name") or "").strip()

                # Only overwrite numeric fields if positive/authoritative, preserving user alerts
                cursor.execute(
                    """
                    UPDATE investments
                    SET units = CASE WHEN ? > 0 THEN ? ELSE units END,
                        investment_amount = CASE WHEN ? > 0 THEN ? ELSE investment_amount END,
                        current_value = CASE WHEN ? > 0 THEN ? ELSE current_value END,
                        avg_buy_price = CASE WHEN ? > 0 THEN ? ELSE avg_buy_price END,
                        isin = CASE WHEN ? != '' THEN ? ELSE isin END,
                        folio_number = CASE WHEN ? != '' THEN ? ELSE folio_number END,
                        resolved_name = CASE WHEN ? != '' AND (resolved_name IS NULL OR resolved_name = '') THEN ? ELSE resolved_name END,
                        last_updated_at = CURRENT_TIMESTAMP,
                        last_reconciled_at = CURRENT_TIMESTAMP
                    WHERE id = ?
                    """,
                    (
                        new_units, new_units,
                        new_amount, new_amount,
                        new_val, new_val,
                        new_avg, new_avg,
                        isin, isin,
                        folio, folio,
                        resolved_name, resolved_name,
                        inv_id,
                    ),
                )
                summary["updated"] += 1
            elif op == "insert":
                to_insert.append(item)
            else:
                summary["skipped"] += 1

        conn.commit()
    finally:
        conn.close()

    if to_insert:
        summary["inserted"] = batch_insert_investments(
            to_insert, username=username, family_id=fid
        )
    return summary



def get_tax_deductions(username: str, family_id: int, financial_year: str = "2025-26") -> dict:
    """Retrieve stored tax deduction data for a user and FY. Returns {} if not found."""
    conn = get_connection()
    cursor = conn.cursor()
    fid = family_id or 1
    cursor.execute(
        "SELECT * FROM tax_deductions WHERE username = ? AND family_id = ? AND financial_year = ?",
        (username, fid, financial_year)
    )
    row = cursor.fetchone()
    # Read description BEFORE closing connection (Turso libsql nullifies cursor on close)
    try:
        cols = [desc[0] for desc in cursor.description] if cursor.description else None
    except Exception:
        cols = None
    conn.close()
    if row:
        if not cols:
            cols = [
                "id", "username", "family_id", "financial_year",
                "ppf_contribution", "elss_investment", "lic_premium", "home_loan_principal",
                "school_fees", "nsc_interest_reinvested", "epf_contribution", "tax_saver_fd",
                "health_ins_self", "health_ins_parents", "parents_senior", "nps_80ccd_1b",
                "nps_employer_80ccd2", "home_loan_interest", "hra_basic_salary", "hra_received",
                "rent_paid", "metro_city", "professional_tax", "savings_bank_interest",
                "scss_interest", "tds_deducted", "advance_paid", "created_at", "updated_at",
            ]
        return dict(zip(cols, row))
    return {}


# ──────────────────────────────────────────────────────────────────────────────
# CAPITAL GAINS CRUD
# ──────────────────────────────────────────────────────────────────────────────

def upsert_capital_gains(username: str, family_id: int, financial_year: str,
                          cg_data: dict) -> bool:
    """
    Upsert capital gains data for a given user and FY.
    cg_data keys: equity_ltcg, equity_stcg, equity_mf_ltcg, equity_mf_stcg,
                  debt_mf_ltcg, debt_mf_stcg, property_ltcg, property_stcg,
                  other_ltcg, other_stcg, source, notes
    Returns True on success.
    """
    conn = get_connection()
    cursor = conn.cursor()
    fid = family_id or 1
    float_cols = [
        "equity_ltcg", "equity_stcg", "equity_mf_ltcg", "equity_mf_stcg",
        "debt_mf_ltcg", "debt_mf_stcg", "property_ltcg", "property_stcg",
        "other_ltcg", "other_stcg",
    ]
    set_parts = [f"{c} = ?" for c in float_cols] + ["source = ?", "notes = ?", "updated_at = CURRENT_TIMESTAMP"]
    set_clause = ", ".join(set_parts)
    vals = [float(cg_data.get(c, 0)) for c in float_cols]
    vals += [str(cg_data.get("source", "Manual")), str(cg_data.get("notes", ""))]
    try:
        cursor.execute(
            f"""INSERT INTO capital_gains_entries
                    (username, family_id, financial_year, {', '.join(float_cols)}, source, notes)
                VALUES (?, ?, ?, {', '.join(['?']*len(float_cols))}, ?, ?)
                ON CONFLICT(username, family_id, financial_year)
                DO UPDATE SET {set_clause}""",
            [username, fid, financial_year] + vals + vals
        )
        conn.commit()
        return True
    except Exception as e:
        print(f"upsert_capital_gains error: {e}")
        return False
    finally:
        conn.close()

    conn = get_connection()
    cursor = conn.cursor()
    fid = int(family_id or 1)
    to_insert: List[Dict[str, Any]] = []
    try:
        for item in actions:
            op = str(item.get("operation") or "skip").lower()
            if op == "update" and item.get("matched_id"):
                inv_id = int(item["matched_id"])
                new_units = float(item.get("units") or 0.0)
                new_amount = float(item.get("amount") or 0.0)
                new_val = float(item.get("current_value") or 0.0)
                new_avg = float(item.get("avg_buy_price") or 0.0)
                if new_avg <= 0 and new_units > 0 and new_amount > 0:
                    new_avg = round(new_amount / new_units, 4)
                isin = str(item.get("isin") or "").strip().upper()
                folio = str(item.get("folio_number") or "").strip()
                resolved_name = str(item.get("resolved_name") or "").strip()

                # Only overwrite numeric fields if positive/authoritative, preserving user alerts
                cursor.execute(
                    """
                    UPDATE investments
                    SET units = CASE WHEN ? > 0 THEN ? ELSE units END,
                        investment_amount = CASE WHEN ? > 0 THEN ? ELSE investment_amount END,
                        current_value = CASE WHEN ? > 0 THEN ? ELSE current_value END,
                        avg_buy_price = CASE WHEN ? > 0 THEN ? ELSE avg_buy_price END,
                        isin = CASE WHEN ? != '' THEN ? ELSE isin END,
                        folio_number = CASE WHEN ? != '' THEN ? ELSE folio_number END,
                        resolved_name = CASE WHEN ? != '' AND (resolved_name IS NULL OR resolved_name = '') THEN ? ELSE resolved_name END,
                        last_updated_at = CURRENT_TIMESTAMP,
                        last_reconciled_at = CURRENT_TIMESTAMP
                    WHERE id = ?
                    """,
                    (
                        new_units, new_units,
                        new_amount, new_amount,
                        new_val, new_val,
                        new_avg, new_avg,
                        isin, isin,
                        folio, folio,
                        resolved_name, resolved_name,
                        inv_id,
                    ),
                )
                summary["updated"] += 1
            elif op == "insert":
                to_insert.append(item)
            else:
                summary["skipped"] += 1

        conn.commit()
    finally:
        conn.close()

    if to_insert:
        summary["inserted"] = batch_insert_investments(
            to_insert, username=username, family_id=fid
        )
    return summary



def get_capital_gains(username: str, family_id: int, financial_year: str = "2025-26") -> dict:
    """Retrieve stored capital gains data. Returns {} if not found."""
    conn = get_connection()
    cursor = conn.cursor()
    fid = family_id or 1
    cursor.execute(
        "SELECT * FROM capital_gains_entries WHERE username = ? AND family_id = ? AND financial_year = ?",
        (username, fid, financial_year)
    )
    row = cursor.fetchone()
    # Read description BEFORE closing connection (Turso libsql nullifies cursor on close)
    try:
        cols = [desc[0] for desc in cursor.description] if cursor.description else None
    except Exception:
        cols = None
    conn.close()
    if row:
        if not cols:
            cols = [
                "id", "username", "family_id", "financial_year",
                "equity_ltcg", "equity_stcg", "equity_mf_ltcg", "equity_mf_stcg",
                "debt_mf_ltcg", "debt_mf_stcg", "property_ltcg", "property_stcg",
                "other_ltcg", "other_stcg", "source", "notes",
                "created_at", "updated_at",
            ]
        return dict(zip(cols, row))
    return {}

def get_admin_gemini_api_key() -> str:
    """Retrieves the gemini_api_key of the super admin if available."""
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute("SELECT gemini_api_key FROM users WHERE username = 'admin'")
    row = cursor.fetchone()
    conn.close()
    if row and row[0]:
        return decrypt_secret(row[0])
    return ""

def save_retirement_plan(username: str, family_id: int, plan_data: dict, plan_name: str = "Last Run") -> bool:
    """
    Saves or updates a retirement plan (inputs, outputs, expense roadmap, advisory) for a user.
    """
    import json
    conn = get_connection()
    cursor = conn.cursor()
    fid = family_id or 1
    # Auto-ensure table exists
    try:
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS saved_retirement_plans (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                username TEXT NOT NULL,
                family_id INTEGER DEFAULT 1,
                plan_name TEXT DEFAULT 'Last Run',
                plan_data_json TEXT NOT NULL,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                UNIQUE(username, family_id, plan_name)
            )
        """)
        plan_json = json.dumps(plan_data, default=str)
        cursor.execute("""
            INSERT INTO saved_retirement_plans (username, family_id, plan_name, plan_data_json, updated_at)
            VALUES (?, ?, ?, ?, CURRENT_TIMESTAMP)
            ON CONFLICT(username, family_id, plan_name)
            DO UPDATE SET plan_data_json = ?, updated_at = CURRENT_TIMESTAMP
        """, (username, fid, plan_name, plan_json, plan_json))
        conn.commit()
        return True
    except Exception as e:
        print(f"save_retirement_plan error: {e}")
        return False
    finally:
        conn.close()

    conn = get_connection()
    cursor = conn.cursor()
    fid = int(family_id or 1)
    to_insert: List[Dict[str, Any]] = []
    try:
        for item in actions:
            op = str(item.get("operation") or "skip").lower()
            if op == "update" and item.get("matched_id"):
                inv_id = int(item["matched_id"])
                new_units = float(item.get("units") or 0.0)
                new_amount = float(item.get("amount") or 0.0)
                new_val = float(item.get("current_value") or 0.0)
                new_avg = float(item.get("avg_buy_price") or 0.0)
                if new_avg <= 0 and new_units > 0 and new_amount > 0:
                    new_avg = round(new_amount / new_units, 4)
                isin = str(item.get("isin") or "").strip().upper()
                folio = str(item.get("folio_number") or "").strip()
                resolved_name = str(item.get("resolved_name") or "").strip()

                # Only overwrite numeric fields if positive/authoritative, preserving user alerts
                cursor.execute(
                    """
                    UPDATE investments
                    SET units = CASE WHEN ? > 0 THEN ? ELSE units END,
                        investment_amount = CASE WHEN ? > 0 THEN ? ELSE investment_amount END,
                        current_value = CASE WHEN ? > 0 THEN ? ELSE current_value END,
                        avg_buy_price = CASE WHEN ? > 0 THEN ? ELSE avg_buy_price END,
                        isin = CASE WHEN ? != '' THEN ? ELSE isin END,
                        folio_number = CASE WHEN ? != '' THEN ? ELSE folio_number END,
                        resolved_name = CASE WHEN ? != '' AND (resolved_name IS NULL OR resolved_name = '') THEN ? ELSE resolved_name END,
                        last_updated_at = CURRENT_TIMESTAMP,
                        last_reconciled_at = CURRENT_TIMESTAMP
                    WHERE id = ?
                    """,
                    (
                        new_units, new_units,
                        new_amount, new_amount,
                        new_val, new_val,
                        new_avg, new_avg,
                        isin, isin,
                        folio, folio,
                        resolved_name, resolved_name,
                        inv_id,
                    ),
                )
                summary["updated"] += 1
            elif op == "insert":
                to_insert.append(item)
            else:
                summary["skipped"] += 1

        conn.commit()
    finally:
        conn.close()

    if to_insert:
        summary["inserted"] = batch_insert_investments(
            to_insert, username=username, family_id=fid
        )
    return summary


def get_saved_retirement_plan(username: str, family_id: int, plan_name: str = "Last Run") -> Optional[Dict[str, Any]]:
    """
    Retrieves a saved retirement plan by name for a user.
    """
    import json
    conn = get_connection()
    cursor = conn.cursor()
    fid = family_id or 1
    try:
        cursor.execute("""
            SELECT plan_name, plan_data_json, updated_at 
            FROM saved_retirement_plans 
            WHERE username = ? AND family_id = ? AND plan_name = ?
        """, (username, fid, plan_name))
        row = cursor.fetchone()
        if row:
            data = json.loads(row[1]) if row[1] else {}
            data["_saved_plan_name"] = row[0]
            data["_saved_at"] = str(row[2])
            return data
        return None
    except Exception as e:
        print(f"get_saved_retirement_plan error: {e}")
        return None
    finally:
        conn.close()

    conn = get_connection()
    cursor = conn.cursor()
    fid = int(family_id or 1)
    to_insert: List[Dict[str, Any]] = []
    try:
        for item in actions:
            op = str(item.get("operation") or "skip").lower()
            if op == "update" and item.get("matched_id"):
                inv_id = int(item["matched_id"])
                new_units = float(item.get("units") or 0.0)
                new_amount = float(item.get("amount") or 0.0)
                new_val = float(item.get("current_value") or 0.0)
                new_avg = float(item.get("avg_buy_price") or 0.0)
                if new_avg <= 0 and new_units > 0 and new_amount > 0:
                    new_avg = round(new_amount / new_units, 4)
                isin = str(item.get("isin") or "").strip().upper()
                folio = str(item.get("folio_number") or "").strip()
                resolved_name = str(item.get("resolved_name") or "").strip()

                # Only overwrite numeric fields if positive/authoritative, preserving user alerts
                cursor.execute(
                    """
                    UPDATE investments
                    SET units = CASE WHEN ? > 0 THEN ? ELSE units END,
                        investment_amount = CASE WHEN ? > 0 THEN ? ELSE investment_amount END,
                        current_value = CASE WHEN ? > 0 THEN ? ELSE current_value END,
                        avg_buy_price = CASE WHEN ? > 0 THEN ? ELSE avg_buy_price END,
                        isin = CASE WHEN ? != '' THEN ? ELSE isin END,
                        folio_number = CASE WHEN ? != '' THEN ? ELSE folio_number END,
                        resolved_name = CASE WHEN ? != '' AND (resolved_name IS NULL OR resolved_name = '') THEN ? ELSE resolved_name END,
                        last_updated_at = CURRENT_TIMESTAMP,
                        last_reconciled_at = CURRENT_TIMESTAMP
                    WHERE id = ?
                    """,
                    (
                        new_units, new_units,
                        new_amount, new_amount,
                        new_val, new_val,
                        new_avg, new_avg,
                        isin, isin,
                        folio, folio,
                        resolved_name, resolved_name,
                        inv_id,
                    ),
                )
                summary["updated"] += 1
            elif op == "insert":
                to_insert.append(item)
            else:
                summary["skipped"] += 1

        conn.commit()
    finally:
        conn.close()

    if to_insert:
        summary["inserted"] = batch_insert_investments(
            to_insert, username=username, family_id=fid
        )
    return summary


def delete_saved_retirement_plan(username: str, family_id: int, plan_name: str = "Last Run") -> bool:
    """
    Deletes a saved retirement plan for a user.
    """
    conn = get_connection()
    cursor = conn.cursor()
    fid = family_id or 1
    try:
        cursor.execute("""
            DELETE FROM saved_retirement_plans 
            WHERE username = ? AND family_id = ? AND plan_name = ?
        """, (username, fid, plan_name))
        conn.commit()
        return True
    except Exception as e:
        print(f"delete_saved_retirement_plan error: {e}")
        return False
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# EMAIL SYNC LOG & INVESTMENT RECONCILIATION HELPERS
# ---------------------------------------------------------------------------
def get_processed_email_ids(username: str) -> set:
    """Return set of already-reconciled email Message-IDs for a user."""
    if not username:
        return set()
    conn = get_connection()
    cursor = conn.cursor()
    try:
        cursor.execute(
            "SELECT message_id FROM email_sync_log WHERE username = ?",
            (username.strip().lower(),),
        )
        return {str(r[0]) for r in cursor.fetchall() if r and r[0]}
    except Exception as e:
        print(f"get_processed_email_ids error: {e}")
        return set()
    finally:
        conn.close()


def get_last_email_sync_info(username: str) -> Optional[Dict[str, Any]]:
    """Return the most recent email sync summary for display in Settings / Sync UI."""
    if not username:
        return None
    conn = get_connection()
    cursor = conn.cursor()
    try:
        cursor.execute(
            """
            SELECT MAX(synced_at) AS last_synced, COUNT(*) AS total_emails
            FROM email_sync_log
            WHERE username = ?
            """,
            (username.strip().lower(),),
        )
        row = cursor.fetchone()
        if row and row[0]:
            return {"last_synced": str(row[0]), "total_emails": int(row[1] or 0)}
        return None
    except Exception as e:
        print(f"get_last_email_sync_info error: {e}")
        return None
    finally:
        conn.close()


def log_synced_emails(
    username: str, family_id: int, records: List[Dict[str, Any]]
) -> int:
    """Record processed Message-IDs so subsequent scans skip already-reconciled emails."""
    if not username or not records:
        return 0
    conn = get_connection()
    cursor = conn.cursor()
    logged = 0
    uname = username.strip().lower()
    fid = int(family_id or 1)
    try:
        for rec in records:
            mid = str(rec.get("message_id") or "").strip()
            if not mid:
                continue
            cursor.execute(
                """
                INSERT OR REPLACE INTO email_sync_log
                    (username, family_id, message_id, email_date, sender, subject, sync_scope, items_extracted, synced_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
                """,
                (
                    uname,
                    fid,
                    mid,
                    str(rec.get("date") or "")[:64],
                    str(rec.get("sender") or "")[:160],
                    str(rec.get("subject") or "")[:240],
                    str(rec.get("email_kind") or rec.get("sync_scope") or "both"),
                    int(rec.get("items_extracted") or 0),
                ),
            )
            logged += 1
        conn.commit()
        return logged
    except Exception as e:
        print(f"log_synced_emails error: {e}")
        return logged
    finally:
        conn.close()


def clear_email_sync_log(username: str) -> int:
    """Clear stored Message-IDs for a user so older emails can be re-scanned."""
    if not username:
        return 0
    conn = get_connection()
    cursor = conn.cursor()
    try:
        cursor.execute(
            "DELETE FROM email_sync_log WHERE username = ?",
            (username.strip().lower(),),
        )
        deleted = cursor.rowcount if cursor.rowcount and cursor.rowcount > 0 else 0
        conn.commit()
        return deleted
    except Exception as e:
        print(f"clear_email_sync_log error: {e}")
        return 0
    finally:
        conn.close()


def apply_reconciled_investments(
    actions: List[Dict[str, Any]], username: str, family_id: int = 1
) -> Dict[str, int]:
    """
    Apply user-approved investment reconciliation actions atomically:
      - action == "update": updates units, investment_amount, current_value, avg_buy_price,
        isin, folio_number, last_reconciled_at while strictly preserving user-configured
        stop_loss_pct, target_profit_pct, market_cap, and sector_segment.
      - action == "insert": inserts a new holding into `investments`.
    Returns {"updated": int, "inserted": int, "skipped": int}.
    """
    summary = {"updated": 0, "inserted": 0, "skipped": 0}
    if not actions:
        return summary

    conn = get_connection()
    cursor = conn.cursor()
    fid = int(family_id or 1)
    to_insert: List[Dict[str, Any]] = []
    try:
        for item in actions:
            op = str(item.get("operation") or "skip").lower()
            if op == "update" and item.get("matched_id"):
                inv_id = int(item["matched_id"])
                new_units = float(item.get("units") or 0.0)
                new_amount = float(item.get("amount") or 0.0)
                new_val = float(item.get("current_value") or 0.0)
                new_avg = float(item.get("avg_buy_price") or 0.0)
                if new_avg <= 0 and new_units > 0 and new_amount > 0:
                    new_avg = round(new_amount / new_units, 4)
                isin = str(item.get("isin") or "").strip().upper()
                folio = str(item.get("folio_number") or "").strip()
                resolved_name = str(item.get("resolved_name") or "").strip()

                # Only overwrite numeric fields if positive/authoritative, preserving user alerts
                cursor.execute(
                    """
                    UPDATE investments
                    SET units = CASE WHEN ? > 0 THEN ? ELSE units END,
                        investment_amount = CASE WHEN ? > 0 THEN ? ELSE investment_amount END,
                        current_value = CASE WHEN ? > 0 THEN ? ELSE current_value END,
                        avg_buy_price = CASE WHEN ? > 0 THEN ? ELSE avg_buy_price END,
                        isin = CASE WHEN ? != '' THEN ? ELSE isin END,
                        folio_number = CASE WHEN ? != '' THEN ? ELSE folio_number END,
                        resolved_name = CASE WHEN ? != '' AND (resolved_name IS NULL OR resolved_name = '') THEN ? ELSE resolved_name END,
                        last_updated_at = CURRENT_TIMESTAMP,
                        last_reconciled_at = CURRENT_TIMESTAMP
                    WHERE id = ?
                    """,
                    (
                        new_units, new_units,
                        new_amount, new_amount,
                        new_val, new_val,
                        new_avg, new_avg,
                        isin, isin,
                        folio, folio,
                        resolved_name, resolved_name,
                        inv_id,
                    ),
                )
                summary["updated"] += 1
            elif op == "insert":
                to_insert.append(item)
            else:
                summary["skipped"] += 1

        conn.commit()
    finally:
        conn.close()

    if to_insert:
        summary["inserted"] = batch_insert_investments(
            to_insert, username=username, family_id=fid
        )
    return summary


# ---------------------------------------------------------------------------
# LEARNED PDF PASSWORD FORMULA PATTERNS (ABSTRACT FORMULA PER SENDER DOMAIN)
# ---------------------------------------------------------------------------
def get_sender_pdf_formula(username: str, sender_domain: str) -> Optional[str]:
    """Retrieve a previously learned abstract PDF password formula for a sender domain."""
    if not username or not sender_domain:
        return None
    conn = get_connection()
    cursor = conn.cursor()
    try:
        cursor.execute(
            "SELECT formula FROM pdf_password_patterns WHERE username = ? AND sender_domain = ?",
            (username.strip().lower(), sender_domain.strip().lower()),
        )
        row = cursor.fetchone()
        return str(row[0]) if row and row[0] else None
    except Exception as e:
        print(f"get_sender_pdf_formula error: {e}")
        return None
    finally:
        conn.close()


def save_sender_pdf_formula(username: str, sender_domain: str, formula: str) -> bool:
    """Persist an abstract winning PDF password formula (e.g. 'FIRST4_UPPER+DOB_DDMM') for a sender."""
    if not username or not sender_domain or not formula:
        return False
    conn = get_connection()
    cursor = conn.cursor()
    try:
        cursor.execute(
            """
            INSERT OR REPLACE INTO pdf_password_patterns (username, sender_domain, formula, updated_at)
            VALUES (?, ?, ?, CURRENT_TIMESTAMP)
            """,
            (username.strip().lower(), sender_domain.strip().lower(), formula.strip()),
        )
        conn.commit()
        return True
    except Exception as e:
        print(f"save_sender_pdf_formula error: {e}")
        return False
    finally:
        conn.close()


def get_pdf_pattern_count(username: str) -> int:
    if not username:
        return 0
    conn = get_connection()
    cursor = conn.cursor()
    try:
        cursor.execute(
            "SELECT COUNT(*) FROM pdf_password_patterns WHERE username = ?",
            (username.strip().lower(),),
        )
        row = cursor.fetchone()
        return int(row[0] or 0) if row else 0
    except Exception:
        return 0
    finally:
        conn.close()


def clear_pdf_password_patterns(username: str) -> int:
    if not username:
        return 0
    conn = get_connection()
    cursor = conn.cursor()
    try:
        cursor.execute(
            "DELETE FROM pdf_password_patterns WHERE username = ?",
            (username.strip().lower(),),
        )
        deleted = cursor.rowcount if cursor.rowcount and cursor.rowcount > 0 else 0
        conn.commit()
        return deleted
    except Exception:
        return 0
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# CLOSED BETA HELPERS: SEAT CAP, DAILY AI QUOTA, FEEDBACK, TELEMETRY & ERASURE
# ---------------------------------------------------------------------------
def get_beta_user_count() -> int:
    """Count registered beta users (excluding built-in 'admin' account)."""
    conn = get_connection()
    cursor = conn.cursor()
    try:
        cursor.execute("SELECT COUNT(*) FROM users WHERE LOWER(username) != 'admin'")
        row = cursor.fetchone()
        return int(row[0] or 0) if row else 0
    except Exception:
        return 0
    finally:
        conn.close()


def get_daily_ai_usage(username: str, date_str: Optional[str] = None) -> int:
    """Return how many platform-key AI actions a user has consumed today."""
    if not username:
        return 0
    target_d = date_str or datetime.date.today().isoformat()
    conn = get_connection()
    cursor = conn.cursor()
    try:
        cursor.execute(
            "SELECT COUNT(*) FROM ai_usage_log WHERE username = ? AND used_date = ?",
            (username.strip().lower(), target_d),
        )
        row = cursor.fetchone()
        return int(row[0] or 0) if row else 0
    except Exception:
        return 0
    finally:
        conn.close()


def record_ai_usage(username: str, action_type: str = "general", date_str: Optional[str] = None) -> int:
    """Log one platform-key AI usage event and return updated count for today."""
    if not username:
        return 0
    target_d = date_str or datetime.date.today().isoformat()
    uname = username.strip().lower()
    conn = get_connection()
    cursor = conn.cursor()
    try:
        cursor.execute(
            "INSERT INTO ai_usage_log (username, action_type, used_date) VALUES (?, ?, ?)",
            (uname, str(action_type or "general")[:64], target_d),
        )
        conn.commit()
    except Exception as e:
        print(f"record_ai_usage error: {e}")
    finally:
        conn.close()
    return get_daily_ai_usage(uname, date_str=target_d)


def submit_beta_feedback(
    username: str,
    family_id: int,
    page_name: str,
    rating: int,
    category: str,
    message: str,
) -> bool:
    if not username or not str(message or "").strip():
        return False
    conn = get_connection()
    cursor = conn.cursor()
    try:
        cursor.execute(
            """
            INSERT INTO beta_feedback (username, family_id, page_name, rating, category, message)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                username.strip().lower(),
                int(family_id or 1),
                str(page_name or "")[:64],
                max(1, min(5, int(rating or 5))),
                str(category or "General")[:48],
                str(message).strip()[:2000],
            ),
        )
        conn.commit()
        return True
    except Exception as e:
        print(f"submit_beta_feedback error: {e}")
        return False
    finally:
        conn.close()


def get_all_beta_feedback() -> pd.DataFrame:
    conn = get_connection()
    try:
        return pd.read_sql_query(
            "SELECT id, username, page_name, rating, category, message, created_at FROM beta_feedback ORDER BY created_at DESC",
            conn,
        )
    except Exception:
        return pd.DataFrame(columns=["id", "username", "page_name", "rating", "category", "message", "created_at"])
    finally:
        conn.close()


def log_usage_event(
    username: str,
    family_id: Optional[int],
    event_name: str,
    page_name: str = "",
) -> None:
    if not username or not event_name:
        return
    conn = get_connection()
    cursor = conn.cursor()
    try:
        cursor.execute(
            "INSERT INTO event_log (username, family_id, event_name, page_name) VALUES (?, ?, ?, ?)",
            (username.strip().lower(), int(family_id or 1), str(event_name)[:64], str(page_name or "")[:64]),
        )
        conn.commit()
    except Exception:
        pass
    finally:
        conn.close()


def get_beta_usage_summary() -> Dict[str, Any]:
    """Return closed-beta engagement metrics for the Admin Console."""
    conn = get_connection()
    cursor = conn.cursor()
    try:
        beta_users = get_beta_user_count()
        d7 = (datetime.datetime.now() - datetime.timedelta(days=7)).strftime("%Y-%m-%d %H:%M:%S")
        d14 = (datetime.datetime.now() - datetime.timedelta(days=14)).strftime("%Y-%m-%d %H:%M:%S")
        cursor.execute(
            "SELECT COUNT(DISTINCT username) FROM event_log WHERE created_at >= ? AND LOWER(username) != 'admin'",
            (d7,),
        )
        active_7d = int((cursor.fetchone() or [0])[0] or 0)
        cursor.execute(
            "SELECT COUNT(DISTINCT username) FROM event_log WHERE created_at >= ? AND LOWER(username) != 'admin'",
            (d14,),
        )
        active_14d = int((cursor.fetchone() or [0])[0] or 0)

        events_df = pd.read_sql_query(
            """
            SELECT event_name, COUNT(*) AS hits, COUNT(DISTINCT username) AS unique_users
            FROM event_log
            WHERE LOWER(username) != 'admin'
            GROUP BY event_name
            ORDER BY hits DESC
            """,
            conn,
        )
        fb_df = pd.read_sql_query(
            "SELECT rating FROM beta_feedback",
            conn,
        )
        avg_rating = float(fb_df["rating"].mean()) if not fb_df.empty else 0.0
        return {
            "beta_users": beta_users,
            "active_7d": active_7d,
            "active_14d": active_14d,
            "events_df": events_df,
            "feedback_count": len(fb_df),
            "avg_rating": round(avg_rating, 2),
        }
    except Exception as e:
        print(f"get_beta_usage_summary error: {e}")
        return {
            "beta_users": 0,
            "active_7d": 0,
            "active_14d": 0,
            "events_df": pd.DataFrame(),
            "feedback_count": 0,
            "avg_rating": 0.0,
        }
    finally:
        conn.close()


def delete_user_account_and_data(username: str) -> Tuple[bool, str, Dict[str, int]]:
    """
    Permanently erase a user account and all personal records owned by that username
    across every user-scoped table. Built-in 'admin' is protected from self-deletion.
    """
    uname = (username or "").strip().lower()
    if not uname:
        return False, "Invalid username.", {}
    if uname == "admin":
        return False, "Built-in Super Admin account cannot be self-deleted.", {}

    tables = [
        "expenses",
        "investments",
        "income_sources",
        "tax_deductions",
        "capital_gains_entries",
        "saved_retirement_plans",
        "portfolio_snapshots",
        "email_sync_log",
        "pdf_password_patterns",
        "ai_usage_log",
        "event_log",
        "beta_feedback",
        "users",
    ]
    deleted_counts: Dict[str, int] = {}
    conn = get_connection()
    cursor = conn.cursor()
    try:
        for tbl in tables:
            try:
                cursor.execute(f"DELETE FROM {tbl} WHERE LOWER(username) = ?", (uname,))
                rc = cursor.rowcount if cursor.rowcount and cursor.rowcount > 0 else 0
                deleted_counts[tbl] = int(rc)
            except Exception:
                deleted_counts[tbl] = 0
        conn.commit()
        if deleted_counts.get("users", 0) == 0:
            return False, f"User '{uname}' not found.", deleted_counts
        return True, f"Account '{uname}' and all personal records were permanently deleted.", deleted_counts
    except Exception as e:
        return False, f"Error deleting account: {e}", deleted_counts
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# BIOMETRIC / PASSKEY (OIDC) ACCOUNT LINKING & PROVISIONING
# ---------------------------------------------------------------------------
def _row_to_user_dict(row) -> Dict[str, Any]:
    if isinstance(row, sqlite3.Row):
        u = dict(row)
        u["onboarding_completed"] = int(u.get("onboarding_completed") or 0)
        u["onboarding_checklist_dismissed"] = int(u.get("onboarding_checklist_dismissed") or 0)
        for _k in ("cas_pdf_password", "pan_number", "mobile_last4", "oidc_sub", "oidc_provider", "imap_email", "imap_app_password", "pdf_password"):
            u[_k] = u.get(_k) or ""
    else:
        u = {
            "id": row[0], "username": row[1], "full_name": row[2], "role": row[3],
            "family_id": row[4] or 1, "family_name": row[5] or "Primary Household", "family_code": row[6] or "PRIMARY-1001",
            "gemini_api_key": row[7], "age": row[8] if row[8] is not None else 35,
            "sex": row[9], "dob": row[10], "address": row[11], "city": row[12], "state": row[13],
            "country": row[14], "income_range": row[15], "occupation": row[16], "marital_status": row[17], "risk_tolerance": row[18],
            "email": row[19], "security_question": row[20],
            "imap_email": row[21] or "", "imap_app_password": row[22] or "", "pdf_password": row[23] or "",
            "onboarding_completed": int(row[24] or 0) if len(row) > 24 else 0,
            "onboarding_checklist_dismissed": int(row[25] or 0) if len(row) > 25 else 0,
            "cas_pdf_password": (row[26] or "") if len(row) > 26 else "",
            "pan_number": (row[27] or "") if len(row) > 27 else "",
            "mobile_last4": (row[28] or "") if len(row) > 28 else "",
            "oidc_sub": (row[29] or "") if len(row) > 29 else "",
            "oidc_provider": (row[30] or "") if len(row) > 30 else "",
        }
    for _sf in SENSITIVE_USER_FIELDS:
        if _sf in u and u[_sf]:
            u[_sf] = decrypt_secret(u[_sf])
    return u


def get_user_by_oidc_sub_or_email(oidc_sub: str, email: str = "", provider: str = "oidc") -> Optional[Dict[str, Any]]:
    """
    Find a FinCompass user matching an OIDC subject (oidc_sub) or verified email.
    If matched by verified email and oidc_sub is not yet stored, automatically links it.
    """
    sub_clean = (oidc_sub or "").strip()
    email_clean = (email or "").strip().lower()
    if not sub_clean and not email_clean:
        return None

    base_sql = """
        SELECT u.id, u.username, u.full_name, u.role, u.family_id, f.family_name, f.family_code,
               u.gemini_api_key, u.age, u.sex, u.dob, u.address, u.city, u.state, u.country, u.income_range,
               u.occupation, u.marital_status, u.risk_tolerance, u.email, u.security_question,
               u.imap_email, u.imap_app_password, u.pdf_password,
               u.onboarding_completed, u.onboarding_checklist_dismissed, u.cas_pdf_password,
               u.pan_number, u.mobile_last4, u.oidc_sub, u.oidc_provider
        FROM users u
        LEFT JOIN families f ON u.family_id = f.id
    """
    conn = get_connection()
    cursor = conn.cursor()
    row = None
    matched_by_email = False
    try:
        if sub_clean:
            cursor.execute(base_sql + " WHERE u.oidc_sub = ?", (sub_clean,))
            row = cursor.fetchone()
        if not row and email_clean:
            cursor.execute(base_sql + " WHERE LOWER(u.email) = ?", (email_clean,))
            row = cursor.fetchone()
            matched_by_email = bool(row)
    finally:
        conn.close()

    if not row:
        return None

    user_dict = _row_to_user_dict(row)
    if matched_by_email and sub_clean and not user_dict.get("oidc_sub"):
        link_user_oidc(user_dict["username"], sub_clean, provider=provider)
        user_dict["oidc_sub"] = sub_clean
        user_dict["oidc_provider"] = provider
    return user_dict


def link_user_oidc(username: str, oidc_sub: str, provider: str = "oidc") -> bool:
    if not username or not oidc_sub:
        return False
    conn = get_connection()
    cursor = conn.cursor()
    try:
        cursor.execute(
            "UPDATE users SET oidc_sub = ?, oidc_provider = ? WHERE LOWER(username) = ?",
            (oidc_sub.strip(), (provider or "oidc").strip().lower(), username.strip().lower()),
        )
        conn.commit()
        return True
    except Exception as e:
        print(f"link_user_oidc error: {e}")
        return False
    finally:
        conn.close()


def unlink_user_oidc(username: str) -> bool:
    if not username:
        return False
    conn = get_connection()
    cursor = conn.cursor()
    try:
        cursor.execute(
            "UPDATE users SET oidc_sub = '', oidc_provider = '' WHERE LOWER(username) = ?",
            (username.strip().lower(),),
        )
        conn.commit()
        return True
    except Exception as e:
        print(f"unlink_user_oidc error: {e}")
        return False
    finally:
        conn.close()


def create_oidc_family(
    family_name: str,
    username: str,
    full_name: str,
    email: str,
    oidc_sub: str,
    provider: str = "auth0",
) -> Tuple[bool, str, Optional[Dict[str, Any]]]:
    """Provision a new household for a first-time Biometric/Passkey user."""
    random_pwd = secrets.token_urlsafe(24)
    ok, msg, u_info = create_family(
        family_name=family_name,
        admin_username=username,
        password=random_pwd,
        full_name=full_name,
        email=email,
        security_question="Biometric / Passkey Login Enabled",
        security_answer=secrets.token_urlsafe(16),
    )
    if not ok or not u_info:
        return ok, msg, u_info
    link_user_oidc(u_info["username"], oidc_sub, provider=provider)
    u_info["oidc_sub"] = oidc_sub
    u_info["oidc_provider"] = provider
    return True, msg, u_info


def join_oidc_family_by_code(
    family_code: str,
    username: str,
    full_name: str,
    email: str,
    oidc_sub: str,
    provider: str = "auth0",
) -> Tuple[bool, str, Optional[Dict[str, Any]]]:
    """Join an existing household for a first-time Biometric/Passkey user."""
    random_pwd = secrets.token_urlsafe(24)
    ok, msg, u_info = join_family_by_code(
        family_code=family_code,
        username=username,
        password=random_pwd,
        full_name=full_name,
        role="Member",
        email=email,
        security_question="Biometric / Passkey Login Enabled",
        security_answer=secrets.token_urlsafe(16),
    )
    if not ok or not u_info:
        return ok, msg, u_info
    link_user_oidc(u_info["username"], oidc_sub, provider=provider)
    u_info["oidc_sub"] = oidc_sub
    u_info["oidc_provider"] = provider
    return True, msg, u_info


# ----------------------------------------------------
# LIVE PRICE SYNC PREFERENCES, BATCH UPDATES & ALERTS
# ----------------------------------------------------
def get_user_price_sync_prefs(username: str) -> Dict[str, Any]:
    """Return user's auto live-price sync & alert email frequency settings."""
    defaults = {
        "stock_sync_freq": "hourly",
        "mf_sync_freq": "nightly",
        "alert_email_freq": "off",
        "last_stock_sync_at": None,
        "last_mf_sync_at": None,
        "last_alert_email_at": None,
    }
    if not username:
        return defaults
    conn = get_connection()
    cursor = conn.cursor()
    try:
        cursor.execute(
            """
            SELECT stock_sync_freq, mf_sync_freq, alert_email_freq,
                   last_stock_sync_at, last_mf_sync_at, last_alert_email_at
            FROM users WHERE LOWER(username) = ?
            """,
            (username.strip().lower(),),
        )
        row = cursor.fetchone()
        if not row:
            return defaults
        return {
            "stock_sync_freq": (row[0] or "hourly"),
            "mf_sync_freq": (row[1] or "nightly"),
            "alert_email_freq": (row[2] or "off"),
            "last_stock_sync_at": row[3],
            "last_mf_sync_at": row[4],
            "last_alert_email_at": row[5],
        }
    except Exception:
        return defaults
    finally:
        conn.close()


def update_user_price_sync_prefs(
    username: str,
    stock_sync_freq: str = "hourly",
    mf_sync_freq: str = "nightly",
    alert_email_freq: str = "off",
) -> bool:
    if not username:
        return False
    valid_stock = {"30m", "hourly", "twice_daily", "daily", "off"}
    valid_mf = {"nightly", "weekly", "off"}
    valid_alert = {"off", "immediate", "daily", "weekly"}
    sf = stock_sync_freq if stock_sync_freq in valid_stock else "hourly"
    mf = mf_sync_freq if mf_sync_freq in valid_mf else "nightly"
    af = alert_email_freq if alert_email_freq in valid_alert else "off"
    conn = get_connection()
    cursor = conn.cursor()
    try:
        cursor.execute(
            """
            UPDATE users
            SET stock_sync_freq = ?, mf_sync_freq = ?, alert_email_freq = ?
            WHERE LOWER(username) = ?
            """,
            (sf, mf, af, username.strip().lower()),
        )
        conn.commit()
        return True
    except Exception as e:
        print(f"update_user_price_sync_prefs error: {e}")
        return False
    finally:
        conn.close()


def get_all_users_sync_prefs() -> List[Dict[str, Any]]:
    """Return all users with their sync frequencies, email, and last sync timestamps (for cron)."""
    conn = get_connection()
    cursor = conn.cursor()
    try:
        cursor.execute(
            """
            SELECT username, family_id, full_name, email,
                   stock_sync_freq, mf_sync_freq, alert_email_freq,
                   last_stock_sync_at, last_mf_sync_at, last_alert_email_at
            FROM users
            """
        )
        rows = cursor.fetchall()
        out = []
        for r in rows:
            out.append({
                "username": r[0],
                "family_id": int(r[1]) if r[1] is not None else 1,
                "full_name": r[2] or r[0],
                "email": (r[3] or "").strip(),
                "stock_sync_freq": r[4] or "hourly",
                "mf_sync_freq": r[5] or "nightly",
                "alert_email_freq": r[6] or "off",
                "last_stock_sync_at": r[7],
                "last_mf_sync_at": r[8],
                "last_alert_email_at": r[9],
            })
        return out
    except Exception as e:
        print(f"get_all_users_sync_prefs error: {e}")
        return []
    finally:
        conn.close()


def mark_user_price_synced(username: str, sync_kind: str = "all") -> bool:
    if not username:
        return False
    conn = get_connection()
    cursor = conn.cursor()
    try:
        u = username.strip().lower()
        if sync_kind == "stocks":
            cursor.execute("UPDATE users SET last_stock_sync_at = CURRENT_TIMESTAMP WHERE LOWER(username) = ?", (u,))
        elif sync_kind == "mf":
            cursor.execute("UPDATE users SET last_mf_sync_at = CURRENT_TIMESTAMP WHERE LOWER(username) = ?", (u,))
        else:
            cursor.execute(
                "UPDATE users SET last_stock_sync_at = CURRENT_TIMESTAMP, last_mf_sync_at = CURRENT_TIMESTAMP WHERE LOWER(username) = ?",
                (u,),
            )
        conn.commit()
        return True
    except Exception:
        return False
    finally:
        conn.close()


def apply_live_price_updates(updates: List[Dict[str, Any]]) -> int:
    """Batch-update only live price fields on investments without altering user metadata."""
    if not updates:
        return 0
    conn = get_connection()
    cursor = conn.cursor()
    cnt = 0
    try:
        for u in updates:
            inv_id = u.get("id")
            if not inv_id:
                continue
            cursor.execute(
                """
                UPDATE investments
                SET last_live_price = ?,
                    prev_close_price = ?,
                    current_value = ?,
                    ticker_symbol = ?,
                    price_source = ?,
                    price_sync_status = ?,
                    price_as_of = ?,
                    last_updated_at = CURRENT_TIMESTAMP
                WHERE id = ?
                """,
                (
                    float(u.get("last_live_price", 0.0) or 0.0),
                    float(u.get("prev_close_price", 0.0) or 0.0),
                    float(u.get("current_value", 0.0) or 0.0),
                    str(u.get("ticker_symbol", "") or "").strip(),
                    str(u.get("price_source", "Manual") or "Manual").strip(),
                    str(u.get("price_sync_status", "") or "").strip(),
                    str(u.get("price_as_of", "") or "").strip(),
                    int(inv_id),
                ),
            )
            cnt += 1
        conn.commit()
        return cnt
    except Exception as e:
        print(f"apply_live_price_updates error: {e}")
        return cnt
    finally:
        conn.close()


def save_holding_ticker(
    investment_id: int,
    ticker_symbol: str,
    isin: str = "",
    resolved_name: str = "",
) -> bool:
    """Persist a user-chosen NSE/BSE ticker or AMFI scheme code for a holding."""
    conn = get_connection()
    cursor = conn.cursor()
    try:
        fields = ["ticker_symbol = ?", "price_sync_status = 'OK'"]
        params: List[Any] = [str(ticker_symbol or "").strip()]
        if isin and str(isin).strip():
            fields.append("isin = ?")
            params.append(str(isin).strip().upper())
        if resolved_name and str(resolved_name).strip():
            fields.append("resolved_name = ?")
            params.append(str(resolved_name).strip())
        params.append(int(investment_id))
        cursor.execute(f"UPDATE investments SET {', '.join(fields)} WHERE id = ?", tuple(params))
        conn.commit()
        return True
    except Exception as e:
        print(f"save_holding_ticker error: {e}")
        return False
    finally:
        conn.close()


def record_price_sync_run(
    run_type: str,
    status: str = "success",
    total_holdings: int = 0,
    updated_count: int = 0,
    unmatched_count: int = 0,
    failed_count: int = 0,
    alerts_sent: int = 0,
    duration_ms: int = 0,
    notes: str = "",
) -> bool:
    conn = get_connection()
    cursor = conn.cursor()
    try:
        cursor.execute(
            """
            INSERT INTO price_sync_runs
                (run_type, status, total_holdings, updated_count, unmatched_count,
                 failed_count, alerts_sent, duration_ms, notes, started_at, finished_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)
            """,
            (
                str(run_type or "manual")[:40],
                str(status or "success")[:30],
                int(total_holdings),
                int(updated_count),
                int(unmatched_count),
                int(failed_count),
                int(alerts_sent),
                int(duration_ms),
                str(notes or "")[:500],
            ),
        )
        conn.commit()
        return True
    except Exception as e:
        print(f"record_price_sync_run error: {e}")
        return False
    finally:
        conn.close()


def get_recent_price_sync_runs(limit: int = 25) -> pd.DataFrame:
    conn = get_connection()
    try:
        return pd.read_sql_query(
            """
            SELECT id, run_type, finished_at, status, total_holdings,
                   updated_count, unmatched_count, failed_count, alerts_sent,
                   duration_ms, notes
            FROM price_sync_runs
            ORDER BY id DESC
            LIMIT ?
            """,
            conn,
            params=(int(limit),),
        )
    except Exception:
        return pd.DataFrame()
    finally:
        conn.close()


def was_price_alert_sent_today(username: str, investment_id: int, alert_type: str) -> bool:
    conn = get_connection()
    cursor = conn.cursor()
    try:
        today_str = datetime.date.today().isoformat()
        cursor.execute(
            """
            SELECT COUNT(*) FROM price_alert_log
            WHERE LOWER(username) = ? AND investment_id = ? AND alert_type = ?
              AND DATE(sent_at) = ?
            """,
            (username.strip().lower(), int(investment_id), str(alert_type), today_str),
        )
        row = cursor.fetchone()
        return bool(row and int(row[0]) > 0)
    except Exception:
        return False
    finally:
        conn.close()


def log_price_alert(
    username: str,
    family_id: int,
    investment_id: int,
    alert_type: str,
    holding_name: str,
    returns_pct: float,
    threshold_pct: float,
    sent_via: str = "email",
) -> bool:
    conn = get_connection()
    cursor = conn.cursor()
    try:
        cursor.execute(
            """
            INSERT INTO price_alert_log
                (username, family_id, investment_id, alert_type, holding_name,
                 returns_pct, threshold_pct, sent_via)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                username.strip().lower(),
                int(family_id or 1),
                int(investment_id),
                str(alert_type),
                str(holding_name or "")[:120],
                float(returns_pct or 0.0),
                float(threshold_pct or 0.0),
                str(sent_via or "email"),
            ),
        )
        conn.commit()
        return True
    except Exception:
        return False
    finally:
        conn.close()


def mark_user_alert_email_sent(username: str) -> bool:
    if not username:
        return False
    conn = get_connection()
    cursor = conn.cursor()
    try:
        cursor.execute(
            "UPDATE users SET last_alert_email_at = CURRENT_TIMESTAMP WHERE LOWER(username) = ?",
            (username.strip().lower(),),
        )
        conn.commit()
        return True
    except Exception:
        return False
    finally:
        conn.close()


# ----------------------------------------------------
# CACHED EMAIL WEALTH TIMELINE & GROWTH REPORTS
# ----------------------------------------------------
def save_email_wealth_report(
    username: str,
    family_id: int,
    period_key: str,
    focus_scope: str,
    report_dict: Dict[str, Any],
    emails_scanned: int = 0,
    items_found: int = 0,
) -> bool:
    """Persist the latest Gmail Email Wealth Summary report JSON so revisiting the tab loads instantly."""
    import json

    if not username or not isinstance(report_dict, dict):
        return False
    conn = get_connection()
    cursor = conn.cursor()
    try:
        payload = json.dumps(report_dict, default=str)
        u_clean = username.strip().lower()
        cursor.execute(
            """
            INSERT INTO email_wealth_reports
                (username, family_id, period_key, focus_scope, report_json, emails_scanned, items_found, generated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
            """,
            (
                u_clean,
                int(family_id or 1),
                str(period_key or "1y"),
                str(focus_scope or "all"),
                payload,
                int(emails_scanned or 0),
                int(items_found or 0),
            ),
        )
        # Keep only the 5 most recent reports per user to stay lightweight
        cursor.execute(
            """
            DELETE FROM email_wealth_reports
            WHERE LOWER(username) = ?
              AND id NOT IN (
                  SELECT id FROM email_wealth_reports
                  WHERE LOWER(username) = ?
                  ORDER BY id DESC LIMIT 5
              )
            """,
            (u_clean, u_clean),
        )
        conn.commit()
        return True
    except Exception as e:
        print(f"save_email_wealth_report error: {e}")
        return False
    finally:
        conn.close()


def get_latest_email_wealth_report(username: str) -> Optional[Dict[str, Any]]:
    """Retrieve the most recent cached Email Wealth Summary report for a user."""
    import json

    if not username:
        return None
    conn = get_connection()
    cursor = conn.cursor()
    try:
        cursor.execute(
            """
            SELECT period_key, focus_scope, report_json, emails_scanned, items_found, generated_at
            FROM email_wealth_reports
            WHERE LOWER(username) = ?
            ORDER BY id DESC
            LIMIT 1
            """,
            (username.strip().lower(),),
        )
        row = cursor.fetchone()
        if not row:
            return None
        parsed = json.loads(row[2]) if row[2] else {}
        if isinstance(parsed, dict):
            parsed.setdefault("period_key", row[0])
            parsed.setdefault("focus_scope", row[1])
            parsed.setdefault("emails_scanned", int(row[3] or 0))
            parsed.setdefault("items_found", int(row[4] or 0))
            parsed["generated_at"] = str(row[5] or "")
        return parsed
    except Exception as e:
        print(f"get_latest_email_wealth_report error: {e}")
        return None
    finally:
        conn.close()
