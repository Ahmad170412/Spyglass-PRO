"""Background run engine — wires the dashboard to the recon engines.

Spyglass-Pro ships Spyglass-OSINT and InstaCloak as plain packages
under ``modules/``, alongside the SQLite store that survives of
Lens-Extender, and its own social harness in ``social/``. This module
puts the vendored directory on ``sys.path`` and
exposes one runner per engine plus a small job pool:

* each API endpoint submits its runner with :func:`run_job` and blocks
  on the future, so the existing fetch-then-render frontend contract
  stays unchanged (the pool bounds how many heavy scans run at once);
* runners collect progress lines from the engines' own terminal UIs or
  log callbacks and return them as ``progress`` in the result JSON, next
  to a one-line ``summary``;
* a finished response also carries ``normalized`` — a derived
  entities/facts/provenance block (see ``spyglass_pro.facts``) that gives
  every consumer one contract instead of three payload shapes;
* async jobs publish progress lines *as they happen* into their job
  record, so ``/api/stream`` can render a live run console;
* unexpected failures come back as ``{"error": ...}`` so the dashboard
  always renders JSON.

Browser-driven work is *not* dispatched from here: ``social.harness``
owns the stealth session and serializes it, so a platform scan and an
investigation's Instagram leg share one code path and one lock.

The engines are imported lazily inside the runners: the dashboard must
start (and every other module must keep working) even when an engine's
optional dependencies (phonenumbers, httpx, cloakbrowser) are missing.
"""

from __future__ import annotations

import ipaddress
import os
import re
import sys
import sysconfig
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeoutError
from urllib.parse import urlsplit

# The engines use relative imports internally (except lens_extender,
# whose surviving case store is imported as the absolute
# `lens_extender.store`), so they must be importable as top-level packages.
MODULES_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "modules")
if MODULES_DIR not in sys.path:
    sys.path.insert(0, MODULES_DIR)

# The engines find their CLI tools with ``shutil.which`` *at import time*,
# so anything pip-installed into this project's venv (holehe, sherlock,
# maigret, ignorant, user-scanner) is invisible unless the venv's script
# directory is on PATH. ``source .venv/bin/activate`` puts it there;
# ``.venv/bin/python run.py`` does not, and the recon legs silently skip
# themselves. Put it on PATH before any engine is imported.
_SCRIPTS_DIR = sysconfig.get_path("scripts")
if _SCRIPTS_DIR and os.path.isdir(_SCRIPTS_DIR):
    _path_parts = os.environ.get("PATH", "").split(os.pathsep)
    if _SCRIPTS_DIR not in _path_parts:
        os.environ["PATH"] = os.pathsep.join([_SCRIPTS_DIR] + [p for p in _path_parts if p])

# Bounded pool: a handful of concurrent heavy scans is plenty — a
# username sweep across sherlock/maigret, a breach check, a browser
# collection. Extra requests queue here instead of piling up work.
JOB_POOL = ThreadPoolExecutor(max_workers=3, thread_name_prefix="spyglass-job")


def env_number(name, default, cast=float, minimum=None):
    """Read a numeric tuning knob from the environment, safely.

    These knobs are optional: a typo'd ``SPYGLASS_PRO_MAX_QUEUE=lots``
    used to raise ValueError at import time and take the whole server
    down over a setting whose default was always fine. Junk now falls
    back to the default; ``minimum`` clamps a value that is valid but
    nonsensical (a queue cap of 0 would reject every job).
    """
    try:
        value = cast(os.environ.get(name, default))
    except (TypeError, ValueError):
        return default
    if minimum is not None and value < minimum:
        return minimum
    return value

# Dedicated single worker for browser-driven social collection. The social
# harness serializes on its own lock already; giving it its own queue
# keeps a long Instagram collection from starving the 3 generic workers,
# and keeps a flood of generic scans from starving social.
SOCIAL_POOL = ThreadPoolExecutor(max_workers=1, thread_name_prefix="spyglass-social")

# Queue cap: heavy jobs (a full username sweep runs many minutes at
# worst) must not pile up unboundedly — a client that fires many
# requests gets rejected once the pending queue is full instead of
# stalling the whole server behind a mountain of scans.
MAX_QUEUE = env_number("SPYGLASS_PRO_MAX_QUEUE", 16, int, minimum=1)
# Wall-clock budget per job. The underlying future keeps running
# (it cannot be cancelled mid-scan), but the requester is not held
# hostage by a hung scan.
JOB_TIMEOUT = env_number("SPYGLASS_PRO_JOB_TIMEOUT", 900.0, float)

_JOB_LOCK = threading.Lock()
_PENDING = 0

# Thread-local progress sink. ``submit_job`` registers a per-job push
# function here for the duration of one job's execution, so a
# ``Progress`` created deep inside an engine still lands its lines in the
# job record while the scan runs — not only in the final payload.
_PROGRESS_HOOK = threading.local()


def _safe_error(exc):
    """Flatten an exception for a JSON response — no newlines,
    no multi-kilobyte tracebacks leaked to the client."""
    return " ".join(str(exc).split())[:300]


# Sentinel key marking a result as "the server refused this, try again later"
# rather than "the scan ran and failed". The Flask layer maps it to HTTP 429 so
# an API client can distinguish back-pressure from a real scan error, which a
# bare 200 carrying {"error": ...} does not allow.
REJECTED_KEY = "_rejected"


def _rejected(message):
    return {"error": message, REJECTED_KEY: True}


def run_job(fn, *args, **kwargs):
    """Run ``fn`` in the job pool and block until it finishes.

    Returns the runner's result dict; unexpected exceptions become
    ``{"error": ...}`` so the dashboard never sees a 500.
    """
    global _PENDING
    name = getattr(fn, "__name__", "job")
    with _JOB_LOCK:
        if _PENDING >= MAX_QUEUE:
            return _rejected(f"{name} rejected: job queue full ({MAX_QUEUE} pending)")
        _PENDING += 1

    def _done(_fut):
        global _PENDING
        with _JOB_LOCK:
            _PENDING -= 1

    try:
        fut = JOB_POOL.submit(fn, *args, **kwargs)
    except Exception as exc:
        with _JOB_LOCK:
            _PENDING -= 1
        return {"error": f"{name} rejected: {_safe_error(exc)}"}
    fut.add_done_callback(_done)
    try:
        return fut.result(timeout=JOB_TIMEOUT)
    except FutureTimeoutError:
        return {"error": f"{name} timed out after {int(JOB_TIMEOUT)}s "
                         "(the scan may still be running)"}
    except Exception as exc:
        return {"error": f"{name} failed: {_safe_error(exc)}"}


