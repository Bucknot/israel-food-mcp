"""Tests for GeoJSON delivery polygon checking, deterministic watcher loop, timeout, and cancellation."""

from __future__ import annotations

import time
from pathlib import Path

import pytest

from food_mcp.adapters.base import FoodProvider
from food_mcp.adapters.registry import ProviderRegistry
from food_mcp.adapters.wolt import WoltProvider, point_in_geojson_geometry
from food_mcp.config import FoodConfig
from food_mcp.models import (
    CartItemSpec,
    CartSummary,
    OrderMode,
    PlatformCapabilities,
    PlatformId,
    PlatformStatus,
    Venue,
    VenueAvailability,
    VenueMenu,
)
from food_mcp.security import SessionStore
from food_mcp.watcher import WatchManager


class _FakeProvider(FoodProvider):
    platform_id = PlatformId.WOLT
    capabilities = PlatformCapabilities(search=True, menu=True)

    def __init__(self, responses: list[VenueAvailability]) -> None:
        self._responses = list(responses)
        self.calls = 0

    async def status(self) -> PlatformStatus:
        return PlatformStatus(platform=PlatformId.WOLT, authenticated=True, capabilities=self.capabilities)

    async def search_venues(self, query, lat, lon, limit=12) -> list[Venue]:
        return []

    async def get_menu(self, venue_id, query=None, limit=40) -> VenueMenu:
        return VenueMenu(platform=PlatformId.WOLT, venue_id=venue_id, venue_name=venue_id, total_items=0, returned_items=0)

    async def build_cart(self, venue_id, items: list[CartItemSpec], order_mode=OrderMode.DELIVERY, address_id=None) -> CartSummary:
        return CartSummary(platform=PlatformId.WOLT, venue_id=venue_id, venue_name=venue_id, subtotal_nis=0.0, estimated_total_nis=0.0)

    async def check_availability(self, venue_id: str, lat: float, lon: float) -> VenueAvailability:
        idx = min(self.calls, len(self._responses) - 1)
        self.calls += 1
        return self._responses[idx]


def test_geojson_point_in_polygon_and_hole():
    square_with_hole = {
        "type": "Polygon",
        "coordinates": [
            [[34.80, 32.06], [34.82, 32.06], [34.82, 32.08], [34.80, 32.08], [34.80, 32.06]],
            [[34.808, 32.068], [34.812, 32.068], [34.812, 32.072], [34.808, 32.072], [34.808, 32.068]],
        ],
    }
    assert point_in_geojson_geometry(34.805, 32.065, square_with_hole) is True
    assert point_in_geojson_geometry(34.810, 32.070, square_with_hole) is False  # inside hole
    assert point_in_geojson_geometry(34.850, 32.070, square_with_hole) is False  # outside


@pytest.mark.asyncio
async def test_watch_loop_opens_and_notifies(tmp_path: Path):
    now = int(time.time())
    closed = VenueAvailability(
        platform=PlatformId.WOLT, venue_id="test-place", venue_name="Test Place",
        online=True, delivery_open=True, in_delivery_zone=False, deliverable_now=False,
        reason="outside_current_delivery_zone", checked_at_epoch=now,
    )
    opened = VenueAvailability(
        platform=PlatformId.WOLT, venue_id="test-place", venue_name="Test Place",
        online=True, delivery_open=True, in_delivery_zone=True, deliverable_now=True,
        reason="open_and_delivering", eta_minutes="25-35", delivery_fee_nis=12.0, checked_at_epoch=now,
    )
    fake = _FakeProvider([closed, closed, opened])
    reg = ProviderRegistry()
    reg.register(fake)

    mgr = WatchManager(tmp_path / "watch.db")
    watch = mgr.create_watch(
        platform=PlatformId.WOLT, venue_id="test-place", venue_name="Test Place",
        lat=32.0717, lon=34.8103, interval_seconds=15, timeout_minutes=5,
        initial_reason="outside_current_delivery_zone", spawn_worker=False,
    )

    events: list[tuple[bool, str]] = []

    async def fake_notify(is_open, w, avail):
        events.append((is_open, w.status))

    async def no_sleep(_s: float):
        return None

    final = await mgr.run_watch_loop(watch.watch_id, reg, notifier=fake_notify, sleep_fn=no_sleep, jitter=False)
    assert final is not None
    assert final.status == "opened"
    assert fake.calls == 3
    assert events == [(True, "opened")]


@pytest.mark.asyncio
async def test_watch_loop_times_out_and_notifies(tmp_path: Path):
    now = int(time.time())
    closed = VenueAvailability(
        platform=PlatformId.WOLT, venue_id="closed-place", venue_name="Closed Place",
        online=False, delivery_open=False, in_delivery_zone=True, deliverable_now=False,
        reason="closed", checked_at_epoch=now,
    )
    reg = ProviderRegistry()
    reg.register(_FakeProvider([closed]))

    mgr = WatchManager(tmp_path / "watch.db")
    watch = mgr.create_watch(
        platform=PlatformId.WOLT, venue_id="closed-place", venue_name="Closed Place",
        lat=32.0717, lon=34.8103, interval_seconds=15, timeout_minutes=1,
        initial_reason="closed", spawn_worker=False,
    )
    # Force immediate expiry
    with mgr._connect() as conn:
        conn.execute("UPDATE venue_watches SET expires_at = ? WHERE watch_id = ?", (now - 1, watch.watch_id))

    events: list[tuple[bool, str]] = []

    async def fake_notify(is_open, w, avail):
        events.append((is_open, w.status))

    final = await mgr.run_watch_loop(watch.watch_id, reg, notifier=fake_notify, jitter=False)
    assert final is not None
    assert final.status == "timed_out"
    assert events == [(False, "timed_out")]


@pytest.mark.asyncio
async def test_wolt_live_check_availability(tmp_path: Path):
    cfg = FoodConfig(
        data_dir=tmp_path, sessions_dir=tmp_path / "sessions", db_path=tmp_path / "state.db",
        default_lat=32.0717, default_lon=34.8103, default_city="תל אביב", default_lang="he",
        quote_ttl_seconds=300, price_tolerance_nis=0.05, http_timeout_seconds=15.0,
    )
    wolt = WoltProvider(cfg, SessionStore(cfg.sessions_dir))
    avail = await wolt.check_availability("amore-mio", lat=cfg.default_lat, lon=cfg.default_lon)
    assert avail.platform == PlatformId.WOLT
    assert avail.venue_id == "amore-mio"
    assert avail.in_delivery_zone in (True, False)
    assert avail.reason in (
        "open_and_delivering", "outside_current_delivery_zone", "temporarily_offline", "closed", "delivery_disabled"
    )
