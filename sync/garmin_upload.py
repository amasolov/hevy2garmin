"""
Garmin Connect upload via python-garminconnect (native DI OAuth2 auth).
Uploads a .fit file (bytes or path) as a strength activity.

Authentication is separated from upload:
  1. Call garmin_authenticate() ONCE per sync run
  2. Call upload_fit() for each workout (no re-auth per upload)

For accounts with MFA, run garmin_login.py locally first to save a session
(garmin_tokens.json).
"""
import logging
import tempfile
import time
from pathlib import Path
from typing import Optional, Union

log = logging.getLogger(__name__)

try:
    from garminconnect import (
        Garmin,
        GarminConnectAuthenticationError,
        GarminConnectConnectionError,
        GarminConnectTooManyRequestsError,
    )
except ImportError:
    Garmin = None  # type: ignore[assignment,misc]
    GarminConnectAuthenticationError = Exception  # type: ignore[assignment,misc]
    GarminConnectConnectionError = Exception  # type: ignore[assignment,misc]
    GarminConnectTooManyRequestsError = Exception  # type: ignore[assignment,misc]

MAX_UPLOAD_RETRIES = 3
RETRY_BACKOFF_SEC = 5.0

_client: Optional["Garmin"] = None


def _has_legacy_garth_tokens(session_dir: Path) -> bool:
    """Return True if directory contains old garth tokens without garmin_tokens.json."""
    if not session_dir.is_dir():
        return False
    has_legacy = (session_dir / "oauth1_token.json").exists() or (
        session_dir / "oauth2_token.json"
    ).exists()
    return has_legacy and not (session_dir / "garmin_tokens.json").exists()


def garmin_authenticate(
    email: str,
    password: str,
    session_path: Union[str, Path, None] = None,
) -> None:
    """
    Authenticate with Garmin Connect ONCE.  Call this before any uploads.

    Tries to resume a saved garminconnect token store first (no SSO login
    needed; DI tokens are proactively refreshed). Falls back to credential
    login if no valid tokens exist and saves them to session_path.

    Raises GarminAuthError or GarminRateLimitError on failure.
    """
    global _client
    _client = None

    if Garmin is None:
        raise RuntimeError(
            "garminconnect is not installed. pip install garminconnect curl_cffi"
        )

    email = (email or "").strip()
    password = (password or "").strip()
    if not email or not password:
        raise GarminAuthError("Garmin email and password are required.")

    sp = str(Path(session_path).expanduser()).strip() if session_path else None
    if sp and _has_legacy_garth_tokens(Path(sp)):
        log.warning(
            "Garmin: %s contains legacy garth tokens (oauth1_token.json/"
            "oauth2_token.json), which are incompatible with garminconnect>=0.3. "
            "Attempting fresh login to create garmin_tokens.json...",
            sp,
        )

    client = Garmin(email=email, password=password)
    try:
        client.login(tokenstore=sp)
    except GarminConnectTooManyRequestsError as e:
        raise GarminRateLimitError(
            f"Garmin SSO rate-limited (429/427): {e}. "
            "Wait before retrying, and avoid repeated login attempts."
        ) from e
    except GarminConnectAuthenticationError as e:
        raise GarminAuthError(
            f"Garmin login failed: {e}. "
            "If your account has MFA enabled, run "
            "'python garmin_login.py <email> <password> [session_dir]' LOCALLY "
            "to create garmin_tokens.json, copy the directory to the remote host, "
            "and set 'garmin_session_path' (or 'garth_session_path') in users.json."
        ) from e
    except Exception as e:
        err_str = str(e)
        if "429" in err_str or "427" in err_str or "too many" in err_str.lower():
            raise GarminRateLimitError(
                f"Garmin SSO rate-limited: {e}. "
                "Wait before retrying, and avoid repeated login attempts."
            ) from e
        if "MFA" in err_str or "EOF" in err_str:
            raise GarminAuthError(
                f"Garmin login failed: {e}. "
                "Your account likely has MFA enabled. Run "
                "'python garmin_login.py <email> <password> [session_dir]' LOCALLY "
                "to create garmin_tokens.json, then copy it to the remote host."
            ) from e
        raise GarminAuthError(f"Garmin login failed: {e}") from e

    _client = client
    if sp:
        log.info("Garmin: authenticated (token store: %s)", sp)
    else:
        log.info("Garmin: authenticated")


def upload_fit(fit_bytes: Union[bytes, Path]) -> str:
    """
    Upload a FIT file to Garmin Connect.  Returns activity ID string.

    garmin_authenticate() must have been called first.
    Retries on transient upload errors (not auth/rate-limit errors).
    """
    if Garmin is None:
        raise RuntimeError(
            "garminconnect is not installed. pip install garminconnect curl_cffi"
        )
    if _client is None:
        raise GarminUploadError("Not authenticated. Call garmin_authenticate() first.")

    if isinstance(fit_bytes, Path):
        data = fit_bytes.read_bytes()
    else:
        data = fit_bytes
    if not data:
        raise ValueError("FIT data is empty.")

    last_exc = None
    with tempfile.TemporaryDirectory() as tmpdir:
        tmp_path = Path(tmpdir) / "workout.fit"
        tmp_path.write_bytes(data)

        for attempt in range(MAX_UPLOAD_RETRIES):
            try:
                result = _client.upload_activity(str(tmp_path))
                if result is None:
                    raise GarminUploadError("Garmin upload returned no result.")
                activity_id = (
                    result.get("activityId") if isinstance(result, dict) else str(result)
                )
                return str(activity_id or result)
            except GarminConnectTooManyRequestsError as e:
                raise GarminRateLimitError(
                    "Garmin rate-limited (429). Wait before retrying."
                ) from e
            except GarminConnectAuthenticationError as e:
                raise GarminAuthError(
                    f"Garmin auth expired during upload: {e}. "
                    "Re-run garmin_login.py locally to refresh the session."
                ) from e
            except Exception as e:
                err_str = str(e).lower()
                if "429" in err_str or "too many" in err_str:
                    raise GarminRateLimitError(
                        "Garmin rate-limited (429). Wait 15+ minutes before retrying."
                    ) from e
                if "401" in err_str or "unauthorized" in err_str:
                    raise GarminAuthError(
                        f"Garmin auth expired during upload: {e}. "
                        "Re-run garmin_login.py locally to refresh the session."
                    ) from e
                last_exc = e
                if attempt < MAX_UPLOAD_RETRIES - 1:
                    wait = RETRY_BACKOFF_SEC * (attempt + 1)
                    log.warning(
                        "Upload attempt %d/%d failed: %s. Retrying in %.0fs.",
                        attempt + 1, MAX_UPLOAD_RETRIES, e, wait,
                    )
                    time.sleep(wait)

    raise GarminUploadError(
        f"Garmin upload failed after {MAX_UPLOAD_RETRIES} attempts: {last_exc}"
    ) from last_exc


class GarminUploadError(Exception):
    """Garmin upload failed (network or API error)."""


class GarminAuthError(Exception):
    """Garmin authentication failed (credentials, MFA, or rate-limit on login)."""


class GarminRateLimitError(Exception):
    """Garmin SSO rate-limited (429). Must wait before retrying."""
