"""Dollar amounts must convert to cents exactly, at every call site."""

import argparse
from decimal import Decimal

import pytest

from printify_etsy_automation import app as app_module
from printify_etsy_automation import cli
from printify_etsy_automation.pricing import dollars_to_cents

OK = {"product_type": "tshirt", "status": "created", "product_id": "p1",
      "title": "T", "mockups": []}


class TestDollarsToCents:
    @pytest.mark.parametrize("amount,cents", [
        (19.99, 1999), ("19.99", 1999), (24.99, 2499), (0.29, 29),
        (1.15, 115), (20, 2000), ("20", 2000), (" 4.5 ", 450), (0, 0),
        (Decimal("8.07"), 807), ("0.005", 1), ("19.994", 1999),
        ("19.995", 2000), ("1e2", 10000),
    ])
    def test_exact(self, amount, cents):
        result = dollars_to_cents(amount)
        assert result == cents
        assert type(result) is int

    @pytest.mark.parametrize("amount", [
        -1, "-0.01", float("nan"), float("inf"), float("-inf"), "nan",
        "Infinity", "abc", "", "12,50", "$5", None, True, "1e40",
    ])
    def test_rejects(self, amount):
        with pytest.raises(ValueError):
            dollars_to_cents(amount)


def _publish_args(price):
    return argparse.Namespace(
        image="x.png", product=["tshirt"], title="T", description="",
        tags="", price=price, colors="", sizes="", no_publish=True, seo=False,
        seo_hint="", no_upcharge=False, remove_bg=False, auto_crop=False,
        collection="", ab_titles=0,
    )


class TestCliPublish:
    def _run(self, monkeypatch, price):
        seen = {}

        def fake(**kw):
            seen.update(kw)
            return [OK]

        monkeypatch.setattr(cli, "publish_design", fake)
        cli.cmd_publish(_publish_args(price))
        return seen

    def test_price_is_exact(self, monkeypatch):
        assert self._run(monkeypatch, 19.99)["price_cents"] == 1999

    def test_omitted_price_means_default(self, monkeypatch):
        assert self._run(monkeypatch, None)["price_cents"] == 0

    @pytest.mark.parametrize("price", [-5.0, float("nan"), float("inf")])
    def test_invalid_price_prints_one_line_and_exits(
        self, monkeypatch, capsys, price
    ):
        called = []
        monkeypatch.setattr(
            cli, "publish_design", lambda **kw: called.append(kw) or [OK]
        )
        with pytest.raises(SystemExit) as exc:
            cli.cmd_publish(_publish_args(price))
        assert exc.value.code not in (0, None)
        captured = capsys.readouterr()
        assert captured.out == ""
        assert len(captured.err.strip().splitlines()) == 1
        assert "price" in captured.err.lower()
        assert called == []


class FakeClient:
    def __init__(self):
        self.updates = []
        self.fetched = []

    def get_product(self, pid):
        self.fetched.append(pid)
        return {"variants": [{"id": 1}, {"id": 2}]}

    def update_product(self, pid, **fields):
        self.updates.append((pid, fields))


class TestCliBulkEdit:
    def _args(self, price):
        return argparse.Namespace(
            product_ids="a,b", title=None, description=None, tags=None,
            price=price,
        )

    def test_price_is_exact(self, monkeypatch):
        fake = FakeClient()
        monkeypatch.setattr(cli, "PrintifyClient", lambda: fake)
        cli.cmd_bulk_edit(self._args(19.99))
        assert [pid for pid, _ in fake.updates] == ["a", "b"]
        for _, fields in fake.updates:
            assert fields["variants"] == [
                {"id": 1, "price": 1999}, {"id": 2, "price": 1999},
            ]

    def test_invalid_price_exits_before_touching_any_product(
        self, monkeypatch, capsys
    ):
        fake = FakeClient()
        monkeypatch.setattr(cli, "PrintifyClient", lambda: fake)
        with pytest.raises(SystemExit) as exc:
            cli.cmd_bulk_edit(self._args(-1.0))
        assert exc.value.code not in (0, None)
        captured = capsys.readouterr()
        assert captured.out == ""
        assert len(captured.err.strip().splitlines()) == 1
        assert fake.updates == [] and fake.fetched == []

    def test_zero_price_is_rejected_before_touching_any_product(
        self, monkeypatch
    ):
        fake = FakeClient()
        monkeypatch.setattr(cli, "PrintifyClient", lambda: fake)
        with pytest.raises(SystemExit) as exc:
            cli.cmd_bulk_edit(self._args(0.0))
        assert exc.value.code not in (0, None)
        assert fake.updates == [] and fake.fetched == []


class TestWebPrice:
    def _post(self, monkeypatch, data):
        from fastapi.testclient import TestClient

        seen = {}

        def fake(**kw):
            seen.update(kw)
            return [OK]

        monkeypatch.delenv("PRINTIFY_WEB_PASSWORD", raising=False)
        monkeypatch.setattr(app_module, "publish_design", fake)
        resp = TestClient(app_module.app).post(
            "/publish",
            files={"image": ("d.png", b"x", "image/png")},
            data=data,
        )
        return resp, seen

    def test_price_is_exact(self, monkeypatch):
        resp, seen = self._post(monkeypatch, {"price": "19.99"})
        assert resp.status_code == 200
        assert seen["price_cents"] == 1999

    @pytest.mark.parametrize("data", [{}, {"price": ""}, {"price": "0"}])
    def test_omitted_price_means_default(self, monkeypatch, data):
        resp, seen = self._post(monkeypatch, data)
        assert resp.status_code == 200
        assert seen["price_cents"] == 0

    @pytest.mark.parametrize("price", ["-1", "nan", "inf", "abc", "1e40"])
    def test_invalid_price_is_400_json(self, monkeypatch, price):
        resp, seen = self._post(monkeypatch, {"price": price})
        assert resp.status_code == 400
        assert "price" in resp.json()["error"].lower()
        assert seen == {}
