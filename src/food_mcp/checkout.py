"""Deterministic Two-Phase Commit Checkout Manager with immutable SQLite audit log."""

from __future__ import annotations

import hashlib
import json
import secrets
import sqlite3
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .models import CartLine, CheckoutQuote, OrderMode, PlatformId


class CheckoutGateError(ValueError):
    """Raised when a two-phase checkout invariant is violated."""


@dataclass
class LockedQuote:
    audit_id: str
    confirm_token: str
    platform: PlatformId
    venue_id: str
    venue_name: str
    order_mode: OrderMode
    exact_total_nis: float
    can_submit_via_api: bool
    cart_payload: dict[str, Any]
    checkout_url: str | None


class CheckoutManager:
    def __init__(self, db_path: Path, ttl_seconds: int = 300, price_tolerance_nis: float = 0.05) -> None:
        self._db_path = db_path
        self._ttl_seconds = ttl_seconds
        self._tolerance = price_tolerance_nis
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self._db_path)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_db(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS checkout_quotes (
                    confirm_token TEXT PRIMARY KEY,
                    audit_id TEXT NOT NULL,
                    platform TEXT NOT NULL,
                    venue_id TEXT NOT NULL,
                    venue_name TEXT NOT NULL,
                    order_mode TEXT NOT NULL,
                    cart_hash TEXT NOT NULL,
                    cart_payload_json TEXT NOT NULL,
                    exact_total_nis REAL NOT NULL,
                    can_submit_via_api INTEGER NOT NULL,
                    checkout_url TEXT,
                    status TEXT NOT NULL CHECK (status IN ('pending', 'executing', 'confirmed', 'failed', 'expired')),
                    created_at INTEGER NOT NULL,
                    expires_at INTEGER NOT NULL,
                    confirmed_at INTEGER,
                    user_confirmation_quote TEXT,
                    order_id TEXT
                );
                CREATE TABLE IF NOT EXISTS order_audit_log (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    audit_id TEXT NOT NULL,
                    event TEXT NOT NULL,
                    platform TEXT NOT NULL,
                    venue_name TEXT NOT NULL,
                    total_nis REAL NOT NULL,
                    details_json TEXT NOT NULL,
                    created_at INTEGER NOT NULL
                );
                """
            )

    def _log(
        self,
        conn: sqlite3.Connection,
        audit_id: str,
        event: str,
        platform: str,
        venue_name: str,
        total_nis: float,
        details: dict[str, Any],
    ) -> None:
        conn.execute(
            """
            INSERT INTO order_audit_log(audit_id, event, platform, venue_name, total_nis, details_json, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                audit_id,
                event,
                platform,
                venue_name,
                float(total_nis),
                json.dumps(details, ensure_ascii=False),
                int(time.time()),
            ),
        )

    def create_quote(
        self,
        *,
        platform: PlatformId,
        venue_id: str,
        venue_name: str,
        order_mode: OrderMode,
        address_summary: str,
        payment_summary: str,
        lines: list[CartLine],
        subtotal_nis: float,
        delivery_fee_nis: float,
        service_fee_nis: float,
        discount_nis: float,
        exact_total_nis: float,
        can_submit_via_api: bool,
        cart_payload: dict[str, Any],
        checkout_url: str | None = None,
        browser_handoff_steps: list[str] | None = None,
    ) -> CheckoutQuote:
        now = int(time.time())
        expires_at = now + self._ttl_seconds
        confirm_token = f"chk_{secrets.token_urlsafe(18)}"
        audit_id = f"aud_{secrets.token_hex(6)}"
        canonical = json.dumps(cart_payload, sort_keys=True, ensure_ascii=False)
        cart_hash = hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]

        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO checkout_quotes(
                    confirm_token, audit_id, platform, venue_id, venue_name, order_mode,
                    cart_hash, cart_payload_json, exact_total_nis, can_submit_via_api,
                    checkout_url, status, created_at, expires_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending', ?, ?)
                """,
                (
                    confirm_token,
                    audit_id,
                    platform.value,
                    venue_id,
                    venue_name,
                    order_mode.value,
                    cart_hash,
                    canonical,
                    round(float(exact_total_nis), 2),
                    1 if can_submit_via_api else 0,
                    checkout_url,
                    now,
                    expires_at,
                ),
            )
            self._log(
                conn,
                audit_id,
                "quote_created",
                platform.value,
                venue_name,
                exact_total_nis,
                {"cart_hash": cart_hash, "expires_at": expires_at, "can_submit_via_api": can_submit_via_api},
            )

        return CheckoutQuote(
            confirm_token=confirm_token,
            expires_at_epoch=expires_at,
            platform=platform,
            venue_id=venue_id,
            venue_name=venue_name,
            order_mode=order_mode,
            address_summary=address_summary,
            payment_summary=payment_summary,
            lines=lines,
            subtotal_nis=round(subtotal_nis, 2),
            delivery_fee_nis=round(delivery_fee_nis, 2),
            service_fee_nis=round(service_fee_nis, 2),
            discount_nis=round(discount_nis, 2),
            exact_total_nis=round(exact_total_nis, 2),
            can_submit_via_api=can_submit_via_api,
            checkout_url=checkout_url,
            browser_handoff_steps=browser_handoff_steps or [],
            confirmation_instruction=(
                f"STOP AND CONFIRM WITH USER: Show exact items, address ({address_summary}), "
                f"payment ({payment_summary}), and final total ₪{exact_total_nis:.2f}. "
                f"Only call food_order_confirm after explicit user approval in the current turn."
            ),
        )

    def validate_and_lock(
        self,
        *,
        confirm_token: str,
        confirmed_total_nis: float,
        user_confirmation_quote: str,
    ) -> LockedQuote:
        if not confirm_token or not confirm_token.startswith("chk_"):
            raise CheckoutGateError("Invalid or missing confirm_token. Call food_checkout_prepare first.")
        if not user_confirmation_quote or len(user_confirmation_quote.strip()) < 2:
            raise CheckoutGateError("Explicit user_confirmation_quote from the user's approval message is required.")

        now = int(time.time())
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM checkout_quotes WHERE confirm_token = ?",
                (confirm_token,),
            ).fetchone()
            if row is None:
                raise CheckoutGateError("Unknown confirm_token. Prepare a fresh checkout quote.")

            audit_id = row["audit_id"]
            if row["status"] != "pending":
                self._log(
                    conn,
                    audit_id,
                    "confirm_rejected_status",
                    row["platform"],
                    row["venue_name"],
                    row["exact_total_nis"],
                    {"status": row["status"]},
                )
                raise CheckoutGateError(f"confirm_token already used or closed (status={row['status']}).")

            if now > int(row["expires_at"]):
                conn.execute(
                    "UPDATE checkout_quotes SET status = 'expired' WHERE confirm_token = ?",
                    (confirm_token,),
                )
                self._log(
                    conn,
                    audit_id,
                    "confirm_rejected_expired",
                    row["platform"],
                    row["venue_name"],
                    row["exact_total_nis"],
                    {"expired_at": row["expires_at"], "now": now},
                )
                raise CheckoutGateError("confirm_token expired (>5 min). Re-run food_checkout_prepare for fresh prices.")

            expected = float(row["exact_total_nis"])
            if abs(float(confirmed_total_nis) - expected) > self._tolerance:
                self._log(
                    conn,
                    audit_id,
                    "confirm_rejected_price_mismatch",
                    row["platform"],
                    row["venue_name"],
                    expected,
                    {"confirmed_total_nis": confirmed_total_nis, "expected_total_nis": expected},
                )
                raise CheckoutGateError(
                    f"Total mismatch: user confirmed ₪{confirmed_total_nis:.2f}, "
                    f"but locked quote is ₪{expected:.2f}. Re-confirm exact total."
                )

            cur = conn.execute(
                "UPDATE checkout_quotes SET status = 'executing', user_confirmation_quote = ? "
                "WHERE confirm_token = ? AND status = 'pending'",
                (user_confirmation_quote.strip()[:200], confirm_token),
            )
            if cur.rowcount != 1:
                raise CheckoutGateError("Concurrent order submission blocked.")

            self._log(
                conn,
                audit_id,
                "confirm_locked",
                row["platform"],
                row["venue_name"],
                expected,
                {"user_confirmation_quote": user_confirmation_quote.strip()[:120]},
            )

        return LockedQuote(
            audit_id=audit_id,
            confirm_token=confirm_token,
            platform=PlatformId(row["platform"]),
            venue_id=row["venue_id"],
            venue_name=row["venue_name"],
            order_mode=OrderMode(row["order_mode"]),
            exact_total_nis=expected,
            can_submit_via_api=bool(row["can_submit_via_api"]),
            cart_payload=json.loads(row["cart_payload_json"]),
            checkout_url=row["checkout_url"],
        )

    def mark_result(self, confirm_token: str, audit_id: str, success: bool, order_id: str | None, detail: str) -> None:
        status = "confirmed" if success else "failed"
        now = int(time.time())
        with self._connect() as conn:
            row = conn.execute(
                "SELECT platform, venue_name, exact_total_nis FROM checkout_quotes WHERE confirm_token = ?",
                (confirm_token,),
            ).fetchone()
            conn.execute(
                "UPDATE checkout_quotes SET status = ?, confirmed_at = ?, order_id = ? WHERE confirm_token = ?",
                (status, now, order_id, confirm_token),
            )
            if row:
                self._log(
                    conn,
                    audit_id,
                    f"order_{status}",
                    row["platform"],
                    row["venue_name"],
                    row["exact_total_nis"],
                    {"order_id": order_id, "detail": detail[:300]},
                )

    def recent_audit(self, limit: int = 20) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT audit_id, event, platform, venue_name, total_nis, details_json, created_at "
                "FROM order_audit_log ORDER BY id DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return [
            {
                "audit_id": r["audit_id"],
                "event": r["event"],
                "platform": r["platform"],
                "venue_name": r["venue_name"],
                "total_nis": r["total_nis"],
                "details": json.loads(r["details_json"]),
                "created_at": r["created_at"],
            }
            for r in rows
        ]
