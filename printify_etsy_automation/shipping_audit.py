"""Read-only audit: Printify shipping cost vs. the Etsy shipping profile.

For every Printify product published to Etsy, and for each destination
country asked for, put what Printify charges the seller for shipping next
to what the listing's Etsy shipping profile charges the buyer.

Nothing here writes to either service: only PrintifyClient read methods
(list_all_products, get_shipping_costs) and the GET-only EtsyClient are used.
"""

from decimal import Decimal

DEFAULT_COUNTRIES = ("US", "CA", "GB", "DE", "AU")
DEFAULT_THRESHOLD = Decimal("0.50")
REST_OF_WORLD = "REST_OF_THE_WORLD"
COMPARE_CURRENCY = "USD"  # Printify bills shipping in USD

# Etsy profile destinations can name a region instead of a country:
# "eu" (European Union) or "non_eu" (countries in Europe not in the EU).
EU_COUNTRIES = frozenset(
    "AT BE BG HR CY CZ DK EE FI FR DE GR HU IE IT LV LT LU MT NL PL PT RO SK "
    "SI ES SE".split()
)
# Etsy's spec does not list the members of "non_eu". This is an assumption,
# and every row chosen through it is reported as such.
NON_EU_EUROPE_ASSUMED = frozenset(
    "AD AL BA BY CH FO GB GG GI IM IS JE LI MC MD ME MK NO RS RU SM UA VA XK".split()
)


# ── Etsy side ────────────────────────────────────────────────────────


def _money(value):
    """Etsy Money {amount, divisor, currency_code} -> (Decimal, currency)."""
    if not isinstance(value, dict) or value.get("amount") is None:
        return None, None
    divisor = value.get("divisor") or 1
    return Decimal(value["amount"]) / Decimal(divisor), value.get("currency_code")


def select_etsy_row(destinations, country: str):
    """Pick the profile destination that applies to a country.

    Order: the country's own row, else its region row, else the catch-all
    row (no country and no region). Returns (row, kind) where kind is
    "country", "region:eu", "region:non_eu" or "catch_all"; (None, None)
    when the profile does not ship to that country.
    """
    country = country.upper()
    destinations = [d for d in (destinations or []) if isinstance(d, dict)]

    def region(d):
        value = (d.get("destination_region") or "none").lower()
        return None if value == "none" else value

    for d in destinations:
        if (d.get("destination_country_iso") or "").upper() == country:
            return d, "country"
    for d in destinations:
        if d.get("destination_country_iso"):
            continue
        if region(d) == "eu" and country in EU_COUNTRIES:
            return d, "region:eu"
        if region(d) == "non_eu" and country in NON_EU_EUROPE_ASSUMED:
            return d, "region:non_eu"
    for d in destinations:
        if not d.get("destination_country_iso") and region(d) is None:
            return d, "catch_all"
    return None, None


def profile_currency(profile):
    for d in (profile or {}).get("shipping_profile_destinations") or []:
        for key in ("primary_cost", "secondary_cost"):
            _, currency = _money(d.get(key))
            if currency:
                return currency
    return None


# ── Printify side ────────────────────────────────────────────────────


def _cost(row, key):
    try:
        cost = row["attributes"]["shippingCost"][key]
        return Decimal(cost["amount"]) / 100, cost.get("currency")
    except (KeyError, TypeError, ArithmeticError):
        return None, None


