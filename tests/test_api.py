import threading
import time
from unittest import mock

from django.core.cache import cache
from django.test import SimpleTestCase, TestCase
from rest_framework.test import APIClient

from routing.services.geocoder import Location
from routing.services.planner import plan_route
from routing.services.providers import NoRouteError, OSRMProvider, Route, RoutingError
from routing.services.station_index import get_station_index, reset_station_index
from stations.models import TruckStop


class FakeProvider:
    """Straight road along 39N from Colorado to Missouri (~700 miles). Counts calls."""

    calls = 0

    def route(self, start, finish):
        FakeProvider.calls += 1
        coords = [(39.0, -104.0 + i * 0.5) for i in range(27)]  # -104 .. -91
        return Route(coords, distance_miles=700.0, duration_seconds=700 / 60 * 3600, provider="fake")


def stop(opis_id, lng, price):
    return TruckStop(opis_id=opis_id, name=f"Stop {opis_id}", address="I-70", city="X", state="KS",
                     retail_price=price, lat=39.0, lng=lng, geocode_source="place")


class RouteApiTests(TestCase):
    def setUp(self):
        cache.clear()
        TruckStop.objects.bulk_create([stop(1, -101.0, "3.50"), stop(2, -99.0, "3.10"), stop(3, -96.0, "3.90")])
        reset_station_index()
        FakeProvider.calls = 0
        patcher = mock.patch("routing.services.planner.get_provider", return_value=FakeProvider())
        patcher.start()
        self.addCleanup(patcher.stop)
        self.client = APIClient()

    def post(self, **body):
        body.setdefault("start", "39.0,-104.0")
        body.setdefault("finish", "39.0,-91.0")
        return self.client.post("/api/v1/route/", body, format="json")

    def test_returns_plan_with_one_routing_call(self):
        resp = self.post()
        self.assertEqual(resp.status_code, 200, resp.content)
        data = resp.json()
        self.assertEqual(data["summary"]["routing_calls"], 1)
        self.assertEqual(data["summary"]["fuel_stops"], 1)
        self.assertEqual(data["fuel_stops"][0]["opis_id"], 2)          # the cheapest one in range
        # 700 miles on a 500-mile tank: 200 miles to buy, plus the 25-mile reserve.
        self.assertAlmostEqual(data["summary"]["total_fuel_cost"], 22.5 * 3.10, places=2)
        self.assertEqual(data["summary"]["reserve_miles"], 25)
        self.assertEqual(data["summary"]["fuel_left_at_finish_miles"], 25)
        self.assertEqual(data["summary"]["lowest_fuel_miles"], 25)
        self.assertEqual(data["route"]["type"], "FeatureCollection")

    def test_without_a_reserve_the_plan_runs_down_to_empty(self):
        data = self.post(reserve_miles=0).json()
        self.assertAlmostEqual(data["summary"]["total_fuel_cost"], 20 * 3.10, places=2)
        self.assertEqual(data["summary"]["fuel_left_at_finish_miles"], 0)
        self.assertEqual(data["summary"]["lowest_fuel_miles"], 0)
        self.assertIn("reserve_miles=0", data["map_url"])              # the map shows this same plan

    def test_station_off_the_route_costs_the_way_there_and_back(self):
        TruckStop.objects.filter(opis_id__in=[1, 2, 3]).delete()
        # 6 miles north of the road, about 270 miles in.
        TruckStop.objects.create(opis_id=8, name="Off route", address="US-36", city="Y", state="KS",
                                 retail_price="3.00", lat=39.087, lng=-99.0, geocode_source="place")
        reset_station_index()
        data = self.post().json()
        stop = data["fuel_stops"][0]
        self.assertAlmostEqual(stop["offset_miles"], 6.0, delta=0.1)
        self.assertAlmostEqual(stop["detour_miles"], 2 * 6.0 * 1.3, delta=0.3)     # there and back, by road
        # Fuel at the pump = full tank - road miles - the way in.
        self.assertAlmostEqual(stop["arrive_fuel_miles"], 500 - stop["mile_marker"] - stop["detour_miles"] / 2,
                               places=1)
        summary = data["summary"]
        self.assertAlmostEqual(summary["miles_driven"], summary["distance_miles"] + stop["detour_miles"], places=1)
        self.assertAlmostEqual(summary["gallons_bought"],
                               (summary["miles_driven"] + 25 - 500) / 10, places=2)

    def test_trip_that_only_works_on_the_reserve_says_so(self):
        # 170 miles of fuel reaches the first station (about mile 161) only by using the reserve.
        body = self.post(start_fuel_miles=170).json()
        self.assertEqual(body["error"], "no_feasible_plan")
        self.assertIn("25 miles kept in reserve", body["detail"])
        self.assertIn("only by using its 25-mile reserve", body["detail"])
        self.assertEqual(body["try"]["reserve_miles"], 0)
        self.assertEqual(self.post(start_fuel_miles=170, reserve_miles=0).status_code, 200)

    def test_reports_the_cheapest_possible_plan_for_comparison(self):
        # The comparison fields must be exactly what a stop_cost_usd=0 request returns,
        # and the cheapest plan can never cost more than the default one.
        default = self.post().json()["summary"]
        cheapest = self.post(stop_cost_usd=0).json()["summary"]
        self.assertEqual(default["cheapest_possible_cost"], cheapest["total_fuel_cost"])
        self.assertEqual(default["cheapest_possible_stops"], cheapest["fuel_stops"])
        self.assertLessEqual(cheapest["total_fuel_cost"], default["total_fuel_cost"])
        self.assertAlmostEqual(default["avg_price_per_gallon"], 3.10, places=3)

    def test_map_url_keeps_the_options(self):
        data = self.post(start_fuel_miles=250, stop_cost_usd=0).json()
        self.assertIn("start_fuel_miles=250", data["map_url"])
        self.assertIn("stop_cost_usd=0", data["map_url"])
        self.assertNotIn("stop_cost_usd", self.post().json()["map_url"])
        page = self.client.get(data["map_url"])
        self.assertEqual(page.status_code, 200)

    def test_low_start_fuel_is_explained(self):
        resp = self.post(start_fuel_miles=20)
        self.assertEqual(resp.status_code, 422)
        body = resp.json()
        self.assertIn("starts with 20 miles of fuel", body["detail"])
        # ... and it says how much fuel would be enough, which then really works.
        enough = body["try"]["start_fuel_miles"]
        self.assertIn(f"at least {enough:g} miles of fuel", body["detail"])
        # Enough = the road to the first station plus the 25 miles the plan keeps in reserve.
        self.assertEqual(body["gap"], {"from_mile": 0.0, "to_mile": enough - 25})
        self.assertIn("25 miles kept in reserve", body["detail"])
        self.assertEqual(self.post(start_fuel_miles=enough).status_code, 200)
        self.assertEqual(self.post(start_fuel_miles=enough - 0.1).status_code, 422)
        # The route is included, with the stretch that cannot be crossed as its own line.
        kinds = [f["properties"]["kind"] for f in body["route"]["features"]]
        self.assertEqual(kinds, ["route", "start", "finish", "gap"])
        self.assertEqual(FakeProvider.calls, 1)                        # retries reuse the cached route

    def test_gap_that_a_wider_corridor_closes(self):
        TruckStop.objects.filter(opis_id__in=[2, 3]).delete()
        # 12 miles north of the road: outside the default 10-mile corridor, inside 15.
        TruckStop.objects.create(opis_id=9, name="Off route", address="US-36", city="Y", state="KS",
                                 retail_price="3.20", lat=39.174, lng=-96.0, geocode_source="place")
        reset_station_index()
        resp = self.post()
        self.assertEqual(resp.status_code, 422)
        self.assertEqual(resp.json()["try"], {"corridor_miles": 15.0})
        self.assertIn("corridor_miles=15", resp.json()["detail"])
        self.assertEqual(self.post(corridor_miles=15).status_code, 200)

    def test_impossible_trip_page_offers_retries(self):
        page = self.client.get("/api/v1/route/map/", {"start": "39.0,-104.0", "finish": "39.0,-91.0",
                                                      "start_fuel_miles": "20"})
        self.assertEqual(page.status_code, 422)
        self.assertContains(page, "Try instead", status_code=422)
        self.assertContains(page, "Start with ", status_code=422)
        self.assertContains(page, '"kind": "gap"', status_code=422)

    def test_repeat_request_is_cached(self):
        self.post()
        again = self.post().json()
        self.assertTrue(again["summary"]["cached"])
        self.assertEqual(FakeProvider.calls, 1)

    def test_changing_options_reuses_the_route(self):
        self.post()
        other = self.post(start_fuel_miles=250, stop_cost_usd=0).json()
        self.assertEqual(other["summary"]["routing_calls"], 0)
        self.assertEqual(FakeProvider.calls, 1)

    def test_get_and_map(self):
        resp = self.client.get("/api/v1/route/", {"start": "39.0,-104.0", "finish": "39.0,-91.0"})
        self.assertEqual(resp.status_code, 200)
        # Blank optional fields (as an empty HTML form sends them) are ignored.
        page = self.client.get("/api/v1/route/map/", {"start": "39.0,-104.0", "finish": "39.0,-91.0",
                                                      "start_fuel_miles": "", "stop_cost_usd": ""})
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "leaflet")

    def test_bad_inputs(self):
        self.assertEqual(self.post(start="").status_code, 400)
        resp = self.post(start="Atlantis, ZZ")
        self.assertEqual(resp.status_code, 400)
        self.assertEqual(resp.json()["field"], "start")
        self.assertEqual(self.post(start_fuel_miles=900).status_code, 400)

    def test_unknown_place_suggests_alternatives(self):
        resp = self.post(start="New York, RI")
        self.assertEqual(resp.status_code, 400)
        self.assertEqual(resp.json()["suggestions"][0], "New York, NY")
        self.assertIn("Did you mean New York, NY", resp.json()["detail"])

    def test_map_error_links_to_suggestion(self):
        page = self.client.get("/api/v1/route/map/", {"start": "New York, RI", "finish": "39.0,-91.0"})
        self.assertEqual(page.status_code, 400)
        self.assertContains(page, "start=New+York%2C+NY", status_code=400)

    def test_places_endpoint(self):
        resp = self.client.get("/api/v1/places/", {"state": "ri"})
        self.assertEqual(resp.status_code, 200)
        self.assertIn("Providence", resp.json()["cities"])
        self.assertEqual(self.client.get("/api/v1/places/", {"state": "ZZ"}).status_code, 400)

    def test_unreachable_gap(self):
        TruckStop.objects.filter(opis_id__in=[2, 3]).delete()   # only the stop at mile ~160 is left
        reset_station_index()
        resp = self.post()
        self.assertEqual(resp.status_code, 422)
        self.assertEqual(resp.json()["error"], "no_feasible_plan")
        self.assertEqual(resp.json()["try"], {})                       # nothing within 50 miles either
        self.assertIn("no station within 50 miles", resp.json()["detail"])

    def test_stations_not_loaded(self):
        TruckStop.objects.all().delete()
        reset_station_index()
        resp = self.post()
        self.assertEqual(resp.status_code, 503)
        self.assertEqual(resp.json()["error"], "stations_not_loaded")
        self.assertIn("load_stations", resp.json()["detail"])
        self.assertEqual(FakeProvider.calls, 0)                 # no routing call wasted
        self.assertEqual(self.client.get("/api/v1/health/").status_code, 503)

    def test_provider_failure(self):
        with mock.patch.object(FakeProvider, "route", side_effect=RoutingError("down")):
            resp = self.post()
        self.assertEqual(resp.status_code, 502)

    def test_no_road_route(self):
        with mock.patch.object(FakeProvider, "route", side_effect=NoRouteError("No road route")):
            resp = self.post()
        self.assertEqual(resp.status_code, 422)
        self.assertEqual(resp.json()["error"], "no_route")

    def test_place_text_too_long(self):
        resp = self.post(start="A" * 300 + ", TX")
        self.assertEqual(resp.status_code, 400)
        self.assertEqual(resp.json()["error"], "invalid_request")

    def test_every_error_has_a_code_and_readable_detail(self):
        invalid = self.client.post("/api/v1/route/", {"finish": "39.0,-91.0", "stop_cost_usd": "x"}, format="json")
        self.assertEqual(invalid.status_code, 400)
        self.assertEqual(invalid.json()["error"], "invalid_request")
        self.assertIn("start: This field is required.", invalid.json()["detail"])
        self.assertIn("stop_cost_usd", invalid.json()["fields"])

        bad_json = self.client.post("/api/v1/route/", data="{oops", content_type="application/json")
        self.assertEqual((bad_json.status_code, bad_json.json()["error"]), (400, "parse_error"))
        nested = self.client.post("/api/v1/route/", data="[" * 100_000, content_type="application/json")
        self.assertEqual((nested.status_code, nested.json()["error"]), (400, "parse_error"))
        wrong_method = self.client.delete("/api/v1/route/")
        self.assertEqual((wrong_method.status_code, wrong_method.json()["error"]), (405, "method_not_allowed"))
        wrong_type = self.client.post("/api/v1/route/", data="a=b", content_type="text/plain")
        self.assertEqual((wrong_type.status_code, wrong_type.json()["error"]), (415, "unsupported_media_type"))
        huge = self.post(start={"lat": 10 ** 400, "lng": -100})
        self.assertEqual((huge.status_code, huge.json()["error"]), (400, "location_not_found"))

    def test_unexpected_error_is_a_json_500(self):
        with mock.patch.object(FakeProvider, "route", side_effect=ZeroDivisionError("boom")), \
                self.assertLogs(level="ERROR"):                        # the traceback goes to the log
            resp = self.post()
        self.assertEqual(resp.status_code, 500)
        self.assertEqual(resp.json(), {"error": "server_error", "detail": "Unexpected server error."})

    def test_urls_work_without_the_trailing_slash(self):
        body = {"start": "39.0,-104.0", "finish": "39.0,-91.0"}
        self.assertEqual(self.client.post("/api/v1/route", body, format="json").status_code, 200)
        self.assertEqual(self.client.get("/api/v1/route", body).status_code, 200)
        self.assertEqual(self.client.get("/api/v1/route/map", body).status_code, 200)
        self.assertEqual(self.client.get("/api/v1/health").status_code, 200)

    def test_fuel_equal_to_the_reported_distance_needs_no_stop(self):
        # 300.04 miles is reported as 300.0; a truck with 300 miles of fuel must not
        # be sent to a station to buy a hundredth of a gallon.
        short = Route([(39.0, -104.0 + i * 0.5) for i in range(12)], 300.04, 5 * 3600, "fake")
        with mock.patch.object(FakeProvider, "route", return_value=short):
            data = self.post(start_fuel_miles=300, reserve_miles=0).json()
        self.assertEqual(data["summary"]["distance_miles"], 300.0)
        self.assertEqual(data["fuel_stops"], [])
        self.assertEqual(data["summary"]["total_fuel_cost"], 0)

    def test_same_route_asked_twice_at_once_makes_one_routing_call(self):
        get_station_index()  # load in this thread; the workers below must not touch the database

        def slow_route(start, finish):
            FakeProvider.calls += 1
            time.sleep(0.3)
            return Route([(39.0, -104.0 + i * 0.5) for i in range(27)], 700.0, 42000, "fake")

        with mock.patch.object(FakeProvider, "route", side_effect=slow_route):
            workers = [threading.Thread(target=plan_route, args=("39.0,-104.0", "39.0,-91.0"),
                                        kwargs={"stop_cost_usd": cost}) for cost in (0, 5, 10, 20)]
            for w in workers:
                w.start()
            for w in workers:
                w.join()
        self.assertEqual(FakeProvider.calls, 1)

    def test_map_page_wording(self):
        ok = self.client.get("/api/v1/route/map/", {"start": "39.0,-104.0", "finish": "39.0,-91.0"})
        self.assertContains(ok, "1 fuel stop<")                       # not "1 fuel stops"
        bad = self.client.get("/api/v1/route/map/", {"finish": "39.0,-91.0"})
        self.assertContains(bad, "start: This field is required.", status_code=400)
        self.assertNotContains(bad, "ErrorDetail", status_code=400)
        html_only = self.client.get("/api/v1/route/map/", {"start": "39.0,-104.0", "finish": "39.0,-91.0"},
                                    HTTP_ACCEPT="text/html")
        self.assertEqual(html_only.status_code, 200)

    def test_large_response_is_gzipped(self):
        resp = self.client.get("/api/v1/route/", {"start": "39.0,-104.0", "finish": "39.0,-91.0"},
                               HTTP_ACCEPT_ENCODING="gzip")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.get("Content-Encoding"), "gzip")


