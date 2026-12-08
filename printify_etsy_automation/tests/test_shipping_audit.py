"""shipping-audit: row selection, grouping, currency, threshold, pagination."""

import argparse
import json
from decimal import Decimal

import pytest

from printify_etsy_automation import cli, printify_client, shipping_audit
from printify_etsy_automation.etsy_auth import EtsyAuthError
from printify_etsy_automation.shipping_audit import (
    build_audit,
    select_etsy_row,
    summarize_printify,
)


# ── builders ─────────────────────────────────────────────────────────


def money(amount, currency="USD"):
    return {"amount": amount, "divisor": 100, "currency_code": currency}


def dest(country=None, region="none", first=500, additional=100, currency="USD"):
    return {
        "destination_country_iso": country,
        "destination_region": region,
        "primary_cost": money(first, currency),
        "secondary_cost": money(additional, currency),
    }


def profile(pid, destinations, **extra):
    return {
        "shipping_profile_id": pid,
        "title": f"Profile {pid}",
        "profile_type": "manual",
        "is_deleted": False,
        "shipping_profile_destinations": destinations,
        "shipping_profile_upgrades": [],
        **extra,
    }


def cost_row(country, first, additional, variant=1, currency="USD"):
    return {
        "type": "shipping",
        "attributes": {
            "variantId": variant,
            "country": {"code": country},
            "shippingCost": {
                "firstItem": {"amount": first, "currency": currency},
                "additionalItems": {"amount": additional, "currency": currency},
            },
            "handlingTime": {"from": 10, "to": 30},
        },
    }


def product(pid, blueprint=10, provider=20, listing="1001", template="900",
            economy=False, published=True):
    p = {
        "id": pid,
        "title": f"Product {pid}",
        "blueprint_id": blueprint,
        "print_provider_id": provider,
        "is_economy_shipping_enabled": economy,
    }
    if published:
        p["external"] = {"id": listing, "handle": f"https://etsy.com/listing/{listing}"}
        if template:
            p["external"]["shipping_template_id"] = template
    else:
        p["external"] = []
    return p


class FakePrintify:
    def __init__(self, products, costs=None):
        self.products = products
        self.costs = costs or {}
        self.cost_calls = []

    def list_all_products(self):
        return list(self.products)

    def get_shipping_costs(self, blueprint_id, provider_id, method="standard"):
        self.cost_calls.append((blueprint_id, provider_id, method))
        return self.costs.get((blueprint_id, provider_id, method), [])


class FakeEtsy:
    def __init__(self, profiles, listing_profiles=None):
        self.profiles = profiles
        self.listing_profiles = listing_profiles or {}

    def get_shop_id(self):
        return 77

    def get_shipping_profiles(self, shop_id):
        assert shop_id == 77
        return self.profiles

    def get_listing_shipping_profile_ids(self, listing_ids):
        return {i: self.listing_profiles[i] for i in map(str, listing_ids)
                if i in self.listing_profiles}


STANDARD = {(10, 20, "standard"): [
    cost_row("US", 475, 200), cost_row("CA", 939, 109),
    cost_row("REST_OF_THE_WORLD", 1500, 500),
]}


def _entry(report, country, group=0):
    return next(e for e in report["groups"][group]["countries"] if e["country"] == country)


# ── Etsy row selection ───────────────────────────────────────────────


class TestSelectEtsyRow:
    DESTS = [
        dest("US", first=499),
        dest(None, "eu", first=899),
        dest(None, "non_eu", first=999),
        dest(None, "none", first=1499),
    ]

    @pytest.mark.parametrize(
        "country,kind,first",
        [
            ("US", "country", 499),
            ("us", "country", 499),
            ("DE", "region:eu", 899),
            ("FR", "region:eu", 899),
            ("GB", "region:non_eu", 999),
            ("AU", "catch_all", 1499),
            ("CA", "catch_all", 1499),
        ],
    )
    def test_country_then_region_then_catch_all(self, country, kind, first):
        row, got = select_etsy_row(self.DESTS, country)
        assert got == kind
        assert row["primary_cost"]["amount"] == first

    def test_country_row_wins_over_region(self):
        row, kind = select_etsy_row([dest(None, "eu", 899), dest("DE", first=650)], "DE")
        assert kind == "country" and row["primary_cost"]["amount"] == 650

    def test_eu_country_falls_to_catch_all_without_eu_row(self):
        _, kind = select_etsy_row([dest("US"), dest(None, None, 1499)], "DE")
        assert kind == "catch_all"

    def test_gb_is_not_in_the_eu_region(self):
        assert select_etsy_row([dest(None, "eu")], "GB") == (None, None)

    def test_not_shipped(self):
        assert select_etsy_row([dest("US"), dest("CA")], "AU") == (None, None)
        assert select_etsy_row([], "US") == (None, None)
        assert select_etsy_row(None, "US") == (None, None)


