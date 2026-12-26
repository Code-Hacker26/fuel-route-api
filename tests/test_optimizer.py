import random

import numpy as np
from django.test import SimpleTestCase
from scipy.optimize import Bounds, LinearConstraint, milp

from routing.services.optimizer import (
    NoFeasiblePlan,
    StationOnRoute as S,
    greedy_fuel_plan,
    plan_fuel_stops,
)


def simulate(plan, total_miles, tank=500.0):
    """Drive the plan and check the truck never runs dry or overfills."""
    fuel, pos = plan.start_fuel_miles, 0.0
    for stop in plan.stops:
        fuel -= stop.station.mile - pos
        assert fuel > -1e-6, "ran out of fuel before a stop"
        fuel += stop.miles_bought
        assert fuel <= tank + 1e-6, "bought more than the tank holds"
        pos = stop.station.mile
    fuel -= total_miles - pos
    assert fuel > -1e-6, "ran out of fuel before the finish"


def exact_optimum(stations, total_miles, start_fuel, stop_cost, tank=500.0, mpg=10.0):
    """Minimum of fuel cost + stop_cost * stops from an exact MILP solver (None if impossible).

    An independent reference: it only knows the physics (the tank stays between 0 and
    full, the truck must arrive), not the "fill or just enough" shortcut of the DP.
    Variables: miles of fuel bought at each station, and a 0/1 "we stop here" flag.
    """
    st = sorted((s for s in stations if 0 <= s.mile <= total_miles), key=lambda s: s.mile)
    n = len(st)
    if n == 0:
        return 0.0 if start_fuel >= total_miles else None
    mile = np.array([s.mile for s in st])
    cost = np.concatenate([np.array([s.price for s in st]) / mpg, np.full(n, float(stop_cost))])
    before, upto, zero = np.tril(np.ones((n, n)), -1), np.tril(np.ones((n, n))), np.zeros((n, n))
    constraints = [
        LinearConstraint(np.hstack([before, zero]), mile - start_fuel, np.inf),        # never below empty
        LinearConstraint(np.hstack([upto, zero]), -np.inf, tank + mile - start_fuel),  # never above full
        LinearConstraint(np.hstack([np.ones((1, n)), np.zeros((1, n))]), total_miles - start_fuel, np.inf),
        LinearConstraint(np.hstack([np.eye(n), -tank * np.eye(n)]), -np.inf, 0),       # buy only at a stop
    ]
    res = milp(cost, constraints=constraints,
               bounds=Bounds(np.zeros(2 * n), np.concatenate([np.full(n, tank), np.ones(n)])),
               integrality=np.concatenate([np.zeros(n), np.ones(n)]), options={"mip_rel_gap": 1e-10})
    return float(res.fun) if res.success else None


