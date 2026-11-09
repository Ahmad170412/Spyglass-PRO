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
from urllib.parse import urlsplit

from spyglass_pro import artifacts, jobs, social_ops

# Re-exported so ``runner.list_cases``-style callers (every case route in
# ``app.py`` and the suite) keep working unchanged; the store logic itself
# lives in ``case_store``. Imported at module level rather than lazily so a
# broken store module fails at import, not on the first Cases click.
from spyglass_pro.case_store import (  # noqa: F401 - deliberate re-export
    case_diff,
    case_profile,
    case_timeline,
    delete_case,
    list_cases,
)
from spyglass_pro.errors import _safe_error
from spyglass_pro.paths import augment_path

# The engines use relative imports internally (except lens_extender,
# whose surviving case store is imported as the absolute
# `lens_extender.store`), so they must be importable as top-level packages.
MODULES_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "modules")
if MODULES_DIR not in sys.path:
    sys.path.insert(0, MODULES_DIR)

# The engines find their CLI tools with ``shutil.which`` *at import time*,
# so the tool directories have to be on PATH before any engine module is
# imported — and that has to happen for every entry point, not only the
# launcher: the installed console script and ``python -m spyglass_pro``
# never execute run.py. One list lives in ``spyglass_pro.paths`` so a
# pipx-installed engine cannot be visible to one start path and invisible
# to another.
augment_path()


# ─── shared helpers ────────────────────────────────────────────



def _apply_spyglass_proxy():
    """Point spyglass_osint's subprocess tooling at the dashboard proxy."""
    try:
        from spyglass_osint import utils
    except ImportError:
        return
    proxy = artifacts.env_proxy()
    if proxy:
        utils.set_proxy(proxy)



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
    if not value or len(value) > artifacts.MAX_TARGET_LEN:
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
    if not value or len(value) > artifacts.MAX_TARGET_LEN:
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
        if len(target) > artifacts.MAX_TARGET_LEN:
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

    if len(target) > artifacts.MAX_TARGET_LEN:
        return (f"{module}: target is too long ({len(target)} characters, "
                f"maximum {artifacts.MAX_TARGET_LEN})")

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
    progress = jobs.Progress()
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
                artifacts.add_artifact(response, export.json_output(result, target, qtype), "json")
            if flags.get("csv"):
                artifacts.add_artifact(response, export.csv_output(result, target, qtype), "csv")
            if flags.get("report"):
                artifacts.add_artifact(response, report_mod.write_report(result, qtype, target), "report")
            if flags.get("store"):
                run_id = store.store_result(result, qtype, target)
                if run_id:
                    response["stored_run_id"] = run_id
        except Exception as exc:
            response["artifact_error"] = _safe_error(exc)

    response["progress"] = progress.lines
    response["summary"] = _spyglass_summary(qtype, target, result)
    artifacts.attach_facts(response, qtype, target)
    return response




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





def run_investigate(payload):
    """Correlated multi-input investigation, with optional social legs."""
    payload = payload or {}
    progress = jobs.Progress()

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
    specs, rejected = social_ops.leg_payload(payload)
    if not inputs and len(specs) < social_ops.MIN_SOCIAL_ONLY_LEGS:
        detail = (" " + " ".join(rejected)) if rejected else ""
        return {"error": (
            "provide at least one email, username, phone or website — or "
            f"{social_ops.MIN_SOCIAL_ONLY_LEGS} social legs, because one account on "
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
    legs = social_ops.run_legs(payload, progress, specs=specs, rejected=rejected)
    if legs:
        result["social"] = legs
    # A run with no anchor still needs a name: the handles it was about.
    target = ", ".join(inputs.values()) or social_ops.target_label(legs)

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
                artifacts.add_artifact(result, export.json_output(result, target, "investigation"), "json")
            if payload.get("csv"):
                artifacts.add_artifact(result, export.csv_output(result, target, "investigation"), "csv")
            if payload.get("report"):
                artifacts.add_artifact(result, report_mod.write_report(result, "investigation", target),
                              "report")
            if payload.get("store"):
                run_id = store.store_result(result, "investigation", target)
                if run_id:
                    result["stored_run_id"] = run_id
        except Exception as exc:
            result["artifact_error"] = _safe_error(exc)

    artifacts.attach_facts(result, "investigation", target)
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