# ─── async job registry (non-blocking API) ───────────────────────
#
# run_job() above blocks the HTTP worker until the scan finishes. Under
# the Flask dev server — and under any threaded WSGI server — a handful
# of concurrent long scans (username sweeps run minutes) exhausts HTTP
# workers even though the pool already bounds scan concurrency.
#
# submit_job() instead queues the same runners and returns a job_id
# immediately; the caller polls get_job(). The HTTP thread is freed,
# the scan still honors MAX_QUEUE / JOB_TIMEOUT, and the sync API is
# untouched. Code-only: in-memory registry, no Redis, no Docker.
#
# Known limitation (documented, not hidden): a timed-out scan keeps its
# pool worker until the underlying function returns — Python threads
# cannot be killed. The HTTP caller is released; pool capacity is not.

_ASYNC_LOCK = threading.Lock()
_ASYNC_JOBS: dict = {}
_ASYNC_MAX_JOBS = env_number("SPYGLASS_PRO_MAX_JOBS", 200, int, minimum=1)
_ASYNC_TTL = float(os.environ.get("SPYGLASS_PRO_JOB_TTL", "3600"))

# One condition over the job registry: progress pushers and finished-job
# callbacks notify it, stream readers wait on it (bounded, so a missed
# notification costs one timeout, never a hung socket).
_PROGRESS_COND = threading.Condition(_ASYNC_LOCK)


def _prune_jobs(now=None):
    now = now if now is not None else time.time()
    with _ASYNC_LOCK:
        ids = list(_ASYNC_JOBS.keys())
        for job_id in ids:
            job = _ASYNC_JOBS.get(job_id)
            if job and (now - job.get("created_at", now)) > _ASYNC_TTL:
                _ASYNC_JOBS.pop(job_id, None)
        # Hard cap: drop oldest finished first, then oldest overall.
        while len(_ASYNC_JOBS) > _ASYNC_MAX_JOBS:
            oldest = min(_ASYNC_JOBS.items(),
                         key=lambda kv: (kv[1].get("status") == "running",
                                         kv[1].get("created_at", 0)))
            _ASYNC_JOBS.pop(oldest[0], None)


def submit_job(fn, *args, pool=None, **kwargs):
    """Queue ``fn`` and return ``{"job_id": ..., "status": "running"}``.

    Honors the same MAX_QUEUE back-pressure as run_job(); a full queue
    returns ``{"error": ...}`` with REJECTED_KEY so Flask maps it to 429.
    """
    global _PENDING
    name = getattr(fn, "__name__", "job")
    target_pool = pool or JOB_POOL
    with _JOB_LOCK:
        if _PENDING >= MAX_QUEUE:
            return _rejected(f"{name} rejected: job queue full ({MAX_QUEUE} pending)")
        _PENDING += 1
    _prune_jobs()
    job_id = uuid.uuid4().hex
    job = {"job_id": job_id, "name": name, "status": "running",
           "created_at": time.time(), "result": None, "error": None,
           "progress": []}
    with _ASYNC_LOCK:
        _ASYNC_JOBS[job_id] = job

    def _push(line):
        """Append one live progress line to this job's record."""
        with _PROGRESS_COND:
            stored = _ASYNC_JOBS.get(job_id)
            if stored is None:  # pruned or already finished — nothing to do
                return
            stored.setdefault("progress", []).append(line)
            _PROGRESS_COND.notify_all()

    def _publish(*args, **kwargs):
        # Thread-local: only this job's worker sees the sink, so parallel
        # jobs never push into each other's records.
        _PROGRESS_HOOK.push = _push
        try:
            return fn(*args, **kwargs)
        finally:
            _PROGRESS_HOOK.push = None

    try:
        fut = target_pool.submit(_publish, *args, **kwargs)
    except Exception as exc:
        with _JOB_LOCK:
            _PENDING -= 1
        with _ASYNC_LOCK:
            _ASYNC_JOBS.pop(job_id, None)
        return {"error": f"{name} rejected: {_safe_error(exc)}"}

    def _finish_async(_fut):
        global _PENDING
        try:
            try:
                result = _fut.result(timeout=JOB_TIMEOUT)
            except FutureTimeoutError:
                result = {"error": f"{name} timed out after {int(JOB_TIMEOUT)}s "
                                   "(the scan may still be running)"}
            except Exception as exc:
                result = {"error": f"{name} failed: {_safe_error(exc)}"}
            with _PROGRESS_COND:
                stored = _ASYNC_JOBS.get(job_id)
                if stored is not None:
                    stored["status"] = "done"
                    stored["result"] = result
                    stored["finished_at"] = time.time()
                # Notify even when the job was pruned: a stream waiting on
                # this id must wake up and report it gone, not wait out its
                # timeout every cycle.
                _PROGRESS_COND.notify_all()
        finally:
            with _JOB_LOCK:
                _PENDING -= 1

    fut.add_done_callback(_finish_async)
    return {"job_id": job_id, "status": "running", "name": name}


def get_job(job_id):
    """Return a snapshot of the stored job dict, or ``{"error": ...}``.

    ``progress`` is copied: a stream reader must be able to iterate it
    while the job's worker is still appending.
    """
    job_id = (job_id or "").strip()
    if not job_id:
        return {"error": "job_id required"}
    with _ASYNC_LOCK:
        job = _ASYNC_JOBS.get(job_id)
        if job is None:
            return {"error": f"unknown job: {job_id}"}
        out = dict(job)
        out["progress"] = list(job.get("progress") or [])
        return out


