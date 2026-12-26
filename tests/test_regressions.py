import unittest
from unittest import mock

from src.services.flights import (
    FlightDetailParams,
    FlightSearchParams,
    execute_flight_detail,
    execute_flight_search,
    price_float,
)
from src.services.matrix import MatrixClient, Slice, build_search_body
from src.services.request_options import SearchOptions
from src.services.validation import parse_weekdays


class RecordingClient(MatrixClient):
    def __init__(self) -> None:
        self.path = ""

    def _get_batch(self, path: str) -> dict:
        self.path = path
        return {"locations": []}


class RecordingPostClient(MatrixClient):
    def __init__(self) -> None:
        self.body = {}
        self.path = ""

    def _post_batch(self, body: dict, path: str) -> dict:
        self.body = body
        self.path = path
        return {"ok": True}


class RegressionTests(unittest.TestCase):
    def test_lookup_locations_url_encodes_partial_name(self) -> None:
        client = RecordingClient()

        self.assertEqual(client.lookup_locations("New York"), [])
        self.assertIn("New%20York", client.path)
        self.assertNotIn("New York", client.path)

    def test_price_float_reads_display_values(self) -> None:
        self.assertEqual(price_float("USD123.45"), 123.45)
        self.assertIsNone(price_float("bad"))

    def test_detail_preserves_search_input_knobs(self) -> None:
        client = RecordingPostClient()
        options = SearchOptions(
            cabin="BUSINESS",
            max_stops=0,
            sorts="duration",
            currency="ILS",
            sales_city="TLV",
        )

        self.assertEqual(
            client.detail(
                {"solutionSet": "set", "session": "session"},
                "solution",
                [Slice(origin="TLV", destination="SFO", date="2026-05-18")],
                **options.detail_kwargs(),
            ),
            {"ok": True},
        )

        inputs = client.body["inputs"]
        self.assertEqual(client.path, "/v1/summarize")
        self.assertEqual(inputs["cabin"], "BUSINESS")
        self.assertEqual(inputs["maxLegsRelativeToMin"], 0)
        self.assertEqual(inputs["sorts"], "duration")
        self.assertEqual(inputs["currency"], "ILS")
        self.assertEqual(inputs["salesCity"], "TLV")

    def test_request_inputs_omit_fields_matrix_rejects(self) -> None:
        # Matrix validates `inputs` strictly: since 2026-12 it answers
        # "Unknown name "internalUser" at 'inputs': Cannot find field." to both
        # /v1/search and /v1/summarize when the field is present.
        slices = [Slice(origin="TLV", destination="SFO", date="2026-05-18")]
        client = RecordingPostClient()
        client.detail({"solutionSet": "set", "session": "s"}, "sol", slices)
        bodies = {
            "/v1/search": build_search_body(slices),
            "/v1/summarize": client.body,
        }
        for path, body in bodies.items():
            with self.subTest(path=path):
                self.assertNotIn("internalUser", body["inputs"])

    def test_sort_maps_to_matrix_wire_value(self) -> None:
        # Matrix accepts only "default" and "duration"; any other value makes it
        # return an input error instead of solutions.
        slices = [Slice(origin="TLV", destination="SFO", date="2026-05-18")]
        cases = {
            "default": "default",
            "price": "default",
            "duration": "duration",
            "departureTime": "default",
            "arrivalTime": "default",
        }
        for public, wire in cases.items():
            with self.subTest(sort=public):
                self.assertEqual(
                    build_search_body(slices, sorts=public)["inputs"]["sorts"], wire
                )
                client = RecordingPostClient()
                client.detail(
                    {"solutionSet": "set", "session": "s"}, "sol", slices, sorts=public
                )
                self.assertEqual(client.body["inputs"]["sorts"], wire)

        with self.assertRaises(ValueError) as ctx:
            build_search_body(slices, sorts="bogus")
        self.assertIn("bogus", str(ctx.exception))

    def test_search_honours_sort_order(self) -> None:
        def solution(sol_id, price, duration, departure, arrival):
            return {
                "id": sol_id,
                "displayTotal": f"USD{price}.00",
                "itinerary": {
                    "carriers": [{"code": "LY"}],
                    "slices": [
                        {
                            "origin": {"code": "TLV"},
                            "destination": {"code": "SFO"},
                            "departure": f"2026-05-18T{departure}",
                            "arrival": f"2026-05-18T{arrival}",
                            "duration": duration,
                            "flights": ["LY5"],
                        }
                    ],
                },
            }

        # Matrix's own order is cheapest-first.
        raw = {
            "solutionSet": "set",
            "session": "s",
            "solutionList": {
                "solutions": [
                    solution("A", 100, 600, "12:00", "08:00"),
                    solution("C", 200, 700, "09:00", "07:00"),
                    solution("B", 300, 200, "06:00", "10:00"),
                ]
            },
        }
        expected = {
            "default": ["A", "C", "B"],
            "price": ["A", "C", "B"],
            "duration": ["B", "A", "C"],
            "departureTime": ["B", "C", "A"],
            "arrivalTime": ["C", "A", "B"],
        }
        trip = {"source": "TLV", "destination": "SFO", "depart_date": "2026-05-18"}
        for sort, order in expected.items():
            with (
                self.subTest(sort=sort),
                mock.patch.object(MatrixClient, "search", return_value=raw),
                mock.patch.object(
                    MatrixClient, "detail", return_value={"bookingDetails": {}}
                ) as detail,
            ):
                result = execute_flight_search(FlightSearchParams(**trip, sort=sort))
                self.assertEqual([s["id"] for s in result["solutions"]], order)
                # Rank 1 expands the top row of the requested order.
                execute_flight_detail(FlightDetailParams(**trip, sort=sort, rank=1))
                self.assertEqual(detail.call_args.args[1], order[0])

    def test_search_options_share_search_and_detail_values(self) -> None:
        options = SearchOptions(
            cabin="FIRST",
            max_stops=2,
            page_size=25,
            sorts="price",
            currency="USD",
            sales_city="NYC",
        )

        self.assertEqual(
            options.search_kwargs(),
            {
                "cabin": "FIRST",
                "max_stops": 2,
                "page_size": 25,
                "change_of_airport": True,
                "currency": "USD",
                "sales_city": "NYC",
                "sorts": "price",
            },
        )
        self.assertEqual(
            options.detail_kwargs(),
            {
                "cabin": "FIRST",
                "max_stops": 2,
                "change_of_airport": True,
                "currency": "USD",
                "sales_city": "NYC",
                "sorts": "price",
            },
        )

    def test_parse_weekdays_accepts_known_values(self) -> None:
        self.assertEqual(parse_weekdays("sun, MON"), {6, 0})
        self.assertIsNone(parse_weekdays(""))

    def test_parse_weekdays_rejects_unknown_values(self) -> None:
        with self.assertRaises(ValueError) as ctx:
            parse_weekdays("FUNDAY")
        self.assertIn("FUNDAY", str(ctx.exception))
