import numpy as np
from django.test import SimpleTestCase

from routing.services import geocoder
from routing.services.corridor import densify, stations_along_route
from routing.services.geo import decode_polyline, haversine_miles, simplify_line, to_unit_xyz
from stations.management.commands.build_places import clean_name

# Approximate downtown coordinates of well-known cities, from general knowledge.
# Guards against two real bugs: merged city-county names ("Nashville-Davidson",
# "Indianapolis city (balance)") and Census centre points far from the city
# (San Francisco's was 34 miles out in the Pacific).
MAJOR_CITIES = [
    ("New York", "NY", 40.713, -74.006), ("Los Angeles", "CA", 34.052, -118.244),
    ("Chicago", "IL", 41.878, -87.630), ("Houston", "TX", 29.760, -95.370),
    ("Phoenix", "AZ", 33.448, -112.074), ("Philadelphia", "PA", 39.953, -75.165),
    ("San Antonio", "TX", 29.424, -98.494), ("San Diego", "CA", 32.716, -117.161),
    ("Dallas", "TX", 32.777, -96.797), ("Jacksonville", "FL", 30.332, -81.656),
    ("San Francisco", "CA", 37.775, -122.419), ("Indianapolis", "IN", 39.768, -86.158),
    ("Seattle", "WA", 47.606, -122.332), ("Denver", "CO", 39.739, -104.990),
    ("Washington", "DC", 38.907, -77.037), ("Boston", "MA", 42.360, -71.059),
    ("Nashville", "TN", 36.163, -86.782), ("Detroit", "MI", 42.331, -83.046),
    ("Oklahoma City", "OK", 35.468, -97.516), ("Las Vegas", "NV", 36.170, -115.140),
    ("Memphis", "TN", 35.150, -90.049), ("Louisville", "KY", 38.253, -85.759),
    ("Kansas City", "MO", 39.100, -94.579), ("Atlanta", "GA", 33.749, -84.388),
    ("Miami", "FL", 25.762, -80.192), ("Minneapolis", "MN", 44.978, -93.265),
    ("New Orleans", "LA", 29.951, -90.072), ("Honolulu", "HI", 21.307, -157.858),
    ("Anchorage", "AK", 61.218, -149.900), ("Lexington", "KY", 38.041, -84.504),
    ("St. Louis", "MO", 38.627, -90.199), ("Salt Lake City", "UT", 40.761, -111.891),
    ("Boise", "ID", 43.615, -116.202), ("Macon", "GA", 32.841, -83.632),
    ("Corpus Christi", "TX", 27.801, -97.396), ("Augusta", "GA", 33.474, -82.011),
    ("Athens", "GA", 33.952, -83.358), ("Butte", "MT", 46.004, -112.535),
    ("Ventura", "CA", 34.281, -119.295), ("Carson City", "NV", 39.164, -119.767),
    ("Juneau", "AK", 58.302, -134.420), ("Galveston", "TX", 29.301, -94.798),
    ("Portland", "OR", 45.515, -122.678), ("El Paso", "TX", 31.762, -106.485),
    ("Billings", "MT", 45.783, -108.501), ("Laredo", "TX", 27.531, -99.480),
]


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

    def test_rejects_points_far_from_any_us_place(self):
        # Inside the bounding box, but in the Atlantic / deep in Mexico.
        for bad in ["30.0,-78.0", "25.67,-100.31"]:
            with self.assertRaisesMessage(geocoder.GeocodingError, "outside the USA"):
                geocoder.geocode(bad)

    def test_major_cities_are_found_near_downtown(self):
        for city, state, lat, lng in MAJOR_CITIES:
            with self.subTest(city=city, state=state):
                place = geocoder.lookup(city, state)
                self.assertIsNotNone(place, f"{city}, {state} not found")
                self.assertLess(float(haversine_miles(lat, lng, place.lat, place.lng)), 12.0)

    def test_everyday_ways_of_writing_a_place(self):
        same = geocoder.geocode("Portland, OR")
        for text in ["Portland, OR, USA", "portland , or", "Portland, Oregon", "Portland, O.R."]:
            self.assertEqual(geocoder.geocode(text).label, same.label)
        self.assertEqual(geocoder.geocode("Washington, D.C.").label, "Washington, DC")
        self.assertAlmostEqual(geocoder.geocode("New York City, NY").lat, geocoder.geocode("New York, NY").lat)

    def test_coordinate_spellings(self):
        self.assertEqual(geocoder.geocode("+39.74, -104.99").lat, 39.74)
        self.assertEqual(geocoder.geocode({"latitude": "39.74", "lon": -104.99}).lng, -104.99)
        for bad in [{"lat": 10 ** 400, "lng": -100}, {"lat": None, "lng": -100}, {"lat": 39.7}, {}]:
            with self.assertRaises(geocoder.GeocodingError):
                geocoder.geocode(bad)

    def test_census_names_are_reduced_to_everyday_names(self):
        self.assertIn("Nashville", clean_name("Nashville-Davidson metropolitan government (balance)"))
        self.assertIn("Indianapolis", clean_name("Indianapolis city (balance)"))
        self.assertIn("Macon", clean_name("Macon-Bibb County"))
        self.assertIn("Ventura", clean_name("San Buenaventura (Ventura) city"))
        self.assertEqual(list(clean_name("Winston-Salem city")), ["Winston-Salem"])  # a real hyphen stays