def wait_progress(job_id, timeout=1.0):
    """Block until this job pushes a progress line, finishes, or the
    timeout elapses. Returns False when the job no longer exists.

    Stream readers loop on this instead of busy-polling: a line arrives
    promptly, and a slow leg costs at most one timeout per check.
    """
    with _PROGRESS_COND:
        if job_id not in _ASYNC_JOBS:
            return False
        _PROGRESS_COND.wait(timeout)
        return True


def list_jobs(limit=50):
    """Newest-first snapshot of the in-memory job registry."""
    try:
        limit = max(1, min(int(limit), 200))
    except (TypeError, ValueError):
        limit = 50
    with _ASYNC_LOCK:
        jobs = list(_ASYNC_JOBS.values())
    jobs.sort(key=lambda j: j.get("created_at", 0), reverse=True)
    out = []
    for job in jobs[:limit]:
        entry = dict(job)
        # Do not ship full results in the list view — poll one job for that.
        if entry.get("result") is not None:
            entry["has_result"] = True
            entry.pop("result", None)
        out.append(entry)
    return out


def forget_job(job_id):
    """Drop a finished job from the registry. Running jobs are kept."""
    job_id = (job_id or "").strip()
    with _ASYNC_LOCK:
        job = _ASYNC_JOBS.get(job_id)
        if job is None:
            return {"error": f"unknown job: {job_id}"}
        if job.get("status") == "running":
            return {"error": "job is still running and cannot be forgotten"}
        _ASYNC_JOBS.pop(job_id, None)
        return {"job_id": job_id, "forgotten": True}


class Progress:
    """Collects progress lines from a tool's terminal UI.

    When the running job registered a sink (see ``submit_job``), each
    line is also pushed into the job record so ``/api/stream`` can show
    it live. Push failures must never fail the scan: the line is already
    collected locally either way.
    """

    def __init__(self):
        self.lines = []

    def add(self, msg):
        line = re.sub(r"\s+", " ", str(msg)).strip()
        if not line:
            return
        self.lines.append(line)
        push = getattr(_PROGRESS_HOOK, "push", None)
        if push is not None:
            try:
                push(line)
            except Exception:
                pass


# ─── shared helpers ────────────────────────────────────────────

def _env_proxy():
    return os.environ.get("SPYGLASS_PROXY") or os.environ.get("ALL_PROXY")


def _apply_spyglass_proxy():
    """Point spyglass_osint's subprocess tooling at the dashboard proxy."""
    try:
        from spyglass_osint import utils
    except ImportError:
        return
    proxy = _env_proxy()
    if proxy:
        utils.set_proxy(proxy)


def _add_artifact(response, path, kind):
    if path:
        response.setdefault("artifacts", []).append(
            {"kind": kind, "path": str(path)}
        )


# ─── Spyglass-OSINT ────────────────────────────────────────────

def _sg_email(target, flags, progress):
    try:
        from spyglass_osint import email as mod
    except ImportError as exc:
        return {"error": f"email module unavailable: {exc}"}
    return _finish(mod.email(target), "email", target, flags, progress)


def _sg_username(target, flags, progress):
    try:
        from spyglass_osint import username as mod
    except ImportError as exc:
        return {"error": f"username module unavailable: {exc}"}
    return _finish(mod.username(target), "username", target, flags, progress)


def _sg_phone(target, flags, progress):
    try:
        from spyglass_osint import phone as mod
    except ImportError as exc:
        return {"error": f"phone module unavailable: {exc} (pip install phonenumbers)"}
    return _finish(mod.phone(target), "phone", target, flags, progress)


def _sg_website(target, flags, progress):
    try:
        from spyglass_osint import website as mod
    except ImportError as exc:
        return {"error": f"website module unavailable: {exc}"}
    # Normalise a pasted URL to its host so `example.com` and
    # `https://example.com/page` are the same case, not two.
    host = _website_host(target) or target
    # The engine gets the normalized host too, not the raw input. A
    # scheme-less path ("example.com/about") survives the validator but
    # would reach the engine as a bogus hostname and answer with an empty
    # WHOIS/DNS/CT report instead of the site's records.
    return _finish(mod.website(host), "website", host, flags, progress)


def _sg_darkweb(target, flags, progress):
    try:
        from spyglass_osint import darkweb as mod
    except ImportError as exc:
        return {"error": f"darkweb module unavailable: {exc}"}
    # The darkweb form's type selector hints the query class.
    return _finish(mod.darkweb(target, qtype=flags.get("type") or None),
                   "darkweb", target, flags, progress)


def _sg_opsec(target, flags, progress):
    try:
        from spyglass_osint import opsec as mod
    except ImportError as exc:
        return {"error": f"opsec module unavailable: {exc}"}
    # Health check runs against the local machine — no target needed.
    return _finish(mod.health_check(), "opsec", target or "self", flags, progress)


def _sg_metadata(target, flags, progress):
    try:
        from spyglass_osint import metadata as mod
    except ImportError as exc:
        return {"error": f"metadata module unavailable: {exc}"}
    return _finish(mod.extract(target), "metadata", target, flags, progress)


_SPYGLASS_HANDLERS = {
    "email": _sg_email,
    "username": _sg_username,
    "phone": _sg_phone,
    "website": _sg_website,
    "darkweb": _sg_darkweb,
    "opsec": _sg_opsec,
    "metadata": _sg_metadata,
}

# ─── target validation ───────────────────────────────────────────
#
# Recon targets are user input that ends up in subprocess arguments and in
# queries sent to third parties. Without a check, arbitrary junk is accepted:
# a 2KB garbage string reached the opsec panel and came back with confident
# "geo / ISP" data for the operator's own IP, and a 700-character string was
# handed to sherlock, which then held a worker for minutes. Both waste the
# worker pool and produce results that look authoritative but describe the
# wrong thing.
#
# Validation is per-module because the modules accept genuinely different
# shapes: opsec ignores its target and health-checks the local machine,
# metadata takes a filesystem path, and the rest take an identifier of a
# specific kind. A blanket "must look like a domain" rule would break the
# first two.

# Generous ceiling: no real email, handle, domain or phone number comes close.
MAX_TARGET_LEN = 254  # the DNS name limit, the longest of these shapes

