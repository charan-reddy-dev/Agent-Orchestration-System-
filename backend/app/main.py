import gzip
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.api import access, admin, ai_config, auth, health, runs, style, uploads, workspaces
from app.config import Settings, get_settings
from app.errors import install_error_handlers
from app.observability.logging import configure_logging, startup_summary
from app.observability.middleware import RequestContextMiddleware
from app.observability.tracing import configure_tracing
from app.services.events import broadcaster
from app.version import __version__
from app.web import BodySizeLimitMiddleware, csp_header, mount_spa

_GZIP_MIN_BYTES = 512


class SelectiveGZipMiddleware:
    """Pure-ASGI gzip compression for buffered responses >= 512 B.

    Strictly bypasses SSE (`text/event-stream`) and already-encoded responses so live streams
    stay unbuffered with zero added latency.
    """

    def __init__(self, app: ASGIApp, *, minimum_size: int = _GZIP_MIN_BYTES, compresslevel: int = 6) -> None:
        self.app = app
        self.minimum_size = minimum_size
        self.compresslevel = compresslevel

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        accept = dict(scope.get("headers", ())).get(b"accept-encoding", b"").lower()
        if b"gzip" not in accept or scope.get("method") == "HEAD":
            await self.app(scope, receive, send)
            return

        start_message: Message | None = None
        passthrough = False
        body_parts: list[bytes] = []
        body_size = 0

        async def send_wrapper(message: Message) -> None:
            nonlocal start_message, passthrough, body_size
            if message["type"] == "http.response.start":
                headers = list(message.get("headers", ()))
                header_map = {k.lower(): v.lower() for k, v in headers}
                content_type = header_map.get(b"content-type", b"")
                already_encoded = b"content-encoding" in header_map
                if already_encoded or b"text/event-stream" in content_type or message["status"] < 200:
                    passthrough = True
                    await send(message)
                    return
                start_message = message
                return
            if message["type"] == "http.response.body":
                if passthrough or start_message is None:
                    await send(message)
                    return
                chunk = message.get("body", b"")
                if chunk:
                    body_parts.append(chunk)
                    body_size += len(chunk)
                if message.get("more_body", False):
                    # Stream responses that grow past 10 MB uncompressed without buffering further.
                    if body_size > 10 * 1024 * 1024:
                        passthrough = True
                        await send(start_message)
                        await send(
                            {"type": "http.response.body", "body": b"".join(body_parts), "more_body": True}
                        )
                        body_parts.clear()
                    return
                raw = b"".join(body_parts)
                body_parts.clear()
                headers = list(start_message.get("headers", ()))
                if body_size >= self.minimum_size:
                    compressed = gzip.compress(raw, compresslevel=self.compresslevel)
                    if len(compressed) < len(raw):
                        headers = [
                            (k, v) for k, v in headers if k.lower() not in (b"content-length", b"vary")
                        ]
                        headers.append((b"content-encoding", b"gzip"))
                        headers.append((b"content-length", str(len(compressed)).encode()))
                        headers.append((b"vary", b"Accept-Encoding"))
                        start_message["headers"] = headers
                        await send(start_message)
                        await send({"type": "http.response.body", "body": compressed, "more_body": False})
                        return
                await send(start_message)
                await send({"type": "http.response.body", "body": raw, "more_body": False})
                return
            await send(message)

        await self.app(scope, receive, send_wrapper)


@asynccontextmanager
async def _lifespan(_: FastAPI) -> AsyncIterator[None]:
    try:
        yield
    finally:
        broadcaster.stop_listener()


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()
    if problems := settings.web_problems():
        raise ValueError("unsafe production configuration: " + "; ".join(problems))
    configure_logging(settings.log_level, settings.log_json)
    configure_tracing(settings, "aos-api")
    prod = settings.env == "prod"
    app = FastAPI(
        title="Agent Orchestration System API",
        version=__version__,
        # Interactive docs and the schema document are development aids, not public surface.
        docs_url=None if prod else "/api/docs",
        redoc_url=None,
        openapi_url=None if prod else "/api/openapi.json",
        lifespan=_lifespan,
    )
    # Added first, so it runs inside the request-context middleware (errors carry request ids).
    app.add_middleware(SelectiveGZipMiddleware)
    app.add_middleware(BodySizeLimitMiddleware, settings=get_settings)
    app.add_middleware(RequestContextMiddleware, production=prod)
    install_error_handlers(app)
    routers = (
        health.router,
        auth.router,
        access.router,
        admin.router,
        workspaces.router,
        runs.router,
        uploads.router,
        style.router,
        ai_config.router,
    )
    for router in routers:
        app.include_router(router)
    if settings.static_dir is not None:
        mount_spa(app, settings.static_dir, csp=csp_header(settings))
    startup_summary(settings, "api")
    return app


app = create_app()
