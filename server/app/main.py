from contextlib import asynccontextmanager
from pathlib import Path
import os
import re
import sys
from time import monotonic
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from anyio import to_thread
from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from starlette.concurrency import run_in_threadpool

from app.models import ClientKind
from app.version import __version__
from app.api.account import router as account_router
from app.api.admin.content import router as admin_content_router
from app.api.admin.mode import router as admin_mode_router
from app.api.admin.users import router as admin_users_router
from app.api.auth import router as auth_router
from app.api.applications import router as applications_router
from app.api.blog import router as blog_router
from app.api.chat import router as chat_router
from app.api.chat_private import router as chat_private_router
from app.api.debug import router as debug_router
from app.api.devices import router as devices_router
from app.api.device_combos import router as device_combos_router
try:
    from app.api.discovery import router as discovery_router
except ImportError:
    discovery_router = None
try:
    from app.api.sync import router as sync_router
except ImportError:
    sync_router = None
from app.api.health import router as health_router
from app.api.mode import router as mode_router
from app.api.media import router as media_router
from app.api.moderation import router as moderation_router
from app.api.realtime import router as realtime_router
from app.api.support import router as support_router
from app.api.user_reports import router as user_reports_router
from app.config import ConfigError, get_settings
from app.db import initialize_data_layer
from app.logging import configure_logging, get_logger, install_runtime_log_filters
from app.realtime import ChatRealtimeBroker
from app.security import FailureRateLimiter, InMemoryRateLimiter, SecurityAuditService
from app.security.body_limit import BodySizeLimitMiddleware
from app.security.infrastructure import is_infrastructure_path
from app.security.network import resolve_client_ip
from app.services.auth import AuthService
from app.services.chat import ChatService
from app.services.debug_log import DebugLogService
from app.services.auto_moderator import AutoModerator  # noqa: F401 (legacy scanner)
from app.services.auto_moderation import AutoModerationService


def _now_ms() -> int:
    return int(monotonic() * 1000)





