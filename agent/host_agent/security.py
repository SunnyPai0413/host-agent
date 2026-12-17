"""Access control middleware: real peer IP allowlist, strict Origin & CORS, quiet audit logging."""

import logging

from fastapi import Request
from fastapi.responses import JSONResponse, Response
from starlette.middleware.base import BaseHTTPMiddleware

from .config import HostAgentConfig, normalize_ip

AUDIT_LOG = logging.getLogger("host_agent.audit")
SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})


class AccessControlMiddleware(BaseHTTPMiddleware):
    """Enforce source IP allowlist, strict Origin checking, CORS preflight, and selective audit logs."""

    def __init__(self, app, config: HostAgentConfig):
        super().__init__(app)
        self.ac = config.access_control
        self._header_lower = self.ac.mutation_header.lower()

    def _cors_headers(self, origin: str) -> dict[str, str]:
        return {
            "Access-Control-Allow-Origin": origin,
            "Access-Control-Allow-Methods": "GET, POST, OPTIONS",
            "Access-Control-Allow-Headers": f"Content-Type, {self.ac.mutation_header}",
            "Access-Control-Max-Age": "600",
            "Vary": "Origin",
        }

    async def dispatch(self, request: Request, call_next):
        client = request.client
        peer_str = client.host if client and client.host else "-"
        if client is None or not client.host:
            AUDIT_LOG.warning("403 missing client address %s %s", request.method, request.url.path)
            return JSONResponse({"detail": "Forbidden: missing client address"}, status_code=403)

        try:
            peer_ip = normalize_ip(client.host)
        except ValueError:
            AUDIT_LOG.warning("403 invalid client address=%s %s %s", peer_str, request.method, request.url.path)
            return JSONResponse({"detail": "Forbidden: invalid client address"}, status_code=403)

        if peer_ip not in self.ac.allowed_ips:
            AUDIT_LOG.warning("403 ip_denied peer=%s %s %s", peer_ip, request.method, request.url.path)
            return JSONResponse({"detail": "Forbidden: client IP not allowed"}, status_code=403)

        origin = request.headers.get("origin")
        if origin is not None and origin not in self.ac.allowed_origins:
            AUDIT_LOG.warning("403 origin_denied peer=%s origin=%s %s %s", peer_ip, origin, request.method, request.url.path)
            return JSONResponse({"detail": "Forbidden: origin not allowed"}, status_code=403)

        if request.method == "OPTIONS":
            if origin is None:
                return JSONResponse({"detail": "Forbidden: missing origin"}, status_code=403)
            return Response(status_code=204, headers=self._cors_headers(origin))

        if request.method not in SAFE_METHODS:
            if origin is None:
                AUDIT_LOG.warning("403 write_missing_origin peer=%s %s %s", peer_ip, request.method, request.url.path)
                return JSONResponse({"detail": "Forbidden: origin required for write"}, status_code=403)
            if request.headers.get(self._header_lower) != self.ac.mutation_value:
                AUDIT_LOG.warning("403 write_missing_header peer=%s %s %s", peer_ip, request.method, request.url.path)
                return JSONResponse(
                    {"detail": f"Forbidden: missing {self.ac.mutation_header} header"},
                    status_code=403,
                )

        response = await call_next(request)
        if origin is not None:
            for key, value in self._cors_headers(origin).items():
                response.headers[key] = value

        if request.method not in SAFE_METHODS:
            AUDIT_LOG.info("mutation peer=%s %s %s -> %d", peer_ip, request.method, request.url.path, response.status_code)
        elif response.status_code >= 400:
            AUDIT_LOG.warning("http_error peer=%s %s %s -> %d", peer_ip, request.method, request.url.path, response.status_code)
        return response
