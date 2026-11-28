"""
Biometric / Passkey Authentication Helper for FinCompass (via Streamlit Native OIDC).

Supports Face ID, Touch ID, Android Fingerprint, and Windows Hello using top-level
OIDC redirects (`st.login()` / `st.user` / `st.logout()`), bypassing Streamlit's
sandboxed iframe restriction on `navigator.credentials`.

Supported `[auth]` Streamlit Secrets configurations:
  - `[auth.auth0]`  -> Dedicated Passkeys (Face ID / Touch ID / Windows Hello) + Google
  - `[auth.google]` -> Google Sign-In with Google Passkeys
  - `[auth]`        -> Unnamed default OIDC provider
"""

from typing import Any, Dict, List, Optional
import streamlit as st


def _get_auth_secrets() -> Dict[str, Any]:
    """Safely read the `[auth]` section from Streamlit secrets without raising."""
    try:
        raw = st.secrets.get("auth")
        if raw is None:
            return {}
        return dict(raw)
    except Exception:
        return {}


def parse_oidc_providers_from_auth_dict(auth_cfg: Optional[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """
    Pure helper (unit-testable): inspect a Streamlit `[auth]` config dict and return
    a list of configured OIDC providers ready for `st.login(provider_key)`.
    """
    if not auth_cfg or not isinstance(auth_cfg, dict):
        return []

    redirect_uri = str(auth_cfg.get("redirect_uri") or "").strip()
    cookie_secret = str(auth_cfg.get("cookie_secret") or "").strip()
    if not redirect_uri or not cookie_secret:
        return []

    providers: List[Dict[str, Any]] = []

    # Check named sub-sections (e.g. [auth.auth0], [auth.google], [auth.okta])
    known_labels = {
        "auth0": ("🔐 Sign in with Biometrics / Passkey", "Auth0 Passkeys (Face ID · Touch ID · Fingerprint)"),
        "google": ("🔑 Continue with Google (Passkey)", "Google OIDC"),
        "microsoft": ("🔑 Continue with Microsoft", "Microsoft Entra ID"),
        "okta": ("🔐 Sign in with Okta Passkey", "Okta OIDC"),
    }

    for key, val in auth_cfg.items():
        if isinstance(val, dict) or (hasattr(val, "get") and not isinstance(val, (str, bytes))):
            cid = str(val.get("client_id") or "").strip()
            csec = str(val.get("client_secret") or "").strip()
            meta = str(val.get("server_metadata_url") or "").strip()
            if cid and csec and meta:
                lbl, desc = known_labels.get(
                    key.lower(),
                    (f"🔐 Sign in with {key.title()} (Biometrics)", f"{key.title()} OIDC"),
                )
                providers.append({
                    "key": key,
                    "label": lbl,
                    "description": desc,
                })

    # Fallback: unnamed default `[auth]` provider
    if not providers:
        cid = str(auth_cfg.get("client_id") or "").strip()
        csec = str(auth_cfg.get("client_secret") or "").strip()
        meta = str(auth_cfg.get("server_metadata_url") or "").strip()
        if cid and csec and meta:
            providers.append({
                "key": None,
                "label": "🔐 Sign in with Biometrics / Passkey",
                "description": "OIDC Passkey Provider",
            })

    return providers


def get_configured_oidc_providers() -> List[Dict[str, Any]]:
    """Return all configured OIDC providers in `.streamlit/secrets.toml`."""
    if not hasattr(st, "login"):
        return []
    return parse_oidc_providers_from_auth_dict(_get_auth_secrets())


def is_biometric_login_available() -> bool:
    """Return True when Streamlit supports `st.login` and at least one OIDC provider is configured."""
    return len(get_configured_oidc_providers()) > 0


def get_oidc_identity() -> Optional[Dict[str, str]]:
    """
    Safely read the authenticated OIDC identity from `st.user`.
    Returns None if not logged in via OIDC or if `[auth]` is unconfigured.
    """
    try:
        user_obj = getattr(st, "user", None)
        if user_obj is None:
            return None
        if not bool(getattr(user_obj, "is_logged_in", False)):
            return None
        email = str(user_obj.get("email") or getattr(user_obj, "email", "") or "").strip().lower()
        sub = str(user_obj.get("sub") or getattr(user_obj, "sub", "") or "").strip()
        name = str(user_obj.get("name") or getattr(user_obj, "name", "") or "").strip()
        if not sub and not email:
            return None
        # Detect provider hint from `sub` prefix (e.g. 'auth0|...', 'google-oauth2|...')
        provider = "oidc"
        if sub.startswith("auth0|") or "auth0" in str(user_obj.get("iss") or "").lower():
            provider = "auth0"
        elif "google" in str(user_obj.get("iss") or "").lower() or sub.startswith("google"):
            provider = "google"
        return {
            "sub": sub,
            "email": email,
            "name": name or (email.split("@")[0] if email else "User"),
            "provider": provider,
        }
    except Exception:
        return None


def trigger_biometric_login(provider_key: Optional[str] = None) -> None:
    """Invoke Streamlit's top-level OIDC redirect for Passkey / Biometric login."""
    try:
        if provider_key:
            st.login(provider_key)
        else:
            st.login()
    except Exception as exc:
        st.error(
            f"Biometric / Passkey login could not start ({type(exc).__name__}): {exc}. "
            "Check Streamlit Secrets `[auth]` (`redirect_uri`, `cookie_secret`, `server_metadata_url`) "
            "and ensure the app was rebooted after installing `Authlib`."
        )


def safe_oidc_logout() -> None:
    """Clear Streamlit's OIDC identity cookie if currently signed in via OIDC."""
    try:
        if get_oidc_identity() is not None and hasattr(st, "logout"):
            st.logout()
    except Exception:
        pass
