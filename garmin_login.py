#!/usr/bin/env python3
"""
One-time helper: log in to Garmin Connect locally and save the session.

Run this on your local machine (not the server), then copy the saved
session directory to the remote host.  The sync script will reuse the
saved garminconnect tokens (garmin_tokens.json), bypassing CAPTCHA/MFA.

Usage:
    pip install garminconnect curl_cffi
    python garmin_login.py <email> <password> [session_dir]

The session is saved to ./garmin_session/ by default (or whichever
directory you pass). Copy that directory to the remote host and set
"garmin_session_path" (or legacy "garth_session_path") in your users.json.
"""
import sys
from pathlib import Path

from garminconnect import (
    Garmin,
    GarminConnectAuthenticationError,
    GarminConnectConnectionError,
    GarminConnectTooManyRequestsError,
)
from garminconnect.client import token_file_path


def main():
    if len(sys.argv) < 3:
        print("Usage: python garmin_login.py <email> <password> [session_dir]")
        sys.exit(1)

    email = sys.argv[1]
    password = sys.argv[2]
    session_dir = sys.argv[3] if len(sys.argv) > 3 else "./garmin_session"
    session_path = Path(session_dir).expanduser()
    token_file = token_file_path(str(session_path))

    if session_path.is_dir() and not token_file.exists():
        legacy = (session_path / "oauth1_token.json").exists() or (
            session_path / "oauth2_token.json"
        ).exists()
        if legacy:
            print(
                f"Note: {session_dir}/ contains legacy garth tokens "
                "(oauth1_token.json/oauth2_token.json), which are incompatible "
                "with garminconnect>=0.3. Logging in fresh to create garmin_tokens.json..."
            )

    print(f"Logging in to Garmin Connect as {email}...")
    client = Garmin(
        email=email,
        password=password,
        prompt_mfa=lambda: input("Enter Garmin MFA code: ").strip(),
    )
    try:
        client.login(tokenstore=str(session_path))
    except GarminConnectTooManyRequestsError as e:
        print(f"Rate-limited by Garmin (429/427): {e}")
        print("\nStop retrying for a while (often 24-48 hours if account/IP is throttled),")
        print("or try again from a different network/IP.")
        sys.exit(1)
    except GarminConnectAuthenticationError as e:
        print(f"Authentication failed: {e}")
        print("\nIf you see a CAPTCHA error, try:")
        print("  1. Log in to https://connect.garmin.com in your browser first")
        print("  2. Then run this script again")
        sys.exit(1)
    except (GarminConnectConnectionError, Exception) as e:
        print(f"Login failed: {e}")
        sys.exit(1)

    # Garmin.login() suppresses dump errors internally; ensure tokens are written.
    if not token_file.exists():
        client.client.dump(str(session_path))

    display = getattr(client, "display_name", None) or getattr(client, "username", None) or email
    print(f"Logged in as: {display}")
    print(f"Session saved to: {token_file}")
    print("\nNext steps:")
    print(f"  1. Copy '{session_dir}/' to the remote host")
    print(f"     e.g.: scp -r {session_dir} ha:/config/scripts/hevy2garmin/garmin_session_alice")
    print("  2. In users.json, set:")
    print('     "garmin_session_path": "/config/scripts/hevy2garmin/garmin_session_alice"')
    print("     (legacy 'garth_session_path' is also still supported)")
    print("  3. The sync script will reuse this session (and auto-refresh tokens)")


if __name__ == "__main__":
    main()