def summarize_printify(rows, country: str, variant_ids=None):
    """Printify's cost range for a country across the provider's variants.

    When ``variant_ids`` is given, only those variants' rows are used (the
    variants the products actually sell); if none of them has a row, all
    rows are used rather than reporting nothing.

    Uses the country's own rows, else the REST_OF_THE_WORLD rows. Returns
    None when the method is not offered for that country.
    """
    country = country.upper()

    def code(row):
        try:
            return str(row["attributes"]["country"]["code"]).upper()
        except (KeyError, TypeError):
            return ""

    rows = [r for r in (rows or []) if isinstance(r, dict)]
    if variant_ids:
        wanted = {str(v) for v in variant_ids}
        own = [
            r for r in rows
            if str((r.get("attributes") or {}).get("variantId")) in wanted
        ]
        rows = own or rows
    picked, kind = [r for r in rows if code(r) == country], "country"
    if not picked:
        picked, kind = [r for r in rows if code(r) == REST_OF_WORLD], "rest_of_world"
    firsts, additionals, currencies = [], [], set()
    for row in picked:
        first, cur1 = _cost(row, "firstItem")
        additional, cur2 = _cost(row, "additionalItems")
        if first is None:
            continue
        firsts.append(first)
        additionals.append(additional if additional is not None else first)
        currencies.update(c for c in (cur1, cur2) if c)
    if not firsts:
        return None
    return {
        "row": kind,
        "currency": currencies.pop() if len(currencies) == 1 else None,
        "first_min": min(firsts),
        "first_max": max(firsts),
        "additional_min": min(additionals),
        "additional_max": max(additionals),
        "varies": min(firsts) != max(firsts)
        or min(additionals) != max(additionals),
    }


# ── The audit ────────────────────────────────────────────────────────


def _is_published(product) -> bool:
    external = product.get("external")
    return isinstance(external, dict) and bool(external.get("id"))


def _resolve_profile(product, etsy_listing_profiles):
    """(profile_id, source, etsy_id, printify_id) for one product."""
    external = product.get("external") or {}
    etsy_id = etsy_listing_profiles.get(str(external.get("id")))
    printify_id = external.get("shipping_template_id")
    printify_id = str(printify_id) if printify_id else None
    if etsy_id:
        return etsy_id, "etsy_listing", etsy_id, printify_id
    if printify_id:
        return printify_id, "printify_external", None, printify_id
    return None, None, None, None


def _compare(etsy_amount, low, high, threshold):
    """Difference range Etsy minus Printify, and whether Etsy undercharges."""
    diff_min, diff_max = etsy_amount - high, etsy_amount - low
    return {"min": diff_min, "max": diff_max}, diff_min < -threshold


def _country_entry(country, profile, standard, economy, threshold):
    entry = {
        "country": country,
        "printify": {"standard": standard, "economy": economy},
        "etsy": None,
        "comparable": False,
        "not_comparable_reason": None,
        "difference": None,
        "flags": [],
    }
    if standard is None:
        entry["flags"].append("printify_no_standard_rate")

    if profile is None:
        entry["not_comparable_reason"] = "no Etsy shipping profile"
        return entry

    row, kind = select_etsy_row(
        profile.get("shipping_profile_destinations"), country
    )
    if row is None:
        entry["flags"].append("etsy_does_not_ship")
        entry["not_comparable_reason"] = "the Etsy profile does not ship there"
        return entry
    first, currency = _money(row.get("primary_cost"))
    additional, currency2 = _money(row.get("secondary_cost"))
    currency = currency or currency2
    entry["etsy"] = {
        "row": kind,
        "first": first,
        "additional": additional,
        "currency": currency,
    }
    if kind == "region:non_eu":
        entry["flags"].append("non_eu_membership_assumed")

    if profile.get("profile_type") == "calculated":
        entry["not_comparable_reason"] = (
            "calculated shipping profile: Etsy computes the buyer's charge"
        )
    elif standard is None:
        entry["not_comparable_reason"] = "Printify has no standard rate there"
    elif first is None:
        entry["not_comparable_reason"] = "the Etsy row has no cost"
    elif currency != COMPARE_CURRENCY or standard["currency"] != COMPARE_CURRENCY:
        entry["flags"].append("currency_mismatch")
        entry["not_comparable_reason"] = (
            f"Etsy profile is in {currency or 'an unknown currency'}, Printify "
            f"in {standard['currency'] or 'an unknown currency'}: amounts are "
            "not subtracted"
        )
    else:
        entry["comparable"] = True
        difference = {}
        difference["first"], under = _compare(
            first, standard["first_min"], standard["first_max"], threshold
        )
        if under:
            entry["flags"].append("etsy_charges_less_first_item")
        if additional is not None:
            difference["additional"], under = _compare(
                additional,
                standard["additional_min"],
                standard["additional_max"],
                threshold,
            )
            if under:
                entry["flags"].append("etsy_charges_less_additional_item")
        if economy and economy["currency"] == COMPARE_CURRENCY:
            difference["economy_first"], _ = _compare(
                first, economy["first_min"], economy["first_max"], threshold
            )
        entry["difference"] = difference
    return entry


