import logging
import re
import time
from uuid import uuid4

from fastapi import FastAPI, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.datastructures import Headers, MutableHeaders
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.request_context import get_request_id, reset_request_id, set_request_id

REQUEST_ID_HEADER = "X-Request-ID"
# Bahar se aaya ID sirf tab maante hain jab chhota aur saaf ho (log injection roko).
VALID_REQUEST_ID = re.compile(r"[A-Za-z0-9._-]{8,64}")

# Conversation endpoints me customer ka text ho sakta hai: cache kabhi nahi.
NO_STORE_PATH = re.compile(
    r"/tenants/[^/]+/conversations(?:/.*)?|/public/v1/conversations(?:/.*)?"
)

access_logger = logging.getLogger("app.access")
error_logger = logging.getLogger("app.errors")


class RequestIdMiddleware:
    """Har request ko ID deta hai, header me lautata hai, aur access log likhta hai.

    Bina handle hue error par 500 deta hai: body me sirf generic message aur
    request_id. Traceback sirf log me jata hai, client ko nahi.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        incoming = Headers(scope=scope).get(REQUEST_ID_HEADER)
        if incoming is not None and VALID_REQUEST_ID.fullmatch(incoming):
            request_id = incoming
        else:
            request_id = uuid4().hex
        token = set_request_id(request_id)
        started = time.perf_counter()
        status = 500
        response_started = False

        async def send_with_id(message: Message) -> None:
            nonlocal status, response_started
            if message["type"] == "http.response.start":
                response_started = True
                status = message["status"]
                headers = MutableHeaders(scope=message)
                headers[REQUEST_ID_HEADER] = request_id
                if NO_STORE_PATH.fullmatch(scope["path"]):
                    headers["Cache-Control"] = "no-store"
            await send(message)

        try:
            await self.app(scope, receive, send_with_id)
        except Exception:
            error_logger.exception("unhandled error")
            if not response_started:
                response = JSONResponse(
                    {"detail": "Internal server error", "request_id": request_id},
                    status_code=500,
                    headers={REQUEST_ID_HEADER: request_id},
                )
                await response(scope, receive, send)
        finally:
            access_logger.info(
                "request",
                extra={
                    "method": scope["method"],
                    "path": scope["path"],
                    "status": status,
                    "duration_ms": round((time.perf_counter() - started) * 1000, 2),
                },
            )
            reset_request_id(token)


async def http_exception_handler(
    request: Request, exc: StarletteHTTPException
) -> JSONResponse:
    return JSONResponse(
        {"detail": exc.detail, "request_id": get_request_id()},
        status_code=exc.status_code,
        headers=exc.headers,
    )


async def validation_exception_handler(
    request: Request, exc: RequestValidationError
) -> JSONResponse:
    return JSONResponse(
        {"detail": jsonable_encoder(exc.errors()), "request_id": get_request_id()},
        status_code=422,
    )


def install_request_handling(app: FastAPI) -> None:
    """Middleware aur error handlers ek saath lagata hai."""
    app.add_middleware(RequestIdMiddleware)
    app.add_exception_handler(StarletteHTTPException, http_exception_handler)  # type: ignore[arg-type]
    app.add_exception_handler(RequestValidationError, validation_exception_handler)  # type: ignore[arg-type]
