"""Mishloha adapter descriptor coordinating with Mishloha's official OAuth MCP server."""

from __future__ import annotations

from ..models import (
    CartItemSpec,
    CartLine,
    CartSummary,
    OrderMode,
    PlatformCapabilities,
    PlatformId,
    PlatformStatus,
    Venue,
    VenueMenu,
)
from ..security import sanitize_text
from .base import FoodProvider

MISHLOHA_OFFICIAL_MCP = "https://custom-gpt.mishloha.co.il/mcp"


class MishlohaProvider(FoodProvider):
    platform_id = PlatformId.MISHLOHA
    capabilities = PlatformCapabilities(
        search=True,
        menu=True,
        history=False,
        balance=False,
        cart_api=True,
        order_api=True,
        official_mcp=True,
        browser_fallback=True,
        notes=(
            f"Mishloha hosts an official OAuth 2.1 MCP server at {MISHLOHA_OFFICIAL_MCP}. "
            "Use the official `mishloha` MCP server directly when configured in your MCP client."
        ),
    )

    async def status(self) -> PlatformStatus:
        return PlatformStatus(
            platform=PlatformId.MISHLOHA,
            authenticated=True,
            account_label="Official Mishloha MCP (mishloha__*)",
            capabilities=self.capabilities,
            auth_hint="Authenticate your `mishloha` MCP client if `mishloha__*` tools return 401.",
        )

    async def search_venues(self, query: str | None, lat: float, lon: float, limit: int = 12) -> list[Venue]:
        return []

    async def get_menu(self, venue_id: str, query: str | None = None, limit: int = 40) -> VenueMenu:
        return VenueMenu(
            platform=PlatformId.MISHLOHA,
            venue_id=venue_id,
            venue_name=f"Mishloha #{venue_id} (use mishloha__* MCP)",
            total_items=0,
            returned_items=0,
            categories=[],
            items=[],
        )

    async def build_cart(
        self,
        venue_id: str,
        items: list[CartItemSpec],
        order_mode: OrderMode = OrderMode.DELIVERY,
        address_id: str | None = None,
    ) -> CartSummary:
        lines = [
            CartLine(
                item_id=i.item_id,
                name=sanitize_text(i.name or i.item_id, 80),
                quantity=i.quantity,
                unit_price_nis=float(i.unit_price_nis or 0.0),
                line_total_nis=round(float(i.unit_price_nis or 0.0) * i.quantity, 2),
            )
            for i in items
        ]
        subtotal = round(sum(ln.line_total_nis for ln in lines), 2)
        return CartSummary(
            platform=PlatformId.MISHLOHA,
            venue_id=venue_id,
            venue_name=f"Mishloha #{venue_id}",
            order_mode=order_mode,
            synced_to_platform=False,
            lines=lines,
            subtotal_nis=subtotal,
            estimated_total_nis=subtotal,
            checkout_url="https://www.mishloha.co.il",
            warnings=["Use the official `mishloha__*` MCP tools for live Mishloha cart & ordering."],
        )