def build_audit(printify, etsy, countries=DEFAULT_COUNTRIES,
                threshold=DEFAULT_THRESHOLD) -> dict:
    """Read both services and return the audit report (plain dict).

    Raises whatever the clients raise when something cannot be read.
    """
    threshold = Decimal(str(threshold))
    countries = list(dict.fromkeys(c.strip().upper() for c in countries if c.strip()))

    all_products = printify.list_all_products()
    products = [p for p in all_products if _is_published(p)]

    shop_id = etsy.get_shop_id()
    profiles = {
        str(p.get("shipping_profile_id")): p
        for p in etsy.get_shipping_profiles(shop_id)
    }
    listing_profiles = etsy.get_listing_shipping_profile_ids(
        (p.get("external") or {}).get("id") for p in products
    )

    # Group products that share blueprint, provider and profile.
    groups: dict = {}
    for product in products:
        external = product.get("external") or {}
        profile_id, source, etsy_id, printify_id = _resolve_profile(
            product, listing_profiles
        )
        key = (product.get("blueprint_id"), product.get("print_provider_id"), profile_id)
        group = groups.setdefault(key, {"products": [], "sources": set()})
        if source:
            group["sources"].add(source)
        group["products"].append(
            {
                "id": product.get("id"),
                "title": product.get("title", ""),
                "etsy_listing_id": str(external.get("id")),
                "etsy_url": external.get("handle"),
                "economy_enabled": bool(product.get("is_economy_shipping_enabled")),
                "enabled_variant_ids": [
                    v.get("id") for v in (product.get("variants") or [])
                    if isinstance(v, dict) and v.get("is_enabled")
                ],
                "profile_source": source,
                "etsy_listing_profile_id": etsy_id,
                "printify_profile_id": printify_id,
                "etsy_listing_found": str(external.get("id")) in listing_profiles,
                "profile_disagreement": bool(
                    etsy_id and printify_id and etsy_id != printify_id
                ),
            }
        )

    cost_cache: dict = {}

    def costs(blueprint_id, provider_id, method):
        cache_key = (blueprint_id, provider_id, method)
        if cache_key not in cost_cache:
            cost_cache[cache_key] = printify.get_shipping_costs(
                blueprint_id, provider_id, method
            )
        return cost_cache[cache_key]

    report_groups = []
    for (blueprint_id, provider_id, profile_id), group in groups.items():
        members = group["products"]
        profile = profiles.get(profile_id) if profile_id else None
        economy_count = sum(1 for m in members if m["economy_enabled"])
        sold_variants = {v for m in members for v in m["enabled_variant_ids"]}
        disagreeing = [m["id"] for m in members if m["profile_disagreement"]]
        flags, notes = [], []

        if profile_id is None:
            flags.append("no_profile")
            notes.append(
                "Neither Etsy nor Printify names a shipping profile for "
                "these products."
            )
        elif profile is None:
            flags.append("profile_not_found")
            notes.append(
                f"Shipping profile {profile_id} is not among the Etsy shop's "
                "shipping profiles."
            )
        if "printify_external" in group["sources"]:
            count = sum(1 for m in members if m["profile_source"] == "printify_external")
            notes.append(
                f"Profile taken from Printify's external.shipping_template_id "
                f"for {count} product(s): Etsy returned no profile for the "
                "listing."
            )
        if disagreeing:
            flags.append("profile_disagreement")
            notes.append(
                f"{len(disagreeing)} product(s) use this profile on Etsy but "
                "Printify records a different shipping_template_id; Etsy's "
                "value is used."
            )
        currency = profile_currency(profile)
        if profile is not None:
            if profile.get("is_deleted"):
                flags.append("profile_deleted")
                notes.append("Etsy marks this shipping profile as deleted.")
            if profile.get("profile_type") == "calculated":
                flags.append("calculated_profile")
                notes.append(
                    "Calculated shipping profile: Etsy computes the buyer's "
                    "charge, so fixed costs cannot be compared."
                )
            if currency != COMPARE_CURRENCY:
                flags.append("non_usd_profile")
                notes.append(
                    f"The profile is priced in {currency or 'an unknown currency'}"
                    ", Printify in USD: amounts are shown but not subtracted, "
                    "so the comparison is not meaningful."
                )
        if economy_count:
            flags.append("economy_enabled")
            notes.append(
                f"Economy shipping is enabled on {economy_count} of "
                f"{len(members)} product(s)."
            )

        standard_rows = costs(blueprint_id, provider_id, "standard")
        economy_rows = (
            costs(blueprint_id, provider_id, "economy") if economy_count else []
        )
        entries = [
            _country_entry(
                country,
                profile,
                summarize_printify(standard_rows, country, sold_variants),
                summarize_printify(economy_rows, country, sold_variants),
                threshold,
            )
            for country in countries
        ]
        if any(f.startswith("etsy_charges_less") for e in entries for f in e["flags"]):
            flags.append("etsy_charges_less")
        if any("non_eu_membership_assumed" in e["flags"] for e in entries):
            notes.append(
                "A 'non_eu' region row was used; which countries Etsy counts "
                "in that region is assumed, not documented."
            )

        report_groups.append(
            {
                "blueprint_id": blueprint_id,
                "print_provider_id": provider_id,
                "profile_id": profile_id,
                "profile_title": (profile or {}).get("title"),
                "profile_type": (profile or {}).get("profile_type"),
                "profile_currency": currency,
                "profile_sources": sorted(group["sources"]),
                "upgrades": [
                    {
                        "name": u.get("upgrade_name"),
                        "type": {0: "domestic", 1: "international"}.get(u.get("type")),
                        "price": _money(u.get("price"))[0],
                        "secondary_price": _money(u.get("secondary_price"))[0],
                        "currency": _money(u.get("price"))[1],
                    }
                    for u in (profile or {}).get("shipping_profile_upgrades") or []
                    if isinstance(u, dict)
                ],
                "product_count": len(members),
                "economy_enabled_count": economy_count,
                "products": members,
                "flags": flags,
                "notes": notes,
                "countries": entries,
            }
        )

    all_flags = sorted({f for g in report_groups for f in g["flags"]})
    return {
        "threshold": threshold,
        "countries": countries,
        "etsy_shop_id": shop_id,
        "printify_products": len(all_products),
        "published_products": len(products),
        "groups": report_groups,
        "summary": {
            "groups": len(report_groups),
            "groups_flagged": sum(1 for g in report_groups if g["flags"]),
            "groups_etsy_charges_less": sum(
                1 for g in report_groups if "etsy_charges_less" in g["flags"]
            ),
            "flags": all_flags,
        },
    }