# ── Printify cost rows ───────────────────────────────────────────────


class TestSummarizePrintify:
    def test_single_cost(self):
        s = summarize_printify(STANDARD[(10, 20, "standard")], "CA")
        assert (s["first_min"], s["first_max"]) == (Decimal("9.39"), Decimal("9.39"))
        assert s["additional_min"] == Decimal("1.09")
        assert s["row"] == "country" and s["currency"] == "USD" and not s["varies"]

    def test_range_when_variants_differ(self):
        rows = [cost_row("CA", 939, 109, 1), cost_row("CA", 1239, 209, 2),
                cost_row("CA", 1039, 109, 3), cost_row("US", 1, 1)]
        s = summarize_printify(rows, "CA")
        assert (s["first_min"], s["first_max"]) == (Decimal("9.39"), Decimal("12.39"))
        assert (s["additional_min"], s["additional_max"]) == (Decimal("1.09"), Decimal("2.09"))
        assert s["varies"]

    def test_only_the_sold_variants_are_counted(self):
        rows = [cost_row("CA", 939, 109, 1), cost_row("CA", 1239, 209, 2)]
        s = summarize_printify(rows, "CA", variant_ids=[1])
        assert (s["first_min"], s["first_max"]) == (Decimal("9.39"), Decimal("9.39"))
        assert not s["varies"]
        # Unknown variant ids fall back to every row instead of nothing.
        s = summarize_printify(rows, "CA", variant_ids=[99])
        assert s["first_max"] == Decimal("12.39")

    def test_rest_of_world_fallback(self):
        s = summarize_printify(STANDARD[(10, 20, "standard")], "AU")
        assert s["row"] == "rest_of_world" and s["first_min"] == Decimal("15.00")

    def test_not_offered(self):
        assert summarize_printify([], "US") is None
        assert summarize_printify([cost_row("US", 1, 1)], "CA") is None
        assert summarize_printify([{"attributes": {}}], "CA") is None


# ── Audit ────────────────────────────────────────────────────────────


