"""Fuel planning along a fixed route ("gas station problem").

Two planners, both pure Python (no Django) so they are easy to unit test:

greedy_fuel_plan  -- the classic greedy. At each station: if a cheaper station is
    within one tank, buy just enough to reach it; otherwise fill up and go to the
    cheapest station in range. Provably the cheapest plan, but on long routes it
    makes many tiny top-ups (15+ stops NYC -> LA, some of 1 gallon).

plan_fuel_stops   -- what the API uses. Dynamic program that minimises
    fuel cost + stop_cost per stop. With stop_cost=0 it gives the same cost as the
    greedy; with a few dollars per stop it drops the pointless top-ups.
    It relies on a known property of this problem (Khuller, Malekian & Mestre,
    "To fill or not to fill", 2007): some optimal plan, at every stop, either fills
    the tank or buys just enough to reach the next stop. So the fuel on arrival at a
    stop is either 0 or (tank - distance from the previous stop), which keeps the
    state space small: O(n * k) states, k = stations within one tank.
    tests/test_optimizer.py checks the result against an exact MILP solver that
    knows nothing about this shortcut.

In both, the destination acts as a station with price 0, so the truck never buys
more fuel than it needs to arrive.
"""

from bisect import bisect_right
from dataclasses import dataclass, field

EPS = 1e-9
# Among equally cheap plans, prefer the one with fewer stops (prices tie often:
# chains post the same price at neighbouring stations). One millionth of a dollar
# per stop decides ties without changing any real cost.
TIE_BREAK_USD = 1e-6


@dataclass(frozen=True)
class StationOnRoute:
    ref: object      # anything that identifies the station (index into the station arrays)
    mile: float      # miles from the start along the route
    price: float     # USD per gallon


@dataclass
class FuelStop:
    station: StationOnRoute
    arrive_fuel_miles: float
    miles_bought: float
    mpg: float

    @property
    def gallons(self):
        return self.miles_bought / self.mpg

    @property
    def cost(self):
        return self.gallons * self.station.price


@dataclass
class FuelPlan:
    total_miles: float
    mpg: float
    tank_range_miles: float
    start_fuel_miles: float
    stops: list = field(default_factory=list)
    end_fuel_miles: float = 0.0

    @property
    def gallons_bought(self):
        return sum(s.gallons for s in self.stops)

    @property
    def total_cost(self):
        return sum(s.cost for s in self.stops)

    @property
    def gallons_used(self):
        return self.total_miles / self.mpg


class NoFeasiblePlan(Exception):
    """The truck cannot get across a stretch of the route on the fuel it can carry."""

    def __init__(self, from_mile, to_mile, tank_range, start_fuel=None, to_finish=False):
        self.from_mile, self.to_mile = from_mile, to_mile
        gap = to_mile - from_mile
        if start_fuel is not None and start_fuel < tank_range:
            # The first leg fails because of the fuel at the start, not the tank size.
            target = ("the finish is {gap:.0f} miles away and there is no fuel station on the route"
                      if to_finish else "the first fuel station on the route is {gap:.0f} miles away")
            message = f"The truck starts with {start_fuel:.0f} miles of fuel, but " + target.format(gap=gap) + "."
        else:
            message = (f"No fuel station between mile {from_mile:.0f} and mile {to_mile:.0f} "
                       f"({gap:.0f} miles, more than the {tank_range:.0f}-mile range).")
        super().__init__(message)


def greedy_fuel_plan(stations, total_miles, tank_range=500.0, mpg=10.0, start_fuel_miles=None) -> FuelPlan:
    """Classic greedy (cheapest possible, ignores the number of stops)."""
    fuel = tank_range if start_fuel_miles is None else float(start_fuel_miles)
    if not 0 <= fuel <= tank_range:
        raise ValueError("start_fuel_miles must be between 0 and the tank range.")
    plan = FuelPlan(total_miles, mpg, tank_range, fuel)

    on_route = sorted(
        (s for s in stations if -EPS <= s.mile <= total_miles + EPS),
        key=lambda s: (s.mile, s.price),
    )
    destination = StationOnRoute(ref=None, mile=total_miles, price=0.0)
    nodes = on_route + [destination]

    # Drive from the start to the first station (nothing can be bought before it).
    if nodes[0].mile > fuel + EPS:
        raise NoFeasiblePlan(0.0, nodes[0].mile, tank_range, start_fuel=fuel, to_finish=len(nodes) == 1)
    fuel -= nodes[0].mile
    i = 0

    while nodes[i] is not destination:
        here = nodes[i]
        nxt = nodes[i + 1]
        if nxt.mile - here.mile > tank_range + EPS:
            raise NoFeasiblePlan(here.mile, nxt.mile, tank_range)

        cheaper = cheapest = None
        k = i + 1
        while k < len(nodes) and nodes[k].mile - here.mile <= tank_range + EPS:
            if nodes[k].price < here.price:
                cheaper = k
                break
            if cheapest is None or nodes[k].price < nodes[cheapest].price:
                cheapest = k
            k += 1

        if cheaper is not None:
            target = cheaper
            buy = max(0.0, (nodes[target].mile - here.mile) - fuel)
        else:
            target = cheapest
            buy = tank_range - fuel

        if buy > EPS:
            plan.stops.append(FuelStop(here, arrive_fuel_miles=fuel, miles_bought=buy, mpg=mpg))
            fuel += buy
        fuel -= nodes[target].mile - here.mile
        i = target

    plan.end_fuel_miles = max(fuel, 0.0)
    return plan


