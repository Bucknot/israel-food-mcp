"""Provider registry with parallel fan-out execution."""

from __future__ import annotations

import asyncio
from typing import Iterable

from ..models import PastOrder, PlatformId, PlatformStatus, Venue
from .base import FoodProvider


class ProviderRegistry:
    def __init__(self) -> None:
        self._providers: dict[PlatformId, FoodProvider] = {}

    def register(self, provider: FoodProvider) -> None:
        self._providers[provider.platform_id] = provider

    def get(self, platform: PlatformId | str) -> FoodProvider:
        pid = platform if isinstance(platform, PlatformId) else PlatformId(platform.lower())
        if pid not in self._providers:
            raise KeyError(f"Unknown food platform: {platform}")
        return self._providers[pid]

    def all(self) -> list[FoodProvider]:
        return list(self._providers.values())

    def resolve(self, platforms: Iterable[str] | None) -> list[FoodProvider]:
        if not platforms:
            return self.all()
        return [self.get(p) for p in platforms]

    async def status_all(self, platforms: Iterable[str] | None = None) -> list[PlatformStatus]:
        targets = self.resolve(platforms)
        results = await asyncio.gather(*(p.status() for p in targets), return_exceptions=True)
        out: list[PlatformStatus] = []
        for provider, res in zip(targets, results):
            if isinstance(res, Exception):
                out.append(
                    PlatformStatus(
                        platform=provider.platform_id,
                        authenticated=False,
                        capabilities=provider.capabilities,
                        error=str(res)[:200],
                    )
                )
            else:
                out.append(res)
        return out

    async def search_all(
        self,
        query: str | None,
        lat: float,
        lon: float,
        platforms: Iterable[str] | None = None,
        per_platform_limit: int = 10,
    ) -> tuple[list[Venue], dict[str, str]]:
        targets = self.resolve(platforms)
        results = await asyncio.gather(
            *(p.search_venues(query, lat, lon, limit=per_platform_limit) for p in targets),
            return_exceptions=True,
        )
        venues: list[Venue] = []
        notes: dict[str, str] = {}
        for provider, res in zip(targets, results):
            if isinstance(res, Exception):
                notes[provider.platform_id.value] = str(res)[:200]
            else:
                venues.extend(res)
                if not res and provider.capabilities.official_mcp:
                    notes[provider.platform_id.value] = "Use native mishloha__* MCP tools for live Mishloha search."
        return venues, notes

    async def history_all(
        self,
        platforms: Iterable[str] | None = None,
        limit: int = 8,
    ) -> tuple[list[PastOrder], dict[str, str]]:
        targets = self.resolve(platforms)
        results = await asyncio.gather(*(p.get_history(limit=limit) for p in targets), return_exceptions=True)
        orders: list[PastOrder] = []
        notes: dict[str, str] = {}
        for provider, res in zip(targets, results):
            if isinstance(res, Exception):
                notes[provider.platform_id.value] = str(res)[:200]
            else:
                orders.extend(res)
        orders.sort(key=lambda o: o.date_iso, reverse=True)
        return orders, notes
