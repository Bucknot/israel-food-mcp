# israel-food-mcp

Deterministic, extensible multi-platform Israeli food discovery, cart-building, venue-availability watching, and two-phase-commit ordering MCP server (`food-mcp`).

Built for AI agent systems (Claude Desktop, Cursor, OpenClaw, Antigravity, etc.) with strict checkout guardrails so an agent can never place a real order without an explicit, price-locked human confirmation token.

## Supported Platforms

| Platform | ID | Discovery & Menu | Cart / Ordering | Notes |
|---|---|---|---|---|
| **Wolt** | `wolt` | Public (no auth required) | Refresh token (`__wrtoken`) or browser | Full venue search, delivery polygon checks, menus |
| **10bis** | `10bis` | Authenticated (`user-token` / cookies) | Authenticated or browser fallback | Graceful handling when WAF blocks headless HTTP |
| **Cibus / Pluxee** | `cibus` | Authenticated (`consumers.pluxee.co.il` cookies) | `simulateOrder` & `applyOrder` | Budget, order history, menus, cart & checkout |
| **Mishloha** | `mishloha` | Adapter / official MCP passthrough | Official `mishloha` MCP | Pairs cleanly with Mishloha's official MCP server |

## Key Capabilities

- **Multi-Platform Venue Search & Menus:** Search restaurants across platforms, inspect live menus, delivery fees, ETAs, and GeoJSON delivery polygons.
- **Household Preferences & Dietary Scoring:** Local SQLite `PreferenceStore` for favorites, blocked venues, dietary rules (e.g., vegetarian-friendly ranking), and local order history.
- **Two-Phase-Commit Checkout Gate (`food_checkout_prepare` → `food_checkout_commit`):**
  1. `food_checkout_prepare` creates a short-lived (default 5 min), single-use `confirm_token` locked to an exact NIS total.
  2. `food_checkout_commit` verifies the token, expiration, price tolerance (`±0.05 ₪`), and user confirmation quote before allowing submission.
- **Deterministic Venue Watcher (`food-watch`):** Polls a closed/busy restaurant until delivery opens for your coordinates, then triggers an optional CLI notification hook (`FOOD_NOTIFY_CMD`).

## Installation

Requires Python 3.12 or 3.13.

```bash
git clone https://github.com/Bucknot/israel-food-mcp.git
cd israel-food-mcp

# Using uv (recommended)
uv venv && source .venv/bin/activate
uv pip install -e ".[dev]"

# Or with standard pip
python3 -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
```

## Configuration

Copy `.env.example` and configure your coordinates and city:

```bash
cp .env.example .env
```

Key environment variables:
- `FOOD_MCP_DATA_DIR` — local directory for SQLite state and session tokens (default: `~/.config/food-mcp`, `0700` permissions)
- `FOOD_DEFAULT_LAT` / `FOOD_DEFAULT_LON` / `FOOD_DEFAULT_CITY` — default delivery location
- `FOOD_QUOTE_TTL_SECONDS` — checkout confirmation token TTL in seconds (default: `300`)
- `FOOD_PRICE_TOLERANCE_NIS` — max price drift allowed between quote and commit (default: `0.05`)
- `FOOD_NOTIFY_CMD` — optional CLI notification template for `food-watch`

## MCP Client Configuration

```json
{
  "mcpServers": {
    "food-mcp": {
      "command": "/path/to/israel-food-mcp/.venv/bin/food-serve",
      "env": {
        "FOOD_DEFAULT_LAT": "32.0853",
        "FOOD_DEFAULT_LON": "34.7818",
        "FOOD_DEFAULT_CITY": "Tel Aviv"
      }
    }
  }
}
```

## Companion Agent Skill

A reusable, agent-agnostic `SKILL.md` playbook is included at [`skills/food-ordering/SKILL.md`](skills/food-ordering/SKILL.md).

## Running Tests

```bash
# Offline unit tests (checkout gate, preferences, watcher)
pytest tests/test_checkout.py tests/test_preferences.py tests/test_watcher.py
```

## Security & Privacy

- All session tokens and household preferences are stored locally in `FOOD_MCP_DATA_DIR` (`0700`).
- Checkout commits require a valid, unexpired, single-use `confirm_token` from `food_checkout_prepare`.
- No personal data, addresses, or credentials are stored in the repository.

## License

MIT — see [LICENSE](LICENSE).
