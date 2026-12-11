---
name: food-ordering
description: Multi-platform Israeli food discovery, cart building, club voucher checks, and two-phase-commit ordering procedures for Wolt, 10bis, Cibus (Pluxee), and Mishloha via food-mcp.
---
# Food Ordering Playbook (Wolt · 10bis · Cibus · Mishloha)

## 1. Platform Routing & Capabilities
- **Wolt (`platform="wolt"`):**
  - Search & menu work immediately via `food-mcp` (zero auth required).
  - For authenticated history/credits/basket, store a refresh token via `food_auth(platform="wolt", action="set_refresh_token", params={"refresh_token": "..."})`.
  - If you also run `clubs-discount-tracking` / `fid-mcp`, check `compare_merchant(merchant_name="Wolt", ...)` for discounted vouchers before finalizing.
- **10bis (`platform="10bis"`):**
  - Store `user_token` / session cookies via `food_auth(platform="10bis", action="set_session", ...)`, or fall back to an interactive browser session if WAF returns 403.
  - Check remaining daily/monthly 10bis budget before recommending payment split.
- **Cibus / Pluxee (`platform="cibus"`):**
  - Uses Pluxee IL session cookies stored via `food_auth(platform="cibus", action="set_session", ...)` for budget, order history, menus, cart simulation, and ordering.
- **Mishloha (`platform="mishloha"`):**
  - Use the official `mishloha__*` MCP tools when configured alongside `food-mcp`.

## 2. Discovery & Dietary Preferences
- Use `food_search` and `food_menu` to compare restaurants, ETAs, delivery fees, and menu items.
- Configure household preferences (favorites, blocked venues, dietary rules) via `food_preferences` so recommendations automatically rank suitable venues first.

## 3. Mandatory Two-Phase-Commit Ordering Gate
Never place a food order without explicit user confirmation:
1. Build and validate the cart, then call `food_checkout_prepare` to generate a single-use `confirm_token` locked to the exact NIS total (expires in 5 minutes by default).
2. Present a concise checkout summary to the user:
   - Platform & restaurant name
   - Exact items, quantities, and customizations
   - Subtotal, delivery fee, any voucher/credit applied, and **final total**
   - Delivery address & ETA
3. Ask explicitly: *"Confirm to place this order?"*
4. Only after explicit approval, call `food_checkout_commit` with the `confirm_token` and user confirmation quote.

## 4. Watching Unavailable Restaurants
When a desired restaurant is currently closed or outside delivery hours, offer to start a watch (`food_watch_start`) to monitor delivery availability automatically.
