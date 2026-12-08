"""Minimal read-only Etsy Open API v3 client for the shipping audit.

Only GET requests exist here, by design: this module must not be able to
change anything on Etsy. Paths, parameters and field names follow Etsy's
OpenAPI spec (getMe, getShopShippingProfiles,
getShopShippingProfileDestinationsByShippingProfile,
getShopShippingProfileUpgrades, getListingsShippingByListingIds).
"""

import requests

from . import etsy_auth
from .etsy_auth import EtsyAuthError, EtsyError

API_BASE_URL = "https://openapi.etsy.com/v3/application"
REQUEST_TIMEOUT = 30  # seconds
BATCH_LIMIT = 100  # listing IDs per getListingsShippingByListingIds call
PAGE_LIMIT = 100


class EtsyApiError(EtsyError):
    def __init__(self, status_code: int, message: str):
        super().__init__(message)
        self.status_code = status_code


class EtsyClient:
    def __init__(self, session=None, token_provider=None, refresh_token=None):
        self.session = session or requests.Session()
        self._token = token_provider or etsy_auth.get_access_token
        self._refresh = refresh_token or etsy_auth.refresh_access_token

    def _headers(self, token: str) -> dict:
        return {
            **etsy_auth.api_key_header(),
            "Authorization": f"Bearer {token}",
            "Accept": "application/json",
            "User-Agent": "PrintifyEtsyAutomation/1.0",
        }

    @staticmethod
    def _error_text(resp) -> str:
        try:
            body = resp.json()
        except ValueError:
            return ""
        if isinstance(body, dict):
            return str(body.get("error_description") or body.get("error") or "")[:300]
        return ""

    def _get(self, path: str, params: dict | None = None) -> dict:
        url = f"{API_BASE_URL}{path}"
        resp = self.session.get(
            url, params=params, headers=self._headers(self._token()),
            timeout=REQUEST_TIMEOUT, allow_redirects=False,
        )
        if resp.status_code == 401:
            # The token may have been revoked or expired early: refresh once.
            resp = self.session.get(
                url, params=params, headers=self._headers(self._refresh()),
                timeout=REQUEST_TIMEOUT, allow_redirects=False,
            )
        if resp.status_code in (401, 403):
            detail = self._error_text(resp)
            detail = f" Etsy said: {detail}." if detail else ""
            if resp.status_code == 401:
                raise EtsyAuthError(
                    f"Etsy rejected the access token (HTTP 401) for {path}."
                    f"{detail} Authorize again: run 'etsy-auth start', open "
                    "the URL, then 'etsy-auth finish <redirected URL>'."
                )
            raise EtsyAuthError(
                f"Etsy refused the request (HTTP 403) for {path}.{detail} "
                "Check that ETSY_KEYSTRING and ETSY_SHARED_SECRET are those "
                "of your Etsy app (the x-api-key header must be "
                "keystring:shared_secret), that the app is approved, and "
                "that it was authorized by the shop owner with the scopes "
                f"{' '.join(etsy_auth.SCOPES)} (re-run 'etsy-auth start' "
                "and 'etsy-auth finish' to grant them)."
            )
        if not resp.ok:
            detail = self._error_text(resp)
            raise EtsyApiError(
                resp.status_code,
                f"Etsy API error {resp.status_code} for {path}"
                + (f": {detail}" if detail else ""),
            )
        try:
            return resp.json()
        except ValueError:
            raise EtsyApiError(
                resp.status_code, f"Etsy returned a non-JSON response for {path}"
            ) from None

    # ── Shop ──────────────────────────────────────────────────────────

    def get_me(self) -> dict:
        """The authorized user: {"user_id": ..., "shop_id": ...}."""
        return self._get("/users/me")

    def get_shop_id(self) -> int:
        shop_id = self.get_me().get("shop_id")
        if not shop_id:
            raise EtsyError("The authorized Etsy account has no shop.")
        return shop_id

    # ── Shipping profiles ─────────────────────────────────────────────

    def get_shipping_profile_destinations(self, shop_id, profile_id) -> list[dict]:
        results: list[dict] = []
        offset = 0
        while True:
            page = self._get(
                f"/shops/{shop_id}/shipping-profiles/{profile_id}/destinations",
                params={"limit": PAGE_LIMIT, "offset": offset},
            )
            rows = page.get("results") or []
            results.extend(rows)
            offset += len(rows)
            if not rows or offset >= int(page.get("count") or 0):
                return results

    def get_shipping_profile_upgrades(self, shop_id, profile_id) -> list[dict]:
        page = self._get(
            f"/shops/{shop_id}/shipping-profiles/{profile_id}/upgrades"
        )
        return page.get("results") or []

    def get_shipping_profiles(self, shop_id) -> list[dict]:
        """All shipping profiles of the shop, each with its
        shipping_profile_destinations and shipping_profile_upgrades."""
        profiles = self._get(f"/shops/{shop_id}/shipping-profiles").get("results") or []
        for profile in profiles:
            pid = profile.get("shipping_profile_id")
            # The spec embeds both lists; fetch them only if Etsy left one out.
            if profile.get("shipping_profile_destinations") is None:
                profile["shipping_profile_destinations"] = (
                    self.get_shipping_profile_destinations(shop_id, pid)
                )
            if profile.get("shipping_profile_upgrades") is None:
                profile["shipping_profile_upgrades"] = (
                    self.get_shipping_profile_upgrades(shop_id, pid)
                )
        return profiles

    # ── Listings ──────────────────────────────────────────────────────

    def _listing_shipping_batch(self, ids: list[str], out: dict) -> None:
        try:
            page = self._get(
                "/listings/batch/shipping", params={"listing_ids": ",".join(ids)}
            )
        except EtsyApiError as exc:
            # One unknown ID makes Etsy answer 404 for the whole batch:
            # split until the unknown ones are isolated (and left out).
            if exc.status_code != 404:
                raise
            if len(ids) > 1:
                mid = len(ids) // 2
                self._listing_shipping_batch(ids[:mid], out)
                self._listing_shipping_batch(ids[mid:], out)
            return
        for listing in page.get("results") or []:
            if listing.get("listing_id") is None:
                continue
            profile_id = listing.get("shipping_profile_id")
            out[str(listing["listing_id"])] = (
                str(profile_id) if profile_id else None
            )

    def get_listing_shipping_profile_ids(self, listing_ids) -> dict:
        """Map listing ID -> shipping profile ID (both str) as Etsy has it.

        The value is None when Etsy returns no profile for the listing; a
        listing Etsy does not know is absent from the result.
        """
        ids = list(dict.fromkeys(str(i) for i in listing_ids if str(i).isdigit()))
        out: dict = {}
        for start in range(0, len(ids), BATCH_LIMIT):
            self._listing_shipping_batch(ids[start:start + BATCH_LIMIT], out)
        return out