class TestAudit:
    def test_side_by_side_with_difference(self):
        etsy = FakeEtsy([profile(900, [dest("US", first=499, additional=200),
                                       dest(None, "none", first=1600, additional=500)])],
                        {"1001": "900"})
        report = build_audit(FakePrintify([product("p1")], STANDARD), etsy,
                             ["US", "CA", "AU"])
        g = report["groups"][0]
        assert (g["profile_id"], g["profile_title"], g["profile_currency"]) == (
            "900", "Profile 900", "USD")
        assert g["flags"] == [] and g["profile_sources"] == ["etsy_listing"]

        us = _entry(report, "US")
        assert us["etsy"] == {"row": "country", "first": Decimal("4.99"),
                              "additional": Decimal("2.00"), "currency": "USD"}
        assert us["printify"]["standard"]["first_min"] == Decimal("4.75")
        assert us["printify"]["economy"] is None
        assert us["comparable"]
        assert us["difference"]["first"] == {"min": Decimal("0.24"), "max": Decimal("0.24")}
        assert us["difference"]["additional"]["min"] == Decimal("0.00")

        ca = _entry(report, "CA")
        assert ca["etsy"]["row"] == "catch_all"
        assert ca["difference"]["first"]["min"] == Decimal("6.61")
        au = _entry(report, "AU")
        assert au["printify"]["standard"]["row"] == "rest_of_world"
        assert au["difference"]["first"]["min"] == Decimal("1.00")
        assert report["summary"]["groups_etsy_charges_less"] == 0

    def test_grouping_collapses_identical_products(self):
        products = [product(f"case{i}", listing=str(2000 + i)) for i in range(28)]
        products += [
            product("mug", blueprint=11, listing="3000"),          # other blueprint
            product("other", provider=21, listing="3001"),         # other provider
            product("prof", listing="3002", template="901"),       # other profile
            product("draft", published=False),
        ]
        listing_profiles = {str(2000 + i): "900" for i in range(28)}
        listing_profiles.update({"3000": "900", "3001": "900", "3002": "901"})
        etsy = FakeEtsy([profile(900, [dest("US")]), profile(901, [dest("US")])],
                        listing_profiles)
        printify = FakePrintify(products, STANDARD)

        report = build_audit(printify, etsy, ["US"])

        assert report["printify_products"] == 32 and report["published_products"] == 31
        counts = {(g["blueprint_id"], g["print_provider_id"], g["profile_id"]):
                  g["product_count"] for g in report["groups"]}
        assert counts == {(10, 20, "900"): 28, (11, 20, "900"): 1,
                          (10, 21, "900"): 1, (10, 20, "901"): 1}
        # one Printify cost lookup per blueprint/provider, not per product
        assert sorted(printify.cost_calls) == [
            (10, 20, "standard"), (10, 21, "standard"), (11, 20, "standard")]
        text = shipping_audit.format_report(report)
        assert text.count("Blueprint 10 / provider 20 / Etsy profile 900") == 1
        assert "28 product(s)" in text and "(+25 more)" in text

    @pytest.mark.parametrize(
        "etsy_first,threshold,flagged",
        [
            (475, "0.50", False),   # equal
            (425, "0.50", False),   # exactly the threshold: not "more than"
            (424, "0.50", True),
            (424, "1.00", False),
            (474, "0", True),
            (900, "0.50", False),   # Etsy charges more: fine
        ],
    )
    def test_threshold_flagging(self, etsy_first, threshold, flagged):
        etsy = FakeEtsy([profile(900, [dest("US", first=etsy_first, additional=200)])],
                        {"1001": "900"})
        report = build_audit(FakePrintify([product("p1")], STANDARD), etsy, ["US"],
                             Decimal(threshold))
        us = _entry(report, "US")
        assert ("etsy_charges_less_first_item" in us["flags"]) is flagged
        assert ("etsy_charges_less" in report["groups"][0]["flags"]) is flagged
        assert report["summary"]["groups_etsy_charges_less"] == int(flagged)

    def test_additional_item_undercharge_is_flagged(self):
        etsy = FakeEtsy([profile(900, [dest("US", first=475, additional=0)])],
                        {"1001": "900"})
        report = build_audit(FakePrintify([product("p1")], STANDARD), etsy, ["US"])
        assert _entry(report, "US")["flags"] == ["etsy_charges_less_additional_item"]

    def test_variant_range_flags_on_the_most_expensive_variant(self):
        costs = {(10, 20, "standard"): [cost_row("US", 400, 100, 1),
                                         cost_row("US", 700, 100, 2)]}
        etsy = FakeEtsy([profile(900, [dest("US", first=500, additional=100)])],
                        {"1001": "900"})
        report = build_audit(FakePrintify([product("p1")], costs), etsy, ["US"])
        us = _entry(report, "US")
        assert us["difference"]["first"] == {"min": Decimal("-2.00"), "max": Decimal("1.00")}
        assert "etsy_charges_less_first_item" in us["flags"]
        text = shipping_audit.format_report(report)
        assert "4.00..7.00" in text and "varies by variant" in text
        assert "-2.00..+1.00" in text

    def test_non_usd_profile_is_not_subtracted(self):
        etsy = FakeEtsy([profile(900, [dest("US", first=100, additional=50, currency="EUR")])],
                        {"1001": "900"})
        report = build_audit(FakePrintify([product("p1")], STANDARD), etsy, ["US"])
        g = report["groups"][0]
        us = _entry(report, "US")
        assert g["profile_currency"] == "EUR" and "non_usd_profile" in g["flags"]
        assert "etsy_charges_less" not in g["flags"]
        assert us["comparable"] is False and us["difference"] is None
        assert us["etsy"]["first"] == Decimal("1.00") and us["etsy"]["currency"] == "EUR"
        assert "EUR" in us["not_comparable_reason"]
        text = shipping_audit.format_report(report)
        assert "not compared" in text and "not meaningful" in text
        assert "ETSY CHARGES LESS" not in text

    def test_country_the_profile_does_not_ship_to(self):
        etsy = FakeEtsy([profile(900, [dest("US")])], {"1001": "900"})
        report = build_audit(FakePrintify([product("p1")], STANDARD), etsy, ["US", "CA"])
        ca = _entry(report, "CA")
        assert ca["etsy"] is None and ca["flags"] == ["etsy_does_not_ship"]
        assert ca["printify"]["standard"]["first_min"] == Decimal("9.39")
        assert "does not ship there" in shipping_audit.format_report(report)

    def test_prefers_etsy_profile_and_reports_disagreement(self):
        etsy = FakeEtsy([profile(900, [dest("US")]), profile(901, [dest("US", first=1)])],
                        {"1001": "900"})
        report = build_audit(
            FakePrintify([product("p1", template="901")], STANDARD), etsy, ["US"])
        g = report["groups"][0]
        assert g["profile_id"] == "900" and "profile_disagreement" in g["flags"]
        assert g["products"][0]["printify_profile_id"] == "901"
        assert any("different shipping_template_id" in n for n in g["notes"])

    def test_falls_back_to_printify_template_and_says_so(self):
        # Etsy has no profile for one listing and does not know the other.
        etsy = FakeEtsy([profile(900, [dest("US")])], {"1001": None})
        report = build_audit(
            FakePrintify([product("p1"), product("p2", listing="1002")], STANDARD),
            etsy, ["US"])
        g = report["groups"][0]
        assert g["profile_id"] == "900" and g["product_count"] == 2
        assert g["profile_sources"] == ["printify_external"]
        assert any("external.shipping_template_id" in n for n in g["notes"])
        assert [p["etsy_listing_found"] for p in g["products"]] == [True, False]
        assert _entry(report, "US")["comparable"]

    def test_no_profile_anywhere(self):
        report = build_audit(
            FakePrintify([product("p1", template=None)], STANDARD), FakeEtsy([]), ["US"])
        g = report["groups"][0]
        assert g["profile_id"] is None and g["flags"] == ["no_profile"]
        us = _entry(report, "US")
        assert us["etsy"] is None and not us["comparable"]
        assert us["printify"]["standard"]["first_min"] == Decimal("4.75")
        assert "no Etsy shipping profile" in shipping_audit.format_report(report)

    def test_profile_id_not_among_shop_profiles(self):
        report = build_audit(
            FakePrintify([product("p1", template="555")], STANDARD),
            FakeEtsy([profile(900, [dest("US")])]), ["US"])
        g = report["groups"][0]
        assert g["profile_id"] == "555" and "profile_not_found" in g["flags"]
        assert _entry(report, "US")["etsy"] is None

    def test_economy_shown_only_when_enabled_and_offered(self):
        costs = dict(STANDARD)
        costs[(10, 20, "economy")] = [cost_row("US", 399, 150)]
        etsy = FakeEtsy([profile(900, [dest("US"), dest("CA", first=1000)])],
                        {"1001": "900", "1002": "900"})
        printify = FakePrintify(
            [product("p1", economy=True), product("p2", listing="1002")], costs)
        report = build_audit(printify, etsy, ["US", "CA"])
        g = report["groups"][0]
        assert "economy_enabled" in g["flags"] and g["economy_enabled_count"] == 1
        assert _entry(report, "US")["printify"]["economy"]["first_min"] == Decimal("3.99")
        assert _entry(report, "US")["difference"]["economy_first"]["min"] == Decimal("1.01")
        assert _entry(report, "CA")["printify"]["economy"] is None  # not offered there
        text = shipping_audit.format_report(report)
        assert "Printify economy:  3.99 / 1.50" in text
        assert "Printify economy:  not offered" in text

    def test_economy_not_fetched_when_disabled(self):
        printify = FakePrintify([product("p1")], STANDARD)
        report = build_audit(printify, FakeEtsy([profile(900, [dest("US")])],
                                                {"1001": "900"}), ["US"])
        assert printify.cost_calls == [(10, 20, "standard")]
        assert "economy_enabled" not in report["groups"][0]["flags"]
        assert "economy" not in shipping_audit.format_report(report).lower()

    def test_calculated_profile_is_not_compared(self):
        etsy = FakeEtsy([profile(900, [dest("US", first=0)], profile_type="calculated")],
                        {"1001": "900"})
        report = build_audit(FakePrintify([product("p1")], STANDARD), etsy, ["US"])
        assert "calculated_profile" in report["groups"][0]["flags"]
        assert not _entry(report, "US")["comparable"]
        assert "etsy_charges_less" not in report["groups"][0]["flags"]

    def test_region_row_is_named(self):
        etsy = FakeEtsy([profile(900, [dest(None, "eu", first=2000),
                                       dest(None, "non_eu", first=2000)])],
                        {"1001": "900"})
        report = build_audit(FakePrintify([product("p1")], STANDARD), etsy, ["DE", "GB"])
        assert _entry(report, "DE")["etsy"]["row"] == "region:eu"
        assert "non_eu_membership_assumed" in _entry(report, "GB")["flags"]
        text = shipping_audit.format_report(report)
        assert "EU region row" in text and "membership assumed" in text

    def test_report_is_json_serialisable(self):
        etsy = FakeEtsy([profile(900, [dest("US")])], {"1001": "900"})
        report = build_audit(FakePrintify([product("p1")], STANDARD), etsy, ["US"])
        data = json.loads(json.dumps(shipping_audit.to_jsonable(report)))
        assert data["groups"][0]["countries"][0]["etsy"]["first"] == 5.0
        assert data["threshold"] == 0.5