class OptimizerTests(SimpleTestCase):
    def test_short_trip_needs_no_stop(self):
        plan = plan_fuel_stops([S("a", 100, 3.0)], total_miles=400)
        self.assertEqual(plan.stops, [])
        self.assertEqual(plan.total_cost, 0)

    def test_buys_only_what_is_needed_to_finish(self):
        # Full tank (500) at start, 700-mile trip: buy 200 miles = 20 gallons.
        plan = plan_fuel_stops([S("a", 300, 3.0)], total_miles=700)
        self.assertEqual(len(plan.stops), 1)
        self.assertAlmostEqual(plan.stops[0].gallons, 20.0)
        self.assertAlmostEqual(plan.total_cost, 60.0)

    def test_prefers_cheaper_station_within_range(self):
        stations = [S("pricey", 200, 4.0), S("cheap", 450, 3.0)]
        plan = plan_fuel_stops(stations, total_miles=900, stop_cost=0)
        self.assertEqual([s.station.ref for s in plan.stops], ["cheap"])
        self.assertAlmostEqual(plan.total_cost, 40 * 3.0)

    def test_fills_up_when_current_station_is_cheapest_ahead(self):
        # Start empty at a cheap station; everything ahead is dearer -> fill the tank here.
        stations = [S("cheap", 0, 2.0), S("dear", 400, 5.0)]
        plan = greedy_fuel_plan(stations, total_miles=800, start_fuel_miles=0)
        self.assertAlmostEqual(plan.stops[0].miles_bought, 500)
        self.assertAlmostEqual(plan.stops[1].miles_bought, 400 - 100)  # arrive with 100, 400 to go

    def test_gap_longer_than_tank_is_reported(self):
        with self.assertRaises(NoFeasiblePlan) as ctx:
            plan_fuel_stops([S("a", 300, 3.0)], total_miles=1000)
        self.assertAlmostEqual(ctx.exception.from_mile, 300)
        self.assertAlmostEqual(ctx.exception.to_mile, 1000)

    def test_stop_cost_removes_tiny_top_ups(self):
        # With no stop cost the cheapest plan tops up at every slightly cheaper station.
        stations = [S(i, 100 * i, 3.0 - 0.01 * i) for i in range(1, 15)]
        cheapest = plan_fuel_stops(stations, total_miles=1500, stop_cost=0)
        practical = plan_fuel_stops(stations, total_miles=1500, stop_cost=10)
        self.assertLess(len(practical.stops), len(cheapest.stops))
        self.assertGreaterEqual(practical.total_cost, cheapest.total_cost - 1e-9)

    def test_dp_matches_greedy_cost_on_random_routes(self):
        rng = random.Random(7)
        for _ in range(500):
            total = rng.uniform(50, 3000)
            stations = [S(i, rng.uniform(0, total), round(rng.uniform(2.5, 4.5), 3))
                        for i in range(rng.randint(0, 60))]
            start = rng.choice([None, 0.0, rng.uniform(0, 500)])
            try:
                greedy = greedy_fuel_plan(stations, total, start_fuel_miles=start)
            except NoFeasiblePlan:
                with self.assertRaises(NoFeasiblePlan):
                    plan_fuel_stops(stations, total, start_fuel_miles=start, stop_cost=0)
                continue
            dp = plan_fuel_stops(stations, total, start_fuel_miles=start, stop_cost=0)
            self.assertAlmostEqual(dp.total_cost, greedy.total_cost, places=4)
            simulate(dp, total)
            simulate(plan_fuel_stops(stations, total, start_fuel_miles=start, stop_cost=10), total)

    def test_matches_exact_solver_with_and_without_stop_cost(self):
        rng = random.Random(11)
        solved = 0
        for _ in range(150):
            total = rng.uniform(80, 2600)
            stations = [S(i, round(rng.uniform(0, total), 1), round(rng.uniform(2.6, 4.4), 3))
                        for i in range(rng.randint(0, 14))]
            start = rng.choice([500.0, 500.0, 0.0, rng.uniform(0, 500)])
            stop_cost = rng.choice([0.0, 1.0, 5.0, 10.0, 25.0, 60.0])
            best = exact_optimum(stations, total, start, stop_cost)
            if best is None:
                with self.assertRaises(NoFeasiblePlan):
                    plan_fuel_stops(stations, total, start_fuel_miles=start, stop_cost=stop_cost)
                continue
            plan = plan_fuel_stops(stations, total, start_fuel_miles=start, stop_cost=stop_cost)
            simulate(plan, total)
            self.assertAlmostEqual(plan.total_cost + stop_cost * len(plan.stops), best, places=4)
            solved += 1
        self.assertGreater(solved, 40)  # enough feasible cases to mean something

    def test_low_start_fuel_gives_a_clear_reason(self):
        with self.assertRaises(NoFeasiblePlan) as ctx:
            plan_fuel_stops([S("a", 9, 3.0)], total_miles=300, start_fuel_miles=5)
        self.assertIn("starts with 5 miles of fuel", str(ctx.exception))
        self.assertIn("9 miles away", str(ctx.exception))

    def test_equal_prices_do_not_add_needless_stops(self):
        # Same price everywhere: any split costs the same, so take the fewest stops.
        stations = [S(i, 50 * i, 3.0) for i in range(1, 30)]
        plan = plan_fuel_stops(stations, total_miles=1500, stop_cost=0)
        self.assertEqual(len(plan.stops), 2)             # 1,000 miles to buy, 500 per fill
        self.assertAlmostEqual(plan.total_cost, 100 * 3.0)