# ── Output ───────────────────────────────────────────────────────────


def to_jsonable(value):
    """Decimals become floats (2 places) so the report can be json.dump-ed."""
    if isinstance(value, Decimal):
        return float(round(value, 2))
    if isinstance(value, dict):
        return {k: to_jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [to_jsonable(v) for v in value]
    return value


def _amount(value) -> str:
    return "n/a" if value is None else f"{value:.2f}"


def _range(low, high, signed=False) -> str:
    fmt = "{:+.2f}" if signed else "{:.2f}"
    if low == high:
        return fmt.format(low)
    return f"{fmt.format(low)}..{fmt.format(high)}"


def _printify_text(summary) -> str:
    if summary is None:
        return "not offered"
    text = (
        f"{_range(summary['first_min'], summary['first_max'])} / "
        f"{_range(summary['additional_min'], summary['additional_max'])}"
    )
    if summary["currency"] != COMPARE_CURRENCY:
        text += f" {summary['currency'] or '?'}"
    if summary["row"] == "rest_of_world":
        text += " [rest of world]"
    if summary["varies"]:
        text += " (varies by variant)"
    return text


_ROW_LABELS = {
    "country": "country row",
    "region:eu": "EU region row",
    "region:non_eu": "non-EU Europe region row (membership assumed)",
    "catch_all": "catch-all row",
}


def format_report(report: dict) -> str:
    lines = [
        "",
        "=" * 70,
        "  Shipping audit: Printify cost vs. Etsy shipping profile",
        "=" * 70,
        f"  {report['published_products']} of {report['printify_products']} "
        f"Printify products are published to Etsy, in {len(report['groups'])} "
        "group(s).",
        f"  Amounts are first item / additional item. Difference = Etsy minus "
        f"Printify standard;",
        f"  flagged when Etsy charges less by more than "
        f"{_amount(report['threshold'])}.",
    ]
    for group in report["groups"]:
        if group["profile_id"] is None:
            profile = "no Etsy shipping profile"
        else:
            title = f" \"{group['profile_title']}\"" if group["profile_title"] else ""
            currency = f" ({group['profile_currency']})" if group["profile_currency"] else ""
            profile = f"Etsy profile {group['profile_id']}{title}{currency}"
        lines += [
            "",
            "-" * 70,
            f"  Blueprint {group['blueprint_id']} / provider "
            f"{group['print_provider_id']} / {profile}",
            f"  {group['product_count']} product(s): "
            + "; ".join(p["title"] or str(p["id"]) for p in group["products"][:3])
            + (
                f"; ... (+{group['product_count'] - 3} more)"
                if group["product_count"] > 3
                else ""
            ),
        ]
        if group["upgrades"]:
            lines.append(
                "  Upgrades: "
                + ", ".join(
                    f"{u['name']} +{_amount(u['price'])}" for u in group["upgrades"]
                )
            )
        for note in group["notes"]:
            lines.append(f"  ! {note}")
        for entry in group["countries"]:
            lines.append(f"  {entry['country']}")
            lines.append(
                "      Printify standard: "
                + _printify_text(entry["printify"]["standard"])
            )
            if group["economy_enabled_count"]:
                lines.append(
                    "      Printify economy:  "
                    + _printify_text(entry["printify"]["economy"])
                )
            etsy = entry["etsy"]
            if etsy is None:
                lines.append(
                    "      Etsy:              "
                    + (entry["not_comparable_reason"] or "n/a")
                )
                continue
            lines.append(
                f"      Etsy:              {_amount(etsy['first'])} / "
                f"{_amount(etsy['additional'])} {etsy['currency'] or ''} "
                f"[{_ROW_LABELS[etsy['row']]}]"
            )
            if not entry["comparable"]:
                lines.append(
                    f"      Difference:        not compared "
                    f"({entry['not_comparable_reason']})"
                )
                continue
            diff = entry["difference"]
            text = _range(diff["first"]["min"], diff["first"]["max"], signed=True)
            if "additional" in diff:
                text += " / " + _range(
                    diff["additional"]["min"], diff["additional"]["max"], signed=True
                )
            if any(f.startswith("etsy_charges_less") for f in entry["flags"]):
                text += "   <-- ETSY CHARGES LESS THAN PRINTIFY"
            lines.append(f"      Difference:        {text}")
            if "economy_first" in diff:
                lines.append(
                    "      vs economy (first): "
                    + _range(
                        diff["economy_first"]["min"],
                        diff["economy_first"]["max"],
                        signed=True,
                    )
                )
    summary = report["summary"]
    lines += [
        "",
        "=" * 70,
        f"  {summary['groups_etsy_charges_less']} of {summary['groups']} group(s) "
        "have a country where Etsy charges less than Printify.",
        "  Flags raised: " + (", ".join(summary["flags"]) or "none"),
        "",
    ]
    return "\n".join(lines)
