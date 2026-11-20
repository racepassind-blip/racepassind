"""Cheap liveness response with no database or provider calls."""

from typing import TypedDict


class HttpResponse(TypedDict):
    statusCode: int
    headers: dict[str, str]
    body: str


def handler(event: object, context: object) -> HttpResponse:
    """Return process liveness, not database or payment readiness."""
    return {
        "statusCode": 200,
        "headers": {
            "content-type": "application/json",
            "cache-control": "no-store",
            "x-content-type-options": "nosniff",
        },
        "body": '{"status":"ok","service":"sportpass-v2"}',
    }
