import random

from django.test import SimpleTestCase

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
            self.assertAlmostEqual(dp.total_cost, greedy.total_cost, places=6)
            simulate(dp, total)
            simulate(plan_fuel_stops(stations, total, start_fuel_miles=start, stop_cost=10), total)
