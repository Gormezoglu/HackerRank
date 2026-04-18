"""Etsy OAuth2 with PKCE — one-time auth flow to get access + refresh tokens.

Usage:
    python -m printify_etsy_automation.etsy_auth

Opens a local server, prints a URL to visit in your browser.
After you authorize, tokens are saved to .env automatically.
"""

import base64
import hashlib
import http.server
import json
import os
import secrets
import sys
import threading
import urllib.parse
import webbrowser
from pathlib import Path

import requests


ETSY_AUTH_URL = "https://www.etsy.com/oauth/connect"
ETSY_TOKEN_URL = "https://api.etsy.com/v3/public/oauth/token"
REDIRECT_PORT = 3742
REDIRECT_URI = f"http://localhost:{REDIRECT_PORT}/callback"
SCOPES = "listings_r listings_w listings_d shops_r shops_w"

ENV_PATH = Path(__file__).resolve().parent.parent / ".env"


def _generate_pkce():
    """Generate PKCE code_verifier and code_challenge."""
    verifier = secrets.token_urlsafe(64)[:128]
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
    return verifier, challenge


def _save_tokens_to_env(access_token: str, refresh_token: str):
    """Append or update Etsy tokens in .env file."""
    env_content = ENV_PATH.read_text() if ENV_PATH.exists() else ""

    updates = {
        "ETSY_API_KEYSTRING": None,  # don't touch, already set by user
        "ETSY_ACCESS_TOKEN": access_token,
        "ETSY_REFRESH_TOKEN": refresh_token,
    }

    lines = env_content.splitlines()
    new_lines = []
    found_keys = set()

    for line in lines:
        key = line.split("=", 1)[0].strip() if "=" in line else ""
        if key in updates and updates[key] is not None:
            new_lines.append(f"{key}={updates[key]}")
            found_keys.add(key)
        else:
            new_lines.append(line)

    # Add any missing keys
    for key, val in updates.items():
        if key not in found_keys and val is not None:
            new_lines.append(f"{key}={val}")

    ENV_PATH.write_text("\n".join(new_lines) + "\n")


def run_oauth_flow(api_keystring: str):
    """Run the full OAuth2 PKCE flow."""
    verifier, challenge = _generate_pkce()
    state = secrets.token_urlsafe(16)

    # Build authorization URL
    params = {
        "response_type": "code",
        "client_id": api_keystring,
        "redirect_uri": REDIRECT_URI,
        "scope": SCOPES,
        "state": state,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
    }
    auth_url = f"{ETSY_AUTH_URL}?{urllib.parse.urlencode(params)}"

    # Result holder
    result = {"code": None, "error": None}

    class CallbackHandler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            parsed = urllib.parse.urlparse(self.path)
            qs = urllib.parse.parse_qs(parsed.query)

            if "code" in qs and qs.get("state", [None])[0] == state:
                result["code"] = qs["code"][0]
                self.send_response(200)
                self.send_header("Content-Type", "text/html")
                self.end_headers()
                self.wfile.write(
                    b"<html><body style='font-family:sans-serif;text-align:center;padding:60px;'>"
                    b"<h1>Authorized!</h1>"
                    b"<p>You can close this tab and go back to the terminal.</p>"
                    b"</body></html>"
                )
            else:
                result["error"] = qs.get("error", ["unknown"])[0]
                self.send_response(400)
                self.send_header("Content-Type", "text/html")
                self.end_headers()
                self.wfile.write(b"<html><body><h1>Authorization failed</h1></body></html>")

        def log_message(self, format, *args):
            pass  # Suppress request logs

    server = http.server.HTTPServer(("0.0.0.0", REDIRECT_PORT), CallbackHandler)

    print(f"\n{'=' * 60}")
    print(f"  Etsy OAuth2 Authorization")
    print(f"{'=' * 60}")
    print(f"\n  Open this URL in your browser:\n")
    print(f"  {auth_url}")
    print(f"\n  Waiting for authorization...")

    # Handle one request (the callback)
    server.handle_request()
    server.server_close()

    if result["error"]:
        print(f"\n  Authorization failed: {result['error']}")
        sys.exit(1)

    if not result["code"]:
        print(f"\n  No authorization code received.")
        sys.exit(1)

    print(f"  Authorization code received!")

    # Exchange code for tokens
    print(f"  Exchanging for tokens...")
    resp = requests.post(
        ETSY_TOKEN_URL,
        data={
            "grant_type": "authorization_code",
            "client_id": api_keystring,
            "redirect_uri": REDIRECT_URI,
            "code": result["code"],
            "code_verifier": verifier,
        },
    )

    if not resp.ok:
        print(f"\n  Token exchange failed: {resp.status_code} {resp.text}")
        sys.exit(1)

    tokens = resp.json()
    access_token = tokens["access_token"]
    refresh_token = tokens["refresh_token"]

    # Save to .env
    _save_tokens_to_env(access_token, refresh_token)

    print(f"\n  Tokens saved to .env!")
    print(f"  Access token expires in: {tokens.get('expires_in', '?')} seconds")
    print(f"  Refresh token: saved (90-day lifetime)")
    print(f"\n{'=' * 60}\n")

    return access_token, refresh_token


def main():
    api_key = os.getenv("ETSY_API_KEYSTRING", "")

    if not api_key:
        # Check .env directly
        if ENV_PATH.exists():
            for line in ENV_PATH.read_text().splitlines():
                if line.startswith("ETSY_API_KEYSTRING="):
                    api_key = line.split("=", 1)[1].strip()
                    break

    if not api_key:
        print("Set ETSY_API_KEYSTRING in your .env file first.")
        sys.exit(1)

    run_oauth_flow(api_key)


if __name__ == "__main__":
    main()