# ── CLI ──────────────────────────────────────────────────────────────


def _args(**kw):
    return argparse.Namespace(**{"countries": "US,CA,GB,DE,AU", "threshold": 0.5,
                                 "json": False, **kw})


class TestCli:
    def _install(self, monkeypatch, printify, etsy):
        from printify_etsy_automation import etsy_client

        monkeypatch.setattr(cli, "PrintifyClient", lambda: printify)
        monkeypatch.setattr(etsy_client, "EtsyClient", lambda: etsy)

    def test_mismatch_still_exits_zero(self, monkeypatch, capsys):
        etsy = FakeEtsy([profile(900, [dest("US", first=100)])], {"1001": "900"})
        self._install(monkeypatch, FakePrintify([product("p1")], STANDARD), etsy)
        cli.cmd_shipping_audit(_args(countries="us"))  # returns: exit code 0
        out = capsys.readouterr().out
        assert "ETSY CHARGES LESS THAN PRINTIFY" in out
        assert "1 of 1 group(s)" in out

    def test_json_output(self, monkeypatch, capsys):
        etsy = FakeEtsy([profile(900, [dest("US", first=100)])], {"1001": "900"})
        self._install(monkeypatch, FakePrintify([product("p1")], STANDARD), etsy)
        cli.cmd_shipping_audit(_args(json=True))
        data = json.loads(capsys.readouterr().out)
        assert data["countries"] == ["US", "CA", "GB", "DE", "AU"]
        assert data["summary"]["groups_etsy_charges_less"] == 1

    def test_read_failure_exits_non_zero(self, monkeypatch, capsys):
        class Broken(FakeEtsy):
            def get_shop_id(self):
                raise EtsyAuthError("Not authorized with Etsy yet.")

        self._install(monkeypatch, FakePrintify([product("p1")], STANDARD), Broken([]))
        with pytest.raises(SystemExit) as exc:
            cli.cmd_shipping_audit(_args())
        assert exc.value.code == 1
        captured = capsys.readouterr()
        assert "Not authorized" in captured.err and captured.out == ""

    def test_printify_failure_exits_non_zero(self, monkeypatch):
        class Broken(FakePrintify):
            def get_shipping_costs(self, *a, **kw):
                raise RuntimeError("Printify API error 500: boom")

        etsy = FakeEtsy([profile(900, [dest("US")])], {"1001": "900"})
        self._install(monkeypatch, Broken([product("p1")]), etsy)
        with pytest.raises(SystemExit) as exc:
            cli.cmd_shipping_audit(_args())
        assert exc.value.code == 1

    def test_parser_defaults(self, monkeypatch):
        seen = {}
        monkeypatch.setattr(cli, "cmd_shipping_audit", lambda a: seen.update(vars(a)))
        monkeypatch.setattr(cli.sys, "argv", ["prog", "shipping-audit"])
        cli.main()
        assert (seen["countries"], seen["threshold"], seen["json"]) == (
            "US,CA,GB,DE,AU", 0.5, False)

    @pytest.mark.parametrize("sub", [["start"], ["finish", "url"], ["finish", "c", "s"],
                                     ["listen"], ["status"]])
    def test_etsy_auth_subcommands_exist(self, monkeypatch, sub):
        seen = {}
        monkeypatch.setattr(cli, "cmd_etsy_auth", lambda a: seen.update(vars(a)))
        monkeypatch.setattr(cli.sys, "argv", ["prog", "etsy-auth", *sub])
        cli.main()
        assert seen["etsy_auth_command"] == sub[0]


