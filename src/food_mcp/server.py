"""MCPServer stdio server for food-mcp: deterministic, token-efficient multi-platform food framework."""

from __future__ import annotations

from typing import Any

from mcp.server.mcpserver import MCPServer

from .adapters import (
    CibusProvider,
    MishlohaProvider,
    ProviderRegistry,
    TenbisProvider,
    WoltProvider,
)
from .checkout import CheckoutGateError, CheckoutManager
from .config import FoodConfig
from .models import CartItemSpec, OrderMode, PlatformId
from .preferences import PreferenceStore
from .security import SessionStore
from .watcher import WatchManager

mcp = MCPServer(
    "food-mcp",
    instructions=(
        "Deterministic multi-platform Israeli food discovery, cart, venue-open watcher, and two-phase-commit ordering server "
        "(Wolt, 10bis, Cibus/Pluxee, Mishloha). NEVER call food_order_confirm without explicit user approval "
        "of the exact venue, items, address, and final total in the current chat turn."
    ),
)

_cfg = FoodConfig.load()
_sessions = SessionStore(_cfg.sessions_dir)
_prefs = PreferenceStore(_cfg.db_path)
_watcher = WatchManager(_cfg.db_path)
_checkout = CheckoutManager(
    _cfg.db_path,
    ttl_seconds=_cfg.quote_ttl_seconds,
    price_tolerance_nis=_cfg.price_tolerance_nis,
)
_registry = ProviderRegistry()
_registry.register(WoltProvider(_cfg, _sessions))
_registry.register(CibusProvider(_cfg, _sessions))
_registry.register(TenbisProvider(_cfg, _sessions))
_registry.register(MishlohaProvider())


@mcp.tool()
async def food_status(platforms: list[str] | None = None) -> dict[str, Any]:
    """Check auth readiness, capabilities, and meal-card balances across platforms in parallel."""
    statuses = await _registry.status_all(platforms)
    return {
        "default_location": {"city": _cfg.default_city, "lat": _cfg.default_lat, "lon": _cfg.default_lon},
        "platforms": [s.model_dump(exclude_none=True) for s in statuses],
    }


@mcp.tool()
async def food_search(
    query: str | None = None,
    platforms: list[str] | None = None,
    lat: float | None = None,
    lon: float | None = None,
    vegetarian_required: bool = False,
    max_eta_minutes: int | None = None,
    limit: int = 10,
) -> dict[str, Any]:
    """Search & rank restaurants across platforms using household preferences and dietary fit."""
    use_lat = lat if lat is not None else _cfg.default_lat
    use_lon = lon if lon is not None else _cfg.default_lon
    venues, notes = await _registry.search_all(
        query=query,
        lat=use_lat,
        lon=use_lon,
        platforms=platforms,
        per_platform_limit=max(limit, 10),
    )
    ranked = _prefs.score_venues(
        venues,
        vegetarian_required=vegetarian_required,
        max_eta_minutes=max_eta_minutes,
    )
    return {
        "query": query,
        "vegetarian_required": vegetarian_required,
        "count": min(len(ranked), limit),
        "venues": [v.model_dump(exclude_none=True) for v in ranked[:limit]],
        "platform_notes": notes,
    }


@mcp.tool()
async def food_menu(
    platform: str,
    venue_id: str,
    query: str | None = None,
    limit: int = 35,
) -> dict[str, Any]:
    """Fetch a compact, optionally filtered menu (with prices and required option groups) for a venue."""
    provider = _registry.get(platform)
    menu = await provider.get_menu(venue_id=venue_id, query=query, limit=min(max(limit, 1), 80))
    return menu.model_dump(exclude_none=True)


@mcp.tool()
async def food_history(
    platforms: list[str] | None = None,
    limit: int = 10,
) -> dict[str, Any]:
    """Fetch recent past orders from authenticated platforms plus local household order history."""
    remote_orders, notes = await _registry.history_all(platforms=platforms, limit=limit)
    local_orders = _prefs.get_recent_local_orders(limit=limit)
    return {
        "platform_orders": [o.model_dump(exclude_none=True) for o in remote_orders[:limit]],
        "local_orders": local_orders,
        "platform_notes": notes,
    }


@mcp.tool()
async def food_preferences(
    action: str = "get",
    venue_name: str | None = None,
    sentiment: str | None = None,
    platform: str | None = None,
    tags: list[str] | None = None,
    notes: str = "",
    usual_items: list[str] | None = None,
    profile_key: str | None = None,
    profile_value: Any = None,
) -> dict[str, Any]:
    """Read or update household dietary rules, favorite/disliked venues, and usual items."""
    if action == "get":
        return _prefs.get_profile()
    if action == "set_venue":
        if not venue_name or not sentiment:
            return {"ok": False, "error": "venue_name and sentiment (favorite|liked|neutral|disliked|blocked) required."}
        return _prefs.set_venue_preference(
            venue_name=venue_name,
            sentiment=sentiment,
            platform=platform,
            tags=tags,
            notes=notes,
            usual_items=usual_items,
        )
    if action == "set_profile":
        if not profile_key:
            return {"ok": False, "error": "profile_key is required."}
        _prefs.set_profile_key(profile_key, profile_value)
        return {"ok": True, "profile_key": profile_key}
    return {"ok": False, "error": f"Unknown action: {action}"}


