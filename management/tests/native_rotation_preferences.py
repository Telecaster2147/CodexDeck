"""Preference writes by a separate process in native rotation tests."""

import subprocess
import sys


def set_saved_default(cwd, env):
    subprocess.run(
        [sys.executable, "-c", """
from codex_auto.cli import load_settings
from codex_auto.constants import AUTO_DIR
from codex_auto.homes import HOME_SETTING
from codexdeck_management.homes import DefaultPlan, home_ref, set_default

set_default(AUTO_DIR, DefaultPlan(home_ref("c"), ".codex"))
assert load_settings()[HOME_SETTING] == "c"
"""],
        cwd=cwd, env=env, check=True, timeout=10,
    )