_LABEL = r"[A-Za-z0-9](?:[A-Za-z0-9_-]{0,61}[A-Za-z0-9])?"
_DOMAIN_RE = re.compile(rf"^(?:{_LABEL}\.)+[A-Za-z]{{2,63}}$")
_EMAIL_RE = re.compile(rf"^[A-Za-z0-9][A-Za-z0-9._%+-]*@{_LABEL}(?:\.{_LABEL})+$")
_IPV4_RE = re.compile(r"^(?:\d{1,3}\.){3}\d{1,3}$")
_USERNAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
_SHELL_METACHARS = "<>\"'\\`;|&$(){}[]"


def _is_ipv4(value):
    """True for a dotted quad with every octet in 0-255 (utils has no checker)."""
    if not _IPV4_RE.match(value):
        return False
    return all(part.isdigit() and int(part) <= 255 for part in value.split("."))


def _is_ip_literal(value):
    """True for a well-formed IPv4 *or* IPv6 address (both families)."""
    try:
        ipaddress.ip_address(value)
        return True
    except ValueError:
        return False


def _looks_like_phone(value):
    """A phone number: digits with the separators real formats use.

    Accepts ``+1 415 555 0100`` and ``(415) 555-0100``. A leading ``-`` is
    refused so a value can never read as an option flag once it reaches an
    engine's argv, and anything with a letter (``1-800-FLOWERS``) is not a
    phone number. The accepted characters are a strict subset of the digits,
    one ``+`` and the punctuation below, so no shell metacharacter survives.
    """
    if value.startswith("-"):
        return False
    core = re.sub(r"[()\s.\-]", "", value)
    if core.startswith("+"):
        core = core[1:]
    return core.isdigit() and 5 <= len(core) <= 15


def _is_identifier(value):
    """Email, phone (incl. international formats) or domain-shaped input."""
    if not value or len(value) > MAX_TARGET_LEN:
        return False
    # Checked before the metacharacter gate: real phone formats use space,
    # parens and hyphen, which the gate would otherwise reject.
    if _looks_like_phone(value):
        return True
    if " " in value or any(ch in value for ch in _SHELL_METACHARS):
        return False
    if "@" in value:
        return bool(_EMAIL_RE.match(value))
    if _is_ipv4(value):
        return True
    return bool(_DOMAIN_RE.match(value))


def _website_host(value):
    """The hostname of a domain/URL target, or None when it cannot be one.

    Shared by validation and the website check so both agree on what a
    website target is. Rejects control characters, whitespace, userinfo,
    non-http(s) schemes and malformed URLs; IP-literal detection is the
    caller's job because the message differs.
    """
    if not value or len(value) > MAX_TARGET_LEN:
        return None
    if any(ord(ch) < 32 or ch.isspace() for ch in value):
        return None
    if "@" in value:  # no userinfo, and an email is not a website
        return None
    candidate = value if "://" in value else "//" + value
    try:
        parsed = urlsplit(candidate)
    except ValueError:
        return None
    if parsed.scheme and parsed.scheme.lower() not in ("http", "https"):
        return None
    host = (parsed.hostname or "").rstrip(".")
    return host or None


def _is_website_target(value):
    """A domain name or an http(s) URL — never a bare IP literal.

    Website recon is domain-only: the light engine resolves the host through
    DNS and WHOIS, so an IP address is not a website target.
    """
    host = _website_host(value)
    if not host:
        return False
    if _is_ip_literal(host) or _is_ipv4(host):
        return False
    return bool(_DOMAIN_RE.match(host))


def _validate_target(module, target):
    """Return an error string when (module, target) cannot be a real lookup.

    Empty targets are allowed only for the two modules that do not treat the
    target as a lookup key (opsec self-check, metadata file path) and are
    rejected everywhere else, which would otherwise silently query "".
    """
    if module == "opsec":
        # opsec never reads its target: _sg_opsec calls health_check(), which
        # inspects the local machine, and the target is only a case-store label.
        # A long value here is not a lookup key, it is junk that produced
        # authoritative-looking geo/ISP output about the operator's own IP.
        if len(target) > MAX_TARGET_LEN:
            return (f"opsec: target is ignored by this module and is too long "
                    f"({len(target)} characters); run it with no target")
        return None

    if module == "metadata":
        # metadata takes a filesystem path rather than an identifier.
        if target and len(target) > 4096:
            return f"metadata: path is implausibly long ({len(target)} characters)"
        return None

    if not target:
        return f"{module}: a target is required"

    if len(target) > MAX_TARGET_LEN:
        return (f"{module}: target is too long ({len(target)} characters, "
                f"maximum {MAX_TARGET_LEN})")

    if module == "website":
        # Domain-only: a direct IP is not a website target.
        host = _website_host(target)
        if (_is_ip_literal(target) or _is_ipv4(target)
                or (host and (_is_ip_literal(host) or _is_ipv4(host)))):
            return (f"website: {target!r} is an IP address; enter a domain "
                    "name or a website URL instead")
        if not _is_website_target(target):
            return (f"website: {target!r} is not a domain name or "
                    "http(s) URL")
        return None

    if module == "username":
        if not _USERNAME_RE.match(target):
            return f"username: {target!r} is not a valid username"
        return None

    if not _is_identifier(target):
        return f"{module}: {target!r} is not a valid {module} target"
    return None


def run_spyglass(module, target, flags):
    """Dispatch one spyglass_osint module run."""
    module = (module or "").strip()
    target = (target or "").strip()
    flags = flags or {}
    handler = _SPYGLASS_HANDLERS.get(module)
    if handler is None:
        return {"error": f"unknown module: {module}"}
    # Reject implausible targets before anything reaches a subprocess or a
    # third-party query — see _validate_target for why this is per-module.
    invalid = _validate_target(module, target)
    if invalid:
        return {"error": invalid}
    progress = Progress()
    progress.add(f"starting {module} recon for {target or '(self)'}")
    _apply_spyglass_proxy()
    try:
        result = handler(target, flags, progress)
        if isinstance(result, dict) and "error" in result:
            progress.add(f"{module} recon failed: {result['error']}")
        else:
            progress.add(f"{module} recon complete")
        return result
    except Exception as exc:
        progress.add(f"{module} recon failed: {exc}")
        return {"error": f"spyglass {module} failed: {_safe_error(exc)}"}


