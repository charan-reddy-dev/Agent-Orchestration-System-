"""Consistent JSON error envelope: {"error": {"code", "message", "request_id", "details"?}}."""

import logging
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy.exc import DataError as SQLAlchemyDataError
from sqlalchemy.exc import InterfaceError as SQLAlchemyInterfaceError
from sqlalchemy.exc import OperationalError as SQLAlchemyOperationalError
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.db.availability import Diagnosis
from app.observability.context import current_request_id

log = logging.getLogger("aos.errors")


class AppError(Exception):
    status_code = 400
    code = "bad_request"

    def __init__(self, message: str, *, details: Any = None, headers: dict[str, str] | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.details = details
        self.headers = headers


class Unauthenticated(AppError):
    status_code = 401
    code = "unauthenticated"


class Forbidden(AppError):
    status_code = 403
    code = "forbidden"


class NotFound(AppError):
    """Also used for resources in workspaces the caller cannot access, so IDs never leak."""

    status_code = 404
    code = "not_found"


class Conflict(AppError):
    status_code = 409
    code = "conflict"


class Unprocessable(AppError):
    status_code = 422
    code = "unprocessable"


class TooManyRequests(AppError):
    status_code = 429
    code = "rate_limited"


_HTTP_CODES = {
    400: "bad_request",
    401: "unauthenticated",
    403: "forbidden",
    404: "not_found",
    405: "method_not_allowed",
    409: "conflict",
    422: "unprocessable",
    429: "rate_limited",
}


def error_body(code: str, message: str, details: Any = None) -> dict[str, Any]:
    body: dict[str, Any] = {
        "code": code,
        "message": message,
        "request_id": current_request_id(),
    }
    if details is not None:
        body["details"] = details
    return {"error": body}


def install_error_handlers(app: FastAPI) -> None:
    @app.exception_handler(AppError)
    async def _app_error(_: Request, exc: AppError) -> JSONResponse:
        return JSONResponse(
            error_body(exc.code, exc.message, exc.details), status_code=exc.status_code, headers=exc.headers
        )

    @app.exception_handler(StarletteHTTPException)
    async def _http_error(_: Request, exc: StarletteHTTPException) -> JSONResponse:
        code = _HTTP_CODES.get(exc.status_code, "error")
        return JSONResponse(
            error_body(code, str(exc.detail)),
            status_code=exc.status_code,
            headers=exc.headers,
        )

    @app.exception_handler(RequestValidationError)
    async def _validation_error(_: Request, exc: RequestValidationError) -> JSONResponse:
        # Locations and messages only; never echo submitted values back.
        details = [
            {
                "loc": list(e.get("loc", ())),
                "msg": e.get("msg", ""),
                "type": e.get("type", ""),
            }
            for e in exc.errors()
        ]
        return JSONResponse(
            error_body("validation_error", "Request validation failed", details),
            status_code=422,
        )

    @app.exception_handler(SQLAlchemyDataError)
    async def _unstorable_data(_: Request, exc: Exception) -> JSONResponse:
        # Values PostgreSQL cannot store (e.g. U+0000 in text or JSON) come from the request:
        # 422, not a 500, and never the driver's message, which would echo the value.
        log.warning("request data rejected by the database", extra={"error": type(exc).__name__})
        return JSONResponse(
            error_body("unprocessable", "The request contains characters or values that cannot be stored"),
            status_code=422,
        )

    @app.exception_handler(SQLAlchemyOperationalError)
    @app.exception_handler(SQLAlchemyInterfaceError)
    async def _database_unavailable(_: Request, exc: Exception) -> JSONResponse:
        # A lost or unreachable database is an outage, not a bug: 503 with a reason code the
        # SPA can explain, and Retry-After. Never the host, user or driver message (ADR 0035).
        diagnosis = Diagnosis.from_exception(exc)
        log.error("database unavailable", extra={"reason": diagnosis.reason})
        return JSONResponse(
            error_body(
                "database_unavailable",
                "The database is unavailable; try again shortly",
                {"reason": diagnosis.reason},
            ),
            status_code=503,
            headers={"Retry-After": "10"},
        )


INTERNAL_ERROR_BODY = "An unexpected error occurred; quote the request id when reporting it"
