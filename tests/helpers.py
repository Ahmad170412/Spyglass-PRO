"""Shared import helper for the Spyglass-Pro test suite.

The three packages are vendored as top-level packages under
``spyglass_pro/modules/`` (``spyglass_osint``, ``instacloak`` and
``lens_extender`` — the last a case store only, its recon engine deleted)
because that is where ``spyglass_pro/runner.py`` puts them on ``sys.path``
at runtime. The tests import them exactly the same way, so a passing test
means the dashboard's own import path works.

We also scrub ``sys.path``. ``spyglass_osint/email.py`` and
``spyglass_osint/metadata.py`` shadow stdlib modules of the same name, so
the *engine* directory must never land on ``sys.path`` — only its parent.

The ``spyglass_osint`` suites are inherited from the standalone
Spyglass-OSINT repository and reach their modules through ``imp()``.
"""

import importlib
import os
import sys

# Repository root — the directory that contains the ``spyglass_pro`` package.
_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
# The vendored engines' parent directory.
_MODULES_DIR = os.path.join(_ROOT, "spyglass_pro", "modules")
# The engine directory itself (never import from here — it shadows stdlib).
_PKG_DIR = os.path.join(_MODULES_DIR, "spyglass_osint")

for _path in (_ROOT, _MODULES_DIR):
    if _path not in sys.path:
        sys.path.insert(0, _path)

sys.path[:] = [p for p in sys.path if p and os.path.abspath(p) != _PKG_DIR]

# Forge adapters honour GITHUB_TOKEN / GITLAB_TOKEN from the environment.
# The offline fixtures assume the keyless path (and a fixed number of mocked
# requests), so a developer's own exported token must not change the suite's
# shape. Tests that exercise token behaviour patch these explicitly.
for _token_var in ("GITHUB_TOKEN", "GITLAB_TOKEN"):
    os.environ.pop(_token_var, None)


def imp(name: str = ""):
    """Import a module inside the vendored spyglass_osint package."""
    return importlib.import_module("spyglass_osint" if not name else f"spyglass_osint.{name}")


def dashboard_scripts():
    """The dashboard's JS files, in the order the template loads them.

    The panels are separate scripts sharing one global scope, so a test that
    reads "the dashboard JS" has to read all of them, in load order. The
    order comes from ``index.html`` rather than a list repeated here: a
    second copy would let the suite examine a file the page never loads, or
    the same file in a different order.
    """
    import re

    template = os.path.join(_ROOT, "spyglass_pro", "templates", "index.html")
    with open(template, encoding="utf-8") as handle:
        names = re.findall(r'<script src="/static/js/([\w.-]+)"', handle.read())
    base = os.path.join(_ROOT, "spyglass_pro", "static", "js")
    return [(name, os.path.join(base, name)) for name in names]


def dashboard_js():
    """Every dashboard script concatenated in load order."""
    parts = []
    for _name, path in dashboard_scripts():
        with open(path, encoding="utf-8") as handle:
            parts.append(handle.read())
    return "\n".join(parts)
