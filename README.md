# Fuel Route API

[![CI](https://github.com/Code-Hacker26/fuel-route-api/actions/workflows/ci.yml/badge.svg)](https://github.com/Code-Hacker26/fuel-route-api/actions/workflows/ci.yml)

Django API that takes a start and finish in the USA and returns the route, the
cheapest places to fuel up along it (500-mile range), and the total fuel cost at
10 miles per gallon.

- **One routing API call per request** (OSRM, free, no key). Repeat requests: zero.
- Station coordinates and input geocoding are done **offline** from the US Census
  gazetteer, so nothing else touches the network.
- Plans a driver can count on: the way to each pump and back is counted in the
  fuel, and the truck never goes below a 25-mile reserve.
- Typical response: ~50 ms for a 700-mile trip, ~0.15 s coast to coast (about 45 ms
  is this code, the rest is the routing call), ~5 ms when cached.

![New York to Los Angeles: route, fuel stops and cost](docs/map.jpg)

## Quick start

```bash
python -m venv .venv && source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -r requirements.txt                      # Python 3.12+ (Django 6.1)
python manage.py migrate
python manage.py load_stations                       # CSV -> DB, ~2 s
python manage.py runserver
```

Or with Docker: `docker compose up --build` (API on http://localhost:8000).

Open http://localhost:8000/ for a small form that shows the route and fuel stops on a map.

Run the tests: `python manage.py test tests`

## API

### `POST /api/v1/route/`

```bash
curl -X POST http://localhost:8000/api/v1/route/ \
  -H "Content-Type: application/json" \
  -d '{"start": "New York, NY", "finish": "Los Angeles, CA"}'
```

| Field | Required | Notes |
|---|---|---|
| `start`, `finish` | yes | `"City, ST"`, `"City, State"`, `"lat,lng"` or `{"lat": .., "lng": ..}` |
| `start_fuel_miles` | no | Fuel in the tank at the start, in miles. Default 500 (full tank). |
| `stop_cost_usd` | no | Planning cost of one extra stop. Default 10. `0` = cheapest fuel, ignoring stops. |
| `reserve_miles` | no | Fuel the plan never uses, in miles. Default 25. `0` = plan down to an empty tank. |
| `corridor_miles` | no | Max distance of a station from the route. Default 10. |

`GET /api/v1/route/?start=...&finish=...` does the same with query parameters.

Response (trimmed):

```json
{
  "summary": {
    "distance_miles": 2810.5, "duration_hours": 50.3, "fuel_stops": 7,
    "gallons_bought": 237.83, "total_fuel_cost": 732.25, "avg_price_per_gallon": 3.079,
    "cheapest_possible_cost": 727.13, "cheapest_possible_stops": 11,
    "detour_miles": 42.8, "miles_driven": 2853.3,
    "reserve_miles": 25.0, "lowest_fuel_miles": 25.0, "fuel_left_at_finish_miles": 25.0,
    "start_fuel_miles": 500.0, "stations_in_corridor": 449,
    "routing_calls": 1, "cached": false, "computed_in_ms": 138.5
  },
  "fuel_stops": [
    {"order": 1, "opis_id": 72445, "name": "SHEETZ #639", "address": "I-80 Exit 223",
     "city": "Youngstown", "state": "OH", "lat": 41.099095, "lng": -80.645902,
     "mile_marker": 396.1, "offset_miles": 3.8, "detour_miles": 9.8, "price_per_gallon": 3.059,
     "arrive_fuel_miles": 99.0, "gallons": 40.1, "cost": 122.67}
  ],
  "route": {"type": "FeatureCollection", "features": ["route LineString + start/finish/stop Points"]},
  "map_url": "/api/v1/route/map/?start=New+York%2C+NY&finish=Los+Angeles%2C+CA"
}
```

`route` is GeoJSON (paste it into geojson.io). `map_url` opens a Leaflet map of the
same plan (same options), served from the cache, so it costs no extra routing call.
`cheapest_possible_cost` / `cheapest_possible_stops` show the absolute cheapest plan
next to the chosen one (see "Choosing the stops").

Every error is JSON with an `error` code and a readable `detail`:

| Status | `error` | When |
|---|---|---|
| 400 | `invalid_request` | A missing or badly typed field (`fields` lists them) |
| 400 | `location_not_found` | A place that is not found, or coordinates outside the USA |
| 400 | `parse_error` | The body is not valid JSON |
| 422 | `no_feasible_plan` | A stretch longer than 500 miles without a station, or not enough starting fuel to reach the first one |
| 422 | `no_route` | No road between the two places (Honolulu to Los Angeles), or a point more than 15 miles from any road |
| 502 | `routing_failed` | The routing service is down, busy or answered badly |
| 503 | `stations_not_loaded` | `load_stations` has not been run |

Wrong method, wrong content type and unexpected failures use the same shape
(`method_not_allowed`, `unsupported_media_type`, `server_error`). URLs work with or
without the trailing slash.

A trip that cannot be done as asked says what would make it possible. `try` holds
option values that work (checked, not guessed), and `route` carries the route with
the stretch that cannot be crossed, which the map page draws in red with one-click
retry links:

```json
{"error": "no_feasible_plan",
 "detail": "The truck starts with 5 miles of fuel, but the first fuel station on the route is 9 miles away. The plan also needs 2 more miles to leave the route for the pump and 25 miles kept in reserve. It works with at least 36 miles of fuel at the start.",
 "gap": {"from_mile": 0.0, "to_mile": 9.0},
 "try": {"start_fuel_miles": 36.0},
 "route": {"type": "FeatureCollection", "features": ["route, start, finish and the gap"]}}
```

An unknown place comes with suggestions: close spellings in the same state first, then the same name
in other states, biggest first:

```json
{"error": "location_not_found", "field": "start",
 "detail": "'New York, RI': place not found in the US Census gazetteer. Did you mean New York, NY or New York, FL or New York, MO?",
 "suggestions": ["New York, NY", "New York, FL", "New York, MO"]}
```

`GET /api/v1/places/?state=TX` lists the place names in a state (used by the form's
city suggestions).

`GET /api/v1/health/` reports how many stations are loaded (503 if none).

## How it works

```
one-time:  CSV ──> keep US rows, one row per OPIS id (highest listed price)
               ──> City + State -> lat/lng from the Census gazetteer ──> SQLite

request:   "City, ST" -> lat/lng (in memory)
           ──> OSRM route (the only external call; cached)
           ──> stations within 10 mi of the route + their mile marker (KD-tree)
           ──> fuel plan (dynamic programming)
           ──> JSON + GeoJSON (cached)
```

**Stations near the route** (`routing/services/corridor.py`). The full route
geometry (~35k points coast to coast) is densified to ≤0.5-mile steps and put in a
`scipy` KD-tree on unit-sphere coordinates, so distances are true great-circle
distances with no map projection. Each station inside the route's bounding box
gets its nearest route point: that gives its distance from the road and its mile
marker. ~7 ms coast to coast.

**Choosing the stops** (`routing/services/optimizer.py`). The cheapest plan on a
fixed route has a known structure (Khuller, Malekian & Mestre, *To fill or not to
fill*): at every stop you either fill the tank or buy just enough to reach the next
stop. So the fuel on arrival at a stop is 0 or "tank minus distance from the
previous stop", which keeps a dynamic program small (O(n·k), k = stations per
tank). The destination acts as a free station, so the truck never buys more than
it needs to arrive.

The pure cheapest plan makes a lot of tiny top-ups on long routes (15 stops New
York to Los Angeles, some of 1-2 gallons). A truck stop costs real time, so the
planner adds `stop_cost_usd` (default $10) per stop when choosing:

| Route | stop_cost 0 | stop_cost 10 (default) |
|---|---|---|
| New York, NY → Los Angeles, CA | 11 stops, $727.13 | 7 stops, $732.25 |
| Seattle, WA → Miami, FL | 12 stops, $862.03 | 7 stops, $867.97 |
| Chicago, IL → Houston, TX | 4 stops, $179.46 | 2 stops, $180.01 |

`total_fuel_cost` is always the real money spent on fuel; the stop cost only
affects which stations are picked. Every response also reports the absolute
cheapest plan (`cheapest_possible_cost`, `cheapest_possible_stops`), so the price of
making fewer stops is visible: 1% or less on the routes above. Send
`"stop_cost_usd": 0` to get that plan itself.

**Possible is not the same as safe to promise.** A plan that works only if nothing
goes wrong is not one a driver should count on, so the planner counts two things
the textbook problem leaves out:

- *The way to the pump.* A station is `offset_miles` from the route in a straight
  line. Stopping there means driving that distance by road, there and back
  (straight line x 1.3, both ways: `detour_miles`). The planner burns that fuel,
  `arrive_fuel_miles` is the fuel at the pump after the way in, and a station far
  from the road has to be cheaper by enough to pay for the drive. New York to Los
  Angeles: 43 miles of detours over 7 stops.
- *A reserve.* The cheapest plan on paper reaches pumps with 0.0 miles left. By
  default the plan keeps 25 miles untouched (`reserve_miles`): the truck reaches
  every pump and the finish with at least that much. `lowest_fuel_miles` reports
  the tightest moment of the trip.

Both cost money and the response shows how much: the reserve adds about $5 to $11
on the routes above (compare with `"reserve_miles": 0`). When a trip works only by
using the reserve, the API does not quietly plan it; it answers 422 and says so:
"The truck can make it only by using its 25-mile reserve (reserve_miles=0)".

**Is it really the cheapest?** Checked three ways:

- Against an exact solver. `tests/test_optimizer.py` solves the same problem as a
  mixed-integer program (SciPy / HiGHS) that only knows the physics (tank between
  the reserve and full, a stop costs the way to the pump and back, must arrive),
  not the shortcut the dynamic program uses. On random
  routes, with and without a stop cost and with different starting fuel, both give
  the same optimum.
- On real routes. `python scripts/check_real_routes.py` runs that comparison on 11
  routes (up to 449 stations each), with the detours counted, in 6 settings (with
  and without the reserve, full and half tank, with and without a stop cost): all
  66 plans match the exact optimum to the cent.
- Against the classic greedy algorithm (kept as `greedy_fuel_plan`): same cost on
  500 random routes with `stop_cost=0`. Every plan is also "driven" in the tests to
  check it never runs dry and never overfills.

**Why not Dijkstra?** The plan is a shortest path through states (stop, fuel on
arrival), so a graph search finds it too. `python scripts/compare_planners.py`
solves real routes five ways (on the plain route line, without detours or a
reserve, so all five solve the same textbook problem). New York to Los Angeles,
449 stations:

| Method | Time | Result |
|---|---|---|
| This planner (one pass in route order) | 10 ms | optimum |
| Dijkstra over the same states | 450 ms | same optimum |
| A* (Dijkstra plus a lower bound) | 520 ms | same optimum |
| Classic greedy (cannot count a cost per stop) | 0.3 ms | same cost, 17 stops instead of 15 |
| Exact solver (MILP) | 0.6 to 2 s | same optimum |

The stations already lie in order along the road, so one pass in that order is
enough. Dijkstra has to find its order with a priority queue and handles each of
11,000 states on its own. The greedy is the fastest, but with equal prices it stops
more often than it needs to.

**The line on the map** (`simplify_line` in `routing/services/geo.py`). The full
route line is too big to send (35k points coast to coast). Taking every 24th point
strayed up to 2 km from the road on bends, so the line is thinned with
Douglas-Peucker instead: a point is dropped only if it lies within a tolerance of
the line between the points kept around it. The tolerance is 15 m on a short trip
and up to 100 m coast to coast, which leaves about 2,000 points coast to coast and
a few hundred on shorter trips.

## Where the time goes

`python scripts/time_stages.py` times each step of a first request. New York to
Los Angeles (2,810 miles), on a small cloud VM:

| Step | Time |
|---|---|
| Routing call (network + OSRM) | 25 to 400 ms |
| Decode the route line (35k points) | 5 ms |
| Thin the line for the map | 5 ms |
| Densify, mile markers | 5 ms |
| Stations near the route | 7 ms |
| Fuel plan, and the cheapest possible plan | 20 ms |
| Build the answer, JSON, gzip | 5 ms |
| **This code, total** | **~47 ms** |

The routing call is the part this code does not control: ~25 ms for a short route
on an open connection, ~85 ms coast to coast, ~130 ms more when a new connection
has to be set up (the server closes idle ones after about a minute), and more when
the public server is busy. A repeat request skips all of it (~5 ms).

Two things came out of profiling:

- Decoding the route line in a Python loop took 37 ms, more than every other step
  together. With array operations it takes 5 ms.
- The route line is requested with 5 decimals (about 1 m) instead of 6. That makes
  the routing call ~20 ms faster coast to coast, and on 84 recorded requests every
  plan kept the same stations and the same cost.

## Assumptions

- The truck starts with a full tank (500 miles). The task says a 500-mile range means
  several fuel-ups *might* be needed, so a trip shorter than the range needs none.
  `total_fuel_cost` is the money spent at the stops; the trip burns
  `gallons_used_trip`, of which `gallons_bought` are bought on the way and the rest
  was in the tank at the start. Change the starting fuel with `start_fuel_miles`.
- The plan buys only what the trip needs plus the reserve, so the truck arrives with
  25 miles left (`fuel_left_at_finish_miles`), or empty with `reserve_miles=0`.
- Station price: 597 station ids are listed with more than one price (same address
  and city, the name spelled slightly differently; typically 9 cents apart, up to 90).
  The file does not say which row is current, so the highest is used: the driver
  never pays more per gallon than the plan says.
- Detour to a pump = straight-line distance from the route x 1.3 (`DETOUR_FACTOR`),
  each way. Station positions are city centres (next point), so this is an estimate
  on the safe side: a truck stop at the exit is usually closer than its city's centre.
- Station position: the CSV has no coordinates, so each station is placed at its
  city's Census coordinates. 97.3% of the 6,626 US stations are placed (177 are in
  small unincorporated places that are not in the gazetteer and are skipped; the
  620 Canadian rows are ignored).
- Place names: Census names are reduced to everyday ones ("Nashville-Davidson
  metropolitan government (balance)" is found as Nashville), and six cities whose
  Census centre point is far from downtown are corrected by hand (San Francisco's
  is 34 miles out in the Pacific). A test checks 46 well-known cities.
- "Near the route" = within 10 miles of it.
- OSRM's public server uses a car profile. Set `ROUTING_PROVIDER=ors` and
  `ORS_API_KEY` to use OpenRouteService's heavy-goods-vehicle profile instead.

## Limitations / next steps

- Fuel tax. Fleets pay diesel tax by the miles driven in each state (IFTA), with
  credit for the tax already paid at the pump. So the price that really matters at
  a station is the pump price minus that state's tax. With a table of state rates
  the planner would minimise that net cost; only the price per station changes,
  the algorithm stays the same.
- US stations only. If the route cuts through Canada (northern Maine to the
  Midwest, anything to Alaska), the Canadian stretch has no stations and the API
  reports the gap (and whether a wider corridor would close it) instead of a plan.
- Coordinates given as `lat,lng` must be inside a bounding box and within 50 miles
  of a US place. That rejects the sea and most of Canada and Mexico, but not towns
  right across the border.
- City-level station coordinates: a station in a big city can be a few miles from
  where the pin is. Geocoding the exit text ("I-44, EXIT 283") would fix it.
- The OSRM demo server has no SLA; in production I'd self-host OSRM with US data.
- The detour is an estimate (see Assumptions). With real station coordinates the
  same code would use the true distance to each pump.
- `duration_hours` is driving time on the route; time at the pumps and on the
  detours is not added.
- One fuel economy for the whole trip (10 mpg). Hills, load and weather change it;
  the reserve is what covers that today.
- In-memory cache and station arrays per process, so the Docker image runs one
  gunicorn process with threads, and the server needs a restart after
  `load_stations`. Redis for several workers; PostGIS if the station list grows a lot.

## Layout

```
config/                     settings (env-driven), urls
stations/                   TruckStop model, load_stations / build_places commands
routing/services/
    geocoder.py             "City, ST" -> lat/lng from data/us_places.csv
    providers.py            OSRM / OpenRouteService clients (one call each)
    corridor.py             stations along the route + mile markers
    optimizer.py            fuel plan (DP + classic greedy)
    planner.py              ties it together, caching, response
routing/views.py            API + map view
routing/templates/          Leaflet map
tests/                      optimizer, geometry, API (routing mocked)
data/                       fuel price CSV, us_places.csv (from Census gazetteer 2025)
scripts/check_real_routes.py  planner vs exact solver on 11 real routes
scripts/time_stages.py        time of each step of a request
scripts/compare_planners.py   the planner against Dijkstra, A*, greedy and the exact solver
postman_collection.json     ready-made requests
```
