"""Etsy OAuth: PKCE start/finish, token storage, refresh, local listener.

Everything runs against fakes; no request leaves the process (the listener
tests talk to 127.0.0.1 only).
"""

import base64
import hashlib
import http.client
import json
import os
import stat
import threading
import time
from urllib.parse import parse_qs, urlparse

import pytest
import requests

from printify_etsy_automation import cli, config, etsy_auth


class FakeResponse:
    def __init__(self, status=200, body=None):
        self.status_code = status
        self._body = body if body is not None else {}
        self.ok = 200 <= status < 300

    def json(self):
        return self._body


class FakeTokenEndpoint:
    """Stands in for requests.post on the token URL."""

    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def __call__(self, url, data=None, headers=None, timeout=None, **kw):
        self.calls.append(
            {"url": url, "data": dict(data), "headers": dict(headers), "timeout": timeout}
        )
        return self.responses.pop(0)


def _tokens(n=1, **extra):
    return {
        "access_token": f"111.access{n}",
        "refresh_token": f"111.refresh{n}",
        "token_type": "Bearer",
        "expires_in": 3600,
        "scope": "shops_r listings_r",
        **extra,
    }


@pytest.fixture(autouse=True)
def _etsy_env(monkeypatch):
    monkeypatch.setattr(config, "ETSY_KEYSTRING", "keystr")
    monkeypatch.setattr(config, "ETSY_SHARED_SECRET", "")
    monkeypatch.setattr(config, "ETSY_REDIRECT_URI", "http://localhost:3742/callback")

    def no_network(*a, **kw):
        raise AssertionError("test tried to make a real HTTP request")

    monkeypatch.setattr(requests.Session, "request", no_network)
    monkeypatch.setattr(etsy_auth.requests, "post", no_network)


@pytest.fixture
def endpoint(monkeypatch):
    def install(*responses):
        fake = FakeTokenEndpoint(responses)
        monkeypatch.setattr(etsy_auth.requests, "post", fake)
        return fake

    return install


def _mode(path):
    return stat.S_IMODE(os.stat(path).st_mode)


def _start():
    url = etsy_auth.start_authorization()
    return url, {k: v[0] for k, v in parse_qs(urlparse(url).query).items()}


class TestStart:
    def test_url_requests_only_read_scopes_with_pkce(self):
        url, q = _start()
        assert url.startswith("https://www.etsy.com/oauth/connect?")
        assert q["response_type"] == "code"
        assert q["client_id"] == "keystr"
        assert q["redirect_uri"] == "http://localhost:3742/callback"
        assert q["code_challenge_method"] == "S256"
        scopes = q["scope"].split()
        assert scopes == ["shops_r", "listings_r"]
        assert all(s.endswith("_r") for s in scopes)

        pending = json.loads(open(config.ETSY_PENDING_PATH).read())
        assert pending["state"] == q["state"]
        assert 43 <= len(pending["code_verifier"]) <= 128
        digest = hashlib.sha256(pending["code_verifier"].encode()).digest()
        assert q["code_challenge"] == base64.urlsafe_b64encode(digest).rstrip(b"=").decode()
        assert pending["code_verifier"] not in url

    def test_pending_file_is_private(self):
        _start()
        assert _mode(config.ETSY_PENDING_PATH) == 0o600

    def test_each_start_uses_new_state_and_verifier(self):
        _, a = _start()
        _, b = _start()
        assert a["state"] != b["state"]
        assert a["code_challenge"] != b["code_challenge"]

    def test_missing_keystring_is_a_clear_error(self, monkeypatch):
        monkeypatch.setattr(config, "ETSY_KEYSTRING", "")
        with pytest.raises(etsy_auth.EtsyAuthError, match="ETSY_KEYSTRING"):
            etsy_auth.start_authorization()


