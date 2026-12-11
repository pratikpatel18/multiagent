"""One error envelope for every failure: {"error": {code, message, details, request_id}}. No stack traces."""
import logging
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

log = logging.getLogger(__name__)
_STATUS_CODE = {400: "BAD_REQUEST", 401: "UNAUTHORIZED", 404: "NOT_FOUND", 405: "BAD_REQUEST",
                409: "CONFLICT", 413: "PAYLOAD_TOO_LARGE", 422: "VALIDATION_ERROR", 429: "RATE_LIMITED"}


class ApiError(Exception):
    def __init__(self, status: int, code: str, message: str, details: list[dict[str, Any]] | None = None,
                 headers: dict[str, str] | None = None):
        super().__init__(message)
        self.status, self.code, self.message = status, code, message
        self.details, self.headers = details or [], headers or {}


def error_response(request: Request, status: int, code: str, message: str,
                   details: list[dict[str, Any]] | None = None, headers: dict[str, str] | None = None) -> JSONResponse:
    rid = getattr(request.state, "request_id", None)
    body = {"error": {"code": code, "message": message, "details": details or [], "request_id": rid}}
    return JSONResponse(body, status_code=status, headers={**(headers or {}), **({"X-Request-ID": rid} if rid else {})})


def install_error_handlers(app: FastAPI) -> None:
    @app.exception_handler(ApiError)
    async def _api(request: Request, e: ApiError) -> JSONResponse:
        return error_response(request, e.status, e.code, e.message, e.details, e.headers)

    @app.exception_handler(RequestValidationError)
    async def _validation(request: Request, e: RequestValidationError) -> JSONResponse:
        errors = e.errors()
        if any(x["type"] == "json_invalid" for x in errors):
            return error_response(request, 400, "BAD_REQUEST", "Malformed JSON body")
        details = [{"field": ".".join(str(p) for p in x["loc"] if p != "body"), "issue": x["type"]} for x in errors]
        first = errors[0]
        return error_response(request, 422, "VALIDATION_ERROR",
                              f"{details[0]['field'] or 'request'}: {first['msg']}", details)

    @app.exception_handler(StarletteHTTPException)
    async def _http(request: Request, e: StarletteHTTPException) -> JSONResponse:
        return error_response(request, e.status_code, _STATUS_CODE.get(e.status_code, "BAD_REQUEST"), str(e.detail))

    @app.exception_handler(Exception)
    async def _unexpected(request: Request, e: Exception) -> JSONResponse:
        log.exception("unhandled error on %s %s", request.method, request.url.path)  # details stay in the log
        return error_response(request, 500, "INTERNAL_ERROR", "Something went wrong on our side.")
