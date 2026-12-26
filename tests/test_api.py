from unittest import mock

from django.core.cache import cache
from django.test import TestCase
from rest_framework.test import APIClient

from routing.services.providers import Route, RoutingError
from routing.services.station_index import reset_station_index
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
        self.assertAlmostEqual(data["summary"]["total_fuel_cost"], 20 * 3.10, places=2)
        self.assertEqual(data["route"]["type"], "FeatureCollection")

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
        self.assertIn("starts with 20 miles of fuel", resp.json()["detail"])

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
        TruckStop.objects.all().delete()
        reset_station_index()
        resp = self.post()
        self.assertEqual(resp.status_code, 422)
        self.assertEqual(resp.json()["error"], "no_feasible_plan")

    def test_provider_failure(self):
        with mock.patch.object(FakeProvider, "route", side_effect=RoutingError("down")):
            resp = self.post()
        self.assertEqual(resp.status_code, 502)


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
