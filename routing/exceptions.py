"""One JSON shape for every API error: {"error": "<code>", "detail": "<text>"}."""

import logging

from rest_framework.exceptions import APIException
from rest_framework.response import Response
from rest_framework.views import exception_handler

log = logging.getLogger(__name__)


def api_exception_handler(exc, context):
    if isinstance(exc, RecursionError):  # JSON nested thousands of levels deep
        return Response({"error": "parse_error", "detail": "JSON is nested too deeply."}, status=400)

    response = exception_handler(exc, context)  # DRF's own errors: bad JSON, 405, 415, 404 ...
    if response is None:
        log.exception("Unhandled error in %s", context.get("view"), exc_info=exc)
        return Response({"error": "server_error", "detail": "Unexpected server error."}, status=500)

    code = exc.default_code if isinstance(exc, APIException) else {404: "not_found"}.get(response.status_code, "error")
    detail = response.data.get("detail", response.data) if isinstance(response.data, dict) else response.data
    response.data = {"error": code, "detail": str(detail)}
    return response
