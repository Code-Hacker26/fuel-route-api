"""Orchestrates one route request: geocode -> route (1 API call) -> stations -> plan."""

import hashlib
import json
import threading
import time
from urllib.parse import urlencode

from django.conf import settings
from django.core.cache import cache

from . import geocoder
from .corridor import densify, stations_along_route
from .geo import downsample
from .optimizer import StationOnRoute, plan_fuel_stops
from .providers import get_provider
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


def plan_route(start_query, finish_query, start_fuel_miles=None, corridor_miles=None, stop_cost_usd=None):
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

    key = _cache_key(start, finish, start_fuel, corridor, stop_cost)
    cached = cache.get(key)
    if cached:
        cached = {**cached, "summary": {**cached["summary"], "cached": True, "routing_calls": 0, "routing_ms": 0,
                                         "computed_in_ms": round((time.perf_counter() - t0) * 1000, 1)}}
        return cached

    # The route itself is cached separately, so changing a planning option
    # (start fuel, stop cost, corridor) for the same trip needs no new API call.
    route_key = _cache_key(start, finish, "route")
    route = cache.get(route_key)
    routing_calls = 0
    if route is None:
        with _route_locks[hash(route_key) % len(_route_locks)]:
            route = cache.get(route_key)
            if route is None:
                route = get_provider().route(start, finish)  # the only external call
                routing_calls = 1
                cache.set(route_key, route, cfg["CACHE_TTL_SECONDS"])
    t_route = time.perf_counter()

    # Plan on the same 0.1-mile grid the response reports, so the numbers a client
    # sees (distance, mile markers, fuel) always add up exactly.
    total_miles = round(route.distance_miles, 1)
    line = densify(route.coords, total_miles=total_miles)
    match = stations_along_route(line, idx.lat, idx.lng, idx.xyz, corridor)
    candidates = [
        StationOnRoute(ref=(int(i), float(off)), mile=min(round(float(mile), 1), total_miles),
                       price=float(idx.price[i]))
        for i, off, mile in zip(match.station_idx, match.offset_miles, match.mile_marker)
    ]
    plan = plan_fuel_stops(candidates, total_miles, tank, mpg, start_fuel, stop_cost)
    # The absolute cheapest plan (no cost per stop), reported next to the chosen one
    # so the price of making fewer stops is visible. A few milliseconds.
    cheapest = plan if stop_cost == 0 else plan_fuel_stops(
        candidates, total_miles, tank, mpg, start_fuel, stop_cost=0.0)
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

    result = _build_response(start, finish, route, plan, cheapest, idx, len(candidates), corridor,
                             stop_cost, options)
    result["summary"]["computed_in_ms"] = round((time.perf_counter() - t0) * 1000, 1)
    result["summary"]["routing_ms"] = round((t_route - t0) * 1000, 1)
    result["summary"]["routing_calls"] = routing_calls
    cache.set(key, result, cfg["CACHE_TTL_SECONDS"])
    return result


def _build_response(start, finish, route, plan, cheapest, idx, n_candidates, corridor, stop_cost, options):
    stops = []
    features = [
        {
            "type": "Feature",
            "geometry": {"type": "LineString",
                         "coordinates": [[round(lng, 5), round(lat, 5)] for lat, lng in downsample(route.coords)]},
            "properties": {"kind": "route", "distance_miles": round(route.distance_miles, 1)},
        },
        _point(start.lat, start.lng, {"kind": "start", "label": start.label}),
        _point(finish.lat, finish.lng, {"kind": "finish", "label": finish.label}),
    ]
    for n, stop in enumerate(plan.stops, start=1):
        i, offset = stop.station.ref
        info = {
            "order": n,
            **idx.records[i],
            "lat": round(float(idx.lat[i]), 6),
            "lng": round(float(idx.lng[i]), 6),
            "mile_marker": round(stop.station.mile, 1),
            "offset_miles": round(offset, 1),
            "price_per_gallon": round(stop.station.price, 3),
            "arrive_fuel_miles": round(stop.arrive_fuel_miles, 1),
            "gallons": round(stop.gallons, 2),
            "cost": round(stop.cost, 2),
        }
        stops.append(info)
        features.append(_point(info["lat"], info["lng"], {"kind": "fuel_stop", **info}))

    # Labels are "City, ST" or "lat,lng", both of which the API accepts back.
    params = urlencode({"start": start.label, "finish": finish.label, **options})
    return {
        "start": {"label": start.label, "lat": start.lat, "lng": start.lng},
        "finish": {"label": finish.label, "lat": finish.lat, "lng": finish.lng},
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
            "gallons_used_trip": round(plan.gallons_used, 2),
            "fuel_left_at_finish_miles": round(plan.end_fuel_miles, 1),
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
