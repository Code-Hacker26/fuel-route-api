"""Orchestrates one route request: geocode -> route (1 API call) -> stations -> plan."""

import hashlib
import json
import math
import threading
import time
from urllib.parse import urlencode

import numpy as np
from django.conf import settings
from django.core.cache import cache

from . import geocoder
from .corridor import densify, stations_along_route
from .geo import simplify_line
from .optimizer import NoFeasiblePlan, StationOnRoute, plan_fuel_stops
from .providers import METERS_PER_MILE, get_provider
from .station_index import StationsNotLoaded, get_station_index


# Two requests for the same new route at the same moment must not both call the
# routing API: the second one waits for the first and then reads the cache.
_route_locks = [threading.Lock() for _ in range(64)]


def _num(value):
    """12.5 -> "12.5", 250.0 -> "250" (for URLs)."""
    return f"{value:.6f}".rstrip("0").rstrip(".")


def _cache_key(start, finish, *params):
    raw = json.dumps(
        [round(start.lat, 5), round(start.lng, 5), round(finish.lat, 5), round(finish.lng, 5),
         *params, settings.FUEL_ROUTE["PROVIDER"]]
    )
    return "route:" + hashlib.sha1(raw.encode()).hexdigest()


def plan_route(start_query, finish_query, start_fuel_miles=None, corridor_miles=None, stop_cost_usd=None,
               reserve_miles=None):
    """Return the API response dict.

    Raises GeocodingError, StationsNotLoaded, RoutingError (NoRouteError), NoFeasiblePlan.
    """
    t0 = time.perf_counter()
    cfg = settings.FUEL_ROUTE
    tank = cfg["TANK_RANGE_MILES"]
    mpg = cfg["MILES_PER_GALLON"]
    corridor = float(corridor_miles or cfg["CORRIDOR_MILES"])
    start_fuel = tank if start_fuel_miles is None else float(start_fuel_miles)
    stop_cost = cfg["STOP_COST_USD"] if stop_cost_usd is None else float(stop_cost_usd)
    reserve = cfg["RESERVE_MILES"] if reserve_miles is None else float(reserve_miles)
    detour_factor = cfg["DETOUR_FACTOR"]

    try:
        start = geocoder.geocode(start_query)
    except geocoder.GeocodingError as exc:
        exc.field = "start"
        raise
    try:
        finish = geocoder.geocode(finish_query)
    except geocoder.GeocodingError as exc:
        exc.field = "finish"
        raise

    idx = get_station_index()
    if len(idx) == 0:
        raise StationsNotLoaded()  # before spending a routing call

    key = _cache_key(start, finish, start_fuel, corridor, stop_cost, reserve, detour_factor)
    cached = cache.get(key)
    if cached:
        cached = {**cached, "summary": {**cached["summary"], "cached": True, "routing_calls": 0, "routing_ms": 0,
                                         "computed_in_ms": round((time.perf_counter() - t0) * 1000, 1)}}
        return cached

    # The route itself is cached separately, so changing a planning option
    # (start fuel, stop cost, corridor, reserve) for the same trip needs no new API call.
    route_key = _cache_key(start, finish, "route")
    route = cache.get(route_key)
    routing_calls, routing_ms = 0, 0.0
    if route is None:
        with _route_locks[hash(route_key) % len(_route_locks)]:
            route = cache.get(route_key)
            if route is None:
                t_call = time.perf_counter()
                route = get_provider().route(start, finish)  # the only external call
                routing_calls, routing_ms = 1, (time.perf_counter() - t_call) * 1000
                route.outline = simplify_line(route.coords, _line_tolerance(route))  # once per route
                cache.set(route_key, route, cfg["CACHE_TTL_SECONDS"])

    # Plan on the same 0.1-mile grid the response reports, so the numbers a client
    # sees (distance, mile markers, fuel) always add up exactly.
    total_miles = round(route.distance_miles, 1)
    line = densify(route.coords, total_miles=total_miles)

    def stations_within(miles):
        match = stations_along_route(line, idx.lat, idx.lng, idx.xyz, miles)
        return [
            StationOnRoute(ref=(int(i), float(off)), mile=min(round(float(mile), 1), total_miles),
                           price=float(idx.price[i]), detour=round(float(off) * detour_factor, 1))
            for i, off, mile in zip(match.station_idx, match.offset_miles, match.mile_marker)
        ]

    candidates = stations_within(corridor)
    try:
        plan = plan_fuel_stops(candidates, total_miles, tank, mpg, start_fuel, stop_cost, reserve)
    except NoFeasiblePlan as exc:
        # Say what would make the trip possible, and hand over the route so a map can show the gap.
        exc.ways_out = _ways_out(exc, candidates, stations_within, total_miles, tank, mpg, start_fuel,
                                 corridor, reserve)
        exc.hint = _hint(exc.ways_out, reserve)
        exc.start, exc.finish = _place(start), _place(finish)
        exc.route = {"type": "FeatureCollection",
                     "features": _route_features(start, finish, route)
                     + [_gap_feature(line, exc, _line_tolerance(route))]}
        raise
    # The absolute cheapest plan (no cost per stop), reported next to the chosen one
    # so the price of making fewer stops is visible. A few milliseconds.
    cheapest = plan if stop_cost == 0 else plan_fuel_stops(
        candidates, total_miles, tank, mpg, start_fuel, stop_cost=0.0, reserve_miles=reserve)
    if plan.total_cost - cheapest.total_cost < 0.005:   # same money: the chosen plan is the cheapest
        cheapest = plan

    # Options that differ from the defaults, so map_url shows this same plan.
    options = {}
    if start_fuel != tank:
        options["start_fuel_miles"] = _num(start_fuel)
    if stop_cost != cfg["STOP_COST_USD"]:
        options["stop_cost_usd"] = _num(stop_cost)
    if corridor != cfg["CORRIDOR_MILES"]:
        options["corridor_miles"] = _num(corridor)
    if reserve != cfg["RESERVE_MILES"]:
        options["reserve_miles"] = _num(reserve)

    result = _build_response(start, finish, route, plan, cheapest, idx, len(candidates), corridor,
                             stop_cost, options)
    result["summary"]["computed_in_ms"] = round((time.perf_counter() - t0) * 1000, 1)
    result["summary"]["routing_ms"] = round(routing_ms, 1)
    result["summary"]["routing_calls"] = routing_calls
    cache.set(key, result, cfg["CACHE_TTL_SECONDS"])
    return result


