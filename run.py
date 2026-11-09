#!/usr/bin/env python3
"""Spyglass-Pro — Flask GUI entry point.

The tool-PATH set-up lives in ``spyglass_pro.paths`` so this launcher, the
installed ``spyglass-pro`` console script and ``python -m spyglass_pro``
all see the same engine directories. It runs before ``spyglass_pro.app``
is imported here as well, because this module also checks the bind
address and prints the startup banner.
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from spyglass_pro.paths import augment_path

augment_path()

from spyglass_pro.app import run  # noqa: E402 - PATH fix above must run first

if __name__ == "__main__":
    host = os.environ.get("SPYGLASS_PRO_HOST", "127.0.0.1")
    port = os.environ.get("SPYGLASS_PRO_PORT", "5000")
    if not os.environ.get("SPYGLASS_PRO_TOKEN") and host.lower() not in ("127.0.0.1", "localhost", "::1"):
        print("WARNING: binding to %s without SPYGLASS_PRO_TOKEN — "
              "the dashboard is unauthenticated. Set a token first." % host)
    print("Spyglass-Pro starting on http://%s:%s" % (host, port))
    run()
