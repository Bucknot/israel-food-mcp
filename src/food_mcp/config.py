"""Configuration for food-mcp."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class FoodConfig:
    data_dir: Path
    sessions_dir: Path
    db_path: Path
    default_lat: float
    default_lon: float
    default_city: str
    default_lang: str
    quote_ttl_seconds: int
    price_tolerance_nis: float
    http_timeout_seconds: float

    @classmethod
    def load(cls) -> "FoodConfig":
        base = Path(os.environ.get("FOOD_MCP_DATA_DIR", Path.home() / ".config" / "food-mcp"))
        sessions = base / "sessions"
        base.mkdir(parents=True, exist_ok=True, mode=0o700)
        sessions.mkdir(parents=True, exist_ok=True, mode=0o700)
        os.chmod(base, 0o700)
        os.chmod(sessions, 0o700)
        return cls(
            data_dir=base,
            sessions_dir=sessions,
            db_path=base / "food_state.db",
            default_lat=float(os.environ.get("FOOD_DEFAULT_LAT", "32.0853")),
            default_lon=float(os.environ.get("FOOD_DEFAULT_LON", "34.7818")),
            default_city=os.environ.get("FOOD_DEFAULT_CITY", "Tel Aviv"),
            default_lang=os.environ.get("FOOD_DEFAULT_LANG", "he"),
            quote_ttl_seconds=int(os.environ.get("FOOD_QUOTE_TTL_SECONDS", "300")),
            price_tolerance_nis=float(os.environ.get("FOOD_PRICE_TOLERANCE_NIS", "0.05")),
            http_timeout_seconds=float(os.environ.get("FOOD_HTTP_TIMEOUT_SECONDS", "15.0")),
        )
