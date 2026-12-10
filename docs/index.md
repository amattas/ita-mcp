# ITA Matrix MCP

An MCP server that searches **ITA Matrix**, the fare engine behind much airfare research, through its JSON API. No browser automation and no scraping. It offers six read-only tools over STDIO (`python -m src.server`) or streamable HTTP with path-secret authentication (`python -m src.server_remote`), and can cache Matrix responses in PostgreSQL or in memory.

Use this documentation to:

- Install the server and connect an MCP client
- Configure environment variables, the HTTP transport and the cache
- Understand the path-secret authentication and its caveats
- See what each of the six MCP tools does
- Run the container image

## Features

- **Fixed-date search**: one-way, round trip or multi-city, with cabin, stops, airlines, connection airports, time windows, booking codes, date flexibility and passenger mix.
- **Cheapest dates**: one Matrix search per date in a range, run concurrently under a deadline.
- **Itinerary detail**: segments, booking classes and aircraft for one ranked result.
- **Lookups**: Matrix's city and airport autocomplete, and a bundled airline table (no network).
- **Optional cache** of Matrix search responses in PostgreSQL (or process memory); a database outage never fails a tool.
- **HTTP API** with dual-factor path authentication, a Host/Origin guard when keyless, and log redaction of the secret path.

## Out of scope

Booking, award availability, and anything that needs an account.

This project is not affiliated with Google, ITA Software or ITA Matrix. It started as a fork of [itamx](https://github.com/YogevKr/itamx) by YogevKr (MIT).

## Where to go next

- [Getting Started](getting-started.md): install, connect an MCP client, local development
- [Configuration](configuration.md): environment variables and the cache
- [Authentication](authentication.md): the path-secret scheme of the HTTP transport
- [MCP Tools](tools.md): the six tools and their shared parameters
- [Deployment](deployment.md): the container image and Compose file
- [API Reference](api.md): generated from the docstrings in `src/`

Design decisions are recorded in `DECISIONS.md` in the repository root. Conventions for contributors are in `CLAUDE.md`.
