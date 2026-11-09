"""One-line exception text for anything leaving the process.

Shared by ``runner`` and ``case_store``: the store needs the same cap and
flattening as the runners, and importing it from ``runner`` would make the
dependency circular the moment runner imports the store.
"""



def _safe_error(exc):
    """Flatten an exception for a JSON response — no newlines,
    no multi-kilobyte tracebacks leaked to the client."""
    return " ".join(str(exc).split())[:300]
