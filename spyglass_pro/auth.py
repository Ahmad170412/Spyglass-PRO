"""Who may call the API: token, source throttle, and Host/Origin policy.

The gate exists for the network, never for the machine: loopback callers are
exempt from the failure throttle because a local process can already read
this process environment and the vault. Registration stays in ``app.py``
(``app.before_request``) — this module only owns the decision.
"""

import ipaddress
import os
import secrets
import threading
import time
from urllib.parse import urlsplit

from flask import jsonify, request

from .config import bind_config


def _authorized():
    """True when no token gate is configured or the caller presented it."""
    token = os.environ.get("SPYGLASS_PRO_TOKEN")
    if not token:
        return True
    if not request.path.startswith("/api/"):
        return True  # the HTML shell is harmless; the API is gated
    auth = (request.headers.get("Authorization") or "").split(None, 1)
    supplied = auth[1].strip() if len(auth) == 2 else ""
    if not supplied:
        supplied = request.args.get("token") or request.headers.get("X-Spyglass-Token") or ""
    return secrets.compare_digest(supplied.encode(), token.encode())


# ─── Failed-token throttle ─────────────────────────────────────
#
# The token is the only credential this app has, and an unlimited number of
# guesses is what makes a password-shaped secret weak. Loopback clients are
# exempt on purpose: a local process that can reach the port can already read
# this process's environment (and the vault), so throttling it would only
# inconvenience the operator — the gate exists for the network, not for the
# machine itself.
_AUTH_WINDOW = 60.0         # a failure older than this no longer counts
_AUTH_MAX_FAILURES = 10     # failures per window before the door closes
_AUTH_TRACKED_MAX = 1024    # distinct source addresses remembered
_AUTH_LOCK = threading.Lock()
_AUTH_FAILURES: dict[str, list[float]] = {}


def _auth_key():
    """Client identity for the throttle: the peer address, never a header."""
    return (request.remote_addr or "?").strip()


def _is_local_request():
    """True when the request came from loopback (see the note above)."""
    try:
        return ipaddress.ip_address(_auth_key()).is_loopback
    except ValueError:
        # A unix-socket or proxied peer with no parseable address is treated
        # as remote: an unknown origin gets the stricter treatment.
        return False


def _auth_hits(key, now):
    """Failures for ``key`` still inside the window, pruned in place."""
    hits = [t for t in _AUTH_FAILURES.get(key, []) if now - t < _AUTH_WINDOW]
    if hits:
        _AUTH_FAILURES[key] = hits
    else:
        _AUTH_FAILURES.pop(key, None)
    return hits


def _auth_throttled():
    """True once this client has spent its failed-token budget."""
    now = time.time()
    with _AUTH_LOCK:
        return len(_auth_hits(_auth_key(), now)) >= _AUTH_MAX_FAILURES


def _auth_failed():
    """Record one rejected token for this client."""
    now = time.time()
    with _AUTH_LOCK:
        key = _auth_key()
        hits = _auth_hits(key, now)
        hits.append(now)
        _AUTH_FAILURES[key] = hits[-(_AUTH_MAX_FAILURES + 1):]
        if len(_AUTH_FAILURES) > _AUTH_TRACKED_MAX:
            # Bounded state: an attacker spraying source addresses must not
            # grow this dict without limit. Clearing only forgets counts that
            # are about to age out anyway.
            _AUTH_FAILURES.clear()
            _AUTH_FAILURES[key] = hits[-1:]


def _auth_succeeded():
    """A correct token wipes this client's failures."""
    with _AUTH_LOCK:
        _AUTH_FAILURES.pop(_auth_key(), None)


# Names a browser may use to reach the dashboard when it runs without a
# token. DNS rebinding points an attacker's own domain at 127.0.0.1, so the
# rebound request carries that domain as ``Host`` and looks same-origin to
# the attacker's page — the one thing that stops it reading the API is
# refusing a Host that is not loopback. Operators who serve the dashboard
# under a real hostname add it to SPYGLASS_PRO_ALLOWED_HOSTS (comma-separated;
# "*" disables the check).
_LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1", "0.0.0.0", "::"}
_WILDCARD_BINDS = {"0.0.0.0", "::"}


def _host_name(host):
    """Lowercased hostname from a Host header, port and IPv6 brackets stripped."""
    try:
        return (urlsplit("//" + (host or "").strip()).hostname or "").lower()
    except ValueError:
        return ""


def _origin_host(origin):
    """Lowercased hostname from a full Origin URL, or '' when it has none."""
    try:
        return (urlsplit((origin or "").strip()).hostname or "").lower()
    except ValueError:
        return ""


def _allowed_hosts():
    """(allowed loopback/bind/allowlist names, wildcard) for this process."""
    names = set(_LOOPBACK_HOSTS)
    for part in (os.environ.get("SPYGLASS_PRO_ALLOWED_HOSTS") or "").split(","):
        part = part.strip().lower()
        if not part:
            continue
        if part == "*":
            return names, True
        names.add(_host_name(part) or part)
    try:
        host, _port, _debug = bind_config()
    except Exception:
        host = ""
    if host and host.lower() not in _WILDCARD_BINDS:
        names.add(host.lower())
    return names, False


def _host_allowed():
    """False when an unauthenticated request arrives under a foreign Host.

    Only enforced while the dashboard has no token: with one set, the token
    is the control (an attacker page cannot present it) and hostname- or
    proxy-based access must keep working. The default — no token, loopback
    bind — is exactly the rebinding case, and it is closed here.
    """
    if os.environ.get("SPYGLASS_PRO_TOKEN"):
        return True
    allowed, wildcard = _allowed_hosts()
    if wildcard:
        return True
    host = _host_name(request.host)
    return not host or host in allowed




def gate_request():
    # CSRF: browsers label cross-site requests and send Origin on any
    # cross-origin one, so a foreign page cannot drive the API (including the
    # side-effecting GET run endpoints) even though it can emit the request.
    # A non-browser client (curl, the CLI) sends neither header and is
    # unaffected.
    if (request.headers.get("Sec-Fetch-Site") or "").strip().lower() == "cross-site":
        return jsonify({"error": "cross-site request refused"}), 403
    origin = request.headers.get("Origin")
    if origin is not None:
        stripped = origin.strip().lower()
        if stripped == "null" or _origin_host(origin) != _host_name(request.host):
            return jsonify({"error": "cross-origin request refused"}), 403
    if not _host_allowed():
        return jsonify({"error": "host not allowed: set SPYGLASS_PRO_ALLOWED_HOSTS "
                                  "to permit it"}), 400
    token_set = bool(os.environ.get("SPYGLASS_PRO_TOKEN"))
    throttled_client = token_set and not _is_local_request()
    # Checked *before* the comparison: a limit that still evaluates every
    # guess would only slow the responses down, not the guessing.
    if throttled_client and _auth_throttled():
        return jsonify({"error": "too many failed token attempts — retry "
                                  "in a minute"}), 429
    if not _authorized():
        if throttled_client:
            _auth_failed()
        return jsonify({"error": "unauthorized: set SPYGLASS_PRO_TOKEN and send it as a Bearer token"}), 401
    if token_set:
        _auth_succeeded()

