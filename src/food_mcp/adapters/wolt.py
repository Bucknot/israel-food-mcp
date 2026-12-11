"""Wolt Consumer API adapter (public search & menu + authenticated basket/order)."""

from __future__ import annotations

import time
from typing import Any

import httpx
from rapidfuzz import fuzz

from ..config import FoodConfig
from ..models import (
    CartItemSpec,
    CartLine,
    CartSummary,
    MenuItem,
    MenuOptionChoice,
    MenuOptionGroup,
    OrderMode,
    PastOrder,
    PlatformCapabilities,
    PlatformId,
    PlatformStatus,
    Venue,
    VenueAvailability,
    VenueMenu,
)
from ..security import SessionStore, sanitize_text
from .base import FoodProvider

CONSUMER_API = "https://consumer-api.wolt.com"
RESTAURANT_API = "https://restaurant-api.wolt.com"
AUTH_REFRESH_URL = "https://authentication.wolt.com/v1/wauth/refresh"


def _point_in_ring(lon: float, lat: float, ring: list[list[float]]) -> bool:
    """Ray-casting point-in-polygon test for a GeoJSON [lon, lat] linear ring."""
    inside = False
    n = len(ring)
    if n < 3:
        return False
    j = n - 1
    for i in range(n):
        xi, yi = float(ring[i][0]), float(ring[i][1])
        xj, yj = float(ring[j][0]), float(ring[j][1])
        intersects = ((yi > lat) != (yj > lat)) and (
            lon < (xj - xi) * (lat - yi) / ((yj - yi) or 1e-12) + xi
        )
        if intersects:
            inside = not inside
        j = i
    return inside


def point_in_geojson_geometry(lon: float, lat: float, geom: dict[str, Any] | None) -> bool | None:
    """Check if (lon, lat) lies inside a GeoJSON Polygon or MultiPolygon (respecting holes)."""
    if not isinstance(geom, dict):
        return None
    gtype = geom.get("type")
    coords = geom.get("coordinates")
    if not coords:
        return None

    def _in_polygon(poly_rings: list[list[list[float]]]) -> bool:
        if not poly_rings or not _point_in_ring(lon, lat, poly_rings[0]):
            return False
        for hole in poly_rings[1:]:
            if _point_in_ring(lon, lat, hole):
                return False
        return True

    if gtype == "Polygon":
        return _in_polygon(coords)
    if gtype == "MultiPolygon":
        return any(_in_polygon(poly) for poly in coords)
    return None