@mcp.tool()
async def food_cart_build(
    platform: str,
    venue_id: str,
    items: list[dict[str, Any]],
    order_mode: str = "delivery",
    address_id: str | None = None,
) -> dict[str, Any]:
    """Validate items/options and build or sync a cart on the target platform (does NOT place an order)."""
    provider = _registry.get(platform)
    specs = [CartItemSpec.model_validate(i) for i in items]
    mode = OrderMode(order_mode.lower())
    cart = await provider.build_cart(venue_id=venue_id, items=specs, order_mode=mode, address_id=address_id)
    return cart.model_dump(exclude_none=True)


@mcp.tool()
async def food_checkout_prepare(
    platform: str,
    venue_id: str,
    items: list[dict[str, Any]],
    order_mode: str = "delivery",
    address_id: str | None = None,
    override_total_nis: float | None = None,
    payment_note: str | None = None,
    address_note: str | None = None,
) -> dict[str, Any]:
    """Phase 1 of Two-Phase Commit: build cart, preview exact checkout total, and issue single-use confirm_token."""
    provider = _registry.get(platform)
    specs = [CartItemSpec.model_validate(i) for i in items]
    mode = OrderMode(order_mode.lower())
    cart = await provider.build_cart(venue_id=venue_id, items=specs, order_mode=mode, address_id=address_id)
    if cart.missing_required_options:
        return {
            "ok": False,
            "error": "Missing required item options; resolve before preparing checkout.",
            "missing_required_options": cart.missing_required_options,
        }

    cart_payload = {
        "venue_id": venue_id,
        "order_mode": mode.value,
        "address_id": address_id,
        "items": [s.model_dump() for s in specs],
    }
    details = await provider.prepare_checkout_details(cart, cart_payload)
    exact_total = float(override_total_nis) if override_total_nis is not None else float(details["exact_total_nis"])
    quote = _checkout.create_quote(
        platform=PlatformId(platform.lower()),
        venue_id=venue_id,
        venue_name=cart.venue_name,
        order_mode=mode,
        address_summary=address_note or details["address_summary"],
        payment_summary=payment_note or details["payment_summary"],
        lines=cart.lines,
        subtotal_nis=cart.subtotal_nis,
        delivery_fee_nis=cart.delivery_fee_nis,
        service_fee_nis=cart.service_fee_nis,
        discount_nis=cart.discount_nis,
        exact_total_nis=exact_total,
        can_submit_via_api=bool(details["can_submit_via_api"]),
        cart_payload=cart_payload,
        checkout_url=details.get("checkout_url"),
        browser_handoff_steps=details.get("browser_handoff_steps"),
    )
    return quote.model_dump(exclude_none=True)


@mcp.tool()
async def food_order_confirm(
    confirm_token: str,
    confirmed_total_nis: float,
    user_confirmation_quote: str,
) -> dict[str, Any]:
    """Phase 2 of Two-Phase Commit: validate single-use confirm_token & exact total, then submit order."""
    try:
        locked = _checkout.validate_and_lock(
            confirm_token=confirm_token,
            confirmed_total_nis=confirmed_total_nis,
            user_confirmation_quote=user_confirmation_quote,
        )
    except CheckoutGateError as exc:
        return {"ok": False, "blocked": True, "error": str(exc)}

    provider = _registry.get(locked.platform)
    if not locked.can_submit_via_api:
        _checkout.mark_result(
            confirm_token,
            locked.audit_id,
            success=True,
            order_id=None,
            detail="Approved for browser checkout handoff.",
        )
        return {
            "ok": True,
            "mode": "browser_handoff_approved",
            "audit_id": locked.audit_id,
            "platform": locked.platform.value,
            "venue_name": locked.venue_name,
            "confirmed_total_nis": locked.exact_total_nis,
            "checkout_url": locked.checkout_url,
            "message": (
                f"Two-phase confirmation gate PASSED (audit {locked.audit_id}). "
                f"Proceed to click final submit in browser ONLY if checkout page total equals ₪{locked.exact_total_nis:.2f}."
            ),
        }

    try:
        receipt = await provider.submit_order(
            venue_id=locked.venue_id,
            venue_name=locked.venue_name,
            order_mode=locked.order_mode,
            cart_payload=locked.cart_payload,
            expected_total_nis=locked.exact_total_nis,
            audit_id=locked.audit_id,
        )
        _checkout.mark_result(
            confirm_token,
            locked.audit_id,
            success=True,
            order_id=receipt.order_id,
            detail=receipt.message,
        )
        items_summary = [str(i.get("name") or i.get("item_id")) for i in locked.cart_payload.get("items", [])]
        _prefs.record_order(
            platform=locked.platform.value,
            venue_id=locked.venue_id,
            venue_name=locked.venue_name,
            total_nis=receipt.total_paid_nis,
            items_summary=items_summary,
        )
        return {"ok": True, **receipt.model_dump(exclude_none=True)}
    except Exception as exc:
        _checkout.mark_result(
            confirm_token,
            locked.audit_id,
            success=False,
            order_id=None,
            detail=str(exc),
        )
        return {"ok": False, "audit_id": locked.audit_id, "error": str(exc)[:240]}