def create_app() -> FastAPI:
    """Create and configure the FastAPI application."""
    try:
        settings = get_settings()
    except ConfigError as exc:
        raise RuntimeError(f"Configuration validation failed: {exc}") from exc

    configure_logging(settings)
    logger = get_logger("app.main")

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        install_runtime_log_filters()
        # FastAPI executes sync route handlers and run_in_threadpool() work here.
        # Keep the SQLite/file concurrency bounded on a small ARM board.
        to_thread.current_default_thread_limiter().total_tokens = settings.threadpool_size
        app.state.started_at_monotonic = monotonic()
        app.state.data_layer = initialize_data_layer(settings, logger=logger)
        app.state.realtime_broker = ChatRealtimeBroker()
        app.state.rate_limiter = InMemoryRateLimiter(
            global_limit=settings.rate_limit_max_requests,
            global_window_ms=settings.rate_limit_window_ms,
            auth_limit=settings.auth_rate_limit_max_requests,
            auth_window_ms=settings.auth_rate_limit_window_ms,
        )
        # WebSocket traffic does not pass through the HTTP middleware.  Keep
        # separate per-user and per-IP buckets for realtime events.
        app.state.ws_user_limiter = InMemoryRateLimiter(
            global_limit=30,
            global_window_ms=60_000,
            auth_limit=30,
            auth_window_ms=60_000,
        )
        app.state.ws_ip_limiter = InMemoryRateLimiter(
            global_limit=60,
            global_window_ms=60_000,
            auth_limit=60,
            auth_window_ms=60_000,
        )
        app.state.debug_trace_limiter = InMemoryRateLimiter(
            global_limit=120,
            global_window_ms=60_000,
            auth_limit=120,
            auth_window_ms=60_000,
        )
        app.state.registration_failure_limiter = FailureRateLimiter(
            max_failures=10,
            window_ms=10 * 60_000,
            block_ms=10 * 60_000,
        )
        app.state.private_join_failure_limiter = FailureRateLimiter(
            max_failures=10,
            window_ms=10 * 60_000,
            block_ms=10 * 60_000,
        )
        app.state.pairing_request_limiter = InMemoryRateLimiter(
            global_limit=10,
            global_window_ms=60_000,
            auth_limit=10,
            auth_window_ms=60_000,
        )
        app.state.security_audit = SecurityAuditService(
            db_path=app.state.data_layer.database_path
        )
        try:
            DebugLogService(db_path=app.state.data_layer.database_path).prune()
        except Exception:
            pass

        chat_service = ChatService(app.state.data_layer.database_path)
        default_chat = chat_service.ensure_default_common_chat()
        common_members_added = chat_service.sync_common_chat_members()

        # Auto-moderation: word-list detector that files reports into the
        # regular moderation queue. The legacy 10s scanner is no longer started.
        app.state.auto_moderation = AutoModerationService(
            app.state.data_layer.database_path
        )

        logger.info(
            "Application startup profile=%s host=%s port=%s threadpool_size=%s default_common_chat_id=%s common_members_added=%s",
            settings.profile,
            settings.host,
            settings.port,
            settings.threadpool_size,
            default_chat.chat_id,
            common_members_added,
        )

        # Boot self-test
        try:
            sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
            from boot_selftest import run_boot_self_test
            boot_result = run_boot_self_test()
            logger.info("Boot self-test: %s", boot_result.summary())
            if not boot_result.is_healthy():
                logger.warning("Boot self-test issues: %s", boot_result.to_dict())
        except Exception as boot_err:
            logger.warning("Boot self-test skipped: %s", boot_err)

        try:
            yield
        finally:
            uptime_ms = int((monotonic() - app.state.started_at_monotonic) * 1000)
            logger.info(
                "Application shutdown profile=%s uptime_ms=%s",
                settings.profile,
                uptime_ms,
            )

    expose_api_docs = settings.profile in {"dev", "test"}
    app = FastAPI(
        title="Local Chat Server",
        version=__version__,
        docs_url="/docs" if expose_api_docs else None,
        redoc_url="/redoc" if expose_api_docs else None,
        openapi_url="/openapi.json" if expose_api_docs else None,
        lifespan=lifespan,
    )

    app.state.settings = settings
    app.add_middleware(BodySizeLimitMiddleware)

    @app.middleware("http")
    async def infrastructure_boundary(request: Request, call_next):
        if is_infrastructure_path(request.url.path):
            return JSONResponse(
                status_code=404,
                content={"detail": {"code": "not_found", "message": "Not found"}},
            )
        return await call_next(request)

    @app.middleware("http")
    async def session_header_compat_middleware(request: Request, call_next):
        """Allow clients to authenticate with X-Session-Token without putting
        the token in the URL.  Existing query-token clients keep working during
        the transition; the header wins when both are present."""
        header_token = (request.headers.get("x-session-token") or "").strip()
        if header_token:
            raw_query = request.scope.get("query_string", b"")
            if isinstance(raw_query, bytes):
                raw_query = raw_query.decode("latin-1")
            params = [
                (key, value)
                for key, value in parse_qsl(raw_query, keep_blank_values=True)
                if key != "session_token"
            ]
            params.append(("session_token", header_token))
            request.scope["query_string"] = urlencode(params).encode("latin-1")
        return await call_next(request)

    @app.middleware("http")
    async def security_headers_middleware(request: Request, call_next):
        response = await call_next(request)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("Referrer-Policy", "no-referrer")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Permissions-Policy", "camera=(self), microphone=(self), geolocation=(), payment=()")
        response.headers.setdefault(
            "Content-Security-Policy",
            "default-src 'self'; "
            "img-src 'self' data: blob:; "
            "media-src 'self' blob:; "
            "style-src 'self' 'unsafe-inline'; "
            "script-src 'self' 'unsafe-inline'; "
            "connect-src 'self' ws: wss:; "
            "font-src 'self' data:; "
            "object-src 'none'; "
            "base-uri 'self'; "
            "form-action 'self'; "
            "frame-ancestors 'none'",
        )
        path = request.url.path
        if path == "/" or path == "/admin" or path.startswith(
            (
                "/auth/",
                "/chat/",
                "/account/",
                "/blog/",
                "/support/",
                "/devices/",
                "/ops/",
                "/admin/",
                "/debug/",
                "/sync/",
                "/media/",
                "/reports/",
                "/applications/",
                "/rfid/",
            )
        ):
            response.headers.setdefault("Cache-Control", "no-store")
        return response

    @app.middleware("http")
    async def relative_redirect_middleware(request: Request, call_next):
        # Starlette builds trailing-slash redirects from the client-supplied
        # Host header.  Keep redirects origin-relative so a forged Host cannot
        # turn them into an open redirect or poison a shared cache.
        response = await call_next(request)
        if response.status_code in {307, 308}:
            location = response.headers.get("location")
            if location:
                parsed = urlsplit(location)
                if parsed.scheme or parsed.netloc:
                    response.headers["location"] = urlunsplit(
                        ("", "", parsed.path or "/", parsed.query, parsed.fragment)
                    )
        return response

    @app.middleware("http")
    async def body_size_limit_middleware(request: Request, call_next):
        if request.method in ("POST", "PUT", "PATCH", "DELETE"):
            content_length = request.headers.get("content-length")
            if content_length and int(content_length) > 10 * 1024 * 1024:
                return JSONResponse({"detail": {"code": "payload_too_large", "message": "Max 10MB"}}, status_code=413)
        return await call_next(request)

    @app.middleware("http")
    async def rate_limit_middleware(request: Request, call_next):
        path = request.url.path
        if InMemoryRateLimiter.is_exempt(path):
            return await call_next(request)

        limiter: InMemoryRateLimiter = request.app.state.rate_limiter
        decision = limiter.check(
            ip_address=resolve_client_ip(request),
            path=path,
            now_ms=_now_ms(),
        )

        if not decision.allowed:
            audit: SecurityAuditService = request.app.state.security_audit
            ip_address = resolve_client_ip(request)
            audit.log_event(
                "security.rate_limit_block",
                actor_kind="ip",
                actor_id=ip_address,
                details={
                    "path": path,
                    "method": request.method,
                    "bucket": decision.bucket,
                    "retry_after_ms": decision.retry_after_ms,
                    "limit": decision.limit,
                    "window_ms": decision.window_ms,
                },
            )
            return JSONResponse(
                status_code=429,
                content={
                    "detail": {
                        "code": "rate_limited",
                        "message": "Too many requests",
                        "retry_after_ms": decision.retry_after_ms,
                    }
                },
            )

        return await call_next(request)

    @app.middleware("http")
    async def client_debug_trace_middleware(request: Request, call_next):
        # Debug traces are a development aid.  In production a client-controlled
        # header must never turn every request into a synchronous SQLite write.
        if not settings.debug_trace_enabled:
            return await call_next(request)
        path = request.url.path
        if (
            path.startswith("/health")
            or path.startswith("/static/")
            or path.startswith("/docs")
            or path.startswith("/redoc")
            or path == "/openapi.json"
        ):
            return await call_next(request)
        trace_id = request.headers.get("x-debug-trace")
        if not trace_id:
            return await call_next(request)
        started = monotonic()
        response = await call_next(request)
        # Do not let unauthenticated 404 probes fill the debug log.
        if response.status_code == 404:
            return response

        ip_address = resolve_client_ip(request)
        limiter: InMemoryRateLimiter = request.app.state.debug_trace_limiter
        if not limiter.check(ip_address=ip_address, path=path, now_ms=_now_ms()).allowed:
            return response

        token = (
            request.headers.get("x-session-token")
            or request.query_params.get("session_token")
            or ""
        ).strip()
        if not token:
            return response
        try:
            session = await run_in_threadpool(
                lambda: AuthService(
                    db_path=request.app.state.data_layer.database_path
                ).get_session(token, client_kind=ClientKind.WEB)
            )
        except Exception:
            return response
        try:
            await run_in_threadpool(
                lambda: DebugLogService(
                    db_path=request.app.state.data_layer.database_path
                ).log(
                    stage="server",
                    trace_id=trace_id[:64],
                    action=path,
                    method=request.method,
                    status=response.status_code,
                    ok=response.status_code < 400,
                    details="duration_ms=%d" % int((monotonic() - started) * 1000),
                    user_login=session.user.login,
                    ip=ip_address,
                )
            )
        except Exception:
            pass
        return response

    @app.get("/static/admin", include_in_schema=False)
    @app.get("/static/admin/", include_in_schema=False)
    async def static_admin_redirect() -> RedirectResponse:
        # Старый «статик-адрес» админки — ведём на живую панель.
        return RedirectResponse("/admin", status_code=302)

    static_dir = Path(__file__).resolve().parent / "static"
    app.mount("/static", StaticFiles(directory=str(static_dir)), name="static")

    app.include_router(account_router)
    app.include_router(admin_content_router)
    app.include_router(admin_mode_router)
    app.include_router(admin_users_router)
    app.include_router(auth_router)
    app.include_router(applications_router)
    app.include_router(blog_router)
    app.include_router(support_router)
    app.include_router(user_reports_router)
    app.include_router(devices_router)
    app.include_router(device_combos_router)
    app.include_router(chat_router)
    app.include_router(chat_private_router)
    app.include_router(debug_router)
    app.include_router(media_router)
    app.include_router(mode_router)
    app.include_router(moderation_router)
    if discovery_router:
        app.include_router(discovery_router)
    if sync_router:
        app.include_router(sync_router)
    app.include_router(realtime_router)
    app.include_router(health_router)

    @app.get("/", tags=["meta"], response_class=HTMLResponse)
    async def root() -> HTMLResponse:
        template = Path(__file__).resolve().parent / "templates" / "index.html"
        content = template.read_text(encoding="utf-8")
        # Keep the shell uncached and make the static query string follow the
        # server version.  A release that changes app.js/admin.html must not
        # reuse an old browser cache entry.
        content = re.sub(r"([?&]v=)[^\"'&]+", lambda match: match.group(1) + __version__, content)
        return HTMLResponse(content=content, headers={"Cache-Control": "no-store"})

    @app.get("/admin", tags=["meta"], response_class=HTMLResponse)
    async def admin_page() -> HTMLResponse:
        template = Path(__file__).resolve().parent / "static" / "admin.html"
        return HTMLResponse(content=template.read_text(encoding="utf-8"))

    @app.get("/api/status", tags=["meta"])
    async def api_status() -> dict[str, str]:
        return {
            "service": "local-chat-server",
            "stage": "deploy",
            "status": "bootstrap",
            "profile": settings.profile,
        }

    @app.exception_handler(Exception)
    async def global_exception_handler(request: Request, exc: Exception):
        logger = get_logger(__name__)
        logger.error("Unhandled exception at %s: %s", request.url.path, exc, exc_info=True)
        return JSONResponse(
            status_code=500,
            content={"detail": {"code": "internal_error", "message": "Internal server error"}},
        )


    # Captive portal proxy for WiFi login pages.
    # Disabled by default: relaying credentials is only safe to an explicit
    # HTTPS allowlist.  The response never contains upstream HTML.
    @app.post('/captive-proxy')
    async def captive_proxy(request: Request):
        enabled = os.environ.get('LCS_CAPTIVE_PROXY_ENABLED', '').strip().lower()
        if enabled not in {'1', 'true', 'yes', 'on'}:
            return JSONResponse(
                {'status': 'error', 'message': 'Captive proxy is disabled'},
                status_code=404,
            )

        allowed_hosts = {
            item.strip().lower()
            for item in os.environ.get('LCS_CAPTIVE_ALLOWED_HOSTS', '').split(',')
            if item.strip()
        }
        if not allowed_hosts:
            return JSONResponse(
                {'status': 'error', 'message': 'Captive proxy allowlist is not configured'},
                status_code=503,
            )

        target_url = None
        try:
            with open('/tmp/captive_info.txt', encoding='utf-8') as f:
                for line in f:
                    if line.startswith('REDIR='):
                        target_url = line.split('=', 1)[1].strip()
        except OSError:
            pass
        if not target_url:
            return JSONResponse({'status': 'error', 'message': 'No captive portal'}, status_code=404)

        parsed = urlsplit(target_url)
        host = (parsed.hostname or '').lower()
        if (
            parsed.scheme != 'https'
            or not host
            or host not in allowed_hosts
            or parsed.username is not None
            or parsed.password is not None
        ):
            return JSONResponse(
                {'status': 'error', 'message': 'Captive portal target is not allowed'},
                status_code=400,
            )

        try:
            import requests
        except ImportError:
            return JSONResponse(
                {'status': 'error', 'message': 'Proxy support unavailable (requests module missing)'},
                status_code=503,
            )

        form_data = await request.form()
        try:
            resp = requests.post(
                target_url,
                data=dict(form_data),
                allow_redirects=False,
                timeout=10,
                stream=True,
            )
            upstream_status = resp.status_code
            resp.close()
        except Exception:
            return JSONResponse(
                {'status': 'error', 'message': 'Upstream request failed'},
                status_code=502,
            )
        if 200 <= upstream_status < 400:
            return {'status': 'ok', 'upstream_status': upstream_status}
        return JSONResponse(
            {'status': 'error', 'message': 'Upstream rejected the login', 'upstream_status': upstream_status},
            status_code=502,
        )
    return app


app = create_app()