class WoltProvider(FoodProvider):
    platform_id = PlatformId.WOLT
    capabilities = PlatformCapabilities(
        search=True,
        menu=True,
        history=True,
        balance=True,
        cart_api=True,
        order_api=True,
        official_mcp=False,
        browser_fallback=True,
        notes="Public search & menu work without login; cart sync, history & checkout use Wolt __wrtoken refresh token or browser.",
    )

    def __init__(self, config: FoodConfig, sessions: SessionStore) -> None:
        self._cfg = config
        self._sessions = sessions

    def _headers(self, access_token: str | None = None) -> dict[str, str]:
        h = {
            "Accept": "application/json",
            "Accept-Language": self._cfg.default_lang,
            "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/131.0.0.0 Safari/537.36",
            "App-Language": self._cfg.default_lang,
            "Platform": "Web",
        }
        if access_token:
            h["Authorization"] = f"Bearer {access_token}"
        return h

    async def _get_access_token(self) -> str | None:
        sess = self._sessions.load("wolt")
        if not sess:
            return None
        now = int(time.time())
        if sess.get("access_token") and int(sess.get("expires_at", 0)) > now + 60:
            return str(sess["access_token"])
        refresh_token = sess.get("refresh_token")
        if not refresh_token:
            return None
        async with httpx.AsyncClient(timeout=self._cfg.http_timeout_seconds) as client:
            resp = await client.post(
                AUTH_REFRESH_URL,
                json={"refresh_token": refresh_token},
                headers={"Content-Type": "application/json"},
            )
            if resp.status_code != 200:
                return None
            data = resp.json()
            access = data.get("access_token")
            new_refresh = data.get("refresh_token") or refresh_token
            expires_in = int(data.get("expires_in", 1500))
            if not access:
                return None
            sess.update(
                {
                    "access_token": access,
                    "refresh_token": new_refresh,
                    "expires_at": now + expires_in,
                }
            )
            self._sessions.save("wolt", sess)
            return str(access)

    async def status(self) -> PlatformStatus:
        token = await self._get_access_token()
        if not token:
            return PlatformStatus(
                platform=PlatformId.WOLT,
                authenticated=False,
                capabilities=self.capabilities,
                auth_hint=(
                    "Public search & menu are ready. For cart sync/ordering, call "
                    "food_auth(platform='wolt', action='set_refresh_token', params={'refresh_token': '<__wrtoken>'}) "
                    "or sign in via browser at https://wolt.com."
                ),
            )
        try:
            async with httpx.AsyncClient(timeout=self._cfg.http_timeout_seconds) as client:
                r = await client.get(f"{RESTAURANT_API}/v2/user/me", headers=self._headers(token))
                if r.status_code == 200:
                    u = r.json()
                    label = sanitize_text(u.get("email") or u.get("first_name") or "Wolt user", 60)
                    credits_agorot = u.get("credits", {}).get("amount") if isinstance(u.get("credits"), dict) else None
                    balance = round(credits_agorot / 100.0, 2) if isinstance(credits_agorot, (int, float)) else None
                    return PlatformStatus(
                        platform=PlatformId.WOLT,
                        authenticated=True,
                        account_label=label,
                        balance_nis=balance,
                        capabilities=self.capabilities,
                    )
        except Exception as exc:
            return PlatformStatus(
                platform=PlatformId.WOLT,
                authenticated=False,
                capabilities=self.capabilities,
                error=str(exc)[:180],
            )
        return PlatformStatus(
            platform=PlatformId.WOLT,
            authenticated=False,
            capabilities=self.capabilities,
            auth_hint="Saved Wolt token expired. Refresh __wrtoken via food_auth or browser.",
        )

    async def search_venues(
        self,
        query: str | None,
        lat: float,
        lon: float,
        limit: int = 12,
    ) -> list[Venue]:
        async with httpx.AsyncClient(timeout=self._cfg.http_timeout_seconds) as client:
            if query and query.strip():
                resp = await client.post(
                    f"{CONSUMER_API}/v1/pages/search",
                    json={"q": query.strip(), "lat": lat, "lon": lon, "target": "venues"},
                    headers=self._headers(),
                )
            else:
                resp = await client.get(
                    f"{CONSUMER_API}/v1/pages/restaurants",
                    params={"lat": lat, "lon": lon},
                    headers=self._headers(),
                )
            resp.raise_for_status()
            data = resp.json()

        venues: list[Venue] = []
        seen: set[str] = set()
        for sec in data.get("sections", []):
            for item in sec.get("items", []):
                v = item.get("venue")
                if not isinstance(v, dict):
                    continue
                slug = str(v.get("slug") or "")
                vid = str(v.get("id") or slug)
                if not vid or vid in seen:
                    continue
                seen.add(vid)
                rating_obj = v.get("rating") or {}
                score = rating_obj.get("score") if isinstance(rating_obj, dict) else None
                vol = rating_obj.get("volume") if isinstance(rating_obj, dict) else None
                deliv_int = v.get("delivery_price_int")
                deliv_nis = round(deliv_int / 100.0, 2) if isinstance(deliv_int, (int, float)) else None
                tags = [sanitize_text(t, 40) for t in (v.get("tags") or []) if t]
                venues.append(
                    Venue(
                        platform=PlatformId.WOLT,
                        venue_id=slug or vid,
                        slug=slug or None,
                        name=sanitize_text(v.get("name"), 100),
                        rating=float(score) if isinstance(score, (int, float)) else None,
                        rating_volume=int(vol) if isinstance(vol, int) else None,
                        eta_minutes=sanitize_text(v.get("estimate_range") or v.get("estimate"), 20) or None,
                        delivery_fee_nis=deliv_nis,
                        online=bool(v.get("online", True)),
                        tags=tags[:8],
                        address=sanitize_text(v.get("address"), 120) or None,
                        url=f"https://wolt.com/he/isr/tel-aviv/restaurant/{slug}" if slug else None,
                    )
                )
                if len(venues) >= limit:
                    return venues
        return venues

    async def get_menu(
        self,
        venue_id: str,
        query: str | None = None,
        limit: int = 40,
    ) -> VenueMenu:
        slug = venue_id.strip()
        async with httpx.AsyncClient(timeout=self._cfg.http_timeout_seconds) as client:
            resp = await client.get(
                f"{CONSUMER_API}/consumer-api/consumer-assortment/v1/venues/slug/{slug}/assortment",
                headers=self._headers(),
            )
            resp.raise_for_status()
            data = resp.json()

        item_to_cat: dict[str, tuple[str, str]] = {}
        categories: list[str] = []
        for cat in data.get("categories", []):
            cname = sanitize_text(cat.get("name"), 60)
            cid = str(cat.get("id") or "")
            if cname:
                categories.append(cname)
            for iid in cat.get("item_ids", []):
                item_to_cat[str(iid)] = (cid, cname)

        options_by_id: dict[str, dict[str, Any]] = {
            str(o.get("id")): o for o in data.get("options", []) if isinstance(o, dict) and o.get("id")
        }

        parsed_items: list[MenuItem] = []
        q_norm = query.strip().lower() if query else ""

        for raw in data.get("items", []):
            if not isinstance(raw, dict):
                continue
            name = sanitize_text(raw.get("name"), 100)
            desc = sanitize_text(raw.get("description"), 180)
            if q_norm:
                hay = f"{name} {desc}".lower()
                if q_norm not in hay and fuzz.partial_ratio(q_norm, hay) < 72:
                    continue

            iid = str(raw.get("id") or "")
            price_agorot = raw.get("price", 0)
            price_nis = round(float(price_agorot) / 100.0, 2) if isinstance(price_agorot, (int, float)) else 0.0
            cid, cname = item_to_cat.get(iid, ("", ""))

            opt_groups: list[MenuOptionGroup] = []
            for opt_ref in raw.get("options", []) or []:
                oid = str(opt_ref.get("option_id") or opt_ref.get("id") or "")
                mcc = opt_ref.get("multi_choice_config") or {}
                tr = mcc.get("total_range") or {}
                min_sel = int(tr.get("min", 0))
                max_sel = int(tr.get("max", 1))
                opt_def = options_by_id.get(oid, {})
                choices: list[MenuOptionChoice] = []
                for val in (opt_def.get("values") or [])[:12]:
                    vprice = val.get("price", 0)
                    choices.append(
                        MenuOptionChoice(
                            choice_id=str(val.get("id") or ""),
                            name=sanitize_text(val.get("name"), 60),
                            price_delta_nis=round(float(vprice) / 100.0, 2) if isinstance(vprice, (int, float)) else 0.0,
                        )
                    )
                opt_groups.append(
                    MenuOptionGroup(
                        group_id=oid,
                        name=sanitize_text(opt_ref.get("name") or opt_def.get("name"), 60),
                        min_select=min_sel,
                        max_select=max_sel,
                        required=min_sel > 0,
                        choices=choices,
                    )
                )

            dietary = [sanitize_text(t, 30) for t in (raw.get("dietary_preferences") or []) if t]
            parsed_items.append(
                MenuItem(
                    item_id=iid,
                    category_id=cid or None,
                    category_name=cname or None,
                    name=name,
                    description=desc or None,
                    price_nis=price_nis,
                    available=raw.get("disabled_info") is None,
                    dietary_tags=dietary,
                    option_groups=opt_groups,
                )
            )

        total_items = len(data.get("items", []))
        return VenueMenu(
            platform=PlatformId.WOLT,
            venue_id=slug,
            venue_name=slug.replace("-", " ").title(),
            total_items=total_items,
            returned_items=min(len(parsed_items), limit),
            categories=categories[:25],
            items=parsed_items[:limit],
        )

    async def get_history(self, limit: int = 10) -> list[PastOrder]:
        token = await self._get_access_token()
        if not token:
            return []
        async with httpx.AsyncClient(timeout=self._cfg.http_timeout_seconds) as client:
            resp = await client.get(
                f"{RESTAURANT_API}/v2/order_details/",
                params={"limit": limit},
                headers=self._headers(token),
            )
            if resp.status_code != 200:
                return []
            rows = resp.json()
        orders: list[PastOrder] = []
        for r in rows[:limit] if isinstance(rows, list) else []:
            total_agorot = r.get("total_price", 0)
            orders.append(
                PastOrder(
                    platform=PlatformId.WOLT,
                    order_id=str(r.get("order_id") or r.get("id") or ""),
                    venue_name=sanitize_text(r.get("venue_name"), 100),
                    venue_id=str(r.get("venue_id") or ""),
                    date_iso=sanitize_text(r.get("creation_time") or r.get("delivery_time"), 32),
                    total_nis=round(float(total_agorot) / 100.0, 2) if isinstance(total_agorot, (int, float)) else 0.0,
                    items_summary=[
                        sanitize_text(it.get("name"), 60) for it in (r.get("items") or [])[:6] if isinstance(it, dict)
                    ],
                )
            )
        return orders

    async def build_cart(
        self,
        venue_id: str,
        items: list[CartItemSpec],
        order_mode: OrderMode = OrderMode.DELIVERY,
        address_id: str | None = None,
    ) -> CartSummary:
        menu = await self.get_menu(venue_id, query=None, limit=500)
        by_id = {m.item_id: m for m in menu.items}

        lines: list[CartLine] = []
        missing_required: list[str] = []
        subtotal = 0.0
        warnings: list[str] = []

        for spec in items:
            m = by_id.get(spec.item_id)
            if not m:
                warnings.append(f"Item ID {spec.item_id} not found in live Wolt menu; using provided metadata.")
                unit_price = float(spec.unit_price_nis or 0.0)
                name = sanitize_text(spec.name or spec.item_id, 80)
            else:
                unit_price = m.price_nis
                name = m.name
                selected_group_ids = {str(o.get("group_id") or "") for o in spec.selected_options}
                for grp in m.option_groups:
                    if grp.required and grp.group_id not in selected_group_ids:
                        missing_required.append(f"{name}: missing required option '{grp.name}'")
                for opt in spec.selected_options:
                    unit_price += float(opt.get("price_delta_nis", 0.0))

            line_total = round(unit_price * spec.quantity, 2)
            subtotal = round(subtotal + line_total, 2)
            opt_labels = [sanitize_text(o.get("name") or o.get("choice_id"), 40) for o in spec.selected_options]
            lines.append(
                CartLine(
                    item_id=spec.item_id,
                    name=name,
                    quantity=spec.quantity,
                    unit_price_nis=round(unit_price, 2),
                    line_total_nis=line_total,
                    options_summary=[x for x in opt_labels if x],
                )
            )

        checkout_url = f"https://wolt.com/he/isr/tel-aviv/restaurant/{venue_id}"
        token = await self._get_access_token()
        synced = False
        steps: list[str] = []

        if not token:
            steps = [
                f"Open {checkout_url} in browser.",
                "Ensure logged into Wolt and your delivery address is selected.",
                *[f"Add {ln.quantity}x {ln.name} (₪{ln.line_total_nis:.2f})" for ln in lines],
                "Open checkout drawer to read exact delivery + service fee and STOP before clicking 'לביצוע ההזמנה'.",
            ]
            warnings.append("Wolt session token not set; cart validated against live menu — use browser to fill/checkout or set __wrtoken.")
        else:
            steps = [
                f"Wolt session active. Open {checkout_url} in browser or verify live checkout preview before confirming.",
            ]

        return CartSummary(
            platform=PlatformId.WOLT,
            venue_id=venue_id,
            venue_name=menu.venue_name,
            order_mode=order_mode,
            synced_to_platform=synced,
            lines=lines,
            subtotal_nis=subtotal,
            delivery_fee_nis=0.0,
            service_fee_nis=0.0,
            discount_nis=0.0,
            estimated_total_nis=subtotal,
            checkout_url=checkout_url,
            missing_required_options=missing_required,
            browser_handoff_steps=steps,
            warnings=warnings,
        )

    async def auth_action(self, action: str, params: dict[str, Any]) -> dict[str, Any]:
        if action == "set_refresh_token":
            token = str(params.get("refresh_token") or "").strip()
            if not token:
                return {"platform": "wolt", "ok": False, "message": "Missing refresh_token."}
            self._sessions.save("wolt", {"refresh_token": token})
            access = await self._get_access_token()
            if not access:
                self._sessions.clear("wolt")
                return {"platform": "wolt", "ok": False, "message": "Wolt rejected the refresh token."}
            return {"platform": "wolt", "ok": True, "message": "Wolt session verified and stored securely (0600)."}
        if action == "logout":
            self._sessions.clear("wolt")
            return {"platform": "wolt", "ok": True, "message": "Wolt session cleared."}
        return await super().auth_action(action, params)

    async def check_availability(self, venue_id: str, lat: float, lon: float) -> VenueAvailability:
        """Check live Wolt venue online status, delivery hours, AND dynamic delivery geo_range polygon."""
        slug = venue_id.strip()
        now = int(time.time())
        async with httpx.AsyncClient(timeout=self._cfg.http_timeout_seconds) as client:
            resp = await client.get(
                f"{CONSUMER_API}/order-xp/web/v1/venue/slug/{slug}/dynamic/",
                params={"lat": lat, "lon": lon},
                headers=self._headers(),
            )
            resp.raise_for_status()
            data = resp.json()

        venue = data.get("venue") or {}
        raw = data.get("venue_raw") or {}
        specs = raw.get("delivery_specs") or {}
        deliv_status = venue.get("delivery_open_status") or venue.get("open_status") or {}

        name = sanitize_text(venue.get("name") or slug, 100)
        online = bool(venue.get("online", False)) and bool(raw.get("alive", True))
        delivery_enabled = bool(specs.get("delivery_enabled", True))
        delivery_open = bool(deliv_status.get("is_open", False)) and delivery_enabled
        in_zone = point_in_geojson_geometry(lon=lon, lat=lat, geom=specs.get("geo_range"))

        deliverable_now = online and delivery_open and (in_zone is not False)
        if deliverable_now:
            reason = "open_and_delivering"
        elif not delivery_enabled:
            reason = "delivery_disabled"
        elif not delivery_open:
            reason = "closed"
        elif not online:
            reason = "temporarily_offline"
        elif in_zone is False:
            reason = "outside_current_delivery_zone"
        else:
            reason = "unavailable"

        orig_price = specs.get("original_delivery_price")
        fee_nis = round(float(orig_price) / 100.0, 2) if isinstance(orig_price, (int, float)) else None

        return VenueAvailability(
            platform=PlatformId.WOLT,
            venue_id=slug,
            venue_name=name,
            online=online,
            delivery_open=delivery_open,
            in_delivery_zone=in_zone,
            deliverable_now=deliverable_now,
            reason=reason,
            status_text=sanitize_text(deliv_status.get("value"), 120) or None,
            next_open=sanitize_text(deliv_status.get("next_open"), 40) or None,
            eta_minutes=sanitize_text(venue.get("estimate_range"), 20) or None,
            delivery_fee_nis=fee_nis,
            url=f"https://wolt.com/he/isr/tel-aviv/restaurant/{slug}",
            checked_at_epoch=now,
        )
