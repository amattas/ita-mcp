# ITA Matrix MCP

`itamx` searches **ITA Matrix**, the fare engine behind much airfare research, through its JSON API. No browser automation and no scraping. It ships as:

- a CLI, `itamx` (search, flexible dates, multi-city, lookups, a watch loop, El Al award search);
- a Model Context Protocol (MCP) server with six read-only tools, over STDIO (`itamx-mcp`) or streamable HTTP with path-secret authentication (`itamx-mcp-http`);
- a Python library (`itamx.client.MatrixClient` and the shared services in `itamx.core`).

Use this documentation to:

- Install the package and connect an MCP client
- Configure environment variables and the HTTP transport
- Understand the path-secret authentication and its caveats
- See what each of the six MCP tools does
- Run the container image

## Features

- **Fixed-date search**: one-way, round trip or multi-city, with cabin, stops, airlines, connection airports, time windows, booking codes, date flexibility and passenger mix.
- **Cheapest dates**: one Matrix search per date in a range, run concurrently under a deadline.
- **Itinerary detail**: segments, booking classes and aircraft for one ranked result.
- **Lookups**: Matrix's city and airport autocomplete, and a bundled airline table (no network).
- **HTTP API** with dual-factor path authentication, a Host/Origin guard when keyless, and log redaction of the secret path.

## Out of scope

Booking, award availability over MCP, and anything that needs an account. The El Al award commands, `watch` and cache management are CLI-only.

`itamx` is not affiliated with Google, ITA Software or ITA Matrix.

## Where to go next

- [Getting Started](getting-started.md): install, the CLI, the MCP server, local development
- [Configuration](configuration.md): environment variables and caches
- [Authentication](authentication.md): the path-secret scheme of the HTTP transport
- [MCP Tools](tools.md): the six tools and their shared parameters
- [Deployment](deployment.md): the container image and Compose file
- [API Reference](api.md): generated from the docstrings in `src/itamx/`

Design decisions are recorded in `DECISIONS.md` in the repository root. Conventions for contributors are in `CLAUDE.md`.
