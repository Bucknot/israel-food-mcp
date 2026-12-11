"""Cibus (Pluxee Israel) API adapter using consumers.pluxee.co.il & api.capir.pluxee.co.il."""

from __future__ import annotations

from datetime import date, timedelta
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
    OrderMode,
    OrderReceipt,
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

SITE_ORIGIN = "https://consumers.pluxee.co.il"
API_DOMAIN = "https://api.consumers.pluxee.co.il/api"
CAPIR_BASE = "https://api.capir.pluxee.co.il"
APPLICATION_ID = "E5D5FEF5-A05E-4C64-AEBA-BA0CECA0E402"
SIGNED_OUT_CODES = {172, 173, 174, 175, 176, 177, 178, 179}


class CibusProvider(FoodProvider):
    platform_id = PlatformId.CIBUS
    capabilities = PlatformCapabilities(
        search=True,
        menu=True,
        history=True,
        balance=True,
        cart_api=True,
        order_api=True,
        official_mcp=False,
        browser_fallback=True,
        notes="Uses Pluxee IL session cookies (consumers.pluxee.co.il) for budget, history, restaurants, menus, cart, simulateOrder & applyOrder.",
    )

    def __init__(self, config: FoodConfig, sessions: SessionStore) -> None:
        self._cfg = config
        self._sessions = sessions

    def _cookies(self) -> dict[str, str]:
        sess = self._sessions.load("cibus") or {}
        cookies = sess.get("cookies")
        return cookies if isinstance(cookies, dict) else {}

    def _headers(self) -> dict[str, str]:
        return {
            "Accept": "application/json, text/plain, */*",
            "Content-Type": "application/json",
            "Accept-Language": self._cfg.default_lang,
            "application-id": APPLICATION_ID,
            "Origin": SITE_ORIGIN,
            "Referer": f"{SITE_ORIGIN}/",
        }

    async def _main(self, rpc_type: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
        cookies = self._cookies()
        if not cookies:
            raise RuntimeError("Cibus not authenticated. Sign in via browser and store cookies via food_auth.")
        payload = {"type": rpc_type, **(body or {})}
        async with httpx.AsyncClient(timeout=self._cfg.http_timeout_seconds, cookies=cookies) as client:
            resp = await client.post(f"{API_DOMAIN}/main.py", json=payload, headers=self._headers())
            resp.raise_for_status()
            data = resp.json()
            if resp.cookies:
                merged = {**cookies, **dict(resp.cookies)}
                sess = self._sessions.load("cibus") or {}
                sess["cookies"] = merged
                self._sessions.save("cibus", sess)
        if isinstance(data, dict) and data.get("code") in SIGNED_OUT_CODES:
            raise RuntimeError("Cibus session expired. Re-authenticate via browser.")
        return data if isinstance(data, dict) else {}

    async def _get(self, script: str, params: dict[str, str]) -> Any:
        cookies = self._cookies()
        if not cookies:
            raise RuntimeError("Cibus not authenticated.")
        async with httpx.AsyncClient(timeout=self._cfg.http_timeout_seconds, cookies=cookies) as client:
            resp = await client.get(f"{API_DOMAIN}/{script}", params=params, headers=self._headers())
            resp.raise_for_status()
            return resp.json()

    async def status(self) -> PlatformStatus:
        if not self._cookies():
            return PlatformStatus(
                platform=PlatformId.CIBUS,
                authenticated=False,
                capabilities=self.capabilities,
                auth_hint=(
                    "Sign in at https://consumers.pluxee.co.il in browser, then pass session cookies via "
                    "food_auth(platform='cibus', action='set_cookies', params={'cookies': {...}})."
                ),
            )
        try:
            budgets = (await self._main("prx_get_budgets")).get("data") or []
            total_bal = 0.0
            for b in budgets:
                if isinstance(b, dict):
                    val = b.get("balance") or b.get("remaining") or b.get("budget") or 0
                    if isinstance(val, (int, float)):
                        total_bal += float(val)
            return PlatformStatus(
                platform=PlatformId.CIBUS,
                authenticated=True,
                account_label="Pluxee / Cibus IL",
                balance_nis=round(total_bal, 2),
                capabilities=self.capabilities,
            )
        except Exception as exc:
            return PlatformStatus(
                platform=PlatformId.CIBUS,
                authenticated=False,
                capabilities=self.capabilities,
                error=str(exc)[:180],
            )

    async def _user_context(self) -> tuple[int, int]:
        sess = self._sessions.load("cibus") or {}
        if sess.get("company_id") and sess.get("address_id"):
            return int(sess["company_id"]), int(sess["address_id"])
        info = await self._get("prx_user_info.py", {"lang": self._cfg.default_lang})
        comp_id = int(info.get("comp_id") or info.get("company_id") or 0) if isinstance(info, dict) else 0
        addr_id = int(info.get("addr_id") or info.get("address_id") or 0) if isinstance(info, dict) else 0
        if comp_id or addr_id:
            sess["company_id"] = comp_id
            sess["address_id"] = addr_id
            self._sessions.save("cibus", sess)
        return comp_id, addr_id

    async def search_venues(
        self,
        query: str | None,
        lat: float,
        lon: float,
        limit: int = 12,
    ) -> list[Venue]:
        if not self._cookies():
            return []
        _, addr_id = await self._user_context()
        scan = await self._main(
            "rest_scan",
            {"addr_id": addr_id, "order_type": 1, "radius": 9000, "get_hash": True, "has_15mins_grace": 0},
        )
        scan_hash = scan.get("hash")
        if not isinstance(scan_hash, str) or not scan_hash:
            return []
        res = await self._get("rest_scan.py", {"hash": scan_hash, "lang": self._cfg.default_lang})
        raw_list = res.get("list", []) if isinstance(res, dict) else []

        q_norm = query.strip().lower() if query else ""
        venues: list[Venue] = []
        for r in raw_list:
            if not isinstance(r, dict):
                continue
            name = sanitize_text(r.get("name") or r.get("rest_name"), 100)
            tags = [sanitize_text(t, 40) for t in (r.get("kitchens") or r.get("tags") or []) if t]
            if q_norm:
                hay = f"{name} {' '.join(tags)}".lower()
                if q_norm not in hay and fuzz.partial_ratio(q_norm, hay) < 70:
                    continue
            rid = str(r.get("id") or r.get("rest_id") or "")
            if not rid:
                continue
            deliv = r.get("delivery_cost") or r.get("delivery_fee")
            min_ord = r.get("min_order")
            venues.append(
                Venue(
                    platform=PlatformId.CIBUS,
                    venue_id=rid,
                    name=name,
                    rating=float(r["rating"]) if isinstance(r.get("rating"), (int, float)) else None,
                    eta_minutes=sanitize_text(r.get("delivery_time"), 20) or None,
                    delivery_fee_nis=float(deliv) if isinstance(deliv, (int, float)) else None,
                    min_order_nis=float(min_ord) if isinstance(min_ord, (int, float)) else None,
                    online=bool(r.get("is_open", True)),
                    tags=tags[:8],
                    url=f"{SITE_ORIGIN}/restaurants/{rid}",
                )
            )
            if len(venues) >= limit:
                break
        return venues

    async def get_menu(
        self,
        venue_id: str,
        query: str | None = None,
        limit: int = 40,
    ) -> VenueMenu:
        comp_id, addr_id = await self._user_context()
        tree = await self._get(
            "rest_menu_tree.py",
            {
                "restaurant_id": str(venue_id),
                "comp_id": str(comp_id),
                "order_type": "1",
                "element_type_deep": "16",
                "lang": self._cfg.default_lang,
                "address_id": str(addr_id),
            },
        )
        cats_raw = tree if isinstance(tree, list) else (tree.get("menu", []) if isinstance(tree, dict) else [])
        q_norm = query.strip().lower() if query else ""
        categories: list[str] = []
        items: list[MenuItem] = []

        for cat in cats_raw:
            if not isinstance(cat, dict):
                continue
            cid = str(cat.get("id") or cat.get("element_id") or "")
            cname = sanitize_text(cat.get("name"), 60)
            if cname:
                categories.append(cname)
            for dish in cat.get("children") or cat.get("dishes") or []:
                if not isinstance(dish, dict):
                    continue
                dname = sanitize_text(dish.get("name"), 100)
                ddesc = sanitize_text(dish.get("description"), 180)
                if q_norm and q_norm not in f"{dname} {ddesc}".lower():
                    continue
                price = dish.get("price", 0)
                items.append(
                    MenuItem(
                        item_id=str(dish.get("id") or dish.get("element_id") or ""),
                        category_id=cid or None,
                        category_name=cname or None,
                        name=dname,
                        description=ddesc or None,
                        price_nis=float(price) if isinstance(price, (int, float)) else 0.0,
                        available=True,
                    )
                )

        return VenueMenu(
            platform=PlatformId.CIBUS,
            venue_id=str(venue_id),
            venue_name=f"Cibus #{venue_id}",
            total_items=len(items),
            returned_items=min(len(items), limit),
            categories=categories[:25],
            items=items[:limit],
        )

    async def get_history(self, limit: int = 10) -> list[PastOrder]:
        if not self._cookies():
            return []
        today = date.today()
        from_d = (today - timedelta(days=60)).strftime("%d/%m/%Y")
        to_d = today.strftime("%d/%m/%Y")
        res = await self._main("prx_user_deals", {"from_date": from_d, "to_date": to_d})
        rows = res.get("list") or []
        orders: list[PastOrder] = []
        for r in rows[:limit]:
            if not isinstance(r, dict):
                continue
            orders.append(
                PastOrder(
                    platform=PlatformId.CIBUS,
                    order_id=str(r.get("deal_id") or r.get("id") or ""),
                    venue_name=sanitize_text(r.get("restaurant_name") or r.get("rest_name"), 100),
                    date_iso=sanitize_text(r.get("date") or r.get("deal_date"), 32),
                    total_nis=float(r.get("price") or r.get("amount") or 0.0),
                    items_summary=[],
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
        order_type = 1 if order_mode == OrderMode.DELIVERY else 2
        lines: list[CartLine] = []
        subtotal = 0.0
        synced = False
        warnings: list[str] = []

        if self._cookies():
            await self._main("prx_del_cart")
            for spec in items:
                unit_p = float(spec.unit_price_nis or 0.0)
                for _ in range(spec.quantity):
                    await self._main(
                        "prx_add_prod_to_cart",
                        {
                            "order_type": str(order_type),
                            "dish_list": {
                                "category_id": int(spec.category_id or 0),
                                "dish_id": int(spec.item_id),
                                "dish_price": unit_p,
                                "co_owner_id": -1,
                                "extra_list": [],
                            },
                        },
                    )
                line_t = round(unit_p * spec.quantity, 2)
                subtotal = round(subtotal + line_t, 2)
                lines.append(
                    CartLine(
                        item_id=spec.item_id,
                        name=sanitize_text(spec.name or f"Dish #{spec.item_id}", 80),
                        quantity=spec.quantity,
                        unit_price_nis=unit_p,
                        line_total_nis=line_t,
                    )
                )
            synced = True
        else:
            for spec in items:
                unit_p = float(spec.unit_price_nis or 0.0)
                line_t = round(unit_p * spec.quantity, 2)
                subtotal = round(subtotal + line_t, 2)
                lines.append(
                    CartLine(
                        item_id=spec.item_id,
                        name=sanitize_text(spec.name or f"Dish #{spec.item_id}", 80),
                        quantity=spec.quantity,
                        unit_price_nis=unit_p,
                        line_total_nis=line_t,
                    )
                )
            warnings.append("Cibus not authenticated; cart prepared locally only.")

        return CartSummary(
            platform=PlatformId.CIBUS,
            venue_id=str(venue_id),
            venue_name=f"Cibus #{venue_id}",
            order_mode=order_mode,
            synced_to_platform=synced,
            lines=lines,
            subtotal_nis=subtotal,
            estimated_total_nis=subtotal,
            checkout_url=f"{SITE_ORIGIN}/restaurants/{venue_id}",
            warnings=warnings,
        )

    async def prepare_checkout_details(self, cart: CartSummary, cart_payload: dict[str, Any]) -> dict[str, Any]:
        if not self._cookies() or not cart.synced_to_platform:
            return await super().prepare_checkout_details(cart, cart_payload)
        sim = await self._main("prx_simulate_order", {"order_time": ""})
        exact_total = float(sim.get("total_price") or sim.get("price") or cart.estimated_total_nis)
        return {
            "address_summary": sanitize_text(sim.get("address") or "Default Cibus address", 120),
            "payment_summary": "Cibus (Pluxee) meal card balance",
            "exact_total_nis": round(exact_total, 2),
            "can_submit_via_api": True,
            "checkout_url": cart.checkout_url,
            "browser_handoff_steps": [],
        }

    async def submit_order(
        self,
        *,
        venue_id: str,
        venue_name: str,
        order_mode: OrderMode,
        cart_payload: dict[str, Any],
        expected_total_nis: float,
        audit_id: str,
    ) -> OrderReceipt:
        res = await self._main("prx_apply_order", {"order_time": ""})
        order_id = str(res.get("deal_id") or res.get("order_id") or "")
        return OrderReceipt(
            status="confirmed",
            platform=PlatformId.CIBUS,
            order_id=order_id or None,
            venue_name=venue_name,
            total_paid_nis=expected_total_nis,
            audit_id=audit_id,
            message="Cibus order submitted successfully.",
        )

    async def auth_action(self, action: str, params: dict[str, Any]) -> dict[str, Any]:
        if action == "set_cookies":
            cookies = params.get("cookies")
            if not isinstance(cookies, dict) or not cookies:
                return {"platform": "cibus", "ok": False, "message": "cookies dict is required."}
            self._sessions.save("cibus", {"cookies": {str(k): str(v) for k, v in cookies.items()}})
            st = await self.status()
            return {
                "platform": "cibus",
                "ok": st.authenticated,
                "balance_nis": st.balance_nis,
                "message": "Cibus session verified." if st.authenticated else f"Verification failed: {st.error}",
            }
        if action == "logout":
            self._sessions.clear("cibus")
            return {"platform": "cibus", "ok": True, "message": "Cibus session cleared."}
        return await super().auth_action(action, params)

    async def check_availability(self, venue_id: str, lat: float, lon: float) -> VenueAvailability:
        now = int(time.time())
        if not self._cookies():
            return VenueAvailability(
                platform=PlatformId.CIBUS,
                venue_id=str(venue_id),
                venue_name=f"Cibus #{venue_id}",
                online=False,
                delivery_open=False,
                in_delivery_zone=None,
                deliverable_now=False,
                reason="auth_required",
                checked_at_epoch=now,
            )
        venues = await self.search_venues(query=None, lat=lat, lon=lon, limit=500)
        match = next((v for v in venues if v.venue_id == str(venue_id)), None)
        if not match:
            return VenueAvailability(
                platform=PlatformId.CIBUS,
                venue_id=str(venue_id),
                venue_name=f"Cibus #{venue_id}",
                online=False,
                delivery_open=False,
                in_delivery_zone=False,
                deliverable_now=False,
                reason="not_in_delivery_list",
                url=f"{SITE_ORIGIN}/restaurants/{venue_id}",
                checked_at_epoch=now,
            )
        return VenueAvailability(
            platform=PlatformId.CIBUS,
            venue_id=match.venue_id,
            venue_name=match.name,
            online=match.online,
            delivery_open=match.online,
            in_delivery_zone=True,
            deliverable_now=match.online,
            reason="open_and_delivering" if match.online else "closed",
            eta_minutes=match.eta_minutes,
            delivery_fee_nis=match.delivery_fee_nis,
            url=match.url,
            checked_at_epoch=now,
        )
