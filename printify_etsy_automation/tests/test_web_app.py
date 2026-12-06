"""Web app: home page renders, and the server is not open to the network."""

import base64
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from printify_etsy_automation import app as app_module

OK = {"product_type": "tshirt", "status": "created", "product_id": "p1",
      "title": "T", "mockups": []}


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    monkeypatch.delenv("PRINTIFY_WEB_PASSWORD", raising=False)
    monkeypatch.delenv("PRINTIFY_WEB_HOST", raising=False)


@pytest.fixture
def client():
    return TestClient(app_module.app)


@pytest.fixture
def published(monkeypatch):
    """Replace publish_design with a recorder; returns the list of calls."""
    calls = []
    monkeypatch.setattr(
        app_module, "publish_design", lambda **kw: calls.append(kw) or [OK]
    )
    return calls


def _basic(user, password):
    token = base64.b64encode(f"{user}:{password}".encode()).decode()
    return {"Authorization": f"Basic {token}"}


def _publish(client, data=None, headers=None):
    return client.post(
        "/publish",
        files={"image": ("d.png", b"x", "image/png")},
        data=data or {},
        headers=headers or {},
    )


class TestHomePage:
    def test_home_returns_200(self, client):
        resp = client.get("/")
        assert resp.status_code == 200
        assert "Printify" in resp.text
        assert 'id="publishForm"' in resp.text


class TestAutoPublishDefault:
    def test_omitted_field_creates_a_draft(self, client, published):
        assert _publish(client).status_code == 200
        assert published[0]["auto_publish"] is False

    @pytest.mark.parametrize("sent,expected", [
        # FormData stringifies the checkbox's .checked boolean.
        ("false", False), ("true", True),
    ])
    def test_checkbox_value_is_parsed(self, client, published, sent, expected):
        assert _publish(client, {"auto_publish": sent}).status_code == 200
        assert published[0]["auto_publish"] is expected

    def test_page_sends_checkbox_state_explicitly(self):
        html = (
            Path(app_module.__file__).parent / "templates" / "index.html"
        ).read_text(encoding="utf-8")
        assert (
            "formData.append('auto_publish', "
            "document.getElementById('autoPublish').checked);"
        ) in html


class TestBasicAuth:
    ROUTES = ["/", "/api/health", "/api/products", "/api/orders",
              "/api/shop-products", "/api/analytics", "/docs", "/openapi.json"]

    def test_no_password_configured_means_no_auth(self, client):
        assert client.get("/api/health").status_code == 200

    @pytest.mark.parametrize("path", ROUTES)
    def test_every_get_route_requires_auth(self, client, monkeypatch, path):
        monkeypatch.setenv("PRINTIFY_WEB_PASSWORD", "s3cret")
        resp = client.get(path)
        assert resp.status_code == 401
        assert resp.headers["www-authenticate"].startswith("Basic")

    def test_state_changing_routes_require_auth(
        self, client, monkeypatch, published
    ):
        monkeypatch.setenv("PRINTIFY_WEB_PASSWORD", "s3cret")
        assert _publish(client).status_code == 401
        assert client.put("/api/products/p1", json={"title": "x"}).status_code == 401
        assert published == []

    @pytest.mark.parametrize("headers", [
        _basic("me", "wrong"),
        _basic("me", ""),
        _basic("me", "s3cret-and-more"),
        {"Authorization": "Basic !!!not-base64!!!"},
        {"Authorization": "Basic " + base64.b64encode(b"nocolon").decode()},
        {"Authorization": "Bearer s3cret"},
    ])
    def test_wrong_credentials_rejected(self, client, monkeypatch, headers):
        monkeypatch.setenv("PRINTIFY_WEB_PASSWORD", "s3cret")
        assert client.get("/api/health", headers=headers).status_code == 401

    def test_correct_password_accepted(self, client, monkeypatch, published):
        monkeypatch.setenv("PRINTIFY_WEB_PASSWORD", "s3cret")
        auth = _basic("anyone", "s3cret")
        assert client.get("/api/health", headers=auth).status_code == 200
        assert client.get("/", headers=auth).status_code == 200
        assert _publish(client, headers=auth).status_code == 200
        assert len(published) == 1

    def test_password_may_contain_colon_and_non_ascii(self, client, monkeypatch):
        monkeypatch.setenv("PRINTIFY_WEB_PASSWORD", "pä:ss")
        assert client.get(
            "/api/health", headers=_basic("u", "pä:ss")
        ).status_code == 200

    def test_password_compared_with_compare_digest(self, client, monkeypatch):
        seen = []

        def spy(a, b):
            seen.append((a, b))
            return a == b

        monkeypatch.setattr(app_module.secrets, "compare_digest", spy)
        monkeypatch.setenv("PRINTIFY_WEB_PASSWORD", "s3cret")
        client.get("/api/health", headers=_basic("u", "guess"))
        assert seen == [(b"guess", b"s3cret")]


