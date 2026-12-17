import os
import stat

import pytest

from codex_auto import config_files as files


def test_read_checks_paths_and_size(tmp_path, monkeypatch):
    config = tmp_path / "config.toml"
    assert files.read(config) is None
    assert files.read(tmp_path / "missing-home" / "config.toml") is None
    config.write_bytes(b"model = 'example'\n")
    assert files.read(config) == config.read_bytes()

    alias = tmp_path / "alias"
    alias.symlink_to(config)
    with pytest.raises(ValueError):
        files.read(alias)
    alias.unlink()
    os.link(config, alias)
    with pytest.raises(ValueError):
        files.read(config)
    alias.unlink()
    os.mkfifo(alias)
    with pytest.raises(ValueError):
        files.read(alias)
    alias.unlink()
    alias.symlink_to(tmp_path, target_is_directory=True)
    with pytest.raises(OSError):
        files.read(alias / config.name)

    with config.open("wb") as stream:
        stream.truncate(files.MAX_BYTES + 1)
    with pytest.raises(ValueError):
        files.read(config)
    config.write_bytes(b"config")
    monkeypatch.setattr(files.os, "geteuid", lambda: config.stat().st_uid + 1)
    with pytest.raises(ValueError):
        files.read(config)


def test_commit_publishes_config_before_baseline_with_private_modes(tmp_path, monkeypatch):
    config, baseline = tmp_path / "config.toml", tmp_path / "baseline.json"
    config.write_bytes(b"old")
    config.chmod(0o644)
    link = os.link

    def inspect_baseline(source, target, **kwargs):
        assert target == baseline.name
        assert config.read_bytes() == b"new"
        link(source, target, **kwargs)

    monkeypatch.setattr(files.os, "link", inspect_baseline)
    files.commit({config: b"old", baseline: None}, {config: b"new", baseline: b"{}"})
    assert {path.name for path in tmp_path.iterdir()} == {config.name, baseline.name}
    assert baseline.read_bytes() == b"{}"
    assert stat.S_IMODE(config.stat().st_mode) == stat.S_IMODE(baseline.stat().st_mode) == 0o600


def test_commit_rechecks_read_only_inputs_and_size_before_writing(tmp_path):
    source, target = tmp_path / "source", tmp_path / "target"
    source.write_bytes(b"new source")
    with pytest.raises(ValueError):
        files.commit({source: b"old source", target: None}, {target: b"new"})
    with pytest.raises(ValueError):
        files.commit({target: None}, {target: b"1" * (files.MAX_BYTES + 1)})
    assert not target.exists()


def test_commit_preserves_a_file_created_during_publication(tmp_path, monkeypatch):
    config = tmp_path / "config.toml"
    link = os.link

    def create_concurrent_file(source, target, **kwargs):
        config.write_bytes(b"created by another process")
        link(source, target, **kwargs)

    monkeypatch.setattr(files.os, "link", create_concurrent_file)
    with pytest.raises(OSError):
        files.commit({config: None}, {config: b"our config"})
    assert config.read_bytes() == b"created by another process"
    assert list(tmp_path.iterdir()) == [config]


@pytest.mark.parametrize("keep_concurrent_edit", [False, True])
def test_failed_baseline_restores_previous_writes_without_clobbering_edits(
    tmp_path, monkeypatch, keep_concurrent_edit
):
    config, created, baseline = (tmp_path / name for name in ("config", "created", "baseline"))
    config.write_bytes(b"old")
    baseline.write_bytes(b"old baseline")
    replace = os.replace

    def fail_baseline(source, target, **kwargs):
        if target == baseline.name:
            if keep_concurrent_edit:
                config.write_bytes(b"newer")
            raise OSError("unredacted error")
        replace(source, target, **kwargs)

    monkeypatch.setattr(files.os, "replace", fail_baseline)
    before = {config: b"old", created: None, baseline: b"old baseline"}
    after = {config: b"new", created: b"new", baseline: b"new baseline"}
    with pytest.raises(ValueError if keep_concurrent_edit else OSError) as error:
        files.commit(before, after)
    assert "unredacted" not in str(error.value)
    assert config.read_bytes() == (b"newer" if keep_concurrent_edit else b"old")
    assert baseline.read_bytes() == b"old baseline"
    assert {p.name for p in tmp_path.iterdir()} == {config.name, baseline.name}


def test_commit_recovers_from_parent_replacement(tmp_path, monkeypatch):
    home, moved, baseline = (tmp_path / name for name in ("home", "moved", "baseline"))
    home.mkdir()
    config = home / "config.toml"
    config.write_bytes(b"old config")
    baseline.write_bytes(b"old baseline")
    replace = os.replace

    def move_home(source, target, **kwargs):
        if target == baseline.name and not moved.exists():
            home.rename(moved)
            home.mkdir()
            config.write_bytes(b"other config")
        replace(source, target, **kwargs)

    monkeypatch.setattr(files.os, "replace", move_home)
    with pytest.raises(ValueError):
        files.commit({config: b"old config", baseline: b"old baseline"},
                     {config: b"new config", baseline: b"new baseline"})
    assert config.read_bytes() == b"other config"
    assert (moved / config.name).read_bytes() == b"old config"
    assert baseline.read_bytes() == b"old baseline"
