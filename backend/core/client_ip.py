"""Resolve the caller's real IP address behind the Cloudflare Tunnel.

Every rate limiter and audit call must use this helper. slowapi's
`get_remote_address` only looks at the TCP peer, which is always
127.0.0.1 when cloudflared proxies the request; using it per-route
would put every visitor in one shared bucket.

The proxy header is trusted only when TRUSTED_PROXY_ENABLED is true.
The backend binds to 127.0.0.1, so the only process that can reach it
with a forged header is a local one — which already has full access to
the machine.
"""

from fastapi import Request

from backend.core.config import TRUSTED_PROXY_ENABLED, TRUSTED_PROXY_HEADERS


def get_client_ip(request: Request) -> str:
    if TRUSTED_PROXY_ENABLED:
        for header in TRUSTED_PROXY_HEADERS:
            value = request.headers.get(header)
            if value:
                client_ip = value.split(",")[0].strip()
                if client_ip:
                    return client_ip
    if request.client:
        return request.client.host
    return "unknown"