WIDER_CORRIDORS = (15.0, 20.0, 30.0, 50.0)  # miles; 50 is the most the API accepts


def _ways_out(exc, candidates, stations_within, total_miles, tank, mpg, start_fuel, corridor, reserve):
    """Options that would make an impossible trip possible:
    {"start_fuel_miles": .., "corridor_miles": .., "reserve_miles": 0}."""

    def possible(stations, fuel, keep=reserve):
        try:
            plan_fuel_stops(stations, total_miles, tank, mpg, fuel, reserve_miles=keep)
            return True
        except NoFeasiblePlan:
            return False

    ways = {}
    if exc.from_mile == 0 and start_fuel < tank:        # stuck on the first leg: more fuel at the start?
        needed = math.ceil((exc.needed_miles + reserve) * 10 - 1e-6) / 10
        if needed <= tank and possible(candidates, needed):
            ways["start_fuel_miles"] = needed
    for wider in WIDER_CORRIDORS:                        # or stations a bit further from the route?
        if wider > corridor and possible(stations_within(wider), start_fuel):
            ways["corridor_miles"] = wider
            break
    if reserve > 0 and possible(candidates, start_fuel, keep=0.0):   # or only by using the reserve?
        ways["reserve_miles"] = 0
    return ways


def _hint(ways, reserve=0.0):
    fuel, wider = ways.get("start_fuel_miles"), ways.get("corridor_miles")
    parts = []
    if fuel:
        parts.append(f"at least {_num(fuel)} miles of fuel at the start")
    if wider:
        parts.append(f"stations up to {_num(wider)} miles from the route (corridor_miles={_num(wider)})")
    hint = "It works with " + ", or with ".join(parts) + "." if parts else ""
    if "reserve_miles" in ways:
        # Possible, but not something to count on: say so instead of offering it as a plain fix.
        hint = (hint + " " if hint else "") + (
            f"The truck can make it only by using its {_num(reserve)}-mile reserve (reserve_miles=0).")
    if hint:
        return hint
    return ("There is no station within 50 miles of that stretch either. Only US stations are loaded, "
            "so a route through Canada or very remote country can have such a gap.")


def _place(location):
    return {"label": location.label, "lat": location.lat, "lng": location.lng}