class TestFinish:
    def test_exchanges_code_and_stores_tokens(self, endpoint):
        _, q = _start()
        verifier = json.loads(open(config.ETSY_PENDING_PATH).read())["code_verifier"]
        fake = endpoint(FakeResponse(200, _tokens()))
        before = time.time()

        status = etsy_auth.finish_authorization(
            f"http://localhost:3742/callback?code=THECODE&state={q['state']}"
        )

        call = fake.calls[0]
        assert call["url"] == "https://openapi.etsy.com/v3/public/oauth/token"
        assert call["data"] == {
            "grant_type": "authorization_code",
            "client_id": "keystr",
            "redirect_uri": "http://localhost:3742/callback",
            "code": "THECODE",
            "code_verifier": verifier,
        }
        assert call["timeout"]
        stored = json.loads(open(config.ETSY_TOKEN_PATH).read())
        assert stored["access_token"] == "111.access1"
        assert stored["refresh_token"] == "111.refresh1"
        assert before + 3590 <= stored["expires_at"] <= time.time() + 3600
        assert status["authorized"] and status["scope"] == "shops_r listings_r"
        assert "111." not in json.dumps(status)
        # state is single use
        assert not os.path.exists(config.ETSY_PENDING_PATH)

    def test_accepts_code_and_state_separately(self, endpoint):
        _, q = _start()
        fake = endpoint(FakeResponse(200, _tokens()))
        etsy_auth.finish_authorization("THECODE", q["state"])
        assert fake.calls[0]["data"]["code"] == "THECODE"

    @pytest.mark.parametrize(
        "redirected",
        [
            "http://localhost:3742/callback?code=THECODE&state=wrong",
            "http://localhost:3742/callback?code=THECODE",
            "code=THECODE&state=",
        ],
    )
    def test_wrong_or_missing_state_exchanges_nothing(self, endpoint, redirected):
        _start()
        fake = endpoint()
        with pytest.raises(etsy_auth.EtsyAuthError, match="[Ss]tate"):
            etsy_auth.finish_authorization(redirected)
        assert fake.calls == []
        assert not os.path.exists(config.ETSY_TOKEN_PATH)
        assert os.path.exists(config.ETSY_PENDING_PATH)

    def test_state_compared_in_constant_time(self, endpoint, monkeypatch):
        _, q = _start()
        endpoint(FakeResponse(200, _tokens()))
        seen = []
        real = etsy_auth.hmac.compare_digest
        monkeypatch.setattr(
            etsy_auth.hmac, "compare_digest",
            lambda a, b: seen.append((a, b)) or real(a, b),
        )
        etsy_auth.finish_authorization(f"?code=C&state={q['state']}")
        assert seen == [(q["state"].encode(), q["state"].encode())]

    def test_finish_without_start(self, endpoint):
        fake = endpoint()
        with pytest.raises(etsy_auth.EtsyAuthError, match="etsy-auth start"):
            etsy_auth.finish_authorization("?code=C&state=S")
        assert fake.calls == []

    def test_denied_consent_is_reported(self, endpoint):
        _, q = _start()
        fake = endpoint()
        with pytest.raises(etsy_auth.EtsyAuthError, match="access_denied"):
            etsy_auth.finish_authorization(
                f"http://localhost:3742/callback?error=access_denied&state={q['state']}"
            )
        assert fake.calls == []

    def test_token_endpoint_error_does_not_store(self, endpoint):
        _, q = _start()
        endpoint(FakeResponse(400, {"error": "invalid_grant", "error_description": "bad code"}))
        with pytest.raises(etsy_auth.EtsyAuthError, match="invalid_grant"):
            etsy_auth.finish_authorization(f"?code=C&state={q['state']}")
        assert not os.path.exists(config.ETSY_TOKEN_PATH)


class TestTokenFile:
    def _authorize(self, endpoint):
        _, q = _start()
        endpoint(FakeResponse(200, _tokens()))
        etsy_auth.finish_authorization(f"?code=C&state={q['state']}")

    def test_created_with_mode_0600_and_no_leftovers(self, endpoint, tmp_path):
        old = os.umask(0)  # a permissive umask must not widen the file
        try:
            self._authorize(endpoint)
        finally:
            os.umask(old)
        assert _mode(config.ETSY_TOKEN_PATH) == 0o600
        assert sorted(p.name for p in tmp_path.iterdir()) == ["etsy_tokens.json"]

    def test_rewrite_keeps_0600(self, endpoint):
        self._authorize(endpoint)
        os.chmod(config.ETSY_TOKEN_PATH, 0o644)
        etsy_auth._store_tokens(_tokens(2))
        assert _mode(config.ETSY_TOKEN_PATH) == 0o600

    def test_failed_write_keeps_previous_file(self, endpoint, monkeypatch, tmp_path):
        self._authorize(endpoint)
        monkeypatch.setattr(
            etsy_auth.os, "replace",
            lambda *a: (_ for _ in ()).throw(OSError("disk full")),
        )
        with pytest.raises(OSError):
            etsy_auth._store_tokens(_tokens(2))
        assert json.loads(open(config.ETSY_TOKEN_PATH).read())["access_token"] == "111.access1"
        assert sorted(p.name for p in tmp_path.iterdir()) == ["etsy_tokens.json"]

    def test_tokens_never_printed_by_cli(self, endpoint, capsys, monkeypatch):
        import argparse

        cli.cmd_etsy_auth(argparse.Namespace(etsy_auth_command="start"))
        url = [l for l in capsys.readouterr().out.split() if l.startswith("https://www.etsy.com")][0]
        state = parse_qs(urlparse(url).query)["state"][0]
        endpoint(FakeResponse(200, _tokens()))
        cli.cmd_etsy_auth(argparse.Namespace(
            etsy_auth_command="finish", redirect=[f"?code=C&state={state}"]))
        cli.cmd_etsy_auth(argparse.Namespace(etsy_auth_command="status"))
        out = "".join(capsys.readouterr())
        assert "authorized" in out
        assert "111.access1" not in out and "111.refresh1" not in out

    def test_cli_finish_with_wrong_state_exits_non_zero(self, endpoint, capsys):
        import argparse

        _start()
        endpoint()
        with pytest.raises(SystemExit) as exc:
            cli.cmd_etsy_auth(argparse.Namespace(
                etsy_auth_command="finish", redirect=["?code=C&state=nope"]))
        assert exc.value.code == 1
        assert "State mismatch" in capsys.readouterr().err

    def test_not_authorized(self):
        assert etsy_auth.token_status()["authorized"] is False
        with pytest.raises(etsy_auth.EtsyAuthError, match="etsy-auth start"):
            etsy_auth.get_access_token()