class PolylineTests(SimpleTestCase):
    def test_googles_example(self):
        # The example from Google's "Encoded Polyline Algorithm Format" page (5 decimals).
        points = decode_polyline("_p~iF~ps|U_ulLnnqC_mqNvxq`@", precision=5)
        self.assertEqual(points.tolist(), [[38.5, -120.2], [40.7, -120.95], [43.252, -126.453]])

    def test_empty_and_cut_off_text(self):
        self.assertEqual(decode_polyline("").shape, (0, 2))
        for cut_off in ("_p~iF", "_p~iF~ps|U_ulL", "_p~iF~ps|"):   # half a point, a number missing, mid-number
            with self.assertRaises(ValueError):
                decode_polyline(cut_off)


class SimplifyLineTests(SimpleTestCase):
    def test_straight_road_keeps_few_points_and_a_corner_is_kept(self):
        east = [(39.0, -100.0 + i * 0.001) for i in range(1000)]          # ~86 m steps, dead straight
        north = [(39.0 + i * 0.001, -99.0) for i in range(1, 1000)]       # then a right angle
        kept = simplify_line(east + north, tolerance_m=20).tolist()
        self.assertLess(len(kept), 60)
        self.assertEqual(kept[0], [39.0, -100.0])
        self.assertEqual(kept[-1], [39.999, -99.0])
        self.assertIn([39.0, -99.001], kept)                               # the corner

    def test_every_dropped_point_stays_within_the_tolerance(self):
        rng = np.random.default_rng(7)
        # A winding road: heading drifts at random, ~100 m steps.
        heading = np.cumsum(rng.normal(0, 0.08, 1500))
        lat = 40.0 + np.cumsum(np.cos(heading)) * 0.0009
        lng = -100.0 + np.cumsum(np.sin(heading)) * 0.0012
        road = np.column_stack((lat, lng))
        for tolerance in (15, 100):
            kept = simplify_line(road, tolerance)
            self.assertLess(len(kept), len(road) / 3)
            # Distance from every original point to the nearest stretch of the thinned line, in metres.
            scale = np.array([111_320.0, 111_320.0 * np.cos(np.radians(lat.mean()))])
            p, a, b = road[:, None, :] * scale, kept[None, :-1, :] * scale, kept[None, 1:, :] * scale
            along = np.clip(((p - a) * (b - a)).sum(-1) / np.maximum(((b - a) ** 2).sum(-1), 1e-9), 0, 1)
            off = np.sqrt(((p - a - along[..., None] * (b - a)) ** 2).sum(-1)).min(axis=1)
            self.assertLess(off.max(), tolerance * 1.05)

    def test_tiny_lines_are_returned_as_they_are(self):
        self.assertEqual(simplify_line([(39.0, -100.0), (39.5, -99.0)], 50).tolist(), [[39.0, -100.0], [39.5, -99.0]])
        self.assertEqual(simplify_line(np.empty((0, 2)), 50).shape, (0, 2))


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
