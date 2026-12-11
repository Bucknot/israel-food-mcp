"""Abstract pluggable provider adapter interface for elastic multi-platform food ordering."""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any

from ..models import (
    CartItemSpec,
    CartSummary,
    OrderMode,
    OrderReceipt,
    PastOrder,
    PlatformCapabilities,
    PlatformId,
    PlatformStatus,
    Venue,
    VenueAvailability,
    VenueMenu,
)


class FoodProvider(ABC):
    """Base contract for any food delivery platform adapter."""

    platform_id: PlatformId
    capabilities: PlatformCapabilities

    @abstractmethod
    async def status(self) -> PlatformStatus:
        """Check auth status, balance (if applicable), and readiness."""

    @abstractmethod
    async def search_venues(
        self,
        query: str | None,
        lat: float,
        lon: float,
        limit: int = 12,
    ) -> list[Venue]:
        """Search or list nearby venues."""

    @abstractmethod
    async def get_menu(
        self,
        venue_id: str,
        query: str | None = None,
        limit: int = 40,
    ) -> VenueMenu:
        """Fetch normalized, compact menu items (optionally filtered by query)."""

    async def get_history(self, limit: int = 10) -> list[PastOrder]:
        return []

    @abstractmethod
    async def build_cart(
        self,
        venue_id: str,
        items: list[CartItemSpec],
        order_mode: OrderMode = OrderMode.DELIVERY,
        address_id: str | None = None,
    ) -> CartSummary:
        """Validate items/options and build or sync a cart on the platform."""

    async def prepare_checkout_details(
        self,
        cart: CartSummary,
        cart_payload: dict[str, Any],
    ) -> dict[str, Any]:
        """Return live checkout details (address_summary, payment_summary, exact_total_nis, can_submit_via_api)."""
        return {
            "address_summary": "Saved default address",
            "payment_summary": "Platform default payment method",
            "exact_total_nis": cart.estimated_total_nis,
            "can_submit_via_api": False,
            "checkout_url": cart.checkout_url,
            "browser_handoff_steps": cart.browser_handoff_steps,
        }

    async def submit_order(
        self,
        *,
        venue_id: str,
        venue_name: str,
        order_mode: OrderMode,
        cart_payload: dict[str, Any],
        expected_total_nis: float,
        audit_id: str,
    ) -> OrderReceipt:
        raise NotImplementedError(f"{self.platform_id.value} requires browser checkout handoff.")

    async def auth_action(self, action: str, params: dict[str, Any]) -> dict[str, Any]:
        return {
            "platform": self.platform_id.value,
            "ok": False,
            "message": f"Unsupported auth action '{action}' for {self.platform_id.value}.",
        }

    async def check_availability(self, venue_id: str, lat: float, lon: float) -> VenueAvailability:
        """Check whether a specific venue is open and currently delivering to (lat, lon)."""
        import time

        return VenueAvailability(
            platform=self.platform_id,
            venue_id=venue_id,
            venue_name=venue_id,
            online=False,
            delivery_open=False,
            in_delivery_zone=None,
            deliverable_now=False,
            reason="unsupported_on_platform",
            checked_at_epoch=int(time.time()),
        )
