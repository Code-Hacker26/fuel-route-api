"""Where the time goes on a first (uncached) request, step by step.

    python scripts/time_stages.py ["Start, ST" "Finish, ST"]

Makes one routing call. Every other step is run 15 times and the median is shown.
"""
import gzip
import json
import os
import statistics
import sys
import time
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")

import django  # noqa: E402

django.setup()

from django.conf import settings  # noqa: E402

from routing.services import geocoder, planner, providers  # noqa: E402
from routing.services.corridor import densify, stations_along_route  # noqa: E402
from routing.services.geo import decode_polyline, simplify_line  # noqa: E402
from routing.services.optimizer import StationOnRoute, plan_fuel_stops  # noqa: E402
from routing.services.station_index import get_station_index  # noqa: E402


def timed(fn, repeats=15):
    """(median milliseconds, last result)."""
    times = []
    for _ in range(repeats):
        t0 = time.perf_counter()
        result = fn()
        times.append((time.perf_counter() - t0) * 1000)
    return statistics.median(times), result


def main():
    a, b = sys.argv[1:3] if len(sys.argv) >= 3 else ("New York, NY", "Los Angeles, CA")
    cfg = settings.FUEL_ROUTE
    tank, mpg, corridor, stop_cost = (cfg["TANK_RANGE_MILES"], cfg["MILES_PER_GALLON"],
                                      cfg["CORRIDOR_MILES"], cfg["STOP_COST_USD"])
    geocoder.warm_up()
    idx = get_station_index()
    rows = []

    ms, (start, finish) = timed(lambda: (geocoder.geocode(a), geocoder.geocode(b)))
    rows.append(("find the two places", ms))

    # The one routing call. Keep the encoded line it returns, to time the decoding alone.
    encoded = []
    with mock.patch.object(providers, "decode_polyline",
                           side_effect=lambda text, precision: encoded.append((text, precision)) or decode_polyline(text, precision)):
        call_ms, route = timed(lambda: providers.get_provider().route(start, finish), repeats=1)
    if encoded:
        ms, _ = timed(lambda: decode_polyline(*encoded[0]))
        rows.append((f"decode the route line ({len(route.coords):,} points)", ms))
        call_ms -= ms

    ms, route.outline = timed(lambda: simplify_line(route.coords, planner._line_tolerance(route)))
    rows.append((f"thin the line for the map ({len(route.outline):,} points kept)", ms))

    total = round(route.distance_miles, 1)
    ms, line = timed(lambda: densify(route.coords, total_miles=total))
    rows.append(("densify, mile markers", ms))

    def near_route():
        match = stations_along_route(line, idx.lat, idx.lng, idx.xyz, corridor)
        return [StationOnRoute(ref=(int(i), float(off)), mile=min(round(float(mile), 1), total), price=float(idx.price[i]),
                               detour=round(float(off) * cfg["DETOUR_FACTOR"], 1))
                for i, off, mile in zip(match.station_idx, match.offset_miles, match.mile_marker)]

    ms, stations = timed(near_route)
    rows.append((f"stations near the route ({len(stations)} of {len(idx):,})", ms))
    ms, plan = timed(lambda: plan_fuel_stops(stations, total, tank, mpg, tank, stop_cost, cfg["RESERVE_MILES"]))
    rows.append((f"fuel plan ({len(plan.stops)} stops)", ms))
    ms, cheapest = timed(lambda: plan_fuel_stops(stations, total, tank, mpg, tank, 0.0, cfg["RESERVE_MILES"]))
    rows.append((f"cheapest possible plan ({len(cheapest.stops)} stops)", ms))
    ms, answer = timed(lambda: planner._build_response(start, finish, route, plan, cheapest, idx,
                                                       len(stations), corridor, stop_cost, {}))
    rows.append(("build the answer", ms))
    ms, body = timed(lambda: gzip.compress(json.dumps(answer).encode(), 6))
    rows.append((f"JSON + gzip ({len(body) // 1024} KB sent)", ms))

    print(f"{a} -> {b}, {total} miles")
    print(f"  {'routing call (network + routing server)':45s} {call_ms:7.1f} ms")
    for label, ms in rows:
        print(f"  {label:45s} {ms:7.1f} ms")
    print(f"  {'our own work, total':45s} {sum(ms for _, ms in rows):7.1f} ms")


if __name__ == "__main__":
    main()