def _finish(result, qtype, target, flags, progress):
    """Merge export/store artifacts and progress into a module result."""
    response = dict(result) if isinstance(result, dict) else {"result": result}

    # Exporting or storing an error snapshot is noise — skip it.
    if not (isinstance(result, dict) and "error" in result):
        try:
            from spyglass_osint import export, store
            from spyglass_osint import report as report_mod
            if flags.get("json"):
                _add_artifact(response, export.json_output(result, target, qtype), "json")
            if flags.get("csv"):
                _add_artifact(response, export.csv_output(result, target, qtype), "csv")
            if flags.get("report"):
                _add_artifact(response, report_mod.write_report(result, qtype, target), "report")
            if flags.get("store"):
                run_id = store.store_result(result, qtype, target)
                if run_id:
                    response["stored_run_id"] = run_id
        except Exception as exc:
            response["artifact_error"] = _safe_error(exc)

    response["progress"] = progress.lines
    response["summary"] = _spyglass_summary(qtype, target, result)
    _attach_facts(response, qtype, target)
    return response


def _attach_facts(response, qtype, target):
    """Derive the normalized facts block onto a finished response.

    Called last so provenance sees the final summary/progress/artifacts.
    An errored response carries no normalized block (``normalize``
    returns None) — absence, not null filler, is "nothing was known". A
    failure *in the derived layer* keeps the raw payload intact and says
    so in ``facts_error``, the same contract exports use for
    ``artifact_error``.
    """
    if not isinstance(response, dict):
        return
    try:
        from spyglass_pro import facts as facts_mod
        block = facts_mod.normalize(response, qtype, target)
    except Exception as exc:
        response["facts_error"] = _safe_error(exc)
        return
    if block is not None:
        response["normalized"] = block


def _count_platforms(result):
    """Count {'domain': ...} entries across a result's list values."""
    total = 0
    for value in result.values():
        if isinstance(value, list):
            total += sum(1 for item in value
                         if isinstance(item, dict) and item.get("domain"))
    return total


def _spyglass_summary(qtype, target, result):
    """One-line overview of a module result for the dashboard header."""
    if not isinstance(result, dict):
        return f"{qtype} recon for {target}"
    if "error" in result:
        return f"{qtype} recon for {target} — error"

    detail = ""
    if qtype in ("email", "username"):
        found = _count_platforms(result)
        detail = (f"{found} platform(s) with accounts" if found
                  else "no matching accounts found")
    elif qtype == "phone":
        pi = result.get("phonenumbers")
        if isinstance(pi, dict):
            bits = [str(pi[k]) for k in ("country", "region", "carrier", "line_type")
                    if pi.get(k)]
            detail = " — ".join(bits[:3])
        if not detail:
            detail = "carrier/geo + breach check complete"
    elif qtype == "website":
        ct = result.get("ct") or []
        detail = (f"{len(ct)} CT name(s), owner/WHOIS/DNS"
                  if ct else "owner/WHOIS/DNS recon complete")
    elif qtype == "darkweb":
        hits = len(result.get("ahmia") or [])
        detail = f"{hits} dark-web hit(s)" if hits else "no dark-web hits"
    elif qtype == "metadata":
        detail = f"{len(result)} metadata field(s) extracted"
    elif qtype == "opsec":
        recs = result.get("recommendations") or []
        detail = f"{len(recs)} recommendation(s)" if recs else "no issues detected"

    base = f"{qtype.capitalize()} recon for {target}"
    return f"{base} — {detail}" if detail else base


# ─── Cross-tool investigation ──────────────────────────────────

_INVESTIGATE_CORE_KEYS = ("email", "username", "phone", "website")

# One investigation, a handful of legs: enough to merge a person across the
# platforms they actually use, small enough that a pasted payload cannot turn
# into an hour of scraping.
_MAX_SOCIAL_LEGS = 6
# A run with no email/username/phone/website is allowed, but not on one leg:
# a single account described alone is a profile lookup wearing the word
# investigation. From two legs up the accounts can be cross-referenced.
_MIN_SOCIAL_ONLY_LEGS = 2


def _social_legs_payload(payload) -> tuple[list[dict], list[str]]:
    """The payload's social legs, validated, plus one note per rejection.

    A leg is ``{platform, handle}`` or ``{platform, target_id}``. Platform
    names are resolved through the registry and handles checked against the
    tracker's own rule, so nothing unvetted reaches an adapter.
    """
    from spyglass_pro.social import registry

    raw = payload.get("social")
    if isinstance(raw, dict):
        raw = [raw]
    specs: list[dict] = []
    rejected: list[str] = []
    seen: set[tuple[str, str]] = set()
    # The list is caller-supplied, so it is bounded before it is walked: a
    # 100k-entry body would otherwise be parsed and validated in full to
    # produce the same six legs.
    for item in (raw if isinstance(raw, list) else [])[:_MAX_SOCIAL_LEGS * 8]:
        if not isinstance(item, dict):
            continue
        platform = str(item.get("platform") or "").strip().lower()
        handle = str(item.get("handle") or "").strip().lstrip("@")
        target_id = str(item.get("target_id") or "").strip()
        if not platform:
            continue
        if registry.get(platform) is None:
            rejected.append(f"social: unknown platform {platform!r} — leg skipped")
            continue
        if target_id:
            key = (platform, f"id:{target_id}")
            if key not in seen:
                seen.add(key)
                specs.append({"platform": platform, "target_id": target_id})
            continue
        if not handle or len(handle) > 255 or any(c.isspace() for c in handle):
            rejected.append(f"social: {platform} handle {handle!r} is not valid — leg skipped")
            continue
        key = (platform, handle.lower())
        if key not in seen:
            seen.add(key)
            specs.append({"platform": platform, "handle": handle})
        if len(specs) >= _MAX_SOCIAL_LEGS:
            rejected.append(
                f"social: at most {_MAX_SOCIAL_LEGS} legs run per investigation "
                "— the rest were skipped")
            break
    return specs[:_MAX_SOCIAL_LEGS], rejected


