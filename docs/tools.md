# MCP Tools

All six tools are read-only. Every tool except `search_airlines` queries Matrix live, roughly 15-60 s per query.

| Tool | Purpose |
|---|---|
| `search_flights` | Price one-way or round-trip itineraries on fixed dates |
| `show_flight_details` | Expand one `search_flights` result (by 1-based `rank`) into segments, booking classes and aircraft |
| `search_dates` | Find the cheapest departure dates in a range (one Matrix search per date, about 60 s deadline) |
| `search_multi_city` | Price a multi-city or open-jaw itinerary of 2 to 6 legs in travel order (Matrix's own limit is undocumented; 6 is enforced) |
| `search_locations` | Look up IATA city and airport codes by name (Matrix autocomplete) |
| `search_airlines` | Resolve airline names to IATA codes from the bundled table (no network) |

## Shared parameters

Parameters shared by the search tools have the same meaning everywhere:

| Parameter | Tools | Notes |
|---|---|---|
| `source`, `destination` | flights, details, dates | IATA airport or city code; comma-separate several (`JFK,EWR`) |
| `cabin` | all searches | `COACH`, `PREMIUM_COACH`, `BUSINESS`, `FIRST` (case-insensitive) |
| `max_stops` | all searches | Extra stops beyond the route minimum; `0` = minimum-stop only |
| `airlines`, `via` | flights, details, dates (`airlines` also multi-city) | Carrier codes or names; connection airport for both directions |
| `outbound_routing`, `return_routing` | flights, details | Raw Matrix routing language for one slice; replaces the routing built from `airlines`/`via` for that slice; `max_stops` and `booking_codes` still apply. Printable ASCII, at most 200 characters, no line breaks; blank means none |
| `outbound_time`, `return_time` | flights, details, dates | Departure windows, `6-12` or `0-6,18-23` |
| `booking_codes` | flights, details, dates | Booking classes (RBDs) applied to every slice, one letter A-Z each, e.g. `["Y"]` |
| `flex_days` | flights, details | ± days around each date (0-7) |
| `max_duration_hours` | flights, details | Local post-filter on total itinerary time over the first 100 solutions Matrix returns; applied before `limit` and `rank` |
| `adults`, `seniors`, `youths`, `children`, `infants_in_seat`, `infants_in_lap` | all searches | Passenger mix (adults 1-9, others 0-9); `infants_in_lap` at most `adults + seniors` |
| `sales_city`, `currency` | all searches | Point of sale and display currency (see below) |
| `sort` | all searches | `price`/`default` (cheapest first), `duration`, `departureTime`, `arrivalTime` (the time sorts order the 100 cheapest solutions locally); `search_dates` accepts only the first three |

Arguments outside the published schema are rejected before the tool runs.

## Conventions

The server also states these in its MCP `instructions`.

- **Point of sale.** Matrix prices from the origin's market unless `sales_city` is passed, so a KEF origin is priced in ISK. Pass the traveller's home city for home-market fares; `currency` only changes the display currency.
- **Expanding a result.** `show_flight_details` re-runs the search, so call it with exactly the arguments of the `search_flights` call whose result you are expanding (its `limit` does not matter): `rank` N is that search's Nth solution for any limit. Time sorts and `max_duration_hours` always work over the same first 100 solutions Matrix returns, so they can return fewer than `limit` even when Matrix has more matches. Each call is a live search unless the Redis cache answers it (see [Configuration](configuration.md#redis-cache-and-the-matrix-web-key)): if Matrix's results change between the two calls, the rank can land on another itinerary.
- **Results.** `price` is a display string such as `USD309.50`; `price_value` is the number. Durations are minutes; departure and arrival are local timestamps. `total_count` is Matrix's count before `limit` and local filters.
- **Errors.** Tools return `success: false` with an `error` message instead of raising. `success: true` with zero solutions means nothing matched. `search_dates` returns partial results with `complete: false` and `pending_dates` when its deadline passes; `failed_dates` lists dates whose search errored.

## Resources and prompts

- `resource://itamx-mcp/configuration` lists the registered tools and the accepted cabins and sorts. The URI keeps its original name so existing clients keep working.
- `search-direct-flight` and `find-budget-window` are prompt templates for a nonstop search and a cheapest-dates search.
