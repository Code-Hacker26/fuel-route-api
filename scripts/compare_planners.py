"""The same fuel-planning problem solved five ways, on real routes.

    python scripts/compare_planners.py

Makes one routing call per route (3 in total).

  planner   routing/services/optimizer.py: one pass over the stations in route order
  Dijkstra  shortest path over the same states, with a priority queue
  A*        Dijkstra plus a lower bound on the money still to be spent
  greedy    the classic rule: buy just enough to reach a cheaper station, else fill up
            (it cannot count a cost per stop, so it only runs with stop cost 0)
  exact     mixed-integer program (SciPy / HiGHS), the reference the tests use

All of them must reach the same optimum. The question is how long each one takes.
"""
import heapq
import os
import statistics
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")

import django  # noqa: E402

django.setup()

from routing.services import geocoder  # noqa: E402
from routing.services.corridor import densify, stations_along_route  # noqa: E402
from routing.services.optimizer import (  # noqa: E402
    EPS, TIE_BREAK_USD, StationOnRoute, greedy_fuel_plan, plan_fuel_stops,
)
from routing.services.providers import get_provider  # noqa: E402
from routing.services.station_index import get_station_index  # noqa: E402
from tests.test_optimizer import exact_optimum  # noqa: E402

ROUTES = [("New York, NY", "Los Angeles, CA"), ("Chicago, IL", "Houston, TX"), ("Dallas, TX", "Denver, CO")]
TANK, MPG = 500.0, 10.0


def graph_search(stations, total_miles, stop_cost, a_star=False):
    """Dijkstra (or A*) over the planner's states. Returns (optimum, states taken off the queue).

    States: ("arrive", i, g) = at stop i with g miles of fuel, about to buy;
            ("full", i)      = leaving stop i with a full tank.
    """
    stop_cost = max(stop_cost, TIE_BREAK_USD)
    cheapest_here = {}
    for s in stations:
        if s.mile not in cheapest_here or s.price < cheapest_here[s.mile].price:
            cheapest_here[s.mile] = s
    nodes = sorted(cheapest_here.values(), key=lambda s: s.mile) + [StationOnRoute(None, total_miles, 0.0)]
    mile = [s.mile for s in nodes]
    per_mile = [s.price / MPG for s in nodes]
    n, dest = len(nodes), len(nodes) - 1
    # Lower bound for A*: fuel still to be bought, at the cheapest price from here on.
    cheapest_ahead = [0.0] * (n + 1)
    cheapest_ahead[dest] = float("inf")
    for i in range(dest - 1, -1, -1):
        cheapest_ahead[i] = min(per_mile[i], cheapest_ahead[i + 1])

    def bound(i, fuel, first_station):
        missing = total_miles - mile[i] - fuel
        return missing * cheapest_ahead[first_station] if a_star and missing > EPS else 0.0

    queue, done, taken, tick = [], set(), 0, 0
    for k in range(n):                                   # the truck starts with a full tank
        if mile[k] > TANK + EPS:
            break
        heapq.heappush(queue, (bound(k, TANK - mile[k], k), 0.0, tick, False, k, TANK - mile[k]))
        tick += 1
    while queue:
        _, cost, _, full, i, fuel = heapq.heappop(queue)
        if (full, i, fuel) in done:
            continue
        done.add((full, i, fuel))
        taken += 1
        if i == dest:
            return cost, taken
        for k in range(i + 1, n):
            d = mile[k] - mile[i]
            if d > TANK + EPS:
                break
            if full:                                     # drive on to stop k
                if k != dest:
                    state = (cost + bound(k, TANK - d, k), cost, tick, False, k, TANK - d)
                    heapq.heappush(queue, state)
                    tick += 1
            elif d - fuel > EPS:                         # buy just enough to reach k
                new = cost + (d - fuel) * per_mile[i] + stop_cost
                heapq.heappush(queue, (new + bound(k, 0.0, k), new, tick, False, k, 0.0))
                tick += 1
        if not full and TANK - fuel > EPS:               # or fill up here
            new = cost + (TANK - fuel) * per_mile[i] + stop_cost
            heapq.heappush(queue, (new + bound(i, TANK, i + 1), new, tick, True, i, TANK))
            tick += 1
    return None, taken


def timed(fn, repeats):
    times = []
    for _ in range(repeats):
        t0 = time.perf_counter()
        result = fn()
        times.append((time.perf_counter() - t0) * 1000)
    return statistics.median(times), result


def main():
    geocoder.warm_up()
    idx = get_station_index()
    for a, b in ROUTES:
        route = get_provider().route(geocoder.geocode(a), geocoder.geocode(b))
        total = round(route.distance_miles, 1)
        match = stations_along_route(densify(route.coords, total_miles=total), idx.lat, idx.lng, idx.xyz, 10.0)
        stations = [StationOnRoute(int(i), min(round(float(mile), 1), total), float(idx.price[i]))
                    for i, mile in zip(match.station_idx, match.mile_marker)]
        print(f"\n{a} -> {b}: {total} miles, {len(stations)} stations near the route")
        for stop_cost in (10.0, 0.0):
            ms, plan = timed(lambda: plan_fuel_stops(stations, total, TANK, MPG, TANK, stop_cost), 9)
            best = plan.total_cost + max(stop_cost, TIE_BREAK_USD) * len(plan.stops)
            print(f"  stop cost ${stop_cost:g}: fuel ${plan.total_cost:.2f} in {len(plan.stops)} stops")
            print(f"    {'planner':9s} {ms:8.1f} ms")
            for name, a_star in (("Dijkstra", False), ("A*", True)):
                ms, (found, taken) = timed(lambda: graph_search(stations, total, stop_cost, a_star), 3)
                same = "same optimum" if abs(found - best) < 1e-6 else f"DIFFERENT: {found} vs {best}"
                print(f"    {name:9s} {ms:8.1f} ms   {same}, {taken:,} states")
            if stop_cost == 0:
                ms, greedy = timed(lambda: greedy_fuel_plan(stations, total, TANK, MPG, TANK), 9)
                same = "same fuel cost" if abs(greedy.total_cost - plan.total_cost) < 1e-6 else "DIFFERENT COST"
                print(f"    {'greedy':9s} {ms:8.1f} ms   {same}, but {len(greedy.stops)} stops")
            ms, exact = timed(lambda: exact_optimum(stations, total, TANK, stop_cost, TANK, MPG), 1)
            same = "same optimum" if abs(exact - stop_cost * len(plan.stops) - plan.total_cost) < 1e-4 else "DIFFERENT"
            print(f"    {'exact':9s} {ms:8.1f} ms   {same}")


if __name__ == "__main__":
    main()