class FakeHttp:
    def __init__(self, status_code, body):
        self.status_code, self._body = status_code, body

    def json(self):
        if isinstance(self._body, Exception):
            raise self._body
        return self._body


class OsrmProviderTests(SimpleTestCase):
    """The OSRM client, with the HTTP call replaced."""

    A = Location("a", 39.0, -104.0)
    B = Location("b", 39.0, -91.0)

    def route(self, status_code, body):
        with mock.patch("routing.services.providers._session.request",
                        return_value=FakeHttp(status_code, body)) as request:
            try:
                return OSRMProvider("https://osrm.example", 5).route(self.A, self.B)
            finally:
                self.assertEqual(request.call_count, 1)        # exactly one call per route

    def test_parses_a_route(self):
        # Two points of Google's classic polyline example string.
        body = {"code": "Ok", "routes": [{"geometry": "_p~iF~ps|U_ulLnnqC", "distance": 1609.344, "duration": 60}]}
        route = self.route(200, body)
        self.assertAlmostEqual(route.distance_miles, 1.0)
        self.assertEqual(route.coords.tolist(), [[38.5, -120.2], [40.7, -120.95]])

    def test_no_route_is_not_a_server_error(self):
        with self.assertRaises(NoRouteError):
            self.route(400, {"code": "NoRoute", "message": "Impossible route between points"})

    def test_point_far_from_any_road(self):
        body = {"code": "Ok", "waypoints": [{"distance": 5.0}, {"distance": 80_000.0}],
                "routes": [{"geometry": "_p~iF~ps|U_ulLnnqC", "distance": 1609.344, "duration": 60}]}
        with self.assertRaisesMessage(NoRouteError, "finish point is 50 miles from the nearest road"):
            self.route(200, body)

    def test_rate_limit_and_bad_answers(self):
        with self.assertRaisesMessage(RoutingError, "busy"):
            self.route(429, ValueError("not json"))
        with self.assertRaisesMessage(RoutingError, "invalid JSON"):
            self.route(200, ValueError("not json"))
        with self.assertRaisesMessage(RoutingError, "Unexpected OSRM response"):
            self.route(200, {"code": "Ok", "routes": [{"distance": 1}]})
        with self.assertRaisesMessage(RoutingError, "Unexpected OSRM response"):   # route line cut off
            self.route(200, {"code": "Ok", "routes": [{"geometry": "_p~iF", "distance": 1, "duration": 1}]})


class HomePageTests(TestCase):
    def test_home_page_has_route_form(self):
        res = self.client.get("/")
        self.assertEqual(res.status_code, 200)
        self.assertContains(res, '<option value="TX"')
        self.assertNotContains(res, '<option value="HI"')

    def test_form_redirects_to_map_with_city_and_state(self):
        res = self.client.get("/", {"start_city": "Chicago", "start_state": "IL",
                                    "finish_city": "Houston", "finish_state": "TX",
                                    "start_fuel_miles": "", "stop_cost_usd": "0"})
        self.assertEqual(res.status_code, 302)
        self.assertEqual(res["Location"], "/api/v1/route/map/?start=Chicago%2C+IL"
                                          "&finish=Houston%2C+TX&stop_cost_usd=0")

    def test_form_without_city_shows_error(self):
        res = self.client.get("/", {"start_city": " ", "start_state": "IL",
                                    "finish_city": "Houston", "finish_state": "TX"})
        self.assertEqual(res.status_code, 200)
        self.assertContains(res, "Enter a city")
