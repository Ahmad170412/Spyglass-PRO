"""Social collection: one profile, one leg, one checked target.

The adapters and the harness own the browser; this module owns the options
they are given, the artifacts a run leaves, and the leg machinery an
investigation uses to merge several accounts into one person model. Kept out
of `runner` so the merge layer and the dispatch layer can be read apart.
"""

from spyglass_pro import artifacts
from spyglass_pro.errors import _safe_error
from spyglass_pro.jobs import Progress

# One investigation, a handful of legs: enough to merge a person across the
# platforms they actually use, small enough that a pasted payload cannot turn
# into an hour of scraping.
MAX_SOCIAL_LEGS = 6
# A run with no email/username/phone/website is allowed, but not on one leg:
# a single account described alone is a profile lookup wearing the word
# investigation. From two legs up the accounts can be cross-referenced.
MIN_SOCIAL_ONLY_LEGS = 2


def leg_payload(payload) -> tuple[list[dict], list[str]]:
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
    for item in (raw if isinstance(raw, list) else [])[:MAX_SOCIAL_LEGS * 8]:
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
        if len(specs) >= MAX_SOCIAL_LEGS:
            rejected.append(
                f"social: at most {MAX_SOCIAL_LEGS} legs run per investigation "
                "— the rest were skipped")
            break
    return specs[:MAX_SOCIAL_LEGS], rejected


def target_label(legs) -> str:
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


def run_legs(payload, progress, specs=None, rejected=None) -> list[dict]:
    """Run each validated social leg, one result per leg.

    A failed leg keeps its place in the list with an ``error`` rather than
    vanishing: the person model reports the wall instead of reading silence
    as "no profile". ``specs``/``rejected`` let the caller parse the payload
    once, so the anchor gate and the run agree on what was asked for.
    """
    from spyglass_pro.social import tracking

    if specs is None:
        specs, rejected = leg_payload(payload)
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
    if len(handle) > artifacts.MAX_TARGET_LEN:
        return {"error": f"handle is too long ({len(handle)} characters, "
                         f"maximum {artifacts.MAX_TARGET_LEN})"}

    options = {
        "headless": bool(payload.get("headless")),
        "deep": bool(payload.get("deep")),
        "media": bool(payload.get("media")),
        "proxy_url": artifacts.env_proxy(),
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
                artifacts.add_artifact(response, social_report.write(
                    result, "output", f"{base}.md"), "report")
            if payload.get("json"):
                from spyglass_osint import export as sg_export
                artifacts.add_artifact(response, sg_export.json_output(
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
    artifacts.attach_facts(response, "social", handle)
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