class TestRefresh:
    def _store(self, expires_in):
        etsy_auth._write_private_json(config.ETSY_TOKEN_PATH, {
            "access_token": "111.access1",
            "refresh_token": "111.refresh1",
            "expires_at": time.time() + expires_in,
            "scope": "shops_r listings_r",
            "refresh_token_obtained_at": int(time.time()),
        })

    def test_valid_token_is_used_without_any_request(self, endpoint):
        self._store(3600)
        fake = endpoint()
        assert etsy_auth.get_access_token() == "111.access1"
        assert fake.calls == []

    @pytest.mark.parametrize("expires_in", [-10, 30])
    def test_expired_or_expiring_token_is_refreshed_and_rotated(self, endpoint, expires_in):
        self._store(expires_in)
        fake = endpoint(FakeResponse(200, _tokens(2)), FakeResponse(200, _tokens(3)))

        assert etsy_auth.get_access_token() == "111.access2"

        assert fake.calls[0]["url"] == etsy_auth.TOKEN_URL
        assert fake.calls[0]["data"] == {
            "grant_type": "refresh_token",
            "client_id": "keystr",
            "refresh_token": "111.refresh1",
        }
        stored = json.loads(open(config.ETSY_TOKEN_PATH).read())
        assert stored["access_token"] == "111.access2"
        assert stored["refresh_token"] == "111.refresh2"  # rotated and persisted
        assert stored["expires_at"] > time.time() + 3000
        assert _mode(config.ETSY_TOKEN_PATH) == 0o600
        # now fresh: no further request
        assert etsy_auth.get_access_token() == "111.access2"
        assert len(fake.calls) == 1
        # the next refresh uses the rotated token
        etsy_auth.refresh_access_token()
        assert fake.calls[1]["data"]["refresh_token"] == "111.refresh2"

    def test_refresh_response_without_new_refresh_token_keeps_old(self, endpoint):
        self._store(-1)
        body = _tokens(2)
        del body["refresh_token"]
        endpoint(FakeResponse(200, body))
        etsy_auth.get_access_token()
        stored = json.loads(open(config.ETSY_TOKEN_PATH).read())
        assert stored["refresh_token"] == "111.refresh1"

    def test_refused_refresh_says_to_authorize_again(self, endpoint):
        self._store(-1)
        endpoint(FakeResponse(400, {"error": "invalid_grant"}))
        with pytest.raises(etsy_auth.EtsyAuthError, match="etsy-auth start"):
            etsy_auth.get_access_token()
        # the old record is left alone
        assert json.loads(open(config.ETSY_TOKEN_PATH).read())["refresh_token"] == "111.refresh1"


class TestApiKeyHeader:
    def test_with_shared_secret(self, monkeypatch):
        monkeypatch.setattr(config, "ETSY_SHARED_SECRET", "s3cret")
        assert etsy_auth.api_key_header() == {"x-api-key": "keystr:s3cret"}

    def test_without_shared_secret_sends_placeholder(self):
        assert etsy_auth.api_key_header() == {"x-api-key": "keystr:proxy-injected"}

    def test_sent_on_code_exchange_and_refresh(self, endpoint):
        _, q = _start()
        fake = endpoint(FakeResponse(200, _tokens()), FakeResponse(200, _tokens(2)))
        etsy_auth.finish_authorization(f"?code=C&state={q['state']}")
        etsy_auth.refresh_access_token()
        assert [c["headers"]["x-api-key"] for c in fake.calls] == [
            "keystr:proxy-injected"] * 2