def _social_target_label(legs) -> str:
    """The case title for a run that had no anchor: the handles it covered.

    A leg that failed contributes its platform and nothing else — naming a
    handle it never read would put words in the snapshot's mouth.
    """
    parts: list[str] = []
    for leg in legs or ():
        if not isinstance(leg, dict):
            continue
        handle = str(leg.get("handle") or "").strip().lstrip("@")
        platform = str(leg.get("platform") or "").strip()
        if handle and platform:
            parts.append(f"@{handle} ({platform})")
        elif handle:
            parts.append(f"@{handle}")
        elif platform:
            parts.append(f"{platform} (not read)")
    return ", ".join(parts)


def _run_social_legs(payload, progress, specs=None, rejected=None) -> list[dict]:
    """Run each validated social leg, one result per leg.

    A failed leg keeps its place in the list with an ``error`` rather than
    vanishing: the person model reports the wall instead of reading silence
    as "no profile". ``specs``/``rejected`` let the caller parse the payload
    once, so the anchor gate and the run agree on what was asked for.
    """
    from spyglass_pro.social import tracking

    if specs is None:
        specs, rejected = _social_legs_payload(payload)
    for note in rejected or ():
        progress.add(note)
    legs: list[dict] = []
    for spec in specs:
        platform = spec["platform"]
        if spec.get("target_id"):
            try:
                target_id = int(spec["target_id"])
            except (TypeError, ValueError):
                legs.append({"platform": platform,
                             "error": f"target_id {spec['target_id']!r} is not a number"})
                continue
            try:
                target = tracking.get_target(target_id)
                stored = tracking.latest_snapshot(target_id) if target else None
            except Exception as exc:
                legs.append({"platform": platform, "error": _safe_error(exc)})
                continue
            if not target:
                legs.append({"platform": platform,
                             "error": f"tracked target {target_id} not found"})
                continue
            if not stored:
                legs.append({"platform": target.get("platform") or platform,
                             "handle": target.get("handle") or "",
                             "found": False,
                             "notes": ["no stored snapshot yet — run the social "
                                       "check for this target first"]})
                continue
            leg = dict(stored)
            leg["platform"] = leg.get("platform") or target.get("platform") or platform
            leg["handle"] = leg.get("handle") or target.get("handle") or ""
            leg["source"] = "snapshot"
            legs.append(leg)
            progress.add(f"{platform}: using the stored snapshot for "
                         f"{leg['handle']} (no live request)")
            continue
        legs.append(run_social(platform, spec["handle"], {}, progress=progress))
    return legs


def run_investigate(payload):
    """Correlated multi-input investigation, with optional social legs."""
    payload = payload or {}
    progress = Progress()

    try:
        from spyglass_osint import investigation
    except ImportError as exc:
        return {"error": f"Spyglass-OSINT unavailable: {exc}"}
    _apply_spyglass_proxy()

    inputs = {key: (payload.get(key) or "").strip()
              for key in _INVESTIGATE_CORE_KEYS}
    inputs = {key: value for key, value in inputs.items() if value}
    # An anchor is anything the run can be *about* independently of the
    # social legs. Without one the person block would be a single account
    # asserted to be somebody, so legs alone are allowed from two up: two
    # accounts can at least be cross-referenced against each other.
    specs, rejected = _social_legs_payload(payload)
    if not inputs and len(specs) < _MIN_SOCIAL_ONLY_LEGS:
        detail = (" " + " ".join(rejected)) if rejected else ""
        return {"error": (
            "provide at least one email, username, phone or website — or "
            f"{_MIN_SOCIAL_ONLY_LEGS} social legs, because one account on "
            "its own has nothing to corroborate it" + detail)}
    # Same normalisation as the single website module, so `example.com` and
    # `https://example.com/page` are one case and one identity context.
    if "website" in inputs:
        inputs["website"] = _website_host(inputs["website"]) or inputs["website"]
    # The single-module path rejects junk before dispatch — the
    # investigation must too, or a 700-character "website" sails past the
    # gate straight into every engine.
    for key, value in inputs.items():
        invalid = _validate_target(key, value)
        if invalid:
            return {"error": invalid}

    if inputs:
        progress.add("running parallel recon (email / username / phone / website)")
    else:
        progress.add(f"no anchor input — cross-referencing {len(specs)} social "
                     "legs against each other")
    try:
        result = investigation.investigate(inputs)
    except Exception as exc:
        return {"error": f"investigation failed: {_safe_error(exc)}"}

    # Optional cross-tool legs: any registered social platform, through the
    # shared harness. A `target_id` leg reads the stored snapshot instead of
    # making a request — the caller asked about a target it already tracks.
    # The removed IP/Lens engines never reach this path: `ip` is not an
    # investigation input.
    legs = _run_social_legs(payload, progress, specs=specs, rejected=rejected)
    if legs:
        result["social"] = legs
    # A run with no anchor still needs a name: the handles it was about.
    target = ", ".join(inputs.values()) or _social_target_label(legs)

    # Person resolution is derived, not collected: the raw legs and the
    # correlation list stay the source of truth, and a bug here must not
    # cost the caller the run itself.
    try:
        from spyglass_pro import identity
        result["person"] = identity.resolve(inputs, result)
    except Exception as exc:
        result["person_error"] = _safe_error(exc)

    result["progress"] = progress.lines
    result["summary"] = _investigate_summary(inputs, result, target)

    # The investigation panel's option checkboxes (json/csv/report/store)
    # arrive in the same payload as the target fields, so artifacts are
    # attached here rather than through _finish().
    if not (isinstance(result, dict) and "error" in result):
        try:
            from spyglass_osint import export, store
            from spyglass_osint import report as report_mod
            if payload.get("json"):
                _add_artifact(result, export.json_output(result, target, "investigation"), "json")
            if payload.get("csv"):
                _add_artifact(result, export.csv_output(result, target, "investigation"), "csv")
            if payload.get("report"):
                _add_artifact(result, report_mod.write_report(result, "investigation", target),
                              "report")
            if payload.get("store"):
                run_id = store.store_result(result, "investigation", target)
                if run_id:
                    result["stored_run_id"] = run_id
        except Exception as exc:
            result["artifact_error"] = _safe_error(exc)

    _attach_facts(result, "investigation", target)
    return result


