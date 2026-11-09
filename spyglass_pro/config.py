"""Process configuration: where the server binds, and what proxy it may use.

Split out of ``app.py`` so the request-time host check and the startup
banner read one definition of "how is this process configured", instead of
the route module owning it because it happened to be defined there first.
"""

import os
from urllib.parse import urlparse

# process environment that every subprocess inherits.
_PROXY_SCHEMES = {"http", "https", "socks4", "socks4a", "socks5", "socks5h"}


def _validate_proxy(value):
    """Return the proxy URL if it is safe, else None."""
    value = (value or "").strip()
    if not value:
        return ""
    # Control chars / embedded whitespace would ride the env vars
    # into every subprocess (and could smuggle header breaks).
    if any(ord(ch) < 32 or ch.isspace() for ch in value):
        return None
    try:
        parsed = urlparse(value)
    except ValueError:
        return None
    if parsed.scheme.lower() not in _PROXY_SCHEMES or not parsed.hostname:
        return None
    # urlparse does not validate the port: "host:abc" and "host:99999"
    # both parse and only blow up when ``.port`` is read — which the
    # masking path does on every /api/status. Reject a broken port here,
    # at the door, instead of storing a proxy that 500s the dashboard.
    try:
        port = parsed.port
    except ValueError:
        return None
    if port is not None and port < 1:
        return None
    return value


def _mask_proxy(value):
    """Proxy URL with any userinfo hidden, for anything that echoes it back.

    The credential in ``http://user:pass@host:port`` is the secret; the host
    and port are not. A proxy without credentials (``socks5://127.0.0.1:9050``)
    is returned unchanged because it holds no secret. ``/api/status`` and the
    Settings snapshot must never put a real credential on the wire — the
    dashboard only ever needs to show *that* a proxy is set.
    """
    value = (value or "").strip()
    if not value:
        return ""
    try:
        parsed = urlparse(value)
    except ValueError:
        return "••••"
    if parsed.username or parsed.password:
        host = parsed.hostname or ""
        try:
            port = parsed.port
        except ValueError:
            # A malformed port ("host:abc") parses but cannot be read.
            # Masking runs on /api/status and the Settings snapshot — it
            # must never be the thing that answers 500.
            port = None
        port_suffix = f":{port}" if port else ""
        return f"{parsed.scheme}://••••@{host}{port_suffix}"
    return value



    """(host, port, debug) from the environment, with safe defaults.

    A junk port raises ``ValueError`` with the variable named — the
    caller (``run``) turns that into a one-line startup error instead of
    a traceback. Request-time callers (``_allowed_hosts``) catch it and
    fall back to loopback-only, which is the safe direction.
    """
    host = os.environ.get("SPYGLASS_PRO_HOST", "127.0.0.1")
    raw_port = os.environ.get("SPYGLASS_PRO_PORT", "5000")
    try:
        port = int(str(raw_port).strip())
    except ValueError:
        raise ValueError(
            f"SPYGLASS_PRO_PORT must be an integer (got {raw_port!r})"
        ) from None
    if not 1 <= port <= 65535:
        raise ValueError(
            f"SPYGLASS_PRO_PORT must be between 1 and 65535 (got {port})"
        )
    # Werkzeug debug mode ships an interactive traceback console that is
    # effectively arbitrary code execution. Off by default — opt in with
    # SPYGLASS_PRO_DEBUG=1 on a trusted, loopback-only deployment.
    debug = os.environ.get("SPYGLASS_PRO_DEBUG", "0") == "1"
    return host, port, debug


def bind_config():
    """(host, port, debug) from the environment, with safe defaults.

    A junk port raises ``ValueError`` with the variable named — the
    caller (``run``) turns that into a one-line startup error instead of
    a traceback. Request-time callers (``_allowed_hosts``) catch it and
    fall back to loopback-only, which is the safe direction.
    """
    host = os.environ.get("SPYGLASS_PRO_HOST", "127.0.0.1")
    raw_port = os.environ.get("SPYGLASS_PRO_PORT", "5000")
    try:
        port = int(str(raw_port).strip())
    except ValueError:
        raise ValueError(
            f"SPYGLASS_PRO_PORT must be an integer (got {raw_port!r})"
        ) from None
    if not 1 <= port <= 65535:
        raise ValueError(
            f"SPYGLASS_PRO_PORT must be between 1 and 65535 (got {port})"
        )
    # Werkzeug debug mode ships an interactive traceback console that is
    # effectively arbitrary code execution. Off by default — opt in with
    # SPYGLASS_PRO_DEBUG=1 on a trusted, loopback-only deployment.
    debug = os.environ.get("SPYGLASS_PRO_DEBUG", "0") == "1"
    return host, port, debug