# ── Local listener ───────────────────────────────────────────────────


def _get(port, path):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        conn.request("GET", path)
        return conn.getresponse().status
    finally:
        conn.close()


class TestListener:
    def _run(self, listener, timeout=10):
        box = {}

        def target():
            try:
                box["code"] = listener.wait(timeout)
            except Exception as exc:  # noqa: BLE001 - handed to the test
                box["error"] = exc

        thread = threading.Thread(target=target, daemon=True)
        thread.start()
        return thread, box

    def _listener(self, state="goodstate"):
        return etsy_auth.CallbackListener(
            "http://localhost:3742/callback", state, port=0
        )

    def test_binds_loopback_only(self):
        listener = self._listener()
        try:
            assert listener.server.server_address[0] == "127.0.0.1"
        finally:
            listener.server.server_close()

    def test_other_paths_and_wrong_state_are_ignored_then_valid_accepted(self):
        listener = self._listener()
        thread, box = self._run(listener)
        port = listener.port

        assert _get(port, "/favicon.ico") == 404
        assert _get(port, "/other?code=EVIL&state=goodstate") == 404
        assert _get(port, "/callback/extra?code=EVIL&state=goodstate") == 404
        assert _get(port, "/callback?code=EVIL&state=wrong") == 400
        assert _get(port, "/callback?code=EVIL") == 400
        assert _get(port, "/callback?error=access_denied&state=wrong") == 400
        assert thread.is_alive() and box == {}  # still waiting, not aborted

        assert _get(port, "/callback?code=GOOD&state=goodstate") == 200
        thread.join(5)
        assert box == {"code": "GOOD"}

    def test_state_uses_constant_time_compare(self, monkeypatch):
        seen = []
        real = etsy_auth.hmac.compare_digest
        monkeypatch.setattr(
            etsy_auth.hmac, "compare_digest",
            lambda a, b: seen.append(a) or real(a, b),
        )
        listener = self._listener()
        thread, box = self._run(listener)
        _get(listener.port, "/callback?code=X&state=wrong")
        _get(listener.port, "/callback?code=GOOD&state=goodstate")
        thread.join(5)
        assert seen == [b"wrong", b"goodstate"]

    def test_denied_consent_with_valid_state_ends_with_error(self):
        listener = self._listener()
        thread, box = self._run(listener)
        assert _get(listener.port, "/callback?error=access_denied&state=goodstate") == 200
        thread.join(5)
        assert "access_denied" in str(box["error"])

    def test_times_out(self):
        listener = self._listener()
        started = time.monotonic()
        with pytest.raises(etsy_auth.EtsyAuthError, match="within"):
            listener.wait(timeout=0.3)
        assert time.monotonic() - started < 5

    def test_times_out_despite_junk_requests(self):
        listener = self._listener()
        thread, box = self._run(listener, timeout=0.6)
        for _ in range(3):
            _get(listener.port, "/nope")
        thread.join(5)
        assert isinstance(box.get("error"), etsy_auth.EtsyAuthError)

    @pytest.mark.parametrize(
        "uri", ["https://example.com/callback", "http://0.0.0.0:3742/callback",
                "http://example.com:3742/callback"],
    )
    def test_refuses_non_loopback_redirect_uri(self, uri):
        with pytest.raises(etsy_auth.EtsyAuthError, match="localhost"):
            etsy_auth.CallbackListener(uri, "s")

    def test_full_listen_flow_stores_tokens(self, endpoint, monkeypatch):
        fake = endpoint(FakeResponse(200, _tokens()))
        made = {}
        real = etsy_auth.CallbackListener

        def factory(redirect_uri, state):
            made["listener"] = real(redirect_uri, state, port=0)
            return made["listener"]

        monkeypatch.setattr(etsy_auth, "CallbackListener", factory)
        urls = []
        box = {}
        thread = threading.Thread(
            target=lambda: box.update(
                status=etsy_auth.authorize_with_listener(timeout=10, announce=urls.append)
            ),
            daemon=True,
        )
        thread.start()
        deadline = time.time() + 5
        while not urls and time.time() < deadline:
            time.sleep(0.01)
        state = parse_qs(urlparse(urls[0]).query)["state"][0]
        assert _get(made["listener"].port, f"/callback?code=LCODE&state={state}") == 200
        thread.join(5)
        assert box["status"]["authorized"] is True
        assert fake.calls[0]["data"]["code"] == "LCODE"
        assert _mode(config.ETSY_TOKEN_PATH) == 0o600