# ── PrintifyClient additions ─────────────────────────────────────────


class FakeHttpResponse:
    def __init__(self, body, status=200):
        self._body, self.status_code, self.ok, self.text = body, status, status < 400, ""

    def json(self):
        return self._body


class RecordingSession:
    def __init__(self, handler):
        self.handler, self.calls, self.headers = handler, [], {}

    def request(self, method, url, **kwargs):
        self.calls.append((method, url, kwargs))
        return self.handler(method, url, kwargs)


def _printify(handler):
    client = printify_client.PrintifyClient(api_token="t", shop_id="5")
    client.session = RecordingSession(handler)
    return client


class TestPrintifyClient:
    def test_list_all_products_follows_last_page(self):
        def handler(method, url, kw):
            page = kw["params"]["page"]
            return FakeHttpResponse({"current_page": page, "last_page": 3,
                                     "data": [{"id": f"p{page}a"}, {"id": f"p{page}b"}]})

        client = _printify(handler)
        products = client.list_all_products()
        assert [p["id"] for p in products] == ["p1a", "p1b", "p2a", "p2b", "p3a", "p3b"]
        assert [c[2]["params"]["page"] for c in client.session.calls] == [1, 2, 3]
        assert all(c[0] == "GET" and c[1].endswith("/v1/shops/5/products.json")
                   and c[2]["timeout"] for c in client.session.calls)

    def test_list_all_products_single_page_and_missing_last_page(self):
        client = _printify(lambda m, u, kw: FakeHttpResponse({"data": [{"id": "a"}]}))
        assert len(client.list_all_products()) == 1
        assert len(client.session.calls) == 1

    def test_list_all_products_stops_on_empty_page(self):
        client = _printify(lambda m, u, kw: FakeHttpResponse({"data": [], "last_page": 9}))
        assert client.list_all_products() == []
        assert len(client.session.calls) == 1

    def test_get_shipping_costs_reads_v2(self):
        rows = [cost_row("CA", 939, 109)]
        client = _printify(lambda m, u, kw: FakeHttpResponse({"data": rows}))
        assert client.get_shipping_costs(10, 20, "economy") == rows
        method, url, kw = client.session.calls[0]
        assert method == "GET"
        assert url == ("https://api.printify.com/v2/catalog/blueprints/10/"
                       "print_providers/20/shipping/economy.json")
        assert kw["timeout"]

    def test_get_shipping_costs_empty_when_not_offered(self):
        client = _printify(lambda m, u, kw: FakeHttpResponse({"data": []}))
        assert client.get_shipping_costs(10, 20) == []

    def test_get_shipping_costs_rejects_unknown_method(self):
        client = _printify(lambda m, u, kw: pytest.fail("no request expected"))
        with pytest.raises(ValueError):
            client.get_shipping_costs(10, 20, "teleport")

    def test_audit_uses_only_read_methods(self):
        """The audit must not be able to modify anything on Printify."""
        import inspect

        source = inspect.getsource(shipping_audit)
        for name in ("create_product", "update_product", "delete_product",
                     "publish_product", "upload_image", "_request"):
            assert name not in source
