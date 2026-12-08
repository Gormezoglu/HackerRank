"""Etsy OAuth 2.0 (authorization code + PKCE) for the read-only shipping audit.

Only read scopes are requested. Tokens are kept in a dedicated local JSON
file (mode 0600, written atomically); they are never written to .env, printed
or logged.

Three ways to authorize, all reachable from the CLI:

    etsy-auth start            print the authorization URL, save the PKCE
                               verifier and state to a local pending file
    etsy-auth finish <url>     validate state, exchange the code, store tokens
    etsy-auth listen           same, with a local callback listener (only for
                               use on the computer the browser runs on)

Endpoint URLs, grant parameters and lifetimes follow Etsy's OpenAPI spec and
https://developers.etsy.com/documentation/essentials/authentication .
"""

import base64
import hashlib
import hmac
import json
import os
import secrets
import tempfile
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, urlencode, urlparse

import requests

from . import config

AUTHORIZATION_URL = "https://www.etsy.com/oauth/connect"
TOKEN_URL = "https://openapi.etsy.com/v3/public/oauth/token"

# Read-only scopes (names from the spec's security requirements):
#   shops_r    getMe, getShopShippingProfiles (+destinations/upgrades),
#              getListingsShippingByListingIds
SCOPES = ("shops_r",)

REQUEST_TIMEOUT = 30  # seconds, every HTTP request
REFRESH_SKEW = 120  # refresh when the access token has less than this left
DEFAULT_ACCESS_LIFETIME = 3600  # documented: access tokens last 1 hour
REFRESH_TOKEN_LIFETIME = 90 * 24 * 3600  # documented: 90 days
PROXY_PLACEHOLDER = "proxy-injected"
LISTEN_TIMEOUT = 300


class EtsyError(RuntimeError):
    """Base class for everything that can go wrong talking to Etsy."""


class EtsyAuthError(EtsyError):
    """Authorization is missing, invalid or was refused."""


# ── Configuration ────────────────────────────────────────────────────


def _keystring() -> str:
    keystring = (config.ETSY_KEYSTRING or "").strip()
    if not keystring:
        raise EtsyAuthError(
            "ETSY_KEYSTRING is not set. Add your Etsy app's keystring to "
            "the .env file (see .env.example)."
        )
    return keystring


def api_key_header() -> dict:
    """The x-api-key header Etsy requires on every v3 request.

    Always "keystring:shared_secret". Without ETSY_SHARED_SECRET a
    placeholder is sent so that a network proxy can substitute the real
    value; the header is never omitted.
    """
    secret = (config.ETSY_SHARED_SECRET or "").strip() or PROXY_PLACEHOLDER
    return {"x-api-key": f"{_keystring()}:{secret}"}


# ── Private files ────────────────────────────────────────────────────


