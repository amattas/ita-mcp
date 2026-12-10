# Decisions

Project-specific decisions, newest first. Treat each as final unless superseded here.

## 2026-12-09: Inbound HTTP auth is the sibling path-secret scheme

- **Decision:** `itamx-mcp-http` authenticates with the path-secret scheme used by the
  sibling MCP servers, in its obsidian-mcp variant: MCP is served only at
  `/app/{MCP_API_KEY}/{sha256_hex(MD5_SALT + MCP_API_KEY)}/mcp`, with `/app/health`
  public.
- Without a key, fastmcp's `HostOriginGuardMiddleware` (`mode="strict"`) wraps the
  whole app, inside only the security-headers middleware, and the MCP app's own
  guard is off (`host_origin_protection=False`), so `/app/health` and the 404 handler
  are covered too. With a key there is no guard (a reverse proxy forwards the public
  `Host`) and health is public. This whole-app keyless guard is the fleet standard,
  shared with the sibling servers.
- **Rejected:** OAuth.

## 2026-12-09: Without MCP_API_KEY, HTTP serves only on loopback

- **Decision:** with `MCP_API_KEY` unset, the HTTP server serves unauthenticated
  `/mcp` on a loopback address only and refuses to start on any other bind host.
- This is deliberately stricter than the calendar, homeassistant and obsidian-mcp
  servers.

## 2026-12-09: MCP stack aligned with the sibling servers

- **Decision:** the `mcp` extra uses `fastmcp>=4.2.7` with FastAPI for the HTTP
  transport, as the sibling servers do. The Python floor stays `>=3.12`.
- The floor is 4.2.7, shared by all four sibling servers, because the keyless
  Host/Origin guard relies on `host_origin_protection`, confirmed on 4.2.7 but not
  on 4.1.3.

## 2026-12-09: MCP tool scope

- **Decision:** the MCP server exposes flight, date, multi-city, detail, location and
  airline search only.
- **Excluded:** the El Al award tools (need a login session), `watch` (shells out to a
  command) and cache clearing (not read-only). They remain CLI-only.

## 2026-11-22: Point of sale is a caller argument, not a configured default

Matrix prices from the origin's point of sale when no `salesCity` is sent, so a
KEF or CDG origin returns ISK or EUR fares.

- **Decision:** keep `sales_city` and `currency` as optional caller arguments. The
  MCP tool descriptions say that Matrix defaults the point of sale to the origin, so
  the model passes `sales_city` itself when it wants home-market pricing.
- **Rejected:** `ITAMX_SALES_CITY` / `ITAMX_CURRENCY` environment defaults, and any
  hardcoded default city.

## 2026-11-22: MCP `search_dates` sweeps dates concurrently under a deadline

`search_dates` issued one sequential Matrix request per date with a 90s per-request
timeout and no overall bound, so long ranges outlived the MCP client's tool timeout.

- **Decision:** run the per-date requests concurrently and enforce an overall
  deadline. When the deadline passes, return the dates that finished and mark the
  result incomplete rather than failing the whole call.
