import threading
import time
import unittest

from itamx.mcp.service import (
    DateSearchParams,
    FlightDetailParams,
    FlightSearchParams,
    LookupParams,
    _execute_date_search,
    _execute_flight_detail,
    _execute_flight_search,
    _execute_location_lookup,
)


def _raw_response(price: str = "USD123.45", date: str = "2099-01-01") -> dict:
    return {
        "solutionCount": 1,
        "solutionSet": "fixture-set",
        "session": "fixture-session",
        "solutionList": {
            "solutions": [
                {
                    "id": "solution-1",
                    "displayTotal": price,
                    "itinerary": {
                        "carriers": [{"code": "ZZ"}],
                        "slices": [
                            {
                                "origin": {"code": "SRC"},
                                "destination": {"code": "DST"},
                                "departure": f"{date}T08:00:00",
                                "arrival": f"{date}T10:00:00",
                                "flights": ["ZZ1"],
                                "cabins": ["COACH"],
                                "duration": 120,
                            }
                        ],
                    },
                }
            ]
        },
    }


def _two_solution_response(date: str) -> dict:
    """Matrix order (cheapest first): a cheap long itinerary, then a dear short one.

    Date -02 is cheapest on either pick; -01 is next for the cheap pick, -03 for the short one.
    """
    cheap_price = {"-01": "USD150.00", "-02": "USD100.00", "-03": "USD200.00"}[
        date[-3:]
    ]
    short_price = {"-01": "USD950.00", "-02": "USD900.00", "-03": "USD920.00"}[
        date[-3:]
    ]
    short_minutes = {"-01": 90, "-02": 80, "-03": 60}[date[-3:]]
    raw = _raw_response(price=cheap_price, date=date)
    cheap = raw["solutionList"]["solutions"][0]
    cheap["id"] = "cheap"
    cheap["itinerary"]["slices"][0]["duration"] = 600
    short = _raw_response(price=short_price, date=date)["solutionList"]["solutions"][0]
    short["id"] = "short"
    short["itinerary"]["slices"][0]["duration"] = short_minutes
    raw["solutionList"]["solutions"].append(short)
    return raw


class FakeMatrixClient:
    def __init__(self) -> None:
        self.detail_calls = []
        self.search_calls = []
        self.lookup_calls = []

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return None

    def search(self, slices, *, pax, **kwargs):
        self.search_calls.append({"slices": slices, "pax": pax, "kwargs": kwargs})
        price = "USD100.00" if slices[0].date.endswith("-02") else "USD200.00"
        return _raw_response(price=price, date=slices[0].date)

    def lookup_locations(self, query: str, *, page_size: int):
        self.lookup_calls.append({"query": query, "page_size": page_size})
        return [{"code": "SRC", "displayName": query}]

    def detail(self, search_response, solution_id, slices, *, pax=None, **kwargs):
        self.detail_calls.append(
            {
                "search_response": search_response,
                "solution_id": solution_id,
                "slices": slices,
                "pax": pax,
                "kwargs": kwargs,
            }
        )
        return {
            "bookingDetails": {
                "itinerary": {
                    "slices": [
                        {
                            "origin": {"code": "SRC"},
                            "destination": {"code": "DST"},
                            "departure": "2099-01-01T08:00:00",
                            "arrival": "2099-01-01T10:00:00",
                            "segments": [
                                {
                                    "carrier": {"code": "ZZ"},
                                    "flight": {"number": "1"},
                                    "origin": {"code": "SRC"},
                                    "destination": {"code": "DST"},
                                    "departure": "2099-01-01T08:00:00",
                                    "arrival": "2099-01-01T10:00:00",
                                    "duration": 120,
                                    "bookingInfos": [
                                        {"bookingCode": "Y", "cabin": "COACH"},
                                    ],
                                    "legs": [
                                        {"aircraft": {"shortName": "Test Jet"}},
                                    ],
                                }
                            ],
                        }
                    ]
                }
            }
        }