def _line_tolerance(route):
    """How far (metres) the drawn line may stray from the road: 15 on a short trip, up to 100 coast to coast."""
    return min(100.0, max(15.0, route.distance_miles * METERS_PER_MILE / 50_000))


def _lng_lat(points):
    """(lat, lng) rows -> GeoJSON [lng, lat] pairs."""
    return np.round(points[:, ::-1], 5).tolist()


def _route_features(start, finish, route):
    return [
        {
            "type": "Feature",
            "geometry": {"type": "LineString", "coordinates": _lng_lat(route.outline)},
            "properties": {"kind": "route", "distance_miles": round(route.distance_miles, 1)},
        },
        _point(start.lat, start.lng, {"kind": "start", "label": start.label}),
        _point(finish.lat, finish.lng, {"kind": "finish", "label": finish.label}),
    ]


def _gap_feature(line, exc, tolerance_m):
    """The stretch of the route the truck cannot cross, as its own line."""
    inside = (line.mile >= exc.from_mile) & (line.mile <= exc.to_mile)
    stretch = simplify_line(np.column_stack((line.lat[inside], line.lng[inside])), tolerance_m)
    return {
        "type": "Feature",
        "geometry": {"type": "LineString", "coordinates": _lng_lat(stretch)},
        "properties": {"kind": "gap", "from_mile": round(exc.from_mile, 1), "to_mile": round(exc.to_mile, 1)},
    }


def _build_response(start, finish, route, plan, cheapest, idx, n_candidates, corridor, stop_cost, options):
    stops = []
    features = _route_features(start, finish, route)
    for n, stop in enumerate(plan.stops, start=1):
        i, offset = stop.station.ref
        info = {
            "order": n,
            **idx.records[i],
            "lat": round(float(idx.lat[i]), 6),
            "lng": round(float(idx.lng[i]), 6),
            "mile_marker": round(stop.station.mile, 1),
            "offset_miles": round(offset, 1),
            # Miles driven off the route for this stop, there and back (an estimate: see README).
            "detour_miles": round(stop.detour_miles, 1),
            "price_per_gallon": round(stop.station.price, 3),
            # Fuel in the tank at the pump, after the way in.
            "arrive_fuel_miles": round(stop.arrive_fuel_miles, 1),
            "gallons": round(stop.gallons, 2),
            "cost": round(stop.cost, 2),
        }
        stops.append(info)
        features.append(_point(info["lat"], info["lng"], {"kind": "fuel_stop", **info}))

    # Labels are "City, ST" or "lat,lng", both of which the API accepts back.
    params = urlencode({"start": start.label, "finish": finish.label, **options})
    return {
        "start": _place(start),
        "finish": _place(finish),
        "summary": {
            "distance_miles": round(route.distance_miles, 1),
            "duration_hours": round(route.duration_seconds / 3600, 1),
            "tank_range_miles": plan.tank_range_miles,
            "miles_per_gallon": plan.mpg,
            "start_fuel_miles": plan.start_fuel_miles,
            "fuel_stops": len(stops),
            "gallons_bought": round(plan.gallons_bought, 2),
            "total_fuel_cost": round(plan.total_cost, 2),
            "avg_price_per_gallon": round(plan.total_cost / plan.gallons_bought, 3) if plan.stops else None,
            "cheapest_possible_cost": round(cheapest.total_cost, 2),
            "cheapest_possible_stops": len(cheapest.stops),
            "detour_miles": round(plan.detour_miles, 1),
            "miles_driven": round(plan.miles_driven, 1),
            "gallons_used_trip": round(plan.gallons_used, 2),
            "fuel_left_at_finish_miles": round(plan.end_fuel_miles, 1),
            "reserve_miles": plan.reserve_miles,
            "lowest_fuel_miles": round(plan.lowest_fuel_miles, 1),
            "stations_in_corridor": n_candidates,
            "corridor_miles": corridor,
            "stop_cost_usd": stop_cost,
            "routing_provider": route.provider,
            "routing_calls": 1,
            "cached": False,
        },
        "fuel_stops": stops,
        "route": {"type": "FeatureCollection", "features": features},
        "map_url": f"/api/v1/route/map/?{params}",
    }


def _point(lat, lng, props):
    return {"type": "Feature", "geometry": {"type": "Point", "coordinates": [lng, lat]}, "properties": props}
