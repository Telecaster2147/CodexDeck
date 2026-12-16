from pathlib import Path

import pytest

from codex_auto import runtime
from codex_auto.local_server import native_server


def test_socket_lives_in_owned_runtime_and_is_removed_on_exit(tmp_path, monkeypatch):
    root = tmp_path / ("runtime-" + "x" * 100)
    root.mkdir(mode=0o700)
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(root))
    with native_server("unused", {}, reuse_daemon=False) as (socket, _):
        assert socket.is_socket()
        assert socket.resolve().parent.parent == root / "codex-auto"
        assert socket.parent.resolve().stat().st_mode & 0o777 == 0o700
    assert not list((root / "codex-auto").iterdir())


@pytest.mark.parametrize("kind", ["absent", "relative", "public", "other-owner", "symlink"])
def test_invalid_runtime_uses_private_disposable_fallback(kind, tmp_path, monkeypatch):
    root = tmp_path / "run"
    root.mkdir(mode=0o700)
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(root))
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    notes = []
    monkeypatch.setattr(runtime, "log_note", lambda home, text: notes.append(text))
    if kind == "absent":
        monkeypatch.delenv("XDG_RUNTIME_DIR")
    elif kind == "public":
        root.chmod(0o755)
    elif kind == "symlink":
        (tmp_path / "alias").symlink_to(root)
        monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path / "alias"))
    elif kind == "other-owner":
        monkeypatch.setattr(runtime.os, "getuid", lambda: -1)
    else:
        monkeypatch.chdir(tmp_path)
        monkeypatch.setenv("XDG_RUNTIME_DIR", "run")
    with runtime.temporary_runtime("test-", tmp_path) as temporary:
        directory = Path(temporary)
        assert directory.parent == tmp_path / "cache/codex-auto/runtime"
        assert directory.stat().st_mode & 0o777 == 0o700
    assert not directory.exists() and not list(root.iterdir())
    assert "XDG_RUNTIME_DIR" in notes[0]


@pytest.mark.parametrize("prefix", [".ca-", "wake-"])
def test_reclaims_only_owned_crash_residue(tmp_path, monkeypatch, prefix):
    import os
    import subprocess
    import sys

    root = tmp_path / "run"
    root.mkdir(mode=0o700)
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(root))
    with runtime.temporary_runtime(prefix, tmp_path) as active:
        child = subprocess.run([sys.executable, "-c", """
import os, socket, sys
from pathlib import Path
from codex_auto.runtime import temporary_runtime
with temporary_runtime(sys.argv[1], Path.home()) as name:
    os.chdir(name)
    if sys.argv[1] == ".ca-":
        sock = socket.socket(socket.AF_UNIX)
        sock.bind("tui.sock")
    print(name, flush=True)
    os._exit(7)
""", prefix], capture_output=True, text=True, check=False, env=dict(os.environ, PYTHONPATH=os.pathsep.join(sys.path)))
        assert child.returncode == 7, child.stderr
        orphan = Path(child.stdout.strip())
        assert orphan.parent == root / "codex-auto" and orphan.is_dir()
        assert Path(active).is_dir()
        with runtime.temporary_runtime("wake-", tmp_path):
            assert not orphan.exists()
            assert Path(active).is_dir()
    assert not list((root / "codex-auto").iterdir())


def test_never_reclaims_unowned_or_unexpected_content(tmp_path, monkeypatch):
    root = tmp_path / "run"
    root.mkdir(mode=0o700)
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(root))
    base = root / "codex-auto"
    base.mkdir(mode=0o700)
    extra = base / ".ca-extra"
    extra.mkdir(mode=0o700)
    (extra / runtime._MARKER).touch()
    (extra / "tui.sock").write_text("ordinary file")
    unrelated = base / "wake-other"
    unrelated.mkdir(mode=0o700)
    target = tmp_path / "outside"
    target.mkdir(mode=0o700)
    (target / runtime._MARKER).touch()
    (base / ".ca-link").symlink_to(target)
    with runtime.temporary_runtime(".ca-", tmp_path):
        assert (extra / "tui.sock").read_text() == "ordinary file"
        assert unrelated.is_dir()
        assert (target / runtime._MARKER).exists()


def test_sweeps_cache_after_return_to_xdg_runtime(tmp_path, monkeypatch):
    root = tmp_path / "run"
    root.mkdir(mode=0o700)
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    monkeypatch.delenv("XDG_RUNTIME_DIR", raising=False)
    notes = []
    monkeypatch.setattr(runtime, "log_note", lambda home, text: notes.append(text))
    with runtime.temporary_runtime("wake-", tmp_path) as active:
        stale = Path(active).with_name("wake-crash")
        unknown = Path(active).with_name("wake-unmarked")
        for directory in (stale, unknown):
            directory.mkdir(mode=0o700)
        (stale / runtime._MARKER).touch(mode=0o600)

        monkeypatch.setenv("XDG_RUNTIME_DIR", str(root))
        with runtime.temporary_runtime(".ca-", tmp_path) as new:
            assert Path(new).parent == root / "codex-auto"
            assert Path(active).is_dir()
            assert unknown.is_dir()
            assert not stale.exists()
    assert any("保留 1 个" in note for note in notes)
