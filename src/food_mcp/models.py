"""Normalized, token-efficient Pydantic schemas shared across all food platforms."""

from __future__ import annotations

from enum import Enum
from typing import Any

from pydantic import BaseModel, Field


class PlatformId(str, Enum):
    WOLT = "wolt"
    TENBIS = "10bis"
    CIBUS = "cibus"
    MISHLOHA = "mishloha"


class OrderMode(str, Enum):
    DELIVERY = "delivery"
    PICKUP = "pickup"


class PlatformCapabilities(BaseModel):
    search: bool = False
    menu: bool = False
    history: bool = False
    balance: bool = False
    cart_api: bool = False
    order_api: bool = False
    official_mcp: bool = False
    browser_fallback: bool = True
    notes: str = ""


class PlatformStatus(BaseModel):
    platform: PlatformId
    authenticated: bool = False
    account_label: str | None = None
    balance_nis: float | None = None
    currency: str = "ILS"
    capabilities: PlatformCapabilities
    auth_hint: str = ""
    error: str | None = None


class Venue(BaseModel):
    platform: PlatformId
    venue_id: str
    slug: str | None = None
    name: str
    rating: float | None = None
    rating_volume: int | None = None
    eta_minutes: str | None = None
    delivery_fee_nis: float | None = None
    min_order_nis: float | None = None
    online: bool = True
    tags: list[str] = Field(default_factory=list)
    address: str | None = None
    url: str | None = None
    veg_friendly: bool | None = None
    household_score: float = 0.0
    score_reasons: list[str] = Field(default_factory=list)


class MenuOptionChoice(BaseModel):
    choice_id: str
    name: str
    price_delta_nis: float = 0.0


class MenuOptionGroup(BaseModel):
    group_id: str
    name: str
    min_select: int = 0
    max_select: int = 1
    required: bool = False
    choices: list[MenuOptionChoice] = Field(default_factory=list)


class MenuItem(BaseModel):
    item_id: str
    category_id: str | None = None
    category_name: str | None = None
    name: str
    description: str | None = None
    price_nis: float
    available: bool = True
    dietary_tags: list[str] = Field(default_factory=list)
    option_groups: list[MenuOptionGroup] = Field(default_factory=list)


class VenueMenu(BaseModel):
    platform: PlatformId
    venue_id: str
    venue_name: str
    total_items: int
    returned_items: int
    categories: list[str] = Field(default_factory=list)
    items: list[MenuItem] = Field(default_factory=list)


class CartItemSpec(BaseModel):
    item_id: str
    name: str | None = None
    quantity: int = Field(default=1, ge=1, le=50)
    category_id: str | None = None
    unit_price_nis: float | None = None
    selected_options: list[dict[str, Any]] = Field(default_factory=list)
    notes: str | None = None


class CartLine(BaseModel):
    item_id: str
    name: str
    quantity: int
    unit_price_nis: float
    line_total_nis: float
    options_summary: list[str] = Field(default_factory=list)


class CartSummary(BaseModel):
    platform: PlatformId
    venue_id: str
    venue_name: str
    order_mode: OrderMode = OrderMode.DELIVERY
    cart_id: str | None = None
    synced_to_platform: bool = False
    lines: list[CartLine] = Field(default_factory=list)
    subtotal_nis: float
    delivery_fee_nis: float = 0.0
    service_fee_nis: float = 0.0
    discount_nis: float = 0.0
    estimated_total_nis: float
    checkout_url: str | None = None
    missing_required_options: list[str] = Field(default_factory=list)
    browser_handoff_steps: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


class CheckoutQuote(BaseModel):
    confirm_token: str
    expires_at_epoch: int
    platform: PlatformId
    venue_id: str
    venue_name: str
    order_mode: OrderMode
    address_summary: str
    payment_summary: str
    lines: list[CartLine]
    subtotal_nis: float
    delivery_fee_nis: float
    service_fee_nis: float
    discount_nis: float
    exact_total_nis: float
    can_submit_via_api: bool
    checkout_url: str | None = None
    browser_handoff_steps: list[str] = Field(default_factory=list)
    confirmation_instruction: str


class OrderReceipt(BaseModel):
    status: str
    platform: PlatformId
    order_id: str | None = None
    venue_name: str
    total_paid_nis: float
    eta_minutes: str | None = None
    tracking_url: str | None = None
    audit_id: str
    message: str


class PastOrder(BaseModel):
    platform: PlatformId
    order_id: str
    venue_name: str
    venue_id: str | None = None
    date_iso: str
    total_nis: float
    items_summary: list[str] = Field(default_factory=list)


class VenueAvailability(BaseModel):
    platform: PlatformId
    venue_id: str
    venue_name: str
    online: bool
    delivery_open: bool
    in_delivery_zone: bool | None = None
    deliverable_now: bool
    reason: str
    status_text: str | None = None
    next_open: str | None = None
    eta_minutes: str | None = None
    delivery_fee_nis: float | None = None
    url: str | None = None
    checked_at_epoch: int


class VenueWatch(BaseModel):
    watch_id: str
    platform: PlatformId
    venue_id: str
    venue_name: str
    lat: float
    lon: float
    interval_seconds: int
    timeout_minutes: int
    status: str
    checks_count: int = 0
    last_reason: str | None = None
    last_status_text: str | None = None
    created_at_epoch: int
    last_checked_at_epoch: int | None = None
    expires_at_epoch: int
    notify_channel: str = "telegram"
    notify_target: str | None = None
    worker_pid: int | None = None

