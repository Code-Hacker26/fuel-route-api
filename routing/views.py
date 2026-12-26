from django.shortcuts import render
from rest_framework import status
from rest_framework.response import Response
from rest_framework.views import APIView

from .serializers import RouteRequestSerializer
from .services.geocoder import GeocodingError
from .services.optimizer import NoFeasiblePlan
from .services.planner import plan_route
from .services.providers import RoutingError
from .services.station_index import get_station_index


def _query(request):
    """Query params as a dict, ignoring blank values (e.g. empty form fields)."""
    return {k: v for k, v in request.query_params.dict().items() if v.strip()}


def _run(data):
    """Validate input and plan the route. Returns (body, http_status)."""
    serializer = RouteRequestSerializer(data=data)
    if not serializer.is_valid():
        return {"error": "invalid_request", "details": serializer.errors}, status.HTTP_400_BAD_REQUEST
    v = serializer.validated_data
    try:
        result = plan_route(
            v["start"], v["finish"],
            start_fuel_miles=v.get("start_fuel_miles"),
            corridor_miles=v.get("corridor_miles"),
            stop_cost_usd=v.get("stop_cost_usd"),
        )
        return result, 200
    except GeocodingError as exc:
        return {"error": "location_not_found", "field": getattr(exc, "field", None), "detail": str(exc)}, 400
    except NoFeasiblePlan as exc:
        return {"error": "no_feasible_plan", "detail": str(exc),
                "gap": {"from_mile": round(exc.from_mile, 1), "to_mile": round(exc.to_mile, 1)}}, 422
    except RoutingError as exc:
        return {"error": "routing_failed", "detail": str(exc)}, status.HTTP_502_BAD_GATEWAY


class RouteView(APIView):
    """Plan a route with the cheapest fuel stops.

    POST /api/v1/route/  {"start": "New York, NY", "finish": "Los Angeles, CA"}
    GET  /api/v1/route/?start=New York, NY&finish=Los Angeles, CA
    """

    def post(self, request):
        body, code = _run(request.data)
        return Response(body, status=code)

    def get(self, request):
        body, code = _run(_query(request))
        return Response(body, status=code)


class RouteMapView(APIView):
    """HTML map (Leaflet) of the same plan. Uses the cached result when available."""

    def get(self, request):
        body, code = _run(_query(request))
        return render(
            request, "routing/map.html",
            {"plan": body, "ok": code == 200, "error": body.get("detail") or body.get("details")},
            status=code,
        )


class HealthView(APIView):
    def get(self, request):
        return Response({"status": "ok", "stations_loaded": len(get_station_index())})


def home(request):
    """Start page: a form that opens the route map, plus links to the API."""
    return render(request, "routing/home.html")
