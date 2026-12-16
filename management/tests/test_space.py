import fcntl
import json
import os
from pathlib import Path

import pytest

from codex_auto import space


@pytest.mark.parametrize("execute", ["-e", "--execute"])
def test_dedup_cli_requires_explicit_execute(tmp_path, monkeypatch, capsys, execute):
    from codex_auto import runner

    names = [".codex", "peer"]
    monkeypatch.setattr(space, "list_homes", lambda: names)
    monkeypatch.setattr(space, "home_path", lambda name: tmp_path / name)
    auto = tmp_path / "auto"
    monkeypatch.setattr(runner, "prune_auto_log", auto.mkdir)
    asset = space.REMOTE_CACHE / "demo/1.0.0/assets/picture.png"
    one, two = (tmp_path / name / asset for name in names)
    for path in (one, two):
        path.parent.mkdir(parents=True)
        path.write_bytes(b"fixture")

    assert runner.main(["dedup-installs", "--json"]) == 0
    preview = json.loads(capsys.readouterr().out)
    assert len(preview["targets"]) == 1 and "saved" not in preview
    assert runner.main(["dedup-installs", "--dry-run", "--json"]) == 0
    assert json.loads(capsys.readouterr().out) == preview
    expect = ["--expect", preview["signature"]]
    for options in (expect, ["--dry-run", *expect], ["--dry-run", execute]):
        with pytest.raises(SystemExit) as error:
            runner.main(["dedup-installs", *options])
        assert error.value.code == 2
    assert not one.samefile(two)
    assert not auto.exists()

    assert runner.main(["dedup-installs", execute, *expect, "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["saved"] > 0
    assert one.samefile(two)


def test_dedup_shares_only_identical_install_files(tmp_path, monkeypatch):
    paths = {name: tmp_path / name for name in (".codex", "one", "two")}
    monkeypatch.setattr(space, "list_homes", lambda: list(paths))
    monkeypatch.setattr(space, "home_path", paths.__getitem__)
    release = space.PACKAGE / "releases/0.177.4-test"
    voice = release / "codex-resources/voice/runtime/model.bin"
    pack = Path(".tmp/plugins/.git/objects/pack") / ("pack-" + "a" * 40 + ".pack")
    for name, home in paths.items():
        exe = home / release / "bin/codex"
        exe.parent.mkdir(parents=True)
        exe.write_text("other" if name == "two" else "codex")
        (exe.parent.parent / "codex-package.json").write_text("{}")
        (home / space.PACKAGE / "install.lock").touch()
        (home / pack).parent.mkdir(parents=True)
        (home / pack).write_text("same")
        (home / pack).chmod(0o444)
        (home / "thread_history_1.sqlite").write_text("same")
        (home / voice).parent.mkdir(parents=True)
        (home / voice).write_text("model")
        (home / voice).with_name("state.sqlite").symlink_to(home / "thread_history_1.sqlite")

    primary, peer, different = paths.values()
    exe = release / "bin/codex"
    with (peer / space.PACKAGE / "install.lock").open("rb") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        space.deduplicate_installs()
        assert not (primary / exe).samefile(peer / exe)
        assert not (primary / voice).samefile(peer / voice)
        assert space.deduplicate_installs(peer) == 0
        assert not (peer / ".codex-auto-install-scan.json").exists()
    assert space.deduplicate_installs(peer) > 0
    assert (primary / exe).samefile(peer / exe)
    assert not (primary / exe).samefile(different / exe)
    assert (primary / voice).samefile(peer / voice)
    assert (primary / voice).samefile(different / voice)
    assert (peer / voice).with_name("state.sqlite").is_symlink()
    assert (peer / pack).samefile(different / pack)
    assert not (primary / "thread_history_1.sqlite").samefile(peer / "thread_history_1.sqlite")
    assert space.deduplicate_installs() == 0


def test_startup_skips_unchanged_install_and_rechecks_upgrades(tmp_path, monkeypatch):
    from unittest.mock import Mock

    monkeypatch.setattr(space, "list_homes", lambda: [".codex", "peer"])
    monkeypatch.setattr(space, "home_path", lambda name: tmp_path / name)
    target = tmp_path / ".codex"
    target.mkdir()
    marker = target / ".codex-auto-install-scan.json"
    marker.write_text('{"directories": {}}')
    scan = Mock(return_value=(0, True))
    monkeypatch.setattr(space, "_deduplicate", scan)
    space.deduplicate_installs(target)
    space.deduplicate_installs(target)
    scan.assert_called_once_with(target)

    release = space.PACKAGE / "releases/1.2.3-test"
    voice = target / release / "codex-resources/voice/runtime"
    voice.mkdir(parents=True)
    space.deduplicate_installs(target)
    assert scan.call_count == 2

    (voice / "model.bin").write_text("model")
    space.deduplicate_installs(target)
    assert scan.call_count == 3

    (tmp_path / "peer" / release).mkdir(parents=True)
    space.deduplicate_installs(target)
    space.deduplicate_installs(target)
    assert scan.call_count == 4


def test_dedup_guard_keeps_preview_read_only_and_refuses_stale_file(tmp_path, monkeypatch):
    names = [".codex", "peer"]
    monkeypatch.setattr(space, "list_homes", lambda: names)
    monkeypatch.setattr(space, "home_path", lambda name: tmp_path / name)
    asset = Path("plugins/cache/openai-curated-remote/demo/1.0.0/assets/demo.png")
    one, two = (tmp_path / name / asset for name in names)
    for filename in (one, two):
        filename.parent.mkdir(parents=True)
        filename.write_bytes(b"fixture")
    preview = space.inspect_installs()
    assert len(preview["targets"]) == 1 and not one.samefile(two)
    replacement = two.with_suffix(".replacement")
    replacement.write_bytes(two.read_bytes())
    replacement.replace(two)
    with pytest.raises(RuntimeError, match="变化"):
        space.inspect_installs(expected=preview["signature"])
    assert not one.samefile(two)
    assert space.inspect_installs(expected=space.inspect_installs()["signature"])["saved"] > 0
    assert one.samefile(two)


@pytest.mark.parametrize("outside_link", [False, True])
def test_reclaim_counts_inode_only_when_all_links_are_replaced(tmp_path, monkeypatch, outside_link):
    names = ["a", "b", "c"]
    monkeypatch.setattr(space, "list_homes", lambda: names)
    monkeypatch.setattr(space, "home_path", lambda name: tmp_path / name)
    asset = Path("plugins/cache/openai-curated-remote/demo/1.0.0/assets/demo.png")
    primary, peer, linked_peer = (tmp_path / name / asset for name in names)
    for path in (primary, peer, linked_peer):
        path.parent.mkdir(parents=True)
    primary.write_bytes(b"fixture")
    peer.write_bytes(b"fixture")
    linked_peer.hardlink_to(peer)
    if outside_link:
        (tmp_path / "unmanaged").hardlink_to(peer)

    assert space.inspect_installs(tmp_path / "b")["estimated_reclaim"] == 0
    expected_bytes = 0 if outside_link else peer.stat().st_blocks * 512
    preview = space.inspect_installs()
    assert len(preview["targets"]) == 2
    assert preview["estimated_reclaim"] == expected_bytes
    assert preview["versions"] == [{"version": "demo/1.0.0", "files": 2, "estimated_reclaim": expected_bytes}]
    assert space.inspect_installs(expected=preview["signature"])["saved"] == expected_bytes
    assert primary.samefile(peer) and primary.samefile(linked_peer)


def test_dedup_does_not_lock_same_physical_home_twice(tmp_path, monkeypatch):
    home = tmp_path / "home"
    (home / space.PACKAGE / "releases").mkdir(parents=True)
    (home / space.PACKAGE / "install.lock").touch()
    alias = tmp_path / "alias"
    alias.symlink_to(home, target_is_directory=True)
    monkeypatch.setattr(space, "list_homes", lambda: [".codex", "work"])
    monkeypatch.setattr(space, "home_path", {".codex": home, "work": alias}.__getitem__)
    assert space.inspect_installs(alias)["homes"] == [str(home)]
    assert space.inspect_installs()["blockers"] == []


def test_dedup_preserves_distinct_extended_attributes(tmp_path, monkeypatch):
    names = ["one", "two"]
    monkeypatch.setattr(space, "list_homes", lambda: names)
    monkeypatch.setattr(space, "home_path", lambda name: tmp_path / name)
    asset = space.REMOTE_CACHE / "demo/1.0.0/assets/picture.png"
    one, two = (tmp_path / name / asset for name in names)
    for path in (one, two):
        path.parent.mkdir(parents=True)
        path.write_bytes(b"same bytes")
    os.setxattr(one, "user.fixture", b"one")
    os.setxattr(two, "user.fixture", b"two")
    assert not space.inspect_installs()["targets"]
    assert space.deduplicate_installs() == 0
    assert not one.samefile(two)
    assert os.getxattr(two, "user.fixture") == b"two"


def test_startup_rechecks_in_place_deep_asset_updates(tmp_path, monkeypatch):
    names = ["one", "two"]
    monkeypatch.setattr(space, "list_homes", lambda: names)
    monkeypatch.setattr(space, "home_path", lambda name: tmp_path / name)
    asset = space.REMOTE_CACHE / "demo/1.0.0/skills/my-skill/assets/picture.png"
    one, two = (tmp_path / name / asset for name in names)
    for path in (one, two):
        path.parent.mkdir(parents=True)
    one.write_bytes(b"one")
    two.write_bytes(b"two")
    assert space.deduplicate_installs(tmp_path / "two") == 0
    two.write_bytes(b"one")
    space.deduplicate_installs(tmp_path / "two")
    assert one.samefile(two)
