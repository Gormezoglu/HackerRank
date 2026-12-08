"""EtsyClient: read-only, always sends x-api-key, clear 401/403 errors."""

import pytest

from printify_etsy_automation import config, etsy_client
from printify_etsy_automation.etsy_auth import EtsyAuthError
from printify_etsy_automation.etsy_client import EtsyApiError, EtsyClient


class Resp:
    def __init__(self, status=200, body=None):
        self.status_code = status
        self._body = body if body is not None else {}
        self.ok = 200 <= status < 300

    def json(self):
        return self._body


class FakeSession:
    """Only .get exists: any attempt to write would raise AttributeError."""

    def __init__(self, handler):
        self.handler = handler
        self.calls = []

    def get(self, url, params=None, headers=None, timeout=None,
            allow_redirects=True):
        self.calls.append(
            {"url": url, "params": params, "headers": headers,
             "timeout": timeout, "allow_redirects": allow_redirects}
        )
        return self.handler(url, params or {})


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setattr(config, "ETSY_KEYSTRING", "keystr")
    monkeypatch.setattr(config, "ETSY_SHARED_SECRET", "")


def _client(handler, refresh=None):
    session = FakeSession(handler)
    client = EtsyClient(
        session=session,
        token_provider=lambda: "1.tok",
        refresh_token=refresh or (lambda: "1.tok2"),
    )
    return client, session


BASE = "https://openapi.etsy.com/v3/application"


def test_get_shop_id_and_headers_always_sent():
    client, session = _client(lambda u, p: Resp(200, {"user_id": 1, "shop_id": 77}))
    assert client.get_shop_id() == 77
    call = session.calls[0]
    assert call["url"] == f"{BASE}/users/me"
    assert call["headers"]["x-api-key"] == "keystr:proxy-injected"
    assert call["headers"]["Authorization"] == "Bearer 1.tok"
    assert call["timeout"]


def test_header_uses_shared_secret_when_set(monkeypatch):
    monkeypatch.setattr(config, "ETSY_SHARED_SECRET", "sec")
    client, session = _client(lambda u, p: Resp(200, {"shop_id": 77}))
    client.get_me()
    assert session.calls[0]["headers"]["x-api-key"] == "keystr:sec"


def test_every_request_has_api_key_and_timeout():
    def handler(url, params):
        if url.endswith("/users/me"):
            return Resp(200, {"shop_id": 77})
        if url.endswith("/shipping-profiles"):
            return Resp(200, {"count": 1, "results": [{"shipping_profile_id": 5}]})
        if url.endswith("/destinations"):
            return Resp(200, {"count": 0, "results": []})
        if url.endswith("/upgrades"):
            return Resp(200, {"count": 0, "results": []})
        return Resp(200, {"count": 0, "results": []})

    client, session = _client(handler)
    client.get_shipping_profiles(client.get_shop_id())
    client.get_listing_shipping_profile_ids(["1"])
    assert len(session.calls) == 5
    for call in session.calls:
        assert call["headers"]["x-api-key"] == "keystr:proxy-injected"
        assert call["timeout"]
        assert call["allow_redirects"] is False


def test_shipping_profiles_use_embedded_destinations_and_upgrades():
    profile = {
        "shipping_profile_id": 5,
        "shipping_profile_destinations": [{"destination_country_iso": "US"}],
        "shipping_profile_upgrades": [],
    }
    client, session = _client(lambda u, p: Resp(200, {"count": 1, "results": [profile]}))
    assert client.get_shipping_profiles(77) == [profile]
    assert [c["url"] for c in session.calls] == [f"{BASE}/shops/77/shipping-profiles"]


def test_missing_destinations_are_fetched_with_pagination():
    def handler(url, params):
        if url.endswith("/shipping-profiles"):
            return Resp(200, {"results": [
                {"shipping_profile_id": 5, "shipping_profile_upgrades": []}]})
        assert url == f"{BASE}/shops/77/shipping-profiles/5/destinations"
        rows = [{"shipping_profile_destination_id": i} for i in range(150)]
        return Resp(200, {"count": 150,
                          "results": rows[params["offset"]:params["offset"] + params["limit"]]})

    client, session = _client(handler)
    profiles = client.get_shipping_profiles(77)
    assert len(profiles[0]["shipping_profile_destinations"]) == 150
    assert [c["params"] for c in session.calls[1:]] == [
        {"limit": 100, "offset": 0}, {"limit": 100, "offset": 100}]


def test_listing_profiles_are_batched_by_100_comma_separated():
    def handler(url, params):
        assert url == f"{BASE}/listings/batch/shipping"
        ids = params["listing_ids"].split(",")
        return Resp(200, {"results": [
            {"listing_id": int(i), "shipping_profile_id": 900 if int(i) != 3 else None}
            for i in ids]})

    client, session = _client(handler)
    out = client.get_listing_shipping_profile_ids([str(i) for i in range(1, 151)] + ["x", "1"])
    assert len(session.calls) == 2
    assert len(session.calls[0]["params"]["listing_ids"].split(",")) == 100
    assert out["1"] == "900" and out["3"] is None and len(out) == 150


def test_unknown_listing_in_a_batch_is_isolated():
    def handler(url, params):
        ids = params["listing_ids"].split(",")
        if "13" in ids:
            return Resp(404, {"error": "not found"})
        return Resp(200, {"results": [
            {"listing_id": int(i), "shipping_profile_id": 900} for i in ids]})

    client, _ = _client(handler)
    out = client.get_listing_shipping_profile_ids([str(i) for i in range(1, 21)])
    assert "13" not in out and len(out) == 19


def test_401_refreshes_once_then_succeeds():
    seen = []

    def handler(url, params):
        seen.append(1)
        return Resp(401, {"error": "invalid_token"}) if len(seen) == 1 else Resp(200, {"shop_id": 7})

    client, session = _client(handler)
    assert client.get_shop_id() == 7
    assert [c["headers"]["Authorization"] for c in session.calls] == [
        "Bearer 1.tok", "Bearer 1.tok2"]


def test_persistent_401_says_to_authorize_again():
    client, session = _client(lambda u, p: Resp(401, {"error": "invalid_token"}))
    with pytest.raises(EtsyAuthError, match="etsy-auth start") as exc:
        client.get_me()
    assert len(session.calls) == 2
    assert "1.tok" not in str(exc.value)


def test_403_says_what_to_check():
    client, _ = _client(lambda u, p: Resp(403, {"error": "Invalid API key"}))
    with pytest.raises(EtsyAuthError) as exc:
        client.get_me()
    message = str(exc.value)
    assert "ETSY_SHARED_SECRET" in message and "shops_r" in message
    assert "Invalid API key" in message and "1.tok" not in message


def test_other_errors_carry_status():
    client, _ = _client(lambda u, p: Resp(500, {"error": "boom"}))
    with pytest.raises(EtsyApiError) as exc:
        client.get_me()
    assert exc.value.status_code == 500


def test_client_has_no_write_methods():
    import inspect

    source = inspect.getsource(etsy_client)
    for verb in (".post(", ".put(", ".patch(", ".delete(", ".request("):
        assert verb not in source
    public = [n for n in dir(EtsyClient) if not n.startswith("_")]
    assert all(n.startswith("get_") for n in public), public