def _write_private_json(path, data: dict) -> None:
    """Write JSON atomically to a file only the owner can read (0600)."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    # mkstemp creates the file with mode 0600 from the start.
    fd, tmp = tempfile.mkstemp(
        dir=str(path.parent), prefix=path.name + ".", suffix=".tmp"
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _read_json(path, what: str):
    path = Path(path)
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise EtsyAuthError(
            f"The {what} file {path} is unreadable ({type(exc).__name__}). "
            "Delete it and run 'etsy-auth start' again."
        ) from None
    if not isinstance(data, dict):
        raise EtsyAuthError(
            f"The {what} file {path} is malformed. "
            "Delete it and run 'etsy-auth start' again."
        )
    return data


def load_tokens():
    """Return the stored token record, or None when not authorized yet."""
    return _read_json(config.ETSY_TOKEN_PATH, "Etsy token")


# ── PKCE and the authorization URL ───────────────────────────────────


def generate_pkce() -> tuple[str, str]:
    """Return (code_verifier, code_challenge) per RFC 7636, method S256."""
    verifier = secrets.token_urlsafe(32)  # 43 characters
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
    return verifier, challenge


def build_authorization_url(state: str, challenge: str, redirect_uri: str) -> str:
    return AUTHORIZATION_URL + "?" + urlencode(
        {
            "response_type": "code",
            "client_id": _keystring(),
            "redirect_uri": redirect_uri,
            "scope": " ".join(SCOPES),
            "state": state,
            "code_challenge": challenge,
            "code_challenge_method": "S256",
        },
        quote_via=quote,  # Etsy documents %20 between scopes, not "+"
    )


def _new_request() -> dict:
    verifier, challenge = generate_pkce()
    state = secrets.token_urlsafe(32)
    redirect_uri = config.ETSY_REDIRECT_URI
    return {
        "state": state,
        "code_verifier": verifier,
        "redirect_uri": redirect_uri,
        "url": build_authorization_url(state, challenge, redirect_uri),
    }


# ── Step 1 / step 2 without a listener ───────────────────────────────


def start_authorization() -> str:
    """Begin an authorization; returns the URL the owner must open.

    The PKCE verifier and state are saved to the pending file so that
    finish_authorization() can run later, possibly in another process.
    """
    req = _new_request()
    _write_private_json(
        config.ETSY_PENDING_PATH,
        {
            "state": req["state"],
            "code_verifier": req["code_verifier"],
            "redirect_uri": req["redirect_uri"],
            "created_at": int(time.time()),
        },
    )
    return req["url"]


def parse_redirect(redirected: str, state: str = "") -> tuple[str, str]:
    """Extract (code, state) from what the owner pasted.

    Accepts the full redirected URL, just its query string, or a bare code
    together with a separately given state.
    """
    redirected = (redirected or "").strip()
    if "code=" in redirected or "error=" in redirected or "state=" in redirected:
        query = urlparse(redirected).query if "?" in redirected else redirected
        params = parse_qs(query.lstrip("?"))
        got_state = params.get("state", [""])[0]
        if "error" in params:
            desc = params.get("error_description", [""])[0]
            raise EtsyAuthError(
                "Etsy did not grant access: "
                f"{params['error'][0]}" + (f" ({desc})" if desc else "")
            )
        code = params.get("code", [""])[0]
    else:
        code, got_state = redirected, (state or "").strip()
    if not code:
        raise EtsyAuthError("No authorization code found in the given value.")
    if not got_state:
        raise EtsyAuthError(
            "No state value given. Paste the full redirected URL, or pass "
            "both the code and the state."
        )
    return code, got_state


def _same(a: str, b: str) -> bool:
    return hmac.compare_digest(a.encode("utf-8"), b.encode("utf-8"))


def finish_authorization(redirected: str, state: str = "") -> dict:
    """Validate state, exchange the code and store the tokens.

    Returns the non-secret token summary (see token_status()).
    """
    pending = _read_json(config.ETSY_PENDING_PATH, "pending authorization")
    if not pending or not pending.get("state") or not pending.get("code_verifier"):
        raise EtsyAuthError(
            "No authorization is in progress. Run 'etsy-auth start' first."
        )
    code, got_state = parse_redirect(redirected, state)
    if not _same(got_state, str(pending["state"])):
        raise EtsyAuthError(
            "State mismatch: this redirect does not belong to the "
            "authorization started here. Nothing was exchanged; run "
            "'etsy-auth start' again and use the new URL."
        )
    _exchange_code(code, pending["code_verifier"], pending.get("redirect_uri", ""))
    # The state is single-use.
    try:
        os.unlink(config.ETSY_PENDING_PATH)
    except OSError:
        pass
    return token_status()


# ── Token endpoint ───────────────────────────────────────────────────


def _token_request(data: dict) -> dict:
    resp = requests.post(
        TOKEN_URL,
        data=data,
        headers={
            **api_key_header(),
            "Content-Type": "application/x-www-form-urlencoded",
        },
        timeout=REQUEST_TIMEOUT,
        allow_redirects=False,  # never forward x-api-key to another host
    )
    try:
        body = resp.json()
    except ValueError:
        body = {}
    if not isinstance(body, dict):
        body = {}
    if not resp.ok:
        # Only the standard OAuth error fields are surfaced, never the body.
        detail = ": ".join(
            str(body[k]) for k in ("error", "error_description") if body.get(k)
        )
        raise EtsyAuthError(
            f"Etsy token request failed (HTTP {resp.status_code})"
            + (f": {detail}" if detail else "")
        )
    if not body.get("access_token"):
        raise EtsyAuthError("Etsy token response did not contain an access token.")
    return body


def _store_tokens(body: dict, previous: dict | None = None) -> dict:
    now = int(time.time())
    previous = previous or {}
    try:
        lifetime = int(body.get("expires_in") or DEFAULT_ACCESS_LIFETIME)
    except (TypeError, ValueError):
        lifetime = DEFAULT_ACCESS_LIFETIME
    record = {
        "access_token": body["access_token"],
        "expires_at": now + lifetime,
        "scope": body.get("scope") or previous.get("scope", ""),
    }
    if body.get("refresh_token"):
        record["refresh_token"] = body["refresh_token"]
        record["refresh_token_obtained_at"] = now
    else:
        record["refresh_token"] = previous.get("refresh_token", "")
        record["refresh_token_obtained_at"] = previous.get(
            "refresh_token_obtained_at", now
        )
    _write_private_json(config.ETSY_TOKEN_PATH, record)
    return record


def _exchange_code(code: str, verifier: str, redirect_uri: str) -> dict:
    data = {
        "grant_type": "authorization_code",
        "client_id": _keystring(),
        "code": code,
        "code_verifier": verifier,
    }
    if redirect_uri:
        data["redirect_uri"] = redirect_uri
    return _store_tokens(_token_request(data))


def refresh_access_token() -> str:
    """Use the refresh grant; persists the rotated refresh token."""
    tokens = load_tokens()
    if not tokens or not tokens.get("refresh_token"):
        raise EtsyAuthError(
            "Not authorized with Etsy yet. Run 'etsy-auth start', open the "
            "URL, then 'etsy-auth finish <redirected URL>'."
        )
    try:
        body = _token_request(
            {
                "grant_type": "refresh_token",
                "client_id": _keystring(),
                "refresh_token": tokens["refresh_token"],
            }
        )
    except EtsyAuthError as exc:
        raise EtsyAuthError(
            f"{exc}. The stored Etsy authorization could not be refreshed "
            "(refresh tokens last 90 days); run 'etsy-auth start' and "
            "'etsy-auth finish' again."
        ) from None
    return _store_tokens(body, previous=tokens)["access_token"]


def get_access_token() -> str:
    """A valid access token, refreshed first if expired or about to be."""
    tokens = load_tokens()
    if not tokens or not (tokens.get("access_token") or tokens.get("refresh_token")):
        raise EtsyAuthError(
            "Not authorized with Etsy yet. Run 'etsy-auth start', open the "
            "URL, then 'etsy-auth finish <redirected URL>'."
        )
    try:
        expires_at = float(tokens.get("expires_at") or 0)
    except (TypeError, ValueError):
        expires_at = 0
    if not tokens.get("access_token") or expires_at - time.time() < REFRESH_SKEW:
        return refresh_access_token()
    return tokens["access_token"]


def token_status() -> dict:
    """Non-secret description of the stored authorization."""
    tokens = load_tokens()
    pending = Path(config.ETSY_PENDING_PATH).exists()
    if not tokens:
        return {"authorized": False, "pending_authorization": pending}
    now = time.time()
    obtained = tokens.get("refresh_token_obtained_at")
    return {
        "authorized": True,
        "pending_authorization": pending,
        "scope": tokens.get("scope", ""),
        "access_token_expires_in": int(float(tokens.get("expires_at") or 0) - now),
        "has_refresh_token": bool(tokens.get("refresh_token")),
        "refresh_token_expires_in": (
            int(float(obtained) + REFRESH_TOKEN_LIFETIME - now)
            if obtained
            else None
        ),
    }


# ── Local listener (owner's own computer only) ───────────────────────


class CallbackListener:
    """One-shot HTTP listener for the OAuth redirect.

    Binds 127.0.0.1 only and answers only the configured callback path.
    Requests for other paths, or with a wrong/missing state, are refused
    and ignored: they neither abort nor complete the authorization.
    """

    def __init__(self, redirect_uri: str, expected_state: str, port=None):
        url = urlparse(redirect_uri)
        if url.scheme != "http" or url.hostname not in ("localhost", "127.0.0.1"):
            raise EtsyAuthError(
                "The local listener needs ETSY_REDIRECT_URI to be an "
                "http://localhost or http://127.0.0.1 address; got "
                f"{redirect_uri!r}. Use 'etsy-auth start' / 'etsy-auth "
                "finish' instead."
            )
        self.path = url.path or "/"
        self.expected_state = expected_state
        self.code = None
        self.error = None
        listener = self

        class Handler(BaseHTTPRequestHandler):
            timeout = 5  # a stalled connection cannot hold the listener

            def _reply(self, status: int, text: str):
                body = text.encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "text/plain; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                parsed = urlparse(self.path)
                if parsed.path != listener.path:
                    self._reply(404, "Not found.")
                    return
                params = parse_qs(parsed.query)
                state = params.get("state", [""])[0]
                if not state or not _same(state, listener.expected_state):
                    self._reply(400, "Invalid state.")
                    return
                if "error" in params:
                    desc = params.get("error_description", [""])[0]
                    listener.error = params["error"][0] + (
                        f" ({desc})" if desc else ""
                    )
                    self._reply(200, "Etsy did not grant access. You can close this tab.")
                    return
                code = params.get("code", [""])[0]
                if not code:
                    self._reply(400, "Missing code.")
                    return
                listener.code = code
                self._reply(200, "Authorized. You can close this tab.")

            def log_message(self, *args):
                # The request line carries the authorization code: no logs.
                pass

        self.server = HTTPServer(
            ("127.0.0.1", port if port is not None else (url.port or 80)),
            Handler,
        )
        self.port = self.server.server_address[1]

    def wait(self, timeout: float = LISTEN_TIMEOUT) -> str:
        """Block until a valid callback arrives; returns the code."""
        deadline = time.monotonic() + timeout
        try:
            while self.code is None and self.error is None:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise EtsyAuthError(
                        f"No valid Etsy callback arrived within {int(timeout)} "
                        "seconds."
                    )
                self.server.timeout = min(remaining, 1.0)
                self.server.handle_request()
        finally:
            self.server.server_close()
        if self.error:
            raise EtsyAuthError(f"Etsy did not grant access: {self.error}")
        return self.code


def authorize_with_listener(
    timeout: float = LISTEN_TIMEOUT, announce=print
) -> dict:
    """Run the whole flow with a local listener; returns token_status()."""
    req = _new_request()
    listener = CallbackListener(req["redirect_uri"], req["state"])
    announce(req["url"])
    code = listener.wait(timeout)
    _exchange_code(code, req["code_verifier"], req["redirect_uri"])
    return token_status()
