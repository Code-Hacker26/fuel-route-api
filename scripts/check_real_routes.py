"""Compare the fuel planner with an exact MILP solver on real routes,
with the detour to each pump counted and with and without a fuel reserve.

    python scripts/check_real_routes.py

Makes one routing call per route (11 in total), so it is not part of the test
suite; tests/test_optimizer.py runs the same comparison on random routes.
"""
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")

import django  # noqa: E402

django.setup()

from django.conf import settings  # noqa: E402

from routing.services import geocoder  # noqa: E402
from routing.services.corridor import densify, stations_along_route  # noqa: E402
from routing.services.optimizer import StationOnRoute, plan_fuel_stops  # noqa: E402
from routing.services.providers import get_provider  # noqa: E402
from routing.services.station_index import get_station_index  # noqa: E402
from tests.test_optimizer import exact_optimum  # noqa: E402

ROUTES = [
    ("New York, NY", "Los Angeles, CA"), ("Seattle, WA", "Miami, FL"), ("Chicago, IL", "Houston, TX"),
    ("Dallas, TX", "Denver, CO"), ("Boston, MA", "San Diego, CA"), ("Minneapolis, MN", "New Orleans, LA"),
    ("Portland, OR", "Atlanta, GA"), ("Phoenix, AZ", "Detroit, MI"), ("Miami, FL", "Boston, MA"),
    ("San Francisco, CA", "Salt Lake City, UT"), ("Boston, MA", "Philadelphia, PA"),
]


def stations_on(start, finish):
    route = get_provider().route(geocoder.geocode(start), geocoder.geocode(finish))
    idx = get_station_index()
    match = stations_along_route(densify(route.coords, total_miles=route.distance_miles),
                                 idx.lat, idx.lng, idx.xyz, 10.0)
    total = round(route.distance_miles, 1)
    factor = settings.FUEL_ROUTE["DETOUR_FACTOR"]
    # Same numbers the API plans with: 0.1-mile grid, detour = straight-line offset x factor.
    stations = [StationOnRoute(int(i), min(round(float(mile), 1), total), float(idx.price[i]),
                               detour=round(float(off) * factor, 1))
                for i, off, mile in zip(match.station_idx, match.offset_miles, match.mile_marker)]
    return stations, total


def main():
    mismatches = 0
    for start, finish in ROUTES:
        stations, total = stations_on(start, finish)
        print(f"{start} -> {finish}: {total:.0f} mi, {len(stations)} stations near the route")
        for start_fuel, reserve in ((500.0, 25.0), (250.0, 25.0), (500.0, 0.0)):
            for stop_cost in (0.0, 10.0):
                plan = plan_fuel_stops(stations, total, start_fuel_miles=start_fuel, stop_cost=stop_cost,
                                       reserve_miles=reserve)
                ours = plan.total_cost + stop_cost * len(plan.stops)
                best = exact_optimum(stations, total, start_fuel, stop_cost, reserve=reserve)
                ok = abs(ours - best) < 1e-4
                mismatches += not ok
                print(f"   start {start_fuel:.0f} mi, reserve {reserve:.0f} mi, stop cost ${stop_cost:.0f}: "
                      f"{len(plan.stops):>2} stops, fuel ${plan.total_cost:.2f}, "
                      f"{plan.detour_miles:.1f} mi of detours, lowest fuel {plan.lowest_fuel_miles:.1f} mi | "
                      f"planner {ours:.4f} vs exact {best:.4f} {'OK' if ok else 'MISMATCH'}")
        time.sleep(1)  # be polite to the public routing server
    print("All plans match the exact optimum." if not mismatches else f"{mismatches} mismatches!")
    return 1 if mismatches else 0


if __name__ == "__main__":
    sys.exit(main())
