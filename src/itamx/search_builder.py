"""Shared Matrix request construction helpers."""

from __future__ import annotations

import datetime as dt
from collections.abc import Callable

from itamx import airlines as airline_db
from itamx.client import PaxCount, Slice

AirlineResolvedCallback = Callable[[str, str], None]
AirlineUnresolvedCallback = Callable[[str], None]

# Longest raw routing-language string accepted per slice.
MAX_ROUTING_LENGTH = 200


def _preview(value: str) -> str:
    """Bounded repr of a rejected input for an error message."""
    return repr(value[:20] + "..." if len(value) > 20 else value)


def rbd_command(rbds: list[str] | None) -> str | None:
    """Convert RBD letters into Matrix's fare-class command line.

    A booking class (RBD) is one letter. Each code must be a single ASCII letter
    (case-insensitive; surrounding spaces and empty items are ignored): the codes are
    written into Matrix's command line, so anything else is rejected, never
    normalised.
    """
    if not rbds:
        return None
    codes = []
    for rbd in rbds:
        code = rbd.strip()
        if not code:
            continue
        if len(code) != 1 or not (code.isascii() and code.isalpha()):
            raise ValueError(
                f"booking code must be a single letter A-Z (got {_preview(rbd)})"
            )
        codes.append(code.upper())
    if not codes:
        return None
    return f"f bc={'|'.join(codes)}"


def raw_routing(value: str | None, name: str) -> str | None:
    """Check raw Matrix routing language for one slice; blank means no routing.

    The content is free-form routing language, but must be printable ASCII (no
    control characters, line breaks or invisible Unicode) and at most
    MAX_ROUTING_LENGTH characters. `name` is the argument named in the error.
    """
    if value is None:
        return None
    text = value.strip()
    if not text:
        return None
    if len(text) > MAX_ROUTING_LENGTH:
        raise ValueError(
            f"{name} must be at most {MAX_ROUTING_LENGTH} characters (got {len(text)})"
        )
    if not all(" " <= char <= "~" for char in text):
        raise ValueError(
            f"{name} must be printable ASCII routing language, without control "
            "characters or line breaks"
        )
    return text


def check_leg_dates(dates: list[str]) -> list[str]:
    """Parse multi-city leg dates (YYYY-MM-DD) and require travel order.

    Each leg must depart on or after the previous leg's date. Returns ISO dates.
    """
    parsed: list[dt.date] = []
    for number, value in enumerate(dates, start=1):
        try:
            date = dt.date.fromisoformat(value.strip())
        except ValueError:
            raise ValueError(
                f"leg {number} date must be YYYY-MM-DD (got {_preview(value)})"
            ) from None
        if parsed and date < parsed[-1]:
            raise ValueError(
                f"leg {number} date {date} is before leg {number - 1} ({parsed[-1]}); "
                "legs must be in travel order"
            )
        parsed.append(date)
    return [date.isoformat() for date in parsed]


def combine_commands(*cmds: str | None) -> str | None:
    parts = [cmd for cmd in cmds if cmd]
    return " ".join(parts) if parts else None


def resolve_airlines(
    tokens: list[str] | None,
    *,
    on_resolved: AirlineResolvedCallback | None = None,
    on_unresolved: AirlineUnresolvedCallback | None = None,
) -> list[str]:
    """Resolve airline names or codes into Matrix-ready IATA tokens."""
    out: list[str] = []
    for raw in tokens or []:
        token = raw.strip()
        if not token:
            continue
        resolved = airline_db.resolve(token)
        if resolved:
            out.append(resolved)
            if on_resolved and resolved != token.upper():
                on_resolved(token, resolved)
        else:
            if on_unresolved:
                on_unresolved(token)
            out.append(token.upper())
    return out


def build_routing(
    airlines: list[str] | None,
    via: str | None,
    *,
    strict_airline: bool = True,
    on_resolved: AirlineResolvedCallback | None = None,
    on_unresolved: AirlineUnresolvedCallback | None = None,
) -> str | None:
    """Compose Matrix RouteLanguage from airline and transit-airport filters."""
    airline_codes = resolve_airlines(
        airlines,
        on_resolved=on_resolved,
        on_unresolved=on_unresolved,
    )
    suffix = "+" if strict_airline else ""
    airline_token = None
    if airline_codes:
        airline_token = (
            f"{airline_codes[0]}{suffix}"
            if len(airline_codes) == 1
            else f"({'|'.join(airline_codes)}){suffix}"
        )

    via_token = via.strip().upper() if via else None
    if airline_token and via_token:
        return f"{airline_token} {via_token} {airline_token}"
    return airline_token or via_token


def build_pax_count(
    *,
    adults: int = 1,
    seniors: int = 0,
    youths: int = 0,
    children: int = 0,
    infants_seat: int = 0,
    infants_lap: int = 0,
) -> PaxCount:
    """Passenger mix; each lap infant needs an adult or senior to sit on."""
    if infants_lap > adults + seniors:
        raise ValueError(
            f"lap infants ({infants_lap}) cannot exceed adults plus seniors "
            f"({adults + seniors}): each lap infant travels on an adult's or senior's lap"
        )
    return PaxCount(
        adults=adults,
        seniors=seniors,
        youths=youths,
        children=children,
        infants_in_seat=infants_seat,
        infants_in_lap=infants_lap,
    )


def build_trip_slices(
    *,
    origin: str,
    destination: str,
    depart: str,
    ret: str | None = None,
    flex: int = 0,
    outbound_routing: str | None = None,
    return_routing: str | None = None,
    outbound_command: str | None = None,
    return_command: str | None = None,
    outbound_time_ranges: list[tuple[str, str]] | None = None,
    return_time_ranges: list[tuple[str, str]] | None = None,
    uppercase_codes: bool = False,
) -> list[Slice]:
    """Build one-way or round-trip Matrix slices."""
    out_origin = origin.upper() if uppercase_codes else origin
    out_destination = destination.upper() if uppercase_codes else destination
    slices = [
        Slice(
            origin=out_origin,
            destination=out_destination,
            date=depart,
            flex_minus=flex,
            flex_plus=flex,
            route_language=outbound_routing,
            command_line=outbound_command,
            time_ranges=outbound_time_ranges or [],
        )
    ]
    if ret:
        slices.append(
            Slice(
                origin=out_destination,
                destination=out_origin,
                date=ret,
                flex_minus=flex,
                flex_plus=flex,
                route_language=return_routing,
                command_line=return_command,
                time_ranges=return_time_ranges or [],
            )
        )
    return slices
