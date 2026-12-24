from __future__ import annotations

import errno
import fcntl
import hashlib
import json
import os
import pty
import select
import shutil
import signal
import struct
import subprocess
import sys
import tarfile
import tempfile
import termios
import time
import unittest
import zipfile
from contextlib import contextmanager, suppress
from pathlib import Path

try:
    import tomllib
except ModuleNotFoundError:  # pragma: no cover - Python 3.10
    import tomli as tomllib

from codexdeck.config import VERSION
from codexdeck.presentation.doctor import DOCTOR_SCHEMA_VERSION
from codexdeck.presentation.export import EXPORT_SCHEMA_VERSION
from codexdeck.presentation.json_output import SCHEMA_VERSION

PROJECT_ROOT = Path(__file__).resolve().parents[1]


class InstallScriptTests(unittest.TestCase):
    def test_package_uses_one_non_colliding_namespace(self) -> None:
        pyproject = tomllib.loads((PROJECT_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
        setuptools = pyproject["tool"]["setuptools"]

        self.assertNotIn("py-modules", setuptools)
        self.assertEqual(
            pyproject["tool"]["setuptools"]["packages"]["find"]["include"],
            ["codexdeck*"],
        )
        self.assertEqual(pyproject["project"]["scripts"]["codexdeck"], "codexdeck.cli:run")
        self.assertTrue((PROJECT_ROOT / "src" / "codexdeck" / "__init__.py").is_file())
        for top_level in ("config.py", "models.py", "utils.py", "codex", "network", "presentation"):
            self.assertFalse((PROJECT_ROOT / "src" / top_level).exists(), top_level)

    def test_scripts_are_executable_and_valid_posix_shell(self) -> None:
        for name in ("install.sh", "uninstall.sh"):
            path = PROJECT_ROOT / name
            self.assertTrue(os.access(path, os.X_OK), name)
            result = subprocess.run(
                ["sh", "-n", str(path)],
                check=False,
                capture_output=True,
                text=True,
            )
            self.assertEqual(result.returncode, 0, result.stderr)

    def test_readme_and_package_metadata_publish_mit_install_contract(self) -> None:
        readme = (PROJECT_ROOT / "README.md").read_text(encoding="utf-8")
        pyproject = (PROJECT_ROOT / "pyproject.toml").read_text(encoding="utf-8")

        self.assertIn("## 许可证", readme)
        self.assertIn(f"codexdeck-{VERSION}-py3-none-any.whl.sha256", readme)
        self.assertNotIn("sha256sum dist/codexdeck-VERSION", readme)
        self.assertNotIn("## 开发与验证", readme)
        self.assertIn('license = "MIT"', pyproject)
        self.assertIn('license-files = ["LICENSE"]', pyproject)

    def test_user_guides_document_current_schema_versions(self) -> None:
        for name in ("guide.md", "guide.en.md"):
            with self.subTest(name=name):
                guide = (PROJECT_ROOT / "docs" / name).read_text(encoding="utf-8")
                self.assertIn(f"`schema_version: {SCHEMA_VERSION}`", guide)
                self.assertIn(f"`doctor_schema_version: {DOCTOR_SCHEMA_VERSION}`", guide)
                self.assertIn(f"`export_schema_version: {EXPORT_SCHEMA_VERSION}`", guide)

    def test_built_artifacts_include_license_and_source_installers(self) -> None:
        wheel = PROJECT_ROOT / "dist" / f"codexdeck-{VERSION}-py3-none-any.whl"
        source = PROJECT_ROOT / "dist" / f"codexdeck-{VERSION}.tar.gz"
        if not wheel.is_file() or not source.is_file():
            self.skipTest("build artifacts are not present")

        with zipfile.ZipFile(wheel) as archive:
            names = archive.namelist()
            self.assertTrue(any(name.endswith("/licenses/LICENSE") for name in names))
            metadata_name = next(name for name in names if name.endswith(".dist-info/METADATA"))
            metadata = archive.read(metadata_name).decode("utf-8")
            self.assertIn("License-Expression: MIT", metadata)

        with tarfile.open(source, "r:gz") as archive:
            basenames = {Path(name).name for name in archive.getnames()}
            self.assertIn("install.sh", basenames)
            self.assertIn("uninstall.sh", basenames)
            self.assertIn("LICENSE", basenames)



def write_wheel(
    directory: Path,
    distribution: str,
    version: str,
    commands: tuple[str, ...] = (),
    dependencies: tuple[str, ...] = (),
) -> Path:
    wheel = directory / f"{distribution}-{version}-py3-none-any.whl"
    metadata = f"{distribution}-{version}.dist-info"
    module = f"fixture_{distribution}"
    files = {
        f"{metadata}/METADATA": (
            f"Metadata-Version: 2.1\nName: {distribution}\nVersion: {version}\n"
            + "".join(f"Requires-Dist: {dependency}\n" for dependency in dependencies)
        ),
        f"{metadata}/WHEEL": "Wheel-Version: 1.0\nRoot-Is-Purelib: true\nTag: py3-none-any\n",
        f"{metadata}/entry_points.txt": (
            "[console_scripts]\n" + "".join(f"{name} = {module}:main\n" for name in commands)
        ),
        f"{module}.py": f"""import os
import pty
import select
import sys
from pathlib import Path

def main():
    command = Path(sys.argv[0])
    if os.environ.get("CODEXDECK_TEST_FAIL_PUBLIC") and command.parent.name == "command-bin":
        return 3
    if sys.argv[1:] == ["--version"]:
        print(f"{{command.name}} {version}")
    else:
        print(command.name, *sys.argv[1:])
    return 0
""",
    }
    record = f"{metadata}/RECORD"
    files[record] = "".join(f"{name},,\n" for name in (*files.keys(), record))
    with zipfile.ZipFile(wheel, "w") as archive:
        for name, contents in files.items():
            archive.writestr(name, contents)
    wheel.with_suffix(".whl.sha256").write_text(
        f"{hashlib.sha256(wheel.read_bytes()).hexdigest()}  {wheel.name}\n",
        encoding="ascii",
    )
    return wheel


class Wizard:
    def __init__(self, master, process, original):
        self.master = master
        self.process = process
        self.original = original
        self.output = bytearray()
        self.cursor = 0

    def send(self, keys: bytes) -> None:
        os.write(self.master, keys)

    def read(self, deadline: float) -> bool:
        remaining = deadline - time.monotonic()
        if remaining <= 0 or not select.select([self.master], [], [], remaining)[0]:
            raise AssertionError(self.output.decode(errors="replace"))
        try:
            chunk = os.read(self.master, 8192)
        except OSError as error:
            if error.errno != errno.EIO:
                raise
            return False
        self.output.extend(chunk)
        return bool(chunk)

    def wait_for(self, message: str) -> bytes:
        expected = message.encode()
        deadline = time.monotonic() + 20
        while expected not in self.output[self.cursor:]:
            if not self.read(deadline):
                raise AssertionError(f"Expected {message!r} in {self.output.decode(errors='replace')}")
        end = self.output.index(expected, self.cursor) + len(expected)
        updates = bytes(self.output[self.cursor:end])
        self.cursor = end
        return updates

    def finish(self) -> int:
        deadline = time.monotonic() + 20
        while self.read(deadline):
            pass
        status = self.process.wait(timeout=10)
        if termios.tcgetattr(self.master) != self.original:
            raise AssertionError("Wizard did not restore terminal attributes")
        return status


class IsolatedInstallTests(unittest.TestCase):
    management_commands = (
        "codex-a", "codex-auto", "codex-s", "codex-sessions", "codex-clean", "codex-r",
    )

    def setUp(self) -> None:
        temp_home = PROJECT_ROOT / ".local" / "test-tmp"
        temp_home.mkdir(parents=True, exist_ok=True)
        temporary = tempfile.TemporaryDirectory(prefix="installer-test-", dir=temp_home)
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.home = self.root / "home"
        self.home.mkdir()
        self.wheels = self.root / "wheels"
        self.wheels.mkdir()
        self.install_root = self.root / "install-data"
        self.bin_dir = self.root / "command-bin"
        self.native_bin = self.root / "native-bin"
        self.native_bin.mkdir()
        native = self.native_bin / "codex"
        native.write_text('#!/bin/sh\nprintf "native %s\\n" "$*"\n', encoding="ascii")
        native.chmod(0o755)
        (self.native_bin / "python3").symlink_to(Path(sys.executable).resolve())
        self.codex_home = self.root / "codex-home"
        self.codex_home.mkdir()
        (self.codex_home / "config.toml").write_text("marker", encoding="ascii")
        self.environment = {
            "HOME": str(self.home),
            "PATH": f"{self.bin_dir}:{self.native_bin}:/usr/bin:/bin",
            "SHELL": "/bin/bash",
            "TERM": "dumb",
            "TMPDIR": str(self.root),
            "XDG_DATA_HOME": str(self.home / "data"),
            "XDG_CONFIG_HOME": str(self.home / "config"),
            "XDG_STATE_HOME": str(self.home / "state"),
            "XDG_CACHE_HOME": str(self.home / "cache"),
            "XDG_RUNTIME_DIR": str(self.home / "runtime"),
            "LANG": "C.UTF-8",
            "CODEX_HOME": str(self.codex_home),
            "PIP_CONFIG_FILE": "/dev/null",
        }
        self.monitor = write_wheel(self.wheels, "codexdeck", VERSION, ("codexdeck",))
        self.install_script = self.root / "downloaded-installer.sh"
        shutil.copy2(PROJECT_ROOT / "install.sh", self.install_script)

    def run_command(self, command, extra_env=None):
        return subprocess.run(
            command,
            stdin=subprocess.DEVNULL,
            check=False,
            capture_output=True,
            text=True,
            env={**self.environment, **(extra_env or {})},
            cwd=self.root,
            timeout=90,
        )

    def installer_args(self, *options: str) -> list[str]:
        return [
            str(self.install_script), "--wheel", str(self.monitor),
            "--no-index", "--wheelhouse", str(self.wheels),
            "--install-root", "install-data", "--bin-dir", "command-bin", *options,
        ]

    def install(self, *options: str, extra_env=None):
        return self.run_command(self.installer_args(*options), extra_env)

    def uninstaller_args(self, *options: str) -> list[str]:
        return [str(PROJECT_ROOT / "uninstall.sh"), "--install-root", "install-data", *options]

    def uninstall(self, *options: str):
        return self.run_command(self.uninstaller_args(*options))

    def full_wheels(self) -> Path:
        write_wheel(self.wheels, "websockets", "17.4")
        return write_wheel(
            self.wheels, "codexdeck_management", VERSION, self.management_commands,
            (f"codexdeck=={VERSION}", "websockets>=17.4"),
        )

    def serve_latest_release(self, version: str) -> Path:
        curl = self.native_bin / "curl"
        log = self.root / "curl.log"
        base = "https://github.com/fixture/CodexDeck/releases"
        self.environment["CODEXDECK_REPOSITORY"] = "fixture/CodexDeck"
        curl.write_text(
            "#!/usr/bin/env python3\n"
            "import shutil, sys\n"
            "from pathlib import Path\n"
            f"base = {base!r}\n"
            f"tag = {('v' + version)!r}\n"
            "args = sys.argv[1:]\n"
            "url = args[-1]\n"
            "assert '--location' in args, args\n"
            f"with open({str(log)!r}, 'a', encoding='utf-8') as log:\n"
            "    log.write(('HEAD ' if '--head' in args else 'GET ') + url + '\\n')\n"
            "if url == base + '/latest':\n"
            "    assert '%{url_effective}' in args, args\n"
            "    print(base + '/tag/' + tag, end='')\n"
            "else:\n"
            "    release, name = url.rsplit('/', 1)\n"
            "    assert release == base + '/download/' + tag, url\n"
            f"    asset = Path({str(self.wheels)!r}) / name\n"
            "    if '--head' in args:\n"
            "        assert '--no-fail' in args and '%{http_code}' in args, args\n"
            "        print('200' if asset.is_file() else '404', end='')\n"
            "    else:\n"
            "        shutil.copyfile(asset, args[args.index('--output') + 1])\n",
            encoding="utf-8",
        )
        curl.chmod(0o755)
        return log

    def install_latest(self, *options: str):
        return self.run_command([
            str(self.install_script), "--yes", "--no-index", "--wheelhouse", str(self.wheels),
            "--install-root", "install-data", "--bin-dir", "command-bin", *options,
        ])

    def assert_success(self, result) -> None:
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def profile(self):
        return json.loads((self.install_root / "current/install-profile.json").read_bytes())

    @unittest.skipIf(sys.version_info < (3, 11), "full profile requires Python 3.11+")
    def test_latest_release_without_management_pauses_full_install(self) -> None:
        version = "0.8.42"
        write_wheel(self.wheels, "codexdeck", version, ("codexdeck",))
        log = self.serve_latest_release(version)
        self.assert_success(self.install_latest("--profile", "monitor"))
        current = self.install_root / "current"
        first = current.readlink()
        self.assertEqual(self.profile()["version"], version)
        log.write_text("", encoding="utf-8")

        failed = self.install_latest("--profile", "full", "--lang", "en")
        self.assertNotEqual(failed.returncode, 0)
        self.assertIn(f"Latest release v{version} has no matching management wheel", failed.stderr)
        self.assertIn("Full installation is paused", failed.stderr)
        self.assertEqual(current.readlink(), first)
        self.assertEqual(list((self.install_root / "versions").iterdir()), [first])
        self.assertEqual(list(self.bin_dir.iterdir()), [self.bin_dir / "codexdeck"])
        base = "https://github.com/fixture/CodexDeck/releases"
        self.assertEqual(log.read_text(encoding="utf-8").splitlines(), [
            f"GET {base}/latest",
            f"HEAD {base}/download/v{version}/codexdeck_management-{version}-py3-none-any.whl",
        ])

    @unittest.skipIf(sys.version_info < (3, 11), "full profile requires Python 3.11+")
    def test_latest_release_with_matching_management_installs_full(self) -> None:
        self.full_wheels()
        self.serve_latest_release(VERSION)
        self.assert_success(self.install_latest("--profile", "full"))
        self.assertEqual(self.profile()["version"], VERSION)
        self.assertEqual(self.profile()["profile"], "full")
        self.assertTrue((self.bin_dir / "codex-auto").is_symlink())

    def test_help_documents_install_and_uninstall_boundaries(self) -> None:
        install_result = self.install("--help")
        uninstall_result = self.uninstall("--help")
        self.assert_success(install_result)
        self.assert_success(uninstall_result)
        install = install_result.stdout
        uninstall = uninstall_result.stdout

        self.assertIn("--checksum", install)
        self.assertIn("--install-root", install)
        for option in ("--yes", "--lang", "--no-color", "--verbose"):
            self.assertIn(option, install)
            self.assertIn(option, uninstall)
        self.assertIn("--purge-config", uninstall)

        script = (PROJECT_ROOT / "install.sh").read_text(encoding="utf-8")
        self.assertNotIn("sound_setup", script)
        self.assertNotIn("configure-sound", script)
        for option in ("--profile", "--wrap-codex", "--management-wheel", "--no-index"):
            self.assertIn(option, install)
        for option in ("--disable-wrapper", "--remove-management"):
            self.assertIn(option, uninstall)

    def test_standalone_monitor_uses_relative_paths_and_retains_user_data(self) -> None:
        preferences = self.home / "config/codexdeck"
        preferences.mkdir(parents=True)
        (preferences / "preferences.json").write_text("marker", encoding="ascii")
        outside_target = self.home / "outside-pip-target"
        install = self.install(extra_env={"PIP_TARGET": str(outside_target)})
        self.assert_success(install)
        self.assertFalse(outside_target.exists())
        self.assertIn("[1/5]", install.stdout)
        self.assertIn("[5/5]", install.stdout)
        self.assertIn("INSTALLATION COMPLETE", install.stdout)
        self.assertNotIn("Language /", install.stdout)
        self.assertNotIn("Installing collected packages", install.stdout)
        log, = self.install_root.glob("install-*.log")
        self.assertIn(str(log), install.stdout)
        self.assertEqual(log.stat().st_mode & 0o777, 0o600)
        self.assertIn("Installing collected packages", log.read_text(encoding="utf-8"))
        self.assertEqual(self.profile()["profile"], "monitor")
        self.assertEqual([item.name for item in self.bin_dir.iterdir()], ["codexdeck"])
        self.assertFalse((self.home / ".bashrc").exists())
        command = self.run_command(["codexdeck", "--version"])
        self.assert_success(command)
        self.assertEqual(command.stdout.strip(), f"codexdeck {VERSION}")

        (self.install_root / "unrelated").write_text("keep", encoding="ascii")
        self.assert_success(self.uninstall())
        self.assertFalse((self.bin_dir / "codexdeck").exists())
        self.assertFalse((self.install_root / "current").exists())
        self.assertTrue((self.install_root / "unrelated").is_file())
        self.assertTrue((preferences / "preferences.json").is_file())
        self.assertTrue((self.codex_home / "config.toml").is_file())

    @contextmanager
    def wizard(self, command, *, term="xterm-256color", width=100, extra_env=None):
        master, slave = pty.openpty()
        self.addCleanup(os.close, master)
        try:
            fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", 32, width, 0, 0))
            original = termios.tcgetattr(slave)
            process = subprocess.Popen(
                command,
                stdin=slave,
                stdout=slave,
                stderr=slave,
                start_new_session=True,
                cwd=self.root,
                env={**self.environment, "TERM": term, **(extra_env or {})},
            )
        finally:
            os.close(slave)

        try:
            yield Wizard(master, process, original)
        finally:
            if process.poll() is None:
                with suppress(ProcessLookupError):
                    os.killpg(process.pid, signal.SIGKILL)
                process.wait(timeout=10)

    @unittest.skipIf(sys.version_info < (3, 11), "full profile requires Python 3.11+")
    def test_terminal_wizard_reviews_full_install_and_launches_on_request(self) -> None:
        self.full_wheels()
        with self.wizard(self.installer_args()) as wizard:
            wizard.wait_for("Language / 语言")
            wizard.wait_for("2. 中文")
            wizard.send(b"\r")
            comparisons = wizard.wait_for("2. Full Edition (Recommended)")
            self.assertIn(b"System check", comparisons)
            self.assertIn(str(self.native_bin / "codex").encode(), comparisons)
            self.assertIn(b"Edition comparison", comparisons)
            self.assertIn(b"Shared by both editions", comparisons)
            self.assertIn(b"doctor & JSON/NDJSON/export", comparisons)
            self.assertIn(b"Never modifies native codex", comparisons)
            self.assertIn(b"F2 Homes & Rotation", comparisons)
            self.assertIn(b"F3 Session Library", comparisons)
            self.assertIn(b"F4 Maintenance", comparisons)
            self.assertIn(b"all-Home config sync", comparisons)
            self.assertIn(b"codex-auto, codex-a, codex-s, codex-sessions, codex-clean, codex-r", comparisons)
            self.assertIn(b"Python 3.10+", comparisons)
            self.assertIn(b"Python 3.11+", comparisons)
            wizard.send(b"x" + b"\x1b[A\x1b[B" * 10 + b"\r")
            updates = wizard.wait_for("Bash integration")
            self.assertEqual(updates.count(b"\x1b[1A"), 20)
            self.assertEqual(updates.count(b"\x1b[1B"), 20)
            self.assertNotIn(b"Installation profile", updates)
            self.assertNotIn(b"1. Monitor", updates)
            self.assertNotIn(b"2. Full Edition (Recommended)", updates)
            wizard.wait_for("2. Enable Bash takeover")
            wizard.send(b"\r")
            preview = wizard.wait_for("2. Cancel")
            self.assertIn(b"Bash off", preview)
            self.assertIn(b"Session sync is on by default", preview)
            self.assertIn(b"other accounts", preview)
            self.assertIn(b"codex-a session-sync off", preview)
            self.assertIn(str(self.install_root).encode(), preview)
            self.assertIn(str(self.bin_dir).encode(), preview)
            self.assertIn(f"+ {self.bin_dir / 'codex-auto'}".encode(), preview)
            self.assertFalse(self.install_root.exists())
            self.assertFalse(self.bin_dir.exists())

            wizard.send(b"\x1b")
            wizard.wait_for("Bash integration")
            wizard.wait_for("2. Enable Bash takeover")
            wizard.send(b"\r")
            wizard.wait_for("2. Cancel")
            wizard.send(b"1")
            wizard.wait_for("INSTALLATION COMPLETE")
            wizard.wait_for("Launch CodexDeck")
            self.assertIn(b"codexdeck auto use", wizard.output)
            self.assertIn(b"F4 Maintenance", wizard.output)
            wizard.send(b"1")
            self.assertEqual(wizard.finish(), 0)
            self.assertIn(b"\r\ncodexdeck\r\n", wizard.output)
            self.assertIn(b"\x1b[1;94m", wizard.output)
        self.assertEqual(self.profile()["profile"], "full")
        self.assertFalse(self.profile()["wrap_codex"])
        self.assertFalse((self.home / ".bashrc").exists())

    def test_narrow_no_color_and_dumb_terminals_cancel_chinese_install(self) -> None:
        has_311 = sys.version_info >= (3, 11) or any(
            shutil.which(f"python3.{minor}", path=self.environment["PATH"]) for minor in range(11, 16)
        )
        initial_choice = "选择 > 2" if has_311 else "选择 > 1"
        toggled_choice = "选择 > 1" if has_311 else "选择 > 2"
        for term, width, extra in (("xterm-256color", 12, {"NO_COLOR": ""}), ("dumb", 80, {})):
            with self.subTest(term=term), self.wizard(
                self.installer_args(), term=term, width=width, extra_env=extra,
            ) as wizard:
                wizard.wait_for("2. 中文")
                wizard.send(b"2")
                comparisons = wizard.wait_for("2. 完整版（推荐）")
                self.assertIn("版本功能对比".encode(), comparisons)
                self.assertIn("两个版本均包含".encode(), comparisons)
                self.assertIn("不修改原生 codex".encode(), comparisons)
                self.assertIn("F2 Home 与轮换".encode(), comparisons)
                self.assertIn("F3 会话库".encode(), comparisons)
                self.assertIn("F4 系统维护".encode(), comparisons)
                self.assertIn("全 Home 配置同步".encode(), comparisons)
                self.assertIn(b"codex-auto", comparisons)
                wizard.wait_for(initial_choice)
                wizard.send(b"\x1b[A" if has_311 else b"\x1b[B")
                updates = wizard.wait_for(toggled_choice)
                self.assertNotIn(b"\n", updates)
                self.assertNotIn(b"\x1b[", updates)
                wizard.send(b"\r" if has_311 else b"\x1b[A\r")
                preview = wizard.wait_for("2. 取消")
                self.assertNotIn(b"codex-a session-sync off", preview)
                wizard.send(b"\r")
                wizard.wait_for("已取消安装")
                self.assertEqual(wizard.finish(), 1)
                self.assertNotIn(b"\x1b[", wizard.output)
                self.assertFalse(self.install_root.exists())
                self.assertFalse(self.bin_dir.exists())

    @unittest.skipIf(sys.version_info < (3, 11), "full profile requires Python 3.11+")
    def test_interactive_upgrade_preserves_monitor_default_while_showing_recommended_full(self) -> None:
        # Fresh non-interactive install must still default to monitor.
        self.assert_success(self.install("--yes"))
        self.assertEqual(self.profile()["profile"], "monitor")

        # Interactive upgrade of an existing monitor install keeps monitor as default cursor
        # while still presenting the comparison and Recommended badge on Full Edition.
        with self.wizard(self.installer_args("--lang", "en"), width=50) as wizard:
            comparisons = wizard.wait_for("2. Full Edition (Recommended)")
            self.assertIn(b"Shared by both editions", comparisons)
            self.assertIn(b"all-Home config sync", comparisons)
            wizard.send(b"\r")
            preview = wizard.wait_for("2. Cancel")
            self.assertIn(b"Monitor", preview)
            self.assertNotIn(b"Bash integration", preview)
            wizard.send(b"\r")
            wizard.wait_for("install cancelled")
            self.assertEqual(wizard.finish(), 1)
        self.assertEqual(self.profile()["profile"], "monitor")

    def test_yes_uses_localized_progress_and_verbose_output_in_a_terminal(self) -> None:
        with self.wizard(
            self.installer_args("--yes", "--lang", "zh", "--no-color", "--verbose"),
            extra_env={"WSL_DISTRO_NAME": "Fixture", "SSH_TTY": "/dev/fixture"},
        ) as wizard:
            self.assertEqual(wizard.finish(), 0)
            output = wizard.output.decode()
        self.assertIn("WSL", output)
        self.assertIn("SSH", output)
        self.assertIn("100×32", output)
        for phase in range(1, 6):
            self.assertIn(f"[{phase}/5]", output)
        self.assertRegex(output, r"完成\s+\d+\.\d+s")
        self.assertIn("安装完成", output)
        self.assertIn("Installing collected packages", output)
        self.assertNotIn("Language /", output)
        self.assertNotIn("确认安装", output)
        self.assertNotIn("立即启动", output)
        self.assertNotIn("\x1b[", output)
        self.assertEqual(self.profile()["profile"], "monitor")

    def test_provisioning_failure_retains_private_diagnostics_and_cleans_candidate(self) -> None:
        requirement = "missing-codexdeck-fixture==2.4"
        write_wheel(self.wheels, "codexdeck", VERSION, ("codexdeck",), (requirement,))
        result = self.install()
        self.assertNotEqual(result.returncode, 0)
        log, = self.install_root.glob("install-*.log")
        self.assertEqual(log.stat().st_mode & 0o777, 0o600)
        self.assertIn(str(log), result.stderr)
        self.assertIn("missing dependency wheels", result.stderr)
        self.assertIn(requirement, log.read_text(encoding="utf-8"))
        self.assertNotIn("No matching distribution", result.stdout + result.stderr)
        self.assertEqual(list((self.install_root / "versions").iterdir()), [])
        self.assertFalse((self.install_root / "current").exists())
        self.assertFalse(self.bin_dir.exists())

    def test_uninstall_wizard_previews_purge_and_preserves_data_until_confirmation(self) -> None:
        self.assert_success(self.install())
        current = self.install_root / "current"
        target = current.readlink()
        command = self.bin_dir / "codexdeck"
        preferences = self.home / "config/codexdeck/preferences.json"
        preferences.parent.mkdir(parents=True)
        preferences.write_text("deck", encoding="ascii")
        unrelated = preferences.with_name("unrelated")
        unrelated.write_text("keep", encoding="ascii")

        with self.wizard(self.uninstaller_args("--purge-config")) as wizard:
            wizard.wait_for("2. 中文")
            wizard.send(b"2")
            preview = wizard.wait_for("2. 取消")
            self.assertIn("确认卸载".encode(), preview)
            self.assertIn(str(command).encode(), preview)
            self.assertIn(str(preferences).encode(), preview)
            wizard.send(b"\r")
            wizard.wait_for("已取消卸载")
            self.assertEqual(wizard.finish(), 1)
        self.assertEqual(current.readlink(), target)
        self.assertTrue(command.is_symlink())
        self.assertEqual(preferences.read_text(encoding="ascii"), "deck")

        with self.wizard(
            self.uninstaller_args("--purge-config", "--lang", "en", "--no-color")
        ) as wizard:
            preview = wizard.wait_for("2. Cancel")
            self.assertIn(b"Review changes", preview)
            self.assertNotIn(b"Language /", preview)
            self.assertIn(str(command).encode(), preview)
            self.assertIn(str(preferences).encode(), preview)
            self.assertIn(str(target).encode(), preview)
            self.assertTrue(target.is_dir())
            self.assertTrue(preferences.is_file())
            wizard.send(b"1")
            stages = wizard.wait_for("CodexDeck was removed.")
            self.assertIn(b"[1/2]", stages)
            self.assertIn(b"[2/2]", stages)
            self.assertEqual(wizard.finish(), 0)
            self.assertNotRegex(wizard.output, rb"\x1b\[[0-9;]*m")
        self.assertFalse(current.is_symlink())
        self.assertFalse(target.exists())
        self.assertFalse(command.is_symlink())
        self.assertFalse(preferences.exists())
        self.assertEqual(unrelated.read_text(encoding="ascii"), "keep")
        self.assertEqual((self.codex_home / "config.toml").read_text(encoding="ascii"), "marker")

    def test_default_data_and_uninstall_ignore_relative_xdg_paths(self) -> None:
        env = {"XDG_DATA_HOME": "relative", "XDG_CONFIG_HOME": "relative"}
        command = [str(self.install_script), "--wheel", str(self.monitor), "--no-index"]
        self.assert_success(self.run_command(command, env))
        data = self.home / ".local/share/codexdeck"
        self.assertTrue((data / "current").is_symlink())
        self.assertEqual(data.stat().st_mode & 0o777, 0o700)
        self.assertFalse((self.root / "relative").exists())
        prefs = self.home / ".config/codexdeck/preferences.json"
        prefs.parent.mkdir(parents=True)
        prefs.touch()
        sibling = prefs.with_name("unrelated")
        sibling.touch()
        self.assert_success(self.run_command(
            [str(PROJECT_ROOT / "uninstall.sh"), "--purge-config"], env,
        ))
        self.assertFalse(prefs.exists())
        self.assertTrue(sibling.exists())
        self.assertFalse((data / "current").is_symlink())

    def test_custom_data_root_and_protected_xdg_trees(self) -> None:
        self.environment.update({
            "XDG_STATE_HOME": str(self.home / "state"),
            "XDG_CACHE_HOME": str(self.home / "cache"),
            "CODEX_AUTO_DIR": str(self.home / "override"),
        })
        for name in ("config/codex-auto", "state/codex-auto", "state/codex-sessions",
                     "cache/codex-auto", "cache/codex-sessions", "override"):
            directory = self.home / name
            with self.subTest(name=name):
                self.assertNotEqual(self.install("--install-root", str(directory)).returncode, 0)
                self.assertNotEqual(self.uninstall("--install-root", str(directory)).returncode, 0)
                self.assertFalse(directory.exists())
        self.assertNotEqual(self.install("--bin-dir", str(self.home / "config/codex-auto")).returncode, 0)
        self.assert_success(self.run_command([
            str(self.install_script), "--wheel", str(self.monitor), "--no-index",
        ]))
        current = self.home / "data/codexdeck/current"
        self.assertTrue(current.is_symlink())
        self.assert_success(self.run_command([str(PROJECT_ROOT / "uninstall.sh")]))
        self.assertFalse(current.is_symlink())

    def test_protected_codex_directories_cannot_be_install_targets(self) -> None:
        protected = (
            self.codex_home, self.home / ".codex", self.home / ".multicodex/codexdeck",
        )
        for directory in protected:
            with self.subTest(directory=directory):
                install = self.install("--install-root", str(directory))
                self.assertNotEqual(install.returncode, 0)
                self.assertIn("dedicated CodexDeck installation directory", install.stderr)
                uninstall = self.uninstall("--install-root", str(directory))
                self.assertNotEqual(uninstall.returncode, 0)
                self.assertIn("dedicated CodexDeck installation directory", uninstall.stderr)
                self.assertFalse((directory / ".install.lock").exists())

    @unittest.skipIf(sys.version_info < (3, 11), "full profile requires Python 3.11+")
    def test_full_upgrade_reuses_profile_and_can_disable_wrapper_or_remove_management(self) -> None:
        management = self.full_wheels()
        startup = self.home / ".bashrc"
        original = "# user settings without final newline"
        startup.write_text(original, encoding="ascii")
        self.assert_success(self.install(
            "--profile", "full", "--wrap-codex", "yes", "--management-wheel", str(management),
        ))
        first = (self.install_root / "current").readlink()
        self.assertTrue(self.profile()["wrap_codex"])
        self.assertFalse((self.bin_dir / "codex").exists())
        self.assertEqual(
            sorted(item.name for item in self.bin_dir.iterdir()),
            sorted(("codexdeck", *self.management_commands)),
        )
        bash = ["bash", "--noprofile", "--rcfile", str(startup), "-ic", "codex resume --shared"]
        self.assertEqual(self.run_command(bash).stdout.splitlines()[-1], "codex-auto resume --all")
        noninteractive = self.run_command(["bash", "-c", 'source "$HOME/.bashrc"; codex resume'])
        self.assertEqual(noninteractive.stdout.strip(), "native resume")

        self.assert_success(self.install())
        second = (self.install_root / "current").readlink()
        self.assertNotEqual(second, first)
        self.assertFalse(first.exists())
        self.assertEqual(self.profile()["profile"], "full")
        self.assertTrue(self.profile()["wrap_codex"])
        self.assertEqual(startup.read_text(encoding="ascii").count(">>> CodexDeck"), 1)

        self.assert_success(self.uninstall("--disable-wrapper"))
        self.assertEqual(startup.read_text(encoding="ascii"), original)
        self.assertFalse(self.profile()["wrap_codex"])
        self.assertEqual(self.run_command(bash).stdout.splitlines()[-1], "native resume --shared")
        self.assertTrue((self.bin_dir / "codex-auto").exists())

        self.assert_success(self.uninstall("--remove-management"))
        self.assertEqual(self.profile()["profile"], "monitor")
        self.assertEqual([item.name for item in self.bin_dir.iterdir()], ["codexdeck"])
        self.assertTrue((self.codex_home / "config.toml").is_file())

    @unittest.skipIf(sys.version_info < (3, 11), "full profile requires Python 3.11+")
    def test_full_without_wrapper_preserves_native_and_edited_links_on_uninstall(self) -> None:
        self.full_wheels()
        self.assert_success(self.install("--profile", "full", "--wrap-codex", "no"))
        self.assertFalse((self.home / ".bashrc").exists())
        self.assertEqual(self.run_command(["codex", "list"]).stdout.strip(), "native list")
        self.assertEqual(self.run_command(["codex-auto", "list"]).stdout.strip(), "codex-auto list")
        link = self.bin_dir / "codex-a"
        link.unlink()
        link.symlink_to(self.native_bin / "codex")
        removed = self.uninstall()
        self.assert_success(removed)
        self.assertIn("kept the changed command entry", removed.stderr)
        self.assertEqual(link.readlink(), self.native_bin / "codex")

    @unittest.skipIf(sys.version_info < (3, 11), "full profile requires Python 3.11+")
    def test_activation_failure_restores_previous_target_links_and_shell_file(self) -> None:
        self.assert_success(self.install())
        current = self.install_root / "current"
        first = current.readlink()
        original_link = (self.bin_dir / "codexdeck").readlink()
        self.full_wheels()
        startup = self.home / ".bashrc"
        startup.write_text("# user code\n", encoding="ascii")
        failed = self.install(
            "--profile", "full", "--wrap-codex", "yes",
            extra_env={"CODEXDECK_TEST_FAIL_PUBLIC": "1"},
        )
        self.assertNotEqual(failed.returncode, 0, failed.stdout)
        self.assertEqual(current.readlink(), first)
        self.assertEqual(list((self.install_root / "versions").iterdir()), [first])
        self.assertEqual([item.name for item in self.bin_dir.iterdir()], ["codexdeck"])
        self.assertEqual((self.bin_dir / "codexdeck").readlink(), original_link)
        self.assertEqual(startup.read_text(encoding="ascii"), "# user code\n")
        self.assert_success(self.run_command(["codexdeck", "--version"]))

    @unittest.skipIf(sys.version_info < (3, 11), "full profile requires Python 3.11+")
    def test_alias_and_foreign_command_conflicts_are_untouched(self) -> None:
        self.full_wheels()
        startup = self.home / ".bashrc"
        original = "alias codex='echo already configured'\n"
        startup.write_text(original, encoding="ascii")
        conflict = self.install("--profile", "full", "--wrap-codex", "yes")
        self.assertNotEqual(conflict.returncode, 0)
        self.assertIn("existing codex alias or function", conflict.stderr)
        self.assertEqual(startup.read_text(encoding="ascii"), original)
        self.bin_dir.mkdir()
        foreign = self.bin_dir / "codex-a"
        foreign.symlink_to(self.native_bin / "codex")
        conflict = self.install("--profile", "full", "--wrap-codex", "no")
        self.assertNotEqual(conflict.returncode, 0)
        self.assertIn("not an installer link", conflict.stderr)
        self.assertEqual(foreign.readlink(), self.native_bin / "codex")
        self.assertFalse((self.install_root / "current").exists())

    @unittest.skipIf(sys.version_info < (3, 11), "full profile requires Python 3.11+")
    def test_uninstall_keeps_a_manually_edited_bashrc_wrapper(self) -> None:
        self.full_wheels()
        self.assert_success(self.install("--profile", "full", "--wrap-codex", "yes"))
        startup = self.home / ".bashrc"
        edited = startup.read_bytes().replace(b"    function codex", b"    # edited\n    function codex")
        startup.write_bytes(edited)
        result = self.uninstall()
        self.assert_success(result)
        self.assertIn("was edited", result.stderr)
        self.assertEqual(startup.read_bytes(), edited)
        self.assertFalse((self.install_root / "current").exists())

    def test_bad_checksum_leaves_existing_command_untouched(self) -> None:
        self.assert_success(self.install())
        first = (self.install_root / "current").readlink()
        bad = self.wheels / "bad.sha256"
        bad.write_text("0" * 64, encoding="ascii")
        result = self.install("--checksum", str(bad))
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("SHA-256 verification failed", result.stderr)
        self.assertEqual((self.install_root / "current").readlink(), first)

    def test_purge_without_current_profile_preserves_unrelated_data(self) -> None:
        config = self.home / "config/codexdeck"
        config.mkdir(parents=True)
        path = config / "preferences.json"
        path.touch()
        (config / "unrelated").touch()
        self.assert_success(self.uninstall("--purge-config"))
        self.assertFalse(path.exists())
        self.assertTrue((config / "unrelated").is_file())

    def test_uninstall_filters_wizard_options_for_older_installed_helpers(self) -> None:
        self.install_root.mkdir()
        (self.install_root / "installer.py").write_text(
            "# CodexDeck installer\n"
            "import argparse\n"
            "parser = argparse.ArgumentParser()\n"
            "parser.add_argument('--install-root', required=True)\n"
            "parser.add_argument('--purge-config', required=True, action='store_true')\n"
            "print(parser.parse_args().install_root)\n",
            encoding="ascii",
        )
        result = self.uninstall("--yes", "--lang", "en", "--no-color", "--verbose", "--purge-config")
        self.assert_success(result)
        self.assertEqual((self.root / result.stdout.strip()).resolve(), self.install_root)

    def test_legacy_monitor_uninstall_removes_only_owned_version(self) -> None:
        version = self.install_root / "versions/1.0.0-20261214000000-42"
        version.mkdir(parents=True)
        (version / "pyvenv.cfg").touch()
        current = self.install_root / "current"
        current.symlink_to(f"{self.install_root}/./versions/{version.name}")
        self.bin_dir.mkdir()
        (self.bin_dir / "codexdeck").symlink_to(f"{self.install_root}/./current/bin/codexdeck")
        (self.install_root / "unknown").touch()
        self.assert_success(self.uninstall("--bin-dir", "command-bin"))
        self.assertFalse(version.exists())
        self.assertFalse(current.is_symlink())
        self.assertFalse((self.bin_dir / "codexdeck").is_symlink())
        self.assertTrue((self.install_root / "unknown").is_file())

    def test_upgrade_preserves_in_use_version_and_retires_unused_version(self) -> None:
        self.assert_success(self.install())
        current = self.install_root / "current"
        first = current.readlink()
        with subprocess.Popen(
            [
                str(first / "bin/python"),
                "-c",
                "import sys, time; sys.stdout.write('ready\\n'); sys.stdout.flush(); time.sleep(60)",
            ],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            env=self.environment,
        ) as holder:
            try:
                assert holder.stdout is not None
                self.assertEqual(holder.stdout.readline().strip(), "ready")
                upgraded = self.install()
                self.assert_success(upgraded)
                second = current.readlink()
                self.assertNotEqual(second, first)
                self.assertTrue(first.is_dir())
                self.assertIn("kept the in-use version", upgraded.stderr)
                self.assertIn(str(holder.pid), upgraded.stderr)
            finally:
                holder.terminate()
                with suppress(subprocess.TimeoutExpired):
                    holder.wait(timeout=10)
                if holder.poll() is None:
                    holder.kill()
                    holder.wait(timeout=10)
        retired = self.install()
        self.assert_success(retired)
        third = current.readlink()
        self.assertNotEqual(third, second)
        self.assertFalse(second.exists())
        self.assertNotIn("kept the in-use version", retired.stderr)


if __name__ == "__main__":
    unittest.main()