class MCPServiceTests(unittest.TestCase):
    def test_flight_search_serializes_solution_and_options(self) -> None:
        created = []

        def factory():
            client = FakeMatrixClient()
            created.append(client)
            return client

        result = _execute_flight_search(
            FlightSearchParams(
                source="src",
                destination="dst",
                depart_date="2099-01-01",
                return_date="2099-01-08",
                cabin="BUSINESS",
                max_stops=0,
                airlines=["ZZ"],
                via="hub",
                limit=5,
            ),
            client_factory=factory,
        )

        self.assertTrue(result["success"])
        self.assertEqual(result["trip_type"], "ROUND_TRIP")
        self.assertEqual(result["solutions"][0]["price"], "USD200.00")

        call = created[0].search_calls[0]
        self.assertEqual(call["kwargs"]["cabin"], "BUSINESS")
        self.assertEqual(call["kwargs"]["max_stops"], 0)
        self.assertEqual(call["slices"][0].origin, "SRC")
        self.assertEqual(call["slices"][1].destination, "SRC")
        self.assertIn("HUB", call["slices"][0].route_language)

    def test_time_sorts_request_a_wider_page_than_limit(self) -> None:
        # Matrix cannot order by time, so the client-side sort needs more than
        # the cheapest `limit` solutions to choose from: always the same page,
        # whatever the limit, so show_flight_details ranks the same list.
        for sort, page_size in (
            ("default", 5),
            ("price", 5),
            ("duration", 5),
            ("departureTime", 100),
            ("arrivalTime", 100),
        ):
            with self.subTest(sort=sort):
                client = FakeMatrixClient()
                result = _execute_flight_search(
                    FlightSearchParams(
                        source="SRC",
                        destination="DST",
                        depart_date="2099-01-01",
                        sort=sort,
                        limit=5,
                    ),
                    client_factory=lambda client=client: client,
                )
                self.assertTrue(result["success"], result)
                self.assertEqual(
                    client.search_calls[0]["kwargs"]["page_size"], page_size
                )

    def test_date_search_sweeps_concurrently_cheapest_first(self) -> None:
        # The barrier only opens when all three dates are in flight at once, so
        # a sequential sweep fails every date. The cheapest date (-02) answers
        # last, so the order cannot come from completion order.
        for sort, picked in (
            ("default", "cheap"),
            ("price", "cheap"),
            ("duration", "short"),
        ):
            with self.subTest(sort=sort):
                barrier = threading.Barrier(3, timeout=2)

                class ConcurrentClient(FakeMatrixClient):
                    gate = barrier

                    def search(self, slices, *, pax, **kwargs):
                        self.gate.wait()
                        if slices[0].date.endswith("-02"):
                            time.sleep(0.05)
                        return _two_solution_response(slices[0].date)

                result = _execute_date_search(
                    DateSearchParams(
                        source="SRC",
                        destination="DST",
                        start_date="2099-01-01",
                        end_date="2099-01-03",
                        duration_days=3,
                        sort=sort,
                        limit=2,
                    ),
                    client_factory=ConcurrentClient,
                )

                self.assertTrue(result["success"], result)
                self.assertTrue(result["complete"])
                self.assertEqual(result["pending_dates"], [])
                self.assertEqual(result["failed_dates"], [])
                self.assertEqual(result["trip_type"], "ROUND_TRIP")
                self.assertEqual(result["count"], 2)
                self.assertEqual(
                    [item["depart_date"] for item in result["dates"]],
                    ["2099-01-02", "2099-01-01"]
                    if picked == "cheap"
                    else ["2099-01-02", "2099-01-03"],
                )
                self.assertTrue(
                    all(item["solution"]["id"] == picked for item in result["dates"])
                )

    def test_date_search_returns_partial_result_at_deadline(self) -> None:
        release = threading.Event()
        clients = []

        class SlowClient(FakeMatrixClient):
            def __init__(self) -> None:
                super().__init__()
                self.closed = False
                self.used_after_close = False
                clients.append(self)

            def __exit__(self, *_):
                self.closed = True

            def search(self, slices, *, pax, **kwargs):
                date = slices[0].date
                if date.endswith("-01"):
                    release.wait(5)
                if date.endswith("-03"):
                    raise RuntimeError("upstream exploded")
                self.used_after_close = self.closed
                return super().search(slices, pax=pax, **kwargs)

        started = time.monotonic()
        try:
            result = _execute_date_search(
                DateSearchParams(
                    source="SRC",
                    destination="DST",
                    start_date="2099-01-01",
                    end_date="2099-01-03",
                ),
                client_factory=SlowClient,
                deadline_seconds=0.2,
            )
            elapsed = time.monotonic() - started
        finally:
            release.set()

        self.assertLess(elapsed, 1.0)
        self.assertTrue(result["success"], result)
        self.assertFalse(result["complete"])
        self.assertEqual(result["pending_dates"], ["2099-01-01"])
        self.assertEqual(
            result["failed_dates"],
            [{"date": "2099-01-03", "error": "upstream exploded"}],
        )
        self.assertEqual(
            [item["depart_date"] for item in result["dates"]], ["2099-01-02"]
        )

        # The straggler finishes on its own client, which is closed only after use.
        for _ in range(100):
            if all(client.closed for client in clients):
                break
            time.sleep(0.01)
        self.assertTrue(all(client.closed for client in clients))
        self.assertFalse(any(client.used_after_close for client in clients))

    def test_date_search_with_expired_deadline_reports_every_date_pending(self) -> None:
        # A date skipped because the deadline passed is pending, never "no fare".
        created = []

        def factory():
            client = FakeMatrixClient()
            created.append(client)
            return client

        result = _execute_date_search(
            DateSearchParams(
                source="SRC",
                destination="DST",
                start_date="2099-01-01",
                end_date="2099-01-03",
            ),
            client_factory=factory,
            deadline_seconds=0,
        )

        self.assertTrue(result["success"], result)
        self.assertFalse(result["complete"])
        self.assertEqual(
            result["pending_dates"], ["2099-01-01", "2099-01-02", "2099-01-03"]
        )
        self.assertEqual(result["count"], 0)
        self.assertEqual(created, [])

    def test_location_lookup_uses_requested_limit(self) -> None:
        created = []

        def factory():
            client = FakeMatrixClient()
            created.append(client)
            return client

        result = _execute_location_lookup(
            LookupParams(query="source", limit=7),
            client_factory=factory,
        )

        self.assertTrue(result["success"])
        self.assertEqual(created[0].lookup_calls[0]["page_size"], 7)
        self.assertEqual(result["locations"][0]["code"], "SRC")

    def test_flight_detail_fetches_booking_details(self) -> None:
        created = []

        def factory():
            client = FakeMatrixClient()
            created.append(client)
            return client

        result = _execute_flight_detail(
            FlightDetailParams(
                source="SRC",
                destination="DST",
                depart_date="2099-01-01",
                rank=1,
            ),
            client_factory=factory,
        )

        self.assertTrue(result["success"])
        self.assertEqual(result["solution"]["id"], "solution-1")
        self.assertEqual(
            result["detail"]["slices"][0]["segments"][0]["booking_codes"], ["Y"]
        )
        self.assertEqual(
            result["detail"]["slices"][0]["segments"][0]["aircraft"], "Test Jet"
        )
        self.assertEqual(created[0].detail_calls[0]["solution_id"], "solution-1")

    def test_invalid_sort_is_reported_as_tool_error(self) -> None:
        result = _execute_flight_search(
            FlightSearchParams(
                source="SRC",
                destination="DST",
                depart_date="2099-01-01",
                sort="bogus",
            ),
            client_factory=FakeMatrixClient,
        )

        self.assertFalse(result["success"])
        self.assertIn("sort must be", result["error"])

        # Date search keeps one solution per date, so time orderings are rejected.
        for sort in ("departureTime", "arrivalTime", "bogus"):
            with self.subTest(sort=sort):
                result = _execute_date_search(
                    DateSearchParams(
                        source="SRC",
                        destination="DST",
                        start_date="2099-01-01",
                        end_date="2099-01-01",
                        sort=sort,
                    ),
                    client_factory=FakeMatrixClient,
                )
                self.assertFalse(result["success"])
                self.assertIn(
                    "search_dates sort must be one of default, duration, price",
                    result["error"],
                )

        # A malformed time window fails validation up front, even with no time left.
        created = []
        result = _execute_date_search(
            DateSearchParams(
                source="SRC",
                destination="DST",
                start_date="2099-01-01",
                end_date="2099-01-03",
                outbound_time="morning",
            ),
            client_factory=lambda: created.append(1) or FakeMatrixClient(),
            deadline_seconds=0,
        )
        self.assertFalse(result["success"])
        self.assertIn("Time range must be HH-HH", result["error"])
        self.assertEqual(created, [])


if __name__ == "__main__":
    unittest.main()
