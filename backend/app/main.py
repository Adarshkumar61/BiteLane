import logging
import re
from contextlib import asynccontextmanager
from typing import AsyncIterator

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy.exc import SQLAlchemyError
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.api.router import api_router
from app.core.config import (
    get_settings,
    validate_auth_and_database_settings,
    validate_hosting_and_payment_settings,
    validate_notification_settings,
)
from app.core.logging import configure_logging
from app.services.menu_images import MAX_MENU_IMAGE_BYTES

logger = logging.getLogger("bitelane")
_MENU_IMAGE_UPLOAD_PATH_RE = re.compile(
    r"^/restaurants/[0-9a-fA-F-]{36}/menu/images$"
)


class _PayloadTooLargeError(Exception):
    pass


class SecurityAndRequestLimitMiddleware:
    """Enforce bounded request body size and baseline HTTP security headers."""

    def __init__(self, app: ASGIApp, *, max_body_bytes: int) -> None:
        self.app = app
        self.max_body_bytes = max_body_bytes

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        method = (scope.get("method") or "").upper()
        path = scope.get("path") or ""
        effective_max_bytes = (
            max(self.max_body_bytes, MAX_MENU_IMAGE_BYTES)
            if method == "POST" and _MENU_IMAGE_UPLOAD_PATH_RE.fullmatch(path)
            else self.max_body_bytes
        )

        headers = dict(scope.get("headers") or [])
        raw_content_length = headers.get(b"content-length")
        if raw_content_length is not None:
            try:
                content_length = int(raw_content_length.decode("ascii"))
            except ValueError:
                response = JSONResponse(
                    status_code=400,
                    content={"detail": "Invalid Content-Length header."},
                )
                await response(scope, receive, send)
                return
            if content_length > effective_max_bytes:
                response = JSONResponse(
                    status_code=413,
                    content={"detail": "Request payload is too large."},
                )
                await response(scope, receive, send)
                return

        received_bytes = 0
        response_started = False

        async def limited_receive() -> Message:
            nonlocal received_bytes
            message = await receive()
            if message.get("type") == "http.request":
                chunk = message.get("body", b"")
                received_bytes += len(chunk)
                if received_bytes > effective_max_bytes:
                    raise _PayloadTooLargeError()
            return message

        async def send_with_security_headers(message: Message) -> None:
            nonlocal response_started
            if message.get("type") == "http.response.start":
                response_started = True
                raw_headers = list(message.get("headers") or [])
                existing_names = {name.lower() for name, _ in raw_headers}
                defaults = (
                    (b"x-content-type-options", b"nosniff"),
                    (b"x-frame-options", b"DENY"),
                    (b"referrer-policy", b"strict-origin-when-cross-origin"),
                )
                for header_name, header_value in defaults:
                    if header_name not in existing_names:
                        raw_headers.append((header_name, header_value))
                message = {**message, "headers": raw_headers}
            await send(message)

        try:
            await self.app(scope, limited_receive, send_with_security_headers)
        except _PayloadTooLargeError:
            if not response_started:
                response = JSONResponse(
                    status_code=413,
                    content={"detail": "Request payload is too large."},
                )
                await response(scope, receive, send_with_security_headers)
                return
            raise
        except Exception as error:
            logger.error(
                "Unhandled error while processing HTTP request",
                extra={
                    "operation": "http_request",
                    "method": scope.get("method"),
                    "path": scope.get("path"),
                    "error_type": type(error).__name__,
                },
            )
            if not response_started:
                response = JSONResponse(
                    status_code=500,
                    content={"detail": "Internal server error."},
                )
                await response(scope, receive, send_with_security_headers)
                return
            raise


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    settings = get_settings()
    configure_logging(settings)
    logger.info(
        "BiteLane API starting",
        extra={"environment": settings.app_env, "version": settings.app_version},
    )
    if not settings.database_url:
        logger.info("DATABASE_URL is unset; skipping database engine creation")
    for warning in validate_auth_and_database_settings(settings):
        logger.warning(warning)
    for warning in validate_hosting_and_payment_settings(settings):
        logger.warning(warning)
    for warning in validate_notification_settings(settings):
        logger.warning(warning)
    yield
    logger.info("BiteLane API shutting down")


def create_app() -> FastAPI:
    settings = get_settings()
    application = FastAPI(
        title=settings.app_name,
        version=settings.app_version,
        lifespan=lifespan,
        docs_url="/docs" if not settings.is_production else None,
        redoc_url=None,
    )
    @application.exception_handler(SQLAlchemyError)
    async def sqlalchemy_exception_handler(request, exc: SQLAlchemyError) -> JSONResponse:
        driver_error = getattr(exc, "orig", None)
        logger.error(
            "Database error while handling HTTP request",
            extra={
                "operation": "database_query",
                "method": request.method,
                "path": request.url.path,
                "error_type": type(exc).__name__,
                "driver_error_type": type(driver_error).__name__ if driver_error else None,
            },
        )
        return JSONResponse(
            status_code=503,
            content={
                "detail": "Service temporarily unavailable. Could not reach the database."
            },
        )

    # Register inner middleware first so CORSMiddleware wraps all responses and errors.
    application.add_middleware(
        SecurityAndRequestLimitMiddleware,
        max_body_bytes=settings.max_request_body_bytes,
    )
    application.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origin_list,
        allow_credentials=True,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=[
            "Authorization",
            "Content-Type",
            "Idempotency-Key",
            "X-Razorpay-Signature",
            "x-razorpay-event-id",
        ],
    )
    application.include_router(api_router)
    return application


app = create_app()
