"""Structured DRF exception handling for consistent JSON error payloads."""

from __future__ import annotations

import logging

from rest_framework import status
from rest_framework.response import Response
from rest_framework.views import exception_handler

logger = logging.getLogger(__name__)


class DomainError(Exception):
    """Base domain exception mapped to a clean HTTP error payload."""

    status_code = status.HTTP_400_BAD_REQUEST
    error_code = "domain_error"

    def __init__(self, message: str, *, details: dict | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.details = details or {}


class LocationResolutionError(DomainError):
    status_code = status.HTTP_400_BAD_REQUEST
    error_code = "location_resolution_error"


class NonUSLocationError(DomainError):
    status_code = status.HTTP_400_BAD_REQUEST
    error_code = "non_us_location"


class RoutingProviderError(DomainError):
    status_code = status.HTTP_502_BAD_GATEWAY
    error_code = "routing_provider_error"


class UnreachableRouteError(DomainError):
    status_code = status.HTTP_422_UNPROCESSABLE_ENTITY
    error_code = "unreachable_fuel_route"


def custom_exception_handler(exc: Exception, context: dict) -> Response | None:
    if isinstance(exc, DomainError):
        return Response(
            {
                "error": {
                    "code": exc.error_code,
                    "message": exc.message,
                    "details": exc.details,
                }
            },
            status=exc.status_code,
        )

    response = exception_handler(exc, context)
    if response is not None:
        return Response(
            {
                "error": {
                    "code": "validation_error"
                    if response.status_code == 400
                    else "api_error",
                    "message": "Request validation failed."
                    if response.status_code == 400
                    else str(response.data.get("detail", "Request failed.")),
                    "details": response.data,
                }
            },
            status=response.status_code,
        )

    logger.exception("Unhandled exception in API view", exc_info=exc)
    return Response(
        {
            "error": {
                "code": "internal_server_error",
                "message": "An unexpected internal error occurred.",
                "details": {},
            }
        },
        status=status.HTTP_500_INTERNAL_SERVER_ERROR,
    )
