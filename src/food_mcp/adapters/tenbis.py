"""10bis adapter (NextApi + api.10bis.co.il with graceful browser handoff on WAF 403)."""

from __future__ import annotations

import time
from typing import Any

import httpx

from ..config import FoodConfig
from ..models import (
    CartItemSpec,
    CartLine,
    CartSummary,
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

TENBIS_NEXT_API = "https://www.10bis.co.il/NextApi"
TENBIS_API = "https://api.10bis.co.il"


class TenbisProvider(FoodProvider):
    platform_id = PlatformId.TENBIS
    capabilities = PlatformCapabilities(
        search=True,
        menu=True,
        history=True,
        balance=True,
        cart_api=True,
        order_api=True,
        official_mcp=False,
        browser_fallback=True,
        notes="Uses 10bis user-token & cookies (NextApi / api.10bis.co.il); falls back cleanly to browser if WAF blocks headless HTTP.",
    )

    def __init__(self, config: FoodConfig, sessions: SessionStore) -> None:
        self._cfg = config
        self._sessions = sessions

    def _session(self) -> dict[str, Any]:
        return self._sessions.load("10bis") or {}

    def _headers(self) -> dict[str, str]:
        sess = self._session()
        h = {
            "Accept": "application/json, text/plain, */*",
            "Content-Type": "application/json",
            "Accept-Language": "he-IL,he;q=0.9",
            "Origin": "https://www.10bis.co.il",
            "Referer": "https://www.10bis.co.il/",
            "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/131.0.0.0 Safari/537.36",
        }
        if sess.get("user_token"):
            h["user-token"] = str(sess["user_token"])
        return h

    async def _post_next(self, endpoint: str, payload: dict[str, Any]) -> dict[str, Any]:
        sess = self._session()
        cookies = sess.get("cookies") if isinstance(sess.get("cookies"), dict) else {}
        body = {"culture": "he-IL", "uiCulture": "he", **payload}
        async with httpx.AsyncClient(timeout=self._cfg.http_timeout_seconds, cookies=cookies) as client:
            resp = await client.post(f"{TENBIS_NEXT_API}/{endpoint}", json=body, headers=self._headers())
            if resp.status_code == 403:
                raise RuntimeError(
                    "10bis WAF blocked direct HTTP (403). Use browser at https://www.10bis.co.il directly."
                )
            resp.raise_for_status()
            return resp.json()

    async def status(self) -> PlatformStatus:
        sess = self._session()
        if not sess.get("user_token") and not sess.get("cookies"):
            return PlatformStatus(
                platform=PlatformId.TENBIS,
                authenticated=False,
                capabilities=self.capabilities,
                auth_hint=(
                    "Sign in at https://www.10bis.co.il via browser (email/SMS OTP), or store "
                    "session via food_auth(platform='10bis', action='set_session', params={'user_token': '...', 'cookies': {...}})."
                ),
            )
        try:
            data = await self._post_next("GetUser", {})
            user = data.get("Data") or {}
            email = sanitize_text(user.get("email") or user.get("firstName") or "10bis user", 60)
            bal = user.get("moneycards", [{}])[0].get("balance", {}).get("daily") if isinstance(user.get("moneycards"), list) and user.get("moneycards") else None
            return PlatformStatus(
                platform=PlatformId.TENBIS,
                authenticated=True,
                account_label=email,
                balance_nis=float(bal) if isinstance(bal, (int, float)) else None,
                capabilities=self.capabilities,
            )
        except Exception as exc:
            return PlatformStatus(
                platform=PlatformId.TENBIS,
                authenticated=False,
                capabilities=self.capabilities,
                error=str(exc)[:180],
            )

    async def search_venues(
        self,
        query: str | None,
        lat: float,
        lon: float,
        limit: int = 12,
    ) -> list[Venue]:
        sess = self._session()
        if not sess.get("user_token") and not sess.get("cookies"):
            return []
        data = await self._post_next(
            "SearchRestaurants",
            {
                "latitude": lat,
                "longitude": lon,
                "searchTerm": query or "",
                "deliveryMethod": "delivery",
            },
        )
        raw_list = data.get("Data", {}).get("restaurantsList", []) if isinstance(data.get("Data"), dict) else []
        venues: list[Venue] = []
        for r in raw_list[:limit]:
            if not isinstance(r, dict):
                continue
            rid = str(r.get("restaurantId") or "")
            if not rid:
                continue
            venues.append(
                Venue(
                    platform=PlatformId.TENBIS,
                    venue_id=rid,
                    name=sanitize_text(r.get("restaurantName"), 100),
                    rating=float(r["reviewsRank"]) if isinstance(r.get("reviewsRank"), (int, float)) else None,
                    eta_minutes=sanitize_text(r.get("deliveryTimeInMinutes"), 20) or None,
                    delivery_fee_nis=float(r["deliveryFee"]) if isinstance(r.get("deliveryFee"), (int, float)) else None,
                    min_order_nis=float(r["minimumOrder"]) if isinstance(r.get("minimumOrder"), (int, float)) else None,
                    online=bool(r.get("isActive", True)),
                    url=f"https://www.10bis.co.il/next/restaurants/menu/delivery/{rid}",
                )
            )
        return venues

    async def get_menu(self, venue_id: str, query: str | None = None, limit: int = 40) -> VenueMenu:
        data = await self._post_next("GetMenu", {"restaurantId": int(venue_id), "isDeliveryEnabled": True})
        cats = data.get("Data", {}).get("categoriesList", []) if isinstance(data.get("Data"), dict) else []
        q_norm = query.strip().lower() if query else ""
        categories: list[str] = []
        items = []
        for cat in cats:
            if not isinstance(cat, dict):
                continue
            cname = sanitize_text(cat.get("categoryName"), 60)
            cid = str(cat.get("categoryID") or "")
            if cname:
                categories.append(cname)
            for dish in cat.get("dishList") or []:
                if not isinstance(dish, dict):
                    continue
                dname = sanitize_text(dish.get("dishName"), 100)
                ddesc = sanitize_text(dish.get("dishDescription"), 180)
                if q_norm and q_norm not in f"{dname} {ddesc}".lower():
                    continue
                items.append(
                    {
                        "item_id": str(dish.get("dishId") or ""),
                        "category_id": cid or None,
                        "category_name": cname or None,
                        "name": dname,
                        "description": ddesc or None,
                        "price_nis": float(dish.get("dishPrice") or 0.0),
                        "available": True,
                    }
                )
        return VenueMenu(
            platform=PlatformId.TENBIS,
            venue_id=str(venue_id),
            venue_name=f"10bis #{venue_id}",
            total_items=len(items),
            returned_items=min(len(items), limit),
            categories=categories[:25],
            items=items[:limit],
        )

    async def get_history(self, limit: int = 10) -> list[PastOrder]:
        sess = self._session()
        if not sess.get("user_token") and not sess.get("cookies"):
            return []
        data = await self._post_next("UserTransactionsReport", {"dateBias": 0})
        orders_raw = data.get("Data", {}).get("orderList", []) if isinstance(data.get("Data"), dict) else []
        out: list[PastOrder] = []
        for o in orders_raw[:limit]:
            if not isinstance(o, dict):
                continue
            out.append(
                PastOrder(
                    platform=PlatformId.TENBIS,
                    order_id=str(o.get("orderId") or ""),
                    venue_name=sanitize_text(o.get("restaurantName"), 100),
                    venue_id=str(o.get("restaurantId") or ""),
                    date_iso=sanitize_text(o.get("orderDateStr"), 32),
                    total_nis=float(o.get("totalAmount") or 0.0),
                    items_summary=[],
                )
            )
        return out

    async def build_cart(
        self,
        venue_id: str,
        items: list[CartItemSpec],
        order_mode: OrderMode = OrderMode.DELIVERY,
        address_id: str | None = None,
    ) -> CartSummary:
        lines: list[CartLine] = []
        subtotal = 0.0
        for spec in items:
            up = float(spec.unit_price_nis or 0.0)
            lt = round(up * spec.quantity, 2)
            subtotal = round(subtotal + lt, 2)
            lines.append(
                CartLine(
                    item_id=spec.item_id,
                    name=sanitize_text(spec.name or f"Dish #{spec.item_id}", 80),
                    quantity=spec.quantity,
                    unit_price_nis=up,
                    line_total_nis=lt,
                )
            )

        url = f"https://www.10bis.co.il/next/restaurants/menu/delivery/{venue_id}"
        steps = [
            f"Open {url} in browser (10bis uses WAF protection).",
            "Ensure signed in (if OTP needed, trigger email/SMS and check mail bot or ask user).",
            *[f"Add {ln.quantity}x {ln.name} (₪{ln.line_total_nis:.2f})" for ln in lines],
            "Proceed to checkout summary to read exact total + 10bis budget split and STOP before clicking final order submit.",
        ]
        return CartSummary(
            platform=PlatformId.TENBIS,
            venue_id=str(venue_id),
            venue_name=f"10bis #{venue_id}",
            order_mode=order_mode,
            synced_to_platform=False,
            lines=lines,
            subtotal_nis=subtotal,
            estimated_total_nis=subtotal,
            checkout_url=url,
            browser_handoff_steps=steps,
            warnings=["10bis cart prepared with deterministic browser handoff steps."],
        )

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
        cart_guid = cart_payload.get("shoppingCartGuid")
        if not cart_guid:
            raise NotImplementedError("10bis requires browser checkout when no live shoppingCartGuid is active.")
        res = await self._post_next("SubmitOrder", {"shoppingCartGuid": cart_guid})
        oid = str((res.get("Data") or {}).get("orderId") or "")
        return OrderReceipt(
            status="confirmed",
            platform=PlatformId.TENBIS,
            order_id=oid or None,
            venue_name=venue_name,
            total_paid_nis=expected_total_nis,
            audit_id=audit_id,
            message="10bis order submitted via NextApi.",
        )

    async def auth_action(self, action: str, params: dict[str, Any]) -> dict[str, Any]:
        if action == "set_session":
            payload = {
                "user_token": params.get("user_token"),
                "cookies": params.get("cookies") if isinstance(params.get("cookies"), dict) else {},
            }
            self._sessions.save("10bis", payload)
            st = await self.status()
            return {"platform": "10bis", "ok": st.authenticated, "message": st.error or "10bis session saved."}
        if action == "logout":
            self._sessions.clear("10bis")
            return {"platform": "10bis", "ok": True, "message": "10bis session cleared."}
        return await super().auth_action(action, params)

    async def check_availability(self, venue_id: str, lat: float, lon: float) -> VenueAvailability:
        now = int(time.time())
        try:
            venues = await self.search_venues(query="", lat=lat, lon=lon, limit=250)
        except Exception as exc:
            return VenueAvailability(
                platform=PlatformId.TENBIS,
                venue_id=str(venue_id),
                venue_name=f"10bis #{venue_id}",
                online=False,
                delivery_open=False,
                in_delivery_zone=None,
                deliverable_now=False,
                reason="waf_or_auth_required",
                status_text=str(exc)[:140],
                url=f"https://www.10bis.co.il/next/restaurants/menu/delivery/{venue_id}",
                checked_at_epoch=now,
            )
        match = next((v for v in venues if v.venue_id == str(venue_id)), None)
        if not match:
            return VenueAvailability(
                platform=PlatformId.TENBIS,
                venue_id=str(venue_id),
                venue_name=f"10bis #{venue_id}",
                online=False,
                delivery_open=False,
                in_delivery_zone=False,
                deliverable_now=False,
                reason="not_in_delivery_list",
                url=f"https://www.10bis.co.il/next/restaurants/menu/delivery/{venue_id}",
                checked_at_epoch=now,
            )
        return VenueAvailability(
            platform=PlatformId.TENBIS,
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