def _check_reachable(nodes, start_fuel, tank_range):
    """Raise NoFeasiblePlan at the first gap the truck cannot cross."""
    if nodes[0].mile > start_fuel + EPS:
        raise NoFeasiblePlan(0.0, nodes[0].mile, tank_range, start_fuel=start_fuel, to_finish=len(nodes) == 1)
    for a, b in zip(nodes, nodes[1:]):
        if b.mile - a.mile > tank_range + EPS:
            raise NoFeasiblePlan(a.mile, b.mile, tank_range)


def plan_fuel_stops(stations, total_miles, tank_range=500.0, mpg=10.0, start_fuel_miles=None,
                    stop_cost=0.0) -> FuelPlan:
    """Cheapest plan where every stop also "costs" stop_cost USD (time, detour).

    stations: iterable of StationOnRoute. start_fuel_miles defaults to a full tank.
    The returned plan's total_cost is the real fuel money (stop_cost is only used to
    choose the stops).
    """
    U = float(tank_range)
    f0 = U if start_fuel_miles is None else float(start_fuel_miles)
    if not 0 <= f0 <= U:
        raise ValueError("start_fuel_miles must be between 0 and the tank range.")
    plan = FuelPlan(total_miles, mpg, U, f0)
    stop_cost = max(float(stop_cost), TIE_BREAK_USD)

    # One candidate per position: several stations share a city's coordinates.
    by_mile = {}
    for s in stations:
        if -EPS <= s.mile <= total_miles + EPS:
            key = round(s.mile, 3)
            if key not in by_mile or s.price < by_mile[key].price:
                by_mile[key] = s
    nodes = sorted(by_mile.values(), key=lambda s: s.mile)
    destination = StationOnRoute(ref=None, mile=total_miles, price=0.0)
    nodes.append(destination)
    _check_reachable(nodes, f0, U)
    n = len(nodes)
    dest = n - 1

    # best[k][g] = (cost so far, back-pointer) for arriving at stop k with g miles of fuel.
    # back-pointer = (previous stop index or -1 for the start, its g, miles bought there)
    best = [dict() for _ in range(n)]
    miles = [node.mile for node in nodes]

    # Start: the truck holds f0 miles of fuel; it reaches stop k with f0 - mile_k.
    for k in range(n):
        if miles[k] > f0 + EPS:
            break
        best[k][f0 - miles[k]] = (0.0, (-1, None, 0.0))

    # The two inner loops run ~10k times on a coast-to-coast route, so they use
    # local names and no function calls.
    for i in range(n - 1):
        if not best[i]:
            continue
        here_mile = miles[i]
        ppm = nodes[i].price / mpg  # USD per mile of fuel
        items = sorted(best[i].items())  # by arrival fuel g
        gs = [g for g, _ in items]
        # Fill up at i: arrival fuel g that minimises cost + (U - g) * ppm.
        fill_g, (fill_cost0, _) = min(items, key=lambda it: it[1][0] + (U - it[0]) * ppm)
        fill_total = fill_cost0 + (U - fill_g) * ppm + stop_cost
        fill_back = (i, fill_g, U - fill_g)
        can_fill = U - fill_g > EPS
        # Just enough to reach k: for g <= d, minimise cost - g * ppm (prefix minimum).
        pref, run = [], None
        for g, (c, _) in items:
            v = c - g * ppm
            if run is None or v < run[0]:
                run = (v, g)
            pref.append(run)

        for k in range(i + 1, n):
            d = miles[k] - here_mile
            if d > U + EPS:
                break
            at_k = best[k]
            if can_fill and k != dest:
                cur = at_k.get(U - d)
                if cur is None or fill_total < cur[0] - EPS:
                    at_k[U - d] = (fill_total, fill_back)
            j = bisect_right(gs, d + EPS) - 1
            if j >= 0:
                v, g = pref[j]
                buy = d - g
                if buy > EPS:
                    cost = v + d * ppm + stop_cost
                    cur = at_k.get(0.0)
                    if cur is None or cost < cur[0] - EPS:
                        at_k[0.0] = (cost, (i, g, buy))

    if not best[dest]:
        raise NoFeasiblePlan(0.0, total_miles, U)
    g_end, (cost, back) = min(best[dest].items(), key=lambda it: it[1][0])

    # Walk the back-pointers to list the stops.
    stops, k, g = [], dest, g_end
    plan.end_fuel_miles = max(g_end, 0.0)
    while True:
        _, (prev, prev_g, bought) = best[k][g]
        if prev == -1:
            break
        stops.append(FuelStop(nodes[prev], arrive_fuel_miles=prev_g, miles_bought=bought, mpg=mpg))
        k, g = prev, prev_g
    plan.stops = stops[::-1]
    return plan
