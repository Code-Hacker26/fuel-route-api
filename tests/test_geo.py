import numpy as np
from django.test import SimpleTestCase

from routing.services import geocoder
from routing.services.corridor import densify, stations_along_route
from routing.services.geo import to_unit_xyz


class GeocoderTests(SimpleTestCase):
    def test_city_state(self):
        loc = geocoder.geocode("Chicago, IL")
        self.assertAlmostEqual(loc.lat, 41.84, delta=0.2)
        self.assertAlmostEqual(loc.lng, -87.68, delta=0.2)

    def test_full_state_name_and_spelling_variants(self):
        self.assertEqual(geocoder.geocode("Dallas, Texas").label, geocoder.geocode("Dallas, TX").label)
        self.assertIsNotNone(geocoder.lookup("Saint Louis", "MO"))
        self.assertIsNotNone(geocoder.lookup("Mc Calla", "AL"))

    def test_coordinates(self):
        self.assertEqual(geocoder.geocode("39.74,-104.99").lat, 39.74)
        self.assertEqual(geocoder.geocode({"lat": 39.74, "lng": -104.99}).lng, -104.99)

    def test_rejects_outside_usa_and_unknown(self):
        for bad in ["Toronto, ON", "51.5,-0.12", "Nowhereville, KS", "Chicago"]:
            with self.assertRaises(geocoder.GeocodingError):
                geocoder.geocode(bad)


class CorridorTests(SimpleTestCase):
    def test_mile_markers_and_offsets(self):
        # Straight east-west route along 39N from -100 to -95 (~269 miles).
        line = densify([(39.0, -100.0), (39.0, -95.0)])
        self.assertAlmostEqual(line.total_miles, 269, delta=2)
        st_lat = np.array([39.05, 39.0, 40.0])      # ~3.5 mi off, on route, ~69 mi off
        st_lng = np.array([-97.5, -99.0, -97.0])
        match = stations_along_route(line, st_lat, st_lng, to_unit_xyz(st_lat, st_lng), corridor_miles=10)
        self.assertEqual(sorted(match.station_idx.tolist()), [0, 1])
        by_idx = dict(zip(match.station_idx.tolist(), match.mile_marker.tolist()))
        self.assertAlmostEqual(by_idx[1], 53.8, delta=1.0)   # 1 degree of longitude at 39N
        self.assertAlmostEqual(by_idx[0], 134.5, delta=1.0)

    def test_scales_to_provider_distance(self):
        line = densify([(39.0, -100.0), (39.0, -95.0)], total_miles=300)
        self.assertAlmostEqual(line.total_miles, 300)


class SuggestTests(SimpleTestCase):
    def test_typo_in_same_state(self):
        from routing.services.geocoder import suggest
        self.assertEqual(suggest("Los Angles", "CA")[0], "Los Angeles, CA")
        self.assertEqual(suggest("Huston", "TX")[0], "Houston, TX")

    def test_right_name_wrong_state_prefers_bigger_city(self):
        from routing.services.geocoder import suggest
        self.assertEqual(suggest("New York", "RI")[0], "New York, NY")
        self.assertEqual(suggest("Chicago", "IN")[0], "Chicago, IL")
