"""Pure input validation for search arguments."""

from __future__ import annotations

WEEKDAY_INDEX = {"MON": 0, "TUE": 1, "WED": 2, "THU": 3, "FRI": 4, "SAT": 5, "SUN": 6}


def parse_time_ranges(spec: str | None) -> list[tuple[str, str]]:
    """Parse time-window spec like '6-20' or '0-6,18-23' into HH:MM pairs."""
    if not spec:
        return []
    out: list[tuple[str, str]] = []
    for chunk in spec.split(","):
        chunk = chunk.strip()
        if not chunk:
            continue
        if "-" not in chunk:
            raise ValueError(f"Time range must be HH-HH (got {chunk!r})")
        start, end = chunk.split("-", 1)
        out.append((_to_hhmm(start), _to_hhmm(end)))
    return out


def parse_weekdays(spec: str) -> set[int] | None:
    tokens = [d.strip().upper() for d in spec.split(",") if d.strip()]
    if not tokens:
        return None
    invalid = [d for d in tokens if d not in WEEKDAY_INDEX]
    if invalid:
        valid = ", ".join(WEEKDAY_INDEX)
        raise ValueError(
            f"departure_weekdays must contain only {valid}; got {', '.join(invalid)}"
        )
    return {WEEKDAY_INDEX[d] for d in tokens}


def _to_hhmm(value: str) -> str:
    value = value.strip()
    if ":" in value:
        return value
    if value.isdigit():
        return f"{int(value):02d}:00"
    raise ValueError(f"Bad time {value!r}; expected HH or HH:MM")
