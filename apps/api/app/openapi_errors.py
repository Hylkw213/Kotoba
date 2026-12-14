"""Makes `/openapi.json` describe the errors the api really returns.

FastAPI only documents what a route declares: its success response and
the 422 of request validation. The routers also raise plain
`HTTPException`s (400 bad input, 404 not found, 409 conflict, 410 gone, 413/415 for
uploads, 502 engine unreachable, a 422 of their own with a string
`detail`), and the guard middleware answers 401/403/421. A client
generated from the schema, or a fuzzer (`scripts/chaos/api-fuzz.sh`),
then sees answers the schema says can't happen.

Rather than repeat `responses=` on some 95 routes, `install` post-processes
the generated schema once: every operation gets those error responses,
each with the `{"detail": "..."}` body `HTTPException` sends, and the
422 documents both shapes of `detail`.
"""

from __future__ import annotations

from typing import Any

from fastapi import FastAPI

_ERROR_SCHEMA_NAME = "ErrorDetail"
_ERROR_SCHEMA: dict[str, Any] = {
    "title": _ERROR_SCHEMA_NAME,
    "type": "object",
    # `detail` from `HTTPException`; a few routes answer with their own
    # body instead (`routers/audio.py`'s `{"status": ...}`), so nothing is
    # required.
    "properties": {"detail": {"title": "Detail", "type": "string"}},
}
_ERROR_REF = {"$ref": f"#/components/schemas/{_ERROR_SCHEMA_NAME}"}
_VALIDATION_REF = {"$ref": "#/components/schemas/HTTPValidationError"}

# Status codes any route may answer with, besides its own.
_COMMON_ERRORS = {
    "400": "Bad request",
    "401": "Missing or wrong api token",
    "403": "Cross-site request refused",
    "404": "Not found",
    "409": "Conflict with the current state",
    "410": "Gone for good",
    "413": "Upload too large",
    "415": "Unsupported file type",
    "421": "Wrong Host header",
    "502": "An engine couldn't be reached",
}
_METHODS = ("get", "put", "post", "delete", "patch", "head", "options")


def _error_response(description: str) -> dict[str, Any]:
    return {"description": description, "content": {"application/json": {"schema": _ERROR_REF}}}


def add_error_responses(schema: dict[str, Any]) -> dict[str, Any]:
    """Adds the common error responses to every operation of `schema` (in
    place, and returns it). A response a route declares itself is kept,
    except that a 422 also allows a string `detail`."""
    schema.setdefault("components", {}).setdefault("schemas", {})[_ERROR_SCHEMA_NAME] = _ERROR_SCHEMA
    has_validation = "HTTPValidationError" in schema["components"]["schemas"]
    for path_item in schema.get("paths", {}).values():
        for method in _METHODS:
            op = path_item.get(method)
            if op is None:
                continue
            responses = op.setdefault("responses", {})
            for code, description in _COMMON_ERRORS.items():
                responses.setdefault(code, _error_response(description))
            existing = responses.get("422")
            if existing is None or not has_validation:
                responses.setdefault("422", _error_response("Invalid request"))
            else:
                existing["content"] = {
                    "application/json": {"schema": {"anyOf": [_VALIDATION_REF, _ERROR_REF]}}
                }
    return schema


def install(app: FastAPI) -> None:
    """Replaces `app.openapi` with one that adds the error responses (the
    result is cached by FastAPI, as before)."""
    original = app.openapi

    def openapi() -> dict[str, Any]:
        if app.openapi_schema is None:
            app.openapi_schema = add_error_responses(original())
        return app.openapi_schema

    app.openapi = openapi  # type: ignore[method-assign]
