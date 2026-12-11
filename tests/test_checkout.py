"""Tests for deterministic two-phase commit checkout safety invariants."""

from __future__ import annotations

import time
from pathlib import Path

import pytest

from food_mcp.checkout import CheckoutGateError, CheckoutManager
from food_mcp.models import CartLine, OrderMode, PlatformId


def _sample_quote(mgr: CheckoutManager, total: float = 112.50):
    return mgr.create_quote(
        platform=PlatformId.WOLT,
        venue_id="amore-mio",
        venue_name="Amore Mio",
        order_mode=OrderMode.DELIVERY,
        address_summary="Tel Aviv",
        payment_summary="Saved Visa",
        lines=[CartLine(item_id="1", name="Margherita", quantity=2, unit_price_nis=50.0, line_total_nis=100.0)],
        subtotal_nis=100.0,
        delivery_fee_nis=12.50,
        service_fee_nis=0.0,
        discount_nis=0.0,
        exact_total_nis=total,
        can_submit_via_api=True,
        cart_payload={"venue_id": "amore-mio", "items": [{"item_id": "1", "quantity": 2}]},
    )


def test_valid_two_phase_commit_and_replay_blocked(tmp_path: Path):
    mgr = CheckoutManager(tmp_path / "state.db", ttl_seconds=300)
    q = _sample_quote(mgr, total=112.50)

    locked = mgr.validate_and_lock(
        confirm_token=q.confirm_token,
        confirmed_total_nis=112.50,
        user_confirmation_quote="כן תזמין",
    )
    assert locked.venue_id == "amore-mio"
    assert locked.exact_total_nis == 112.50

    with pytest.raises(CheckoutGateError, match="already used"):
        mgr.validate_and_lock(
            confirm_token=q.confirm_token,
            confirmed_total_nis=112.50,
            user_confirmation_quote="כן תזמין",
        )


def test_rejects_total_mismatch(tmp_path: Path):
    mgr = CheckoutManager(tmp_path / "state.db", ttl_seconds=300)
    q = _sample_quote(mgr, total=112.50)

    with pytest.raises(CheckoutGateError, match="Total mismatch"):
        mgr.validate_and_lock(
            confirm_token=q.confirm_token,
            confirmed_total_nis=100.00,
            user_confirmation_quote="yes",
        )


def test_rejects_expired_token(tmp_path: Path):
    mgr = CheckoutManager(tmp_path / "state.db", ttl_seconds=-1)
    q = _sample_quote(mgr, total=80.00)
    time.sleep(0.05)

    with pytest.raises(CheckoutGateError, match="expired"):
        mgr.validate_and_lock(
            confirm_token=q.confirm_token,
            confirmed_total_nis=80.00,
            user_confirmation_quote="yes",
        )


def test_rejects_missing_or_fake_token(tmp_path: Path):
    mgr = CheckoutManager(tmp_path / "state.db")
    with pytest.raises(CheckoutGateError):
        mgr.validate_and_lock(confirm_token="fake", confirmed_total_nis=50.0, user_confirmation_quote="yes")
    with pytest.raises(CheckoutGateError):
        mgr.validate_and_lock(confirm_token="chk_nonexistent", confirmed_total_nis=50.0, user_confirmation_quote="yes")
