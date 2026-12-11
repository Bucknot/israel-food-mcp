"""Live integration test for Wolt public search & menu in Tel Aviv."""

from __future__ import annotations

from pathlib import Path

import pytest

from food_mcp.adapters.wolt import WoltProvider
from food_mcp.config import FoodConfig
from food_mcp.security import SessionStore


@pytest.mark.asyncio
async def test_wolt_live_search_and_menu(tmp_path: Path):
    cfg = FoodConfig(
        data_dir=tmp_path,
        sessions_dir=tmp_path / "sessions",
        db_path=tmp_path / "state.db",
        default_lat=32.0717,
        default_lon=34.8103,
        default_city="תל אביב",
        default_lang="he",
        quote_ttl_seconds=300,
        price_tolerance_nis=0.05,
        http_timeout_seconds=15.0,
    )
    wolt = WoltProvider(cfg, SessionStore(cfg.sessions_dir))
    venues = await wolt.search_venues(query="pizza", lat=cfg.default_lat, lon=cfg.default_lon, limit=5)
    assert len(venues) >= 1
    assert venues[0].slug

    menu = await wolt.get_menu(venues[0].slug, limit=10)
    assert menu.total_items > 0
    assert len(menu.items) > 0
    assert all(i.price_nis >= 0 for i in menu.items)
