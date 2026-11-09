"""The entry points' PATH engineering.

The server finds its CLI engines even when it is not started from an
interactive login shell — a cron job, a launch agent, a Windows service.
The candidate list below is the contract: every location an engine can be
installed into must appear, per platform, or a module silently degrades to
breach-only with nothing on the dashboard to explain why. The per-platform
branches run under their own CI jobs, so the Windows branch here is
exercised on the Windows runner, not just parsed.

The list is shared: ``run.py``, the ``spyglass-pro`` console script and
``python -m spyglass_pro`` all reach it through ``spyglass_pro.paths``, and
``runner`` applies it on import — so there is one contract, not one per
launcher (the console script used to skip ``run.py`` entirely).
"""

import os
import sys
import sysconfig
import unittest
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
for _p in (str(_ROOT),):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import run
from spyglass_pro import paths


class PathCandidatesTest(unittest.TestCase):
    def setUp(self):
        self.candidates = [c for c in paths.candidate_dirs() if c]
        self.home = os.path.expanduser("~")

    def _assert_any(self, substring, msg=""):
        self.assertTrue(any(substring in c for c in self.candidates),
                        f"missing {substring} from PATH candidates: {msg}")

    def test_venv_scripts_dir_is_first(self):
        """Engines installed inside the running venv resolve before anything
        else — a pipx install of the same tool must not shadow it."""
        self.assertEqual(self.candidates[0],
                         os.path.dirname(os.path.abspath(sys.executable)))

    def test_user_scheme_scripts_dir(self):
        """pip install --user must be visible on every platform. The dir comes
        from sysconfig's <os>_user scheme — POSIX: ~/.local/bin; Windows:
        %APPDATA%\\Python\\<ver>\\Scripts, which a hardcoded userbase/bin
        guess never found."""
        self._assert_any(sysconfig.get_path("scripts", f"{os.name}_user"))

    def test_pipx_dirs_for_this_platform(self):
        if os.name == "nt":
            self._assert_any(os.path.join(self.home, ".local", "bin"),
                             "pipx default on Windows")
            self._assert_any(os.path.join(self.home, ".pyx", "bin"),
                             "pipx alternate layout on Windows")
        else:
            self._assert_any(os.path.join(self.home, ".local", "bin"),
                             "pipx default on POSIX")
            # The Windows-only .pyx dir is meaningless on POSIX, and its
            # absence here is what keeps the list predictable.
            self.assertFalse(any(".pyx" in c for c in self.candidates),
                             "Windows-only pipx dir leaked into a POSIX build")

    def test_pipx_env_var_honoured(self):
        saved = os.environ.get("PIPX_BIN_DIR")
        try:
            os.environ["PIPX_BIN_DIR"] = os.path.join("custom", "pipxbin")
            self.assertTrue(any("custom/pipxbin" in c.replace(os.sep, "/")
                                for c in paths.candidate_dirs()),
                            "PIPX_BIN_DIR must override the default layout")
        finally:
            if saved is None:
                os.environ.pop("PIPX_BIN_DIR", None)
            else:
                os.environ["PIPX_BIN_DIR"] = saved

    def test_blackbird_clone_parent(self):
        """blackbird is a git clone, never a console script — its parent dir
        has to be on PATH or `which('blackbird')` is always false."""
        expected = os.path.join(self.home, ".local", "bin", "blackbird")
        self.assertIn(expected, self.candidates)


class SharedPathTest(unittest.TestCase):
    """The list belongs to the package, not to one launcher.

    ``spyglass-pro`` resolves to ``spyglass_pro.cli:main`` and
    ``python -m spyglass_pro`` runs ``__main__``; neither touches
    ``run.py``. Both reach the app through ``spyglass_pro.runner``, so that
    import is where the fix has to land — a launcher-only copy is exactly
    the bug this test exists to catch.
    """

    def test_runner_applies_the_shared_list_on_import(self):
        from spyglass_pro import runner
        from spyglass_pro.paths import augment_path

        self.assertIs(runner.augment_path, augment_path,
                      "runner must use the shared helper, not its own copy")
        path_parts = os.environ.get("PATH", "").split(os.pathsep)
        for candidate in paths.candidate_dirs():
            if candidate and os.path.isdir(candidate):
                self.assertIn(candidate, path_parts,
                              f"importing runner left {candidate} off PATH")

    def test_launcher_and_package_share_one_function(self):
        from spyglass_pro import paths

        self.assertIs(run.augment_path, paths.augment_path)


if __name__ == "__main__":
    unittest.main()