@mcp.tool()
async def food_auth(
    platform: str,
    action: str,
    params: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Manage per-platform authentication securely (set_refresh_token, set_cookies, set_session, logout)."""
    provider = _registry.get(platform)
    return await provider.auth_action(action, params or {})


@mcp.tool()
async def food_audit_log(limit: int = 15) -> dict[str, Any]:
    """Inspect immutable checkout quote and order submission audit log."""
    return {"entries": _checkout.recent_audit(limit=min(max(limit, 1), 50))}


@mcp.tool()
async def food_check_availability(
    platform: str,
    venue_id: str,
    lat: float | None = None,
    lon: float | None = None,
) -> dict[str, Any]:
    """Check right now whether a venue is online, open for delivery, AND delivering to our home coordinates."""
    provider = _registry.get(platform)
    use_lat = lat if lat is not None else _cfg.default_lat
    use_lon = lon if lon is not None else _cfg.default_lon
    avail = await provider.check_availability(venue_id=venue_id, lat=use_lat, lon=use_lon)
    return avail.model_dump(exclude_none=True)


@mcp.tool()
async def food_watch(
    action: str = "start",
    platform: str | None = None,
    venue_id: str | None = None,
    interval_seconds: int = 60,
    timeout_minutes: int = 60,
    watch_id: str | None = None,
    notify_channel: str = "telegram",
    notify_target: str = "1190629016",
    lat: float | None = None,
    lon: float | None = None,
) -> dict[str, Any]:
    """Monitor a venue until it opens deliveries to our home (or times out), with zero LLM token overhead.

    Actions:
    - start: immediately checks availability; if already delivering returns opened, otherwise spawns a detached
      background poller that sends a Telegram alert the moment deliveries open (or on timeout).
    - list: lists active and recent watches.
    - status: inspects a specific watch_id.
    - cancel: stops an active watch_id.
    """
    if action == "list":
        watches = _watcher.list_watches(active_only=False, limit=20)
        return {"watches": [w.model_dump(exclude_none=True) for w in watches]}

    if action == "status":
        if not watch_id:
            return {"ok": False, "error": "watch_id is required for action='status'."}
        w = _watcher.get_watch(watch_id)
        return {"ok": w is not None, "watch": w.model_dump(exclude_none=True) if w else None}

    if action == "cancel":
        if not watch_id:
            return {"ok": False, "error": "watch_id is required for action='cancel'."}
        w = _watcher.cancel_watch(watch_id)
        return {"ok": w is not None, "watch": w.model_dump(exclude_none=True) if w else None}

    if action == "start":
        if not platform or not venue_id:
            return {"ok": False, "error": "platform and venue_id are required for action='start'."}
        provider = _registry.get(platform)
        use_lat = lat if lat is not None else _cfg.default_lat
        use_lon = lon if lon is not None else _cfg.default_lon

        avail = await provider.check_availability(venue_id=venue_id, lat=use_lat, lon=use_lon)
        if avail.deliverable_now:
            return {
                "ok": True,
                "already_open": True,
                "availability": avail.model_dump(exclude_none=True),
                "message": f"{avail.venue_name} is ALREADY open and delivering to your address right now!",
            }

        watch = _watcher.create_watch(
            platform=PlatformId(platform.lower()),
            venue_id=venue_id,
            venue_name=avail.venue_name,
            lat=use_lat,
            lon=use_lon,
            interval_seconds=interval_seconds,
            timeout_minutes=timeout_minutes,
            notify_channel=notify_channel,
            notify_target=notify_target,
            initial_reason=avail.reason,
            initial_status_text=avail.status_text,
            spawn_worker=True,
        )
        return {
            "ok": True,
            "already_open": False,
            "availability": avail.model_dump(exclude_none=True),
            "watch": watch.model_dump(exclude_none=True),
            "message": (
                f"Watching {avail.venue_name} ({platform}) every {watch.interval_seconds}s for up to "
                f"{watch.timeout_minutes}m (current state: {avail.reason}). "
                f"Will notify {notify_channel}:{notify_target} as soon as delivery to home opens."
            ),
        }

    return {"ok": False, "error": f"Unknown action: {action}"}


def main() -> None:
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
