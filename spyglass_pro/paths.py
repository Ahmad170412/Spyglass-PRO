"""Where the CLI engines live, and how the server finds them.

The engines (``holehe``, ``sherlock``, ``maigret``, ``ignorant``,
``user-scanner``, ``blackbird``) are external programs resolved with
``shutil.which`` **at import time**, so the process PATH has to be widened
before any engine module is imported. Doing that in the launcher alone was
not enough: the installed console script (``spyglass-pro``) and
``python -m spyglass_pro`` never execute ``run.py``, so a server started
from a launch agent, cron or a container ``CMD`` — no login shell, no
``~/.local/bin`` on PATH — silently lost its pipx-installed engines and
degraded to breach-only with nothing on the dashboard to explain why.

This module is the single list. ``runner`` calls :func:`augment_path` on
import; the launchers call it before importing the app; either entry point
sees the same directories.

Two sets of tools feed the identity modules:

* venv-installed engines land beside ``sys.executable``;
* pipx-installed engines land in pipx's own bin dir — ``~/.local/bin`` on
  POSIX, ``%USERPROFILE%\\.local\\bin`` or ``%USERPROFILE%\\.pyx\\bin`` on
  Windows;
* ``pip install --user`` CLIs land in the user-scheme scripts dir:
  ``~/.local/bin`` on POSIX, ``%APPDATA%\\Python\\<ver>\\Scripts`` on
  Windows — hardcoding the POSIX shape once made these invisible on
  Windows, so the dir comes from sysconfig, which knows every scheme.
"""

import os
import sys
import sysconfig


def candidate_dirs() -> list[str]:
    """Directories an engine can be installed into, highest priority first.

    Callers rely on the order: the running interpreter's script dir must
    come first so a pipx install of the same tool cannot shadow the one
    installed beside the interpreter that is actually serving.
    """
    candidates = [os.path.dirname(os.path.abspath(sys.executable))]

    # pipx honours PIPX_BIN_DIR; fall back to its documented defaults.
    candidates.append(os.environ.get("PIPX_BIN_DIR", ""))
    home = os.path.expanduser("~")
    if os.name == "nt":
        candidates += [os.path.join(home, ".local", "bin"),
                       os.path.join(home, ".pyx", "bin")]
    else:
        candidates.append(os.path.join(home, ".local", "bin"))

    # Blackbird is a git clone rather than a console script; utils.py looks for
    # it under a handful of fixed locations, so put its parent on PATH too.
    candidates.append(os.path.join(home, ".local", "bin", "blackbird"))

    # The per-OS user scripts dir. If sysconfig cannot describe this
    # platform (unusual embedders), skip rather than guess.
    try:
        candidates.append(sysconfig.get_path("scripts", f"{os.name}_user"))
    except Exception:
        candidates.append("")
    return candidates


def augment_path() -> None:
    """Put every existing candidate dir at the front of ``PATH``, once.

    Only real directories are added: a stale ``PIPX_BIN_DIR`` pointing at a
    path that does not exist would otherwise clutter ``PATH`` for every
    child process the engines spawn, including the browser sessions.
    """
    current = os.environ.get("PATH", "").split(os.pathsep)
    for candidate in candidate_dirs():
        if candidate and os.path.isdir(candidate) and candidate not in current:
            current.insert(0, candidate)
    os.environ["PATH"] = os.pathsep.join(current)
