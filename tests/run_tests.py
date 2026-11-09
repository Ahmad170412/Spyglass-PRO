#!/usr/bin/env python3
"""Run the whole Spyglass-Pro suite.

Three suites with three different shapes, one command:

* ``test_*.py``       — unittest modules (engine suites + the merge layer)
* ``test_instacloak.py`` — plain test functions, upstream style
* ``test_frontend.js`` — the Cases panel under node, always preceded by a
  ``node --check`` on the dashboard JS itself. Skipped when node is not
  installed locally; on CI (``CI`` in the environment) node is required, a
  missing frontend check is a failure, not a pass-by-absence.

Run:  .venv/bin/python tests/run_tests.py
"""

import os
import re
import sys
import unittest
from pathlib import Path

# Windows CI runs this with a cp1252 console. The frontend suite prints
# arrows and middle dots ("newest → oldest", "24 Oct · 14:09"), so the
# plain sys.stdout.write() below raised UnicodeEncodeError and failed the
# job after every test had already passed. One reconfigure, before any
# suite prints, makes the harness encoding-independent.
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass

TESTS_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(TESTS_DIR))
sys.path.insert(0, str(TESTS_DIR.parents[0] / "spyglass_pro" / "modules"))

import helpers  # noqa: F401  — sets up sys.path for the vendored engines


def run_unittest_modules():
    loader = unittest.TestLoader()
    suite = loader.discover(str(TESTS_DIR), pattern="test_*.py", top_level_dir=str(TESTS_DIR))
    result = unittest.TextTestRunner(verbosity=1).run(suite)
    return result.testsRun, len(result.failures) + len(result.errors)


def run_instacloak():
    """InstaCloak's suite is a list of module-level test functions."""
    import test_instacloak

    fns = [(name, fn) for name, fn in sorted(vars(test_instacloak).items())
           if name.startswith("test_") and callable(fn)]
    print(f"\n== instacloak ({len(fns)} offline tests) ==")
    failed = []
    for name, fn in fns:
        try:
            fn()
            print(f"  [PASS] {name}")
        except Exception as exc:
            print(f"  [FAIL] {name}: {exc}")
            failed.append(name)
    return len(fns), len(failed)


def run_cases_ui():
    """The Cases panel's render functions, checked under node.

    Prefixed by ``node --check`` on the dashboard JS: a syntax error in
    app.js fails loudly even if the render test file never runs. Skipped
    when node is missing on a local machine; on CI node is treated as
    required — silently skipping a whole suite there is how regressions
    pass unnoticed on every other machine.
    """
    import shutil
    import subprocess

    print("\n== cases UI ==")
    node = shutil.which("node")
    if node is None:
        if os.environ.get("CI"):
            print("  [FAIL] node not installed — frontend checks are required on CI")
            return 1, 1
        print("  [SKIP] node not installed")
        return 0, 0

    total = failed = 0
    # Every dashboard script, in the order the page loads them. The list is
    # read from the template rather than repeated here: the suite and the
    # page must exercise the same files, or the split becomes a place for a
    # syntax error to hide in a file nobody checks.
    template = TESTS_DIR.parent / "spyglass_pro" / "templates" / "index.html"
    sources = re.findall(r'<script src="/static/js/([\w.-]+)"',
                         template.read_text(encoding="utf-8"))
    if not sources:
        print("  [FAIL] no dashboard scripts found in index.html")
        total += 1
        failed += 1
    for name in sources:
        path = TESTS_DIR.parent / "spyglass_pro" / "static" / "js" / name
        # Node writes UTF-8; subprocess.run(text=True) without an encoding
        # decodes with the platform codec (cp1252 on default Windows), so a
        # non-ASCII byte in tool output would crash the runner while reporting it.
        check = subprocess.run([node, "--check", str(path)], capture_output=True,
                               text=True, encoding="utf-8", errors="replace")
        if check.returncode == 0:
            print(f"  [PASS] node --check {name}")
        else:
            print(f"  [FAIL] node --check {name}")
            sys.stdout.write(check.stderr)
            failed += 1
        total += 1

    script = TESTS_DIR / "test_frontend.js"
    proc = subprocess.run([node, str(script)], capture_output=True,
                           text=True, encoding="utf-8", errors="replace")
    sys.stdout.write(proc.stdout)
    if proc.returncode:
        sys.stdout.write(proc.stderr)
    passed = sum(1 for line in proc.stdout.splitlines() if "[PASS]" in line)
    frontend_failed = sum(1 for line in proc.stdout.splitlines() if "[FAIL]" in line)
    return total + passed + frontend_failed, failed + frontend_failed


def main():
    total, failed = 0, 0

    ic_total, ic_failed = run_instacloak()
    total += ic_total
    failed += ic_failed

    ui_total, ui_failed = run_cases_ui()
    total += ui_total
    failed += ui_failed

    ut_total, ut_failed = run_unittest_modules()
    total += ut_total
    failed += ut_failed

    print(f"\n{'=' * 40}\n{total} checks, {failed} failed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