def _count_phrase(value, singular, plural=None):
    """'1 conflict', '2 conflicts' — summaries should read like prose."""
    return f"{value} {singular if value == 1 else (plural or singular + 's')}"


def _investigate_summary(inputs, result, target=""):
    parts = []
    person = result.get("person")
    counts = person.get("counts") if isinstance(person, dict) else None
    if isinstance(counts, dict):
        for key, singular, plural in (
                ("accounts", "account", "accounts"),
                ("confirmed_links", "confirmed link", "confirmed links"),
                ("possible_links", "possible lead", "possible leads"),
                ("conflicts", "conflict", "conflicts"),
                ("breaches", "breach source", "breach sources")):
            value = counts.get(key) or 0
            if value:
                parts.append(_count_phrase(value, singular, plural))
    if not parts:
        entities = result.get("entities") or {}
        for key, singular, plural in (
                ("emails", "email", "emails"), ("domains", "domain", "domains"),
                ("ips", "IP", "IPs"), ("phones", "phone", "phones"),
                ("orgs", "org", "orgs")):
            values = entities.get(key) or []
            if values:
                parts.append(_count_phrase(len(values), singular, plural))
        matches = sum(1 for corr in (result.get("correlations") or [])
                      if isinstance(corr, dict) and corr.get("type") == "match")
        if matches:
            parts.append(_count_phrase(matches, "correlation"))
    detail = ", ".join(parts)
    named = target or ", ".join(inputs.values())
    base = ("Investigation complete for " + named) if named else "Investigation complete"
    return f"{base} — {detail}" if detail else base


# ─── Multi-platform social (spyglass_pro.social) ─────────────

def social_platforms():
    """Platforms the social harness can collect, for the UI."""
    try:
        from spyglass_pro.social import registry
        return registry.describe()
    except Exception as exc:
        return {"error": _safe_error(exc)}


def run_social(platform, handle, payload, progress=None):
    """Collect one profile through the shared social harness.

    The harness owns the browser session and its serialization lock, so this
    is only option marshalling and artifact writing.
    """
    payload = payload or {}
    platform = (platform or "").strip().lower()
    handle = (handle or "").strip().lstrip("@")
    own_progress = progress is None
    progress = progress if progress is not None else Progress()

    try:
        from spyglass_pro.social import harness, registry
        from spyglass_pro.social import report as social_report
    except ImportError as exc:
        return {"error": f"social harness unavailable: {_safe_error(exc)}"}

    if registry.get(platform) is None:
        return {"error": f"unknown platform: {platform}"}
    if not handle:
        return {"error": "handle required"}
    # Handles ride into API URLs and directory names — same ceiling as
    # every other target so a megabyte handle cannot do either.
    if len(handle) > MAX_TARGET_LEN:
        return {"error": f"handle is too long ({len(handle)} characters, "
                         f"maximum {MAX_TARGET_LEN})"}

    options = {
        "headless": bool(payload.get("headless")),
        "deep": bool(payload.get("deep")),
        "media": bool(payload.get("media")),
        "proxy_url": _env_proxy(),
    }
    if payload.get("burner_enabled"):
        options["burner_username"] = (payload.get("burner_username") or "").strip()
        options["burner_password"] = payload.get("burner_password") or ""

    progress.add(f"starting {platform} collection for @{handle}")
    result = harness.collect(platform, handle, options, progress=progress)

    progress.add(social_report.summary(result))
    response = dict(result)
    response["progress"] = progress.lines if own_progress else []
    response["summary"] = social_report.summary(result)

    if not result.get("error"):
        try:
            from instacloak.session import safe_dir_name
            base = f"{platform}_{safe_dir_name(handle)}"
            if payload.get("report"):
                _add_artifact(response, social_report.write(
                    result, "output", f"{base}.md"), "report")
            if payload.get("json"):
                from spyglass_osint import export as sg_export
                _add_artifact(response, sg_export.json_output(
                    result, handle, f"social_{platform}"), "json")
            # Stored as social_<platform> so one handle on two platforms
            # lands in two timelines and never diffs against itself.
            if payload.get("store"):
                from spyglass_osint import store as sg_store
                run_id = sg_store.store_result(
                    result, f"social_{platform}", handle)
                if run_id:
                    response["stored_run_id"] = run_id
        except Exception as exc:
            response["artifact_error"] = _safe_error(exc)
    _attach_facts(response, "social", handle)
    return response


def check_social_target(target_id, payload=None, progress=None):
    """One CHECK AGAIN pass against a tracked target: collect → diff → record.

    The target flow replaces the old ad-hoc ``/api/social/run``: a check
    always belongs to a tracked (platform, handle), so the first
    successful run pins the baseline (the diff refuses with "this run is
    the baseline"), every later run reports what changed since the last
    *successful* check, and a failed run updates bookkeeping only —
    ``social.tracking`` never lets a blip write a snapshot or move the
    baseline.

    Returns the normalized payload plus:

    * ``target``  — the updated target row (checks, baseline, status);
    * ``diff``    — ``social.diff``'s verdict, refusal included;
    * ``first``   — whether no baseline existed before this check.
    """
    payload = payload or {}
    own_progress = progress is None
    progress = progress if progress is not None else Progress()

    from spyglass_pro.social import tracking
    from spyglass_pro.social.diff import diff as diff_payloads

    target = tracking.get_target(target_id)
    if target is None:
        return {"error": f"unknown target #{target_id}"}
    platform, handle = target["platform"], target["handle"]

    progress.add(f"checking {platform} @{handle} "
                 f"(target #{target_id}, {target['checks']} check(s) so far)")
    # Read the previous snapshot BEFORE collecting, so the diff is against
    # the state the operator last saw, not against this run's own write.
    previous = tracking.latest_snapshot(target_id)

    result = run_social(platform, handle, payload, progress=progress)
    failed = bool(result.get("error")) or not result.get("found")

    if failed:
        reason = result.get("error") or (
            f"no {platform} profile found for @{handle}")
        updated = tracking.record_check(target_id, None, status="error", error=reason)
        comparison = {"ok": False, "changed": False,
                      "error": f"check failed: {reason}"[:300]}
    else:
        status = "partial" if result.get("partial") else "ok"
        updated = tracking.record_check(target_id, result, status=status)
        # previous=None refuses with the baseline wording — correct: this
        # run just became the baseline.
        comparison = diff_payloads(previous, result)

    response = dict(result)
    response["target"] = updated
    response["diff"] = comparison
    response["first"] = previous is None
    if own_progress:
        response["progress"] = progress.lines
    return response


