"""Uvicorn HTTPS entrypoint with explicit dual-stack socket and quiet access logs."""

import ipaddress
import logging
import socket

import uvicorn

from .app import create_app
from .config import HostAgentConfig


def create_listen_socket(port: int, bind_address: str = "::") -> socket.socket:
    """Create a TCP listening socket (dual-stack IPv4/IPv6 when bound to '::')."""
    addr = ipaddress.ip_address(bind_address)
    if isinstance(addr, ipaddress.IPv6Address):
        sock = socket.socket(socket.AF_INET6, socket.SOCK_STREAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        if bind_address == "::":
            sock.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 0)
        sock.bind((bind_address, port))
    else:
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind((bind_address, port))
    sock.listen(128)
    return sock


def build_uvicorn_config(app, config: HostAgentConfig) -> uvicorn.Config:
    """Build Uvicorn HTTPS configuration with proxy headers and noisy access logs disabled."""
    if not config.tls_certfile or not config.tls_keyfile:
        raise RuntimeError("tls.cert_file and tls.key_file are required for HTTPS mode")
    return uvicorn.Config(
        app=app,
        ssl_certfile=config.tls_certfile,
        ssl_keyfile=config.tls_keyfile,
        proxy_headers=False,
        forwarded_allow_ips="",
        server_header=False,
        date_header=True,
        access_log=False,
    )


def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    config = HostAgentConfig.from_env()
    app = create_app(config)
    uv_config = build_uvicorn_config(app, config)
    sock = create_listen_socket(config.port, config.bind_address)
    try:
        server = uvicorn.Server(uv_config)
        server.run(sockets=[sock])
    finally:
        sock.close()


if __name__ == "__main__":
    main()