class TestOriginCheck:
    def test_cross_origin_post_rejected(self, client, published):
        resp = _publish(client, headers={"Origin": "http://evil.example"})
        assert resp.status_code == 403
        assert "error" in resp.json()
        assert published == []

    @pytest.mark.parametrize("origin", [
        "null", "http://testserver:8000", "http://testserver.evil.example",
    ])
    def test_other_mismatches_rejected(self, client, published, origin):
        assert _publish(client, headers={"Origin": origin}).status_code == 403
        assert published == []

    def test_cross_origin_put_rejected(self, client, monkeypatch):
        import printify_etsy_automation.printify_client as pc

        def boom(*a, **kw):
            raise AssertionError("client must not be built")

        monkeypatch.setattr(pc, "PrintifyClient", boom)
        resp = client.put(
            "/api/products/p1", json={"title": "x"},
            headers={"Origin": "http://evil.example"},
        )
        assert resp.status_code == 403

    @pytest.mark.parametrize("method", ["PATCH", "DELETE"])
    def test_cross_origin_other_unsafe_methods_rejected(self, client, method):
        resp = client.request(
            method, "/api/products/p1", headers={"Origin": "http://evil.example"}
        )
        assert resp.status_code == 403

    @pytest.mark.parametrize("origin", ["http://testserver", "https://TESTSERVER"])
    def test_same_origin_post_allowed(self, client, published, origin):
        assert _publish(client, headers={"Origin": origin}).status_code == 200
        assert len(published) == 1

    def test_post_without_origin_allowed(self, client, published):
        assert _publish(client).status_code == 200

    def test_cross_origin_get_not_blocked(self, client):
        resp = client.get("/api/health", headers={"Origin": "http://evil.example"})
        assert resp.status_code == 200

    def test_origin_checked_even_with_valid_credentials(
        self, client, monkeypatch, published
    ):
        monkeypatch.setenv("PRINTIFY_WEB_PASSWORD", "s3cret")
        headers = {"Origin": "http://evil.example", **_basic("u", "s3cret")}
        assert _publish(client, headers=headers).status_code == 403
        assert published == []


class TestStart:
    @pytest.fixture
    def run(self, monkeypatch):
        calls = []
        monkeypatch.setattr(
            app_module.uvicorn, "run",
            lambda app, **kw: calls.append(kw),
        )
        return calls

    def test_binds_loopback_by_default(self, run):
        app_module.start()
        assert run == [{"host": "127.0.0.1", "port": 8000}]

    def test_host_from_environment_needs_password(self, run, monkeypatch, capsys):
        monkeypatch.setenv("PRINTIFY_WEB_HOST", "0.0.0.0")
        with pytest.raises(SystemExit) as exc:
            app_module.start()
        assert exc.value.code not in (0, None)
        assert "PRINTIFY_WEB_PASSWORD" in str(exc.value.code)
        assert run == []

    def test_host_argument_needs_password(self, run):
        with pytest.raises(SystemExit):
            app_module.start(host="192.168.1.10")
        assert run == []

    def test_empty_password_does_not_count(self, run, monkeypatch):
        monkeypatch.setenv("PRINTIFY_WEB_PASSWORD", "")
        with pytest.raises(SystemExit):
            app_module.start(host="0.0.0.0")
        assert run == []

    def test_non_loopback_allowed_with_password(self, run, monkeypatch):
        monkeypatch.setenv("PRINTIFY_WEB_PASSWORD", "s3cret")
        app_module.start(host="0.0.0.0")
        assert run == [{"host": "0.0.0.0", "port": 8000}]

    def test_argument_overrides_environment(self, run, monkeypatch):
        monkeypatch.setenv("PRINTIFY_WEB_HOST", "0.0.0.0")
        app_module.start(host="127.0.0.1")
        assert run[0]["host"] == "127.0.0.1"

    @pytest.mark.parametrize("host", ["localhost", "::1", "127.0.0.2"])
    def test_other_loopback_names_need_no_password(self, run, host):
        app_module.start(host=host)
        assert run[0]["host"] == host
