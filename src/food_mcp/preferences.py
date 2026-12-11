"""Deterministic SQLite household preference & venue recommendation engine."""

from __future__ import annotations

import json
import sqlite3
import time
from pathlib import Path
from typing import Any

from .models import Venue

_MEAT_HEAVY_KEYWORDS = {
    "steakhouse", "steaks", "butcher", "meat", "bbq", "grill", "shawarma", "kebab",
    "בשרים", "סטייקים", "שווארמה", "קבב", "גריל", "המבורגר", "עוף", "שיפודים",
}
_VEG_FRIENDLY_KEYWORDS = {
    "vegetarian", "vegan", "salad", "salads", "pasta", "pizza", "italian", "sushi",
    "indian", "thai", "asian", "mediterranean", "hummus", "falafel", "bakery", "cafe",
    "dairy", "bowl", "poke", "mexican", "noodles", "breakfast", "sandwiches", "dessert",
    "צמחוני", "טבעוני", "פיצה", "איטלקי", "סושי", "סלט", "סלטים", "פסטה", "אסייתי",
    "חומוס", "פלאפל", "חלבי", "תאילנדי", "הודי", "מאפים", "בית קפה", "ארוחת בוקר",
}


class PreferenceStore:
    """Stores household food profile, venue ratings, dislikes, and order history."""

    def __init__(self, db_path: Path) -> None:
        self._db_path = db_path
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self._db_path)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_db(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS household_profile (
                    key TEXT PRIMARY KEY,
                    value_json TEXT NOT NULL,
                    updated_at INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS venue_preferences (
                    venue_key TEXT PRIMARY KEY,
                    venue_name TEXT NOT NULL,
                    platform TEXT,
                    sentiment TEXT NOT NULL CHECK (sentiment IN ('favorite', 'liked', 'neutral', 'disliked', 'blocked')),
                    tags_json TEXT NOT NULL DEFAULT '[]',
                    notes TEXT NOT NULL DEFAULT '',
                    usual_items_json TEXT NOT NULL DEFAULT '[]',
                    updated_at INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS local_order_history (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    platform TEXT NOT NULL,
                    venue_id TEXT NOT NULL,
                    venue_name TEXT NOT NULL,
                    total_nis REAL NOT NULL,
                    items_json TEXT NOT NULL,
                    ordered_at INTEGER NOT NULL
                );
                """
            )
            defaults = {
                "dietary_rules": [],
                "household_members": [],
                "default_city": "Tel Aviv",
                "preferred_platforms": ["wolt", "10bis", "cibus", "mishloha"],
            }
            now = int(time.time())
            for k, v in defaults.items():
                conn.execute(
                    "INSERT OR IGNORE INTO household_profile(key, value_json, updated_at) VALUES (?, ?, ?)",
                    (k, json.dumps(v, ensure_ascii=False), now),
                )

    def get_profile(self) -> dict[str, Any]:
        with self._connect() as conn:
            rows = conn.execute("SELECT key, value_json FROM household_profile").fetchall()
            prefs = conn.execute(
                "SELECT venue_name, platform, sentiment, tags_json, notes, usual_items_json "
                "FROM venue_preferences ORDER BY updated_at DESC LIMIT 50"
            ).fetchall()
        profile = {r["key"]: json.loads(r["value_json"]) for r in rows}
        profile["venue_preferences"] = [
            {
                "venue_name": p["venue_name"],
                "platform": p["platform"],
                "sentiment": p["sentiment"],
                "tags": json.loads(p["tags_json"]),
                "notes": p["notes"],
                "usual_items": json.loads(p["usual_items_json"]),
            }
            for p in prefs
        ]
        return profile

    def set_profile_key(self, key: str, value: Any) -> None:
        with self._connect() as conn:
            conn.execute(
                "INSERT INTO household_profile(key, value_json, updated_at) VALUES (?, ?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value_json=excluded.value_json, updated_at=excluded.updated_at",
                (key, json.dumps(value, ensure_ascii=False), int(time.time())),
            )

    def set_venue_preference(
        self,
        venue_name: str,
        sentiment: str,
        platform: str | None = None,
        tags: list[str] | None = None,
        notes: str = "",
        usual_items: list[str] | None = None,
    ) -> dict[str, Any]:
        if sentiment not in ("favorite", "liked", "neutral", "disliked", "blocked"):
            raise ValueError(f"Invalid sentiment: {sentiment}")
        key = venue_name.strip().lower()
        now = int(time.time())
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO venue_preferences(venue_key, venue_name, platform, sentiment, tags_json, notes, usual_items_json, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(venue_key) DO UPDATE SET
                    venue_name=excluded.venue_name,
                    platform=COALESCE(excluded.platform, venue_preferences.platform),
                    sentiment=excluded.sentiment,
                    tags_json=excluded.tags_json,
                    notes=excluded.notes,
                    usual_items_json=excluded.usual_items_json,
                    updated_at=excluded.updated_at
                """,
                (
                    key,
                    venue_name.strip(),
                    platform,
                    sentiment,
                    json.dumps(tags or [], ensure_ascii=False),
                    notes.strip(),
                    json.dumps(usual_items or [], ensure_ascii=False),
                    now,
                ),
            )
        return {"venue_name": venue_name.strip(), "sentiment": sentiment, "saved": True}

    def record_order(
        self,
        platform: str,
        venue_id: str,
        venue_name: str,
        total_nis: float,
        items_summary: list[str],
    ) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO local_order_history(platform, venue_id, venue_name, total_nis, items_json, ordered_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    platform,
                    venue_id,
                    venue_name,
                    float(total_nis),
                    json.dumps(items_summary, ensure_ascii=False),
                    int(time.time()),
                ),
            )

    def get_recent_local_orders(self, limit: int = 15) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT platform, venue_id, venue_name, total_nis, items_json, ordered_at "
                "FROM local_order_history ORDER BY ordered_at DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return [
            {
                "platform": r["platform"],
                "venue_id": r["venue_id"],
                "venue_name": r["venue_name"],
                "total_nis": r["total_nis"],
                "items": json.loads(r["items_json"]),
                "ordered_at": r["ordered_at"],
            }
            for r in rows
        ]

    def score_venues(
        self,
        venues: list[Venue],
        vegetarian_required: bool = True,
        max_eta_minutes: int | None = None,
    ) -> list[Venue]:
        """Deterministically score & rank venues using rating, ETA, fee, dietary fit, and household prefs."""
        with self._connect() as conn:
            pref_rows = conn.execute("SELECT venue_key, sentiment, notes FROM venue_preferences").fetchall()
            order_rows = conn.execute(
                "SELECT LOWER(venue_name) AS v, COUNT(*) AS cnt FROM local_order_history GROUP BY LOWER(venue_name)"
            ).fetchall()

        prefs = {r["venue_key"]: (r["sentiment"], r["notes"]) for r in pref_rows}
        order_counts = {r["v"]: int(r["cnt"]) for r in order_rows}

        scored: list[Venue] = []
        for venue in venues:
            score = 0.0
            reasons: list[str] = []
            name_lower = venue.name.lower()
            tokens = set(t.lower() for t in venue.tags) | set(name_lower.replace("|", " ").split())

            matched_pref = prefs.get(name_lower)
            if not matched_pref:
                for pk, pv in prefs.items():
                    if pk in name_lower or name_lower in pk:
                        matched_pref = pv
                        break

            if matched_pref:
                sentiment, _ = matched_pref
                if sentiment == "blocked":
                    continue
                if sentiment == "favorite":
                    score += 35.0
                    reasons.append("מועדף משפחתי")
                elif sentiment == "liked":
                    score += 18.0
                    reasons.append("אהוב בעבר")
                elif sentiment == "disliked":
                    score -= 30.0
                    reasons.append("פחות אהוב")

            past_cnt = order_counts.get(name_lower, 0)
            if past_cnt > 0:
                score += min(15.0, past_cnt * 5.0)
                reasons.append(f"הוזמן {past_cnt}x")

            if venue.rating is not None:
                norm_rating = venue.rating if venue.rating <= 10 else venue.rating / 10.0
                if norm_rating <= 5.0:
                    norm_rating *= 2.0
                score += max(0.0, (norm_rating - 6.0) * 6.0)
                if norm_rating >= 8.8:
                    reasons.append(f"דירוג גבוה ({venue.rating})")

            if not venue.online:
                score -= 40.0
                reasons.append("סגור כרגע")

            if venue.eta_minutes:
                nums = [int(x) for x in venue.eta_minutes.replace("–", "-").split("-") if x.strip().isdigit()]
                if nums:
                    avg_eta = sum(nums) / len(nums)
                    if max_eta_minutes and avg_eta > max_eta_minutes:
                        score -= 20.0
                    elif avg_eta <= 30:
                        score += 8.0
                        reasons.append(f"מהיר ({venue.eta_minutes} דק׳)")

            if venue.delivery_fee_nis is not None:
                if venue.delivery_fee_nis == 0:
                    score += 6.0
                    reasons.append("משלוח חינם")
                elif venue.delivery_fee_nis >= 20:
                    score -= 4.0

            has_veg = bool(tokens & _VEG_FRIENDLY_KEYWORDS)
            has_meat_heavy = bool(tokens & _MEAT_HEAVY_KEYWORDS)
            if has_veg and not has_meat_heavy:
                venue.veg_friendly = True
                if vegetarian_required:
                    score += 12.0
                    reasons.append("ידידותי לצמחונים")
            elif has_meat_heavy and not has_veg:
                venue.veg_friendly = False
                if vegetarian_required:
                    score -= 22.0
                    reasons.append("ממוקד בשר (לבדוק אופציות לאלה)")
            else:
                venue.veg_friendly = None

            venue.household_score = round(score, 1)
            venue.score_reasons = reasons
            scored.append(venue)

        scored.sort(key=lambda v: (v.online, v.household_score, v.rating or 0.0), reverse=True)
        return scored
