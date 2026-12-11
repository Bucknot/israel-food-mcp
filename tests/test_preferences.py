"""Tests for deterministic household preference & dietary scoring."""

from __future__ import annotations

from pathlib import Path

from food_mcp.models import PlatformId, Venue
from food_mcp.preferences import PreferenceStore


def test_vegetarian_and_favorite_ranking(tmp_path: Path):
    store = PreferenceStore(tmp_path / "prefs.db")
    store.set_venue_preference("Amore Mio", sentiment="favorite", platform="wolt", notes="Great pasta")
    store.set_venue_preference("Bad Place", sentiment="blocked", platform="wolt")

    venues = [
        Venue(platform=PlatformId.WOLT, venue_id="steak", name="Steak House", rating=9.2, tags=["steakhouse", "meat"]),
        Venue(platform=PlatformId.WOLT, venue_id="amore", name="Amore Mio", rating=8.8, tags=["italian", "pizza"]),
        Venue(platform=PlatformId.WOLT, venue_id="bad", name="Bad Place", rating=9.5, tags=["pizza"]),
    ]

    ranked = store.score_venues(venues, vegetarian_required=True)
    names = [v.name for v in ranked]
    assert "Bad Place" not in names
    assert names[0] == "Amore Mio"
    assert ranked[0].veg_friendly is True
    assert ranked[1].veg_friendly is False
