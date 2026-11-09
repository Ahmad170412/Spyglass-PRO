"""What a finished run leaves behind: artifacts, proxy, facts.

Shared by the engine runners and by social collection — both write report,
JSON and CSV files next to their result and both attach the same normalized
facts block, so the code lives here rather than in whichever module happened
to run first.
"""

import os

from spyglass_pro.errors import _safe_error

# Generous ceiling: no real email, handle, domain or phone number comes close.
MAX_TARGET_LEN = 254  # the DNS name limit, the longest of these shapes


def env_proxy():
    return os.environ.get("SPYGLASS_PROXY") or os.environ.get("ALL_PROXY")


def add_artifact(response, path, kind):
    if path:
        response.setdefault("artifacts", []).append(
            {"kind": kind, "path": str(path)}
        )


def attach_facts(response, qtype, target):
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
