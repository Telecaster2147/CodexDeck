"""Exercise the shipped wheels and Bash entry points in a disposable user environment."""
from __future__ import annotations

import argparse
import os
import subprocess
import sys
import tempfile
from pathlib import Path

from build_suite import ROOT, check_dist, version


def verify(dist: Path, wheelhouse: Path | None, *, custom_xdg: bool = False) -> None:
    check_dist(dist)
    with tempfile.TemporaryDirectory(prefix="suite-") as tmp:
        home = Path(tmp).resolve()
        state = home / ".codex"
        state.mkdir()
        fixture = state / "config.toml"
        fixture.write_text("# untouched\n")
        native = home / "bin"
        native.mkdir()
        program = native / "codex"
        program.write_text('#!/bin/sh\nprintf "native:%s|%s|%s\\n" "$1" "$2" "$3"\n')
        program.chmod(0o700)
        commands = home / ".local/bin"
        env = {
            "PATH": os.pathsep.join([str(native), str(commands), str(Path(sys.executable).parent),
                                     "/usr/bin", "/bin"]),
            "HOME": str(home), "SHELL": "/bin/bash", "TMPDIR": tmp, "TERM": "dumb",
            "LANG": "C.UTF-8", "PIP_DISABLE_PIP_VERSION_CHECK": "1",
            "NO_COLOR": "1", "PYTHONDONTWRITEBYTECODE": "1",
        }
        if custom_xdg:
            for kind in ("DATA", "CONFIG", "CACHE", "STATE"):
                env[f"XDG_{kind}_HOME"] = str(home / "custom" / kind.lower())
        data = Path(env.get("XDG_DATA_HOME", home / ".local/share"))
        config = Path(env.get("XDG_CONFIG_HOME", home / ".config"))
        persistent = Path(env.get("XDG_STATE_HOME", home / ".local/state"))
        for key in ("HTTPS_PROXY", "HTTP_PROXY", "NO_PROXY", "SSL_CERT_FILE"):
            if key in os.environ:
                env[key] = os.environ[key]

        def run(*argv: str) -> str:
            result = subprocess.run(argv, check=False, text=True, capture_output=True, env=env,
                                    stdin=subprocess.DEVNULL, cwd=home, timeout=150)
            if result.returncode:
                raise RuntimeError(f"{argv[0]} failed: {result.stdout[-500:]} {result.stderr[-900:]}")
            return result.stdout.strip().splitlines()[-1] if argv[0] == "bash" else result.stdout

        install = [str(ROOT / "install.sh"), "--wheel",
                   str(dist / f"codexdeck-{version()}-py3-none-any.whl")]
        if wheelhouse:
            install.extend(["--wheelhouse", str(wheelhouse), "--no-index"])
        remove = str(ROOT / "uninstall.sh")
        python = str(data / "codexdeck/current/bin/python")
        shell = ("bash", "--noprofile", "--rcfile", str(home / ".bashrc"), "-ic")
        bashrc = home / ".bashrc"
        bashrc.write_text("# personal preferences\n")
        run(*install, "--profile", "monitor")
        assert run("codexdeck", "--version").strip() == "codexdeck " + version()
        assert not (commands / "codex-auto").exists()
        run(python, "-I", "-c",
            "from importlib.util import find_spec;assert not find_spec('codexdeck_management')")
        run(*install, "--profile", "full", "--wrap-codex", "no")
        assert run(*shell, "type -t codex").strip() == "file"
        assert run("codex-r", "resume", "two words").strip() == "native:resume|two words|"
        for cmd in ("codex-auto", "codex-a", "codex-s", "codex-sessions", "codex-clean"):
            assert run(cmd, "--help")
        run(python, "-I", "-c", (
            "from codexdeck.presentation.tui.controller import _interactive_launcher;"
            "from codexdeck_management.dashboard import run_dashboard;"
            "assert _interactive_launcher() is run_dashboard"
        ))
        assert str(state) == run("codex-auto", "home-path").strip()
        assert "剩余额度合计" in run("codex-a", "list")
        run(*install, "--profile", "full", "--wrap-codex", "yes")
        assert run(*shell, "type -t codex").strip() == "function"
        assert str(state) == run(*shell, "codex home-path").strip()
        assert run(*shell, "codex resume --shared 'two words'").strip() == "native:resume|--all|two words"
        assert run(*shell, "codex-r --version").strip() == "native:--version||"
        # Exercise the installed packages from a clean working directory. No
        # live account, network quota request or native session is needed.
        (home / ".multicodex/sample").mkdir(parents=True)
        sample = home / ".multicodex/sample/config.toml"
        sample.write_text('[tui.presets.1]\ninput = "/status"\n')
        preview = run("codex-a", "config-sync", "--groups", "presets")
        assert "tui.presets.1" in preview and "/status" not in preview
        assert fixture.read_text() == "# untouched\n"
        run("codexdeck", "auto", "config-sync", "--groups", "presets", "-e")
        assert "/status" in fixture.read_text()
        sample.write_text("# removed\n")
        run("codex-a", "config-sync", "--groups", "presets", "-e")
        assert "/status" not in fixture.read_text()
        assert fixture.read_text().startswith("# untouched")
        fixture.write_text("# untouched\n")
        run("codex-a", "config-sync", "--auto", "off", "-e")
        run(python, "-I", "-c", """
from codexdeck.preferences import CodexDeckPreferences, save_preferences
from codex_auto.constants import AUTO_DIR
from codex_auto.rotation import RotationState
from codexdeck_management.homes import edit_settings
from codexdeck_management.sessions import session_changes
save_preferences(CodexDeckPreferences())
with edit_settings(AUTO_DIR) as values:
    values["CODEX_AUTO_HOME"] = "sample"
rotation = RotationState()
rotation.set_group("example", ["sample"])
rotation.select("example")
with session_changes():
    pass
""")
        assert run(*shell, "codex home-path").strip() == str(home / ".multicodex/sample")
        prefs = config / "codexdeck/preferences.json"
        kept = [
            config / "codex-auto/settings.json", config / "codex-auto/groups.json",
            persistent / "codex-auto/home-rotation.json",
            config / "codex-auto/config-sync.json", persistent / "codex-auto/config-sync-baseline.json",
            persistent / "codex-sessions/mutation.lock",
        ]
        assert prefs.is_file() and all(path.is_file() for path in kept)
        if custom_xdg:
            for name in (".local/share/codexdeck", ".config/codex-auto", ".local/state/codex-auto",
                         ".config/codexdeck", ".local/state/codex-sessions"):
                assert not (home / name).exists(), name
        run(remove, "--disable-wrapper")
        assert run(*shell, "type -t codex").strip() == "file"
        run(remove, "--remove-management")
        assert not (commands / "codex-s").exists()
        run("codexdeck", "--version")
        run(remove)
        assert all(not (commands / name).is_symlink() for name in (
            "codexdeck", "codex-auto", "codex-a", "codex-s", "codex-sessions", "codex-clean", "codex-r",
        ))
        assert not (data / "codexdeck/current").is_symlink()
        assert prefs.is_file() and all(path.is_file() for path in kept)
        run(*install, "--profile", "full", "--wrap-codex", "yes")
        assert run(*shell, "codex home-path").strip() == str(home / ".multicodex/sample")
        assert "example" in run("codex-a", "show")
        run(remove, "--purge-config")
        assert not prefs.exists() and all(path.is_file() for path in kept)
        assert run(*shell, "type -t codex").strip() == "file"
        assert fixture.read_text() == "# untouched\n"
        assert bashrc.read_text() == "# personal preferences\n"
        print("Monitor → full → wrapped Bash → unwrapped → monitor → uninstall → reinstall → purge passed")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dist", type=Path, default=ROOT / "dist")
    parser.add_argument("--wheelhouse", type=Path)
    parser.add_argument("--custom-xdg", action="store_true")
    args = parser.parse_args()
    verify(args.dist.resolve(), args.wheelhouse.resolve() if args.wheelhouse else None,
           custom_xdg=args.custom_xdg)