# ─── Case history (both tools' SQLite stores) ──────────────────

def list_cases(limit=200):
    """Merge stored cases from both tools' stores.

    Shape matches the dashboard's case table:
    ``{id, target, qtype, run_at}``. Reads the runs/scans tables
    directly because the tools' own list APIs aggregate differently
    (spyglass groups by target/qtype; lens lists targets only).
    """
    cases = _spyglass_cases(limit) + _lens_cases(limit)
    cases.sort(key=lambda case: case.get("run_at") or "", reverse=True)
    return cases[:limit]


def _spyglass_cases(limit):
    # Private helpers on purpose: they own the SPYGLASS_HOME path and
    # schema initialisation for this vendored copy.
    try:
        from spyglass_osint import store as sg_store
        db = sg_store._connect()
    except Exception:
        # A read-only home, a missing directory or a corrupt database must
        # not take the whole Cases panel down: this store is a nice-to-have,
        # not a reason for the endpoint to fail.
        return []
    try:
        sg_store._init(db)
        rows = db.execute(
            "SELECT id, target, qtype, run_at FROM runs "
            "ORDER BY id DESC LIMIT ?",
            (limit,),
        ).fetchall()
        return [{"id": row["id"], "target": row["target"],
                 "qtype": row["qtype"], "run_at": row["run_at"]}
                for row in rows]
    except Exception:
        return []
    finally:
        db.close()


def _lens_cases(limit):
    """Legacy Lens runs from the surviving case store.

    Lens-Extender's recon engine was deleted; only its SQLite store
    remains, so runs written by an older build still list here and can
    still be deleted. Nothing in this build can write a new one.
    """
    try:
        from lens_extender import store as le_store
        conn = le_store._get_conn()
    except Exception:
        return []
    try:
        rows = conn.execute(
            "SELECT id, target, scan_type, timestamp FROM scans "
            "ORDER BY id DESC LIMIT ?",
            (limit,),
        ).fetchall()
        return [{"id": row["id"], "target": row["target"],
                 "qtype": f"lens_{row['scan_type']}",
                 "run_at": row["timestamp"]}
                for row in rows]
    except Exception:
        return []
    finally:
        conn.close()


def delete_case(run_id, qtype=""):
    """Delete one stored run (plus its entity index rows) by id.

    ``qtype`` picks the store: ``lens_*`` lives in the surviving Lens
    case store (legacy rows only — the engine itself is gone),
    everything else in the spyglass runs/entities tables. Done in the
    merge layer so the vendored engines stay untouched — same pattern as
    the list helpers above. Without this the case table only grows.
    """
    try:
        run_id = int(run_id)
    except (TypeError, ValueError):
        return {"error": "run id required"}
    if run_id <= 0:
        return {"error": "run id required"}
    qtype = (qtype or "").strip()
    if qtype.startswith("lens_"):
        try:
            from lens_extender import store as le_store
            conn = le_store._get_conn()
        except ImportError:
            return {"error": "Lens-Extender store unavailable"}
        try:
            cur = conn.execute("DELETE FROM scans WHERE id = ?", (run_id,))
            conn.commit()
            if not cur.rowcount:
                return {"error": f"no stored lens run #{run_id}"}
            return {"deleted": run_id, "qtype": qtype}
        except Exception as exc:
            return {"error": _safe_error(exc)}
        finally:
            conn.close()
    try:
        from spyglass_osint import store as sg_store
        db = sg_store._connect()
    except ImportError:
        return {"error": "Spyglass-OSINT store unavailable"}
    try:
        sg_store._init(db)
        # Explicit entity delete: SQLite only cascades with
        # PRAGMA foreign_keys=ON, which the store does not set.
        db.execute("DELETE FROM entities WHERE run_id = ?", (run_id,))
        cur = db.execute("DELETE FROM runs WHERE id = ?", (run_id,))
        db.commit()
        if not cur.rowcount:
            return {"error": f"no stored run #{run_id}"}
        return {"deleted": run_id, "qtype": qtype}
    except Exception as exc:
        return {"error": _safe_error(exc)}
    finally:
        db.close()


# ─── Case queries (entity index) ───────────────────────────

def _spyglass_store():
    """The vendored spyglass_osint store, or None when it can't be loaded."""
    try:
        from spyglass_osint import store
        return store
    except ImportError:
        return None


def case_diff(target, qtype=None):
    """Entity-level delta between the two most recent stored runs.

    Read-only SQLite query against the entity index — cheap enough to
    answer inline rather than through the job pool.
    """
    target = (target or "").strip()
    if not target:
        return {"error": "target required"}
    store = _spyglass_store()
    if store is None:
        return {"error": "Spyglass-OSINT store unavailable"}
    qtype = (qtype or "").strip() or None
    try:
        return store.diff(target, qtype)
    except Exception as exc:
        return {"error": _safe_error(exc)}


def case_timeline(target, qtype=None):
    """Chronological entity snapshots for a target (oldest first)."""
    target = (target or "").strip()
    if not target:
        return {"error": "target required"}
    store = _spyglass_store()
    if store is None:
        return {"error": "Spyglass-OSINT store unavailable"}
    qtype = (qtype or "").strip() or None
    try:
        return {"target": target, "qtype": qtype, "runs": store.timeline(target, qtype)}
    except Exception as exc:
        return {"error": _safe_error(exc)}


def case_profile(target):
    """Merge the latest stored run per query type into one dossier dict."""
    target = (target or "").strip()
    if not target:
        return {"error": "target required"}
    store = _spyglass_store()
    if store is None:
        return {"error": "Spyglass-OSINT store unavailable"}
    try:
        return store.export_profile(target)
    except Exception as exc:
        return {"error": _safe_error(exc)}
