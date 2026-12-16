from pathlib import Path

from codex_auto import space
from codex_auto.plugin_space import GIT_PACKS, REMOTE_CACHE, extra_files


def _file(home: Path, relative: Path, mode: int = 0o644) -> Path:
    path = home / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"fixture")
    path.chmod(mode)
    return path


def test_remote_cache_only_includes_versioned_static_assets(tmp_path):
    version = REMOTE_CACHE / "demo/1.2.3+official"
    included = {
        version / "assets/icon.svg",
        version / "skills/demo/SKILL.md",
        version / "skills/demo/assets/reference.docx",
        version / "skills/demo/assets/reference.pptx",
        version / "skills/demo/assets/reference.xlsx",
        version / "assets/example.PDF",
    }
    excluded = {
        REMOTE_CACHE / "demo/latest/assets/icon.svg",
        REMOTE_CACHE / "demo/.codex-remote-plugin-install.json",
        version / "assets/runtime-state.json",
        version / "assets/.private/cache.md",
        version / "skills/demo/draft.docx",
        version / "skills/demo/assets/run.py",
        version / "README.md",
        Path("plugins/cache/workspace-directory/demo/1.2.3/assets/icon.svg"),
        Path("plugins/data/demo/1.2.3/assets/icon.svg"),
        Path(".tmp/plugins/plugins/demo/assets/icon.svg"),
    }
    for filename in included | excluded:
        _file(tmp_path, filename)
    _file(tmp_path, version / "assets/executable.svg", mode=0o755)

    assert set(extra_files(tmp_path)) == included


def test_only_read_only_content_addressed_git_pack_files_are_included(tmp_path):
    included = {
        GIT_PACKS / ("pack-" + "a" * 40 + ".pack"),
        GIT_PACKS / ("pack-" + "b" * 64 + ".idx"),
        GIT_PACKS / ("pack-" + "b" * 64 + ".rev"),
    }
    for filename in included:
        _file(tmp_path, filename, mode=0o444)
    _file(tmp_path, GIT_PACKS / ("pack-" + "c" * 40 + ".pack"))
    _file(tmp_path, GIT_PACKS / ("pack-" + "d" * 41 + ".pack"), mode=0o444)
    _file(tmp_path, GIT_PACKS / "multi-pack-index", mode=0o444)
    _file(tmp_path, GIT_PACKS.parent.parent / "index", mode=0o444)

    assert set(extra_files(tmp_path)) == included


def test_plugin_links_do_not_expand_candidate_scope(tmp_path):
    home = tmp_path / "home"
    outside = tmp_path / "outside"
    outside_file = _file(outside, Path("demo/1.0.0/assets/image.png"))
    cache = home / REMOTE_CACHE
    cache.parent.mkdir(parents=True)
    cache.symlink_to(outside, target_is_directory=True)
    packs = home / GIT_PACKS
    packs.parent.mkdir(parents=True)
    _file(outside, Path("pack-" + "e" * 40 + ".pack"), mode=0o444)
    packs.symlink_to(outside, target_is_directory=True)

    assert list(extra_files(home)) == []

    cache.unlink()
    assets = cache / "demo/1.0.0/assets"
    assets.mkdir(parents=True)
    (assets / "linked.png").symlink_to(outside_file)
    (assets / "linked-subtree").symlink_to(outside_file.parent, target_is_directory=True)
    (assets.parent.parent / "2.0.0").symlink_to(outside_file.parent.parent, target_is_directory=True)
    (cache / "linked-plugin").symlink_to(outside / "demo", target_is_directory=True)

    assert list(extra_files(home)) == []


def test_reinstalling_same_plugin_version_preserves_other_home(tmp_path, monkeypatch):
    homes = {name: tmp_path / name for name in ("one", "two")}
    monkeypatch.setattr(space, "list_homes", lambda: list(homes))
    monkeypatch.setattr(space, "home_path", homes.__getitem__)
    template = Path("assets/reference.docx")
    relative = REMOTE_CACHE / "demo/1.2.3" / template
    source, destination = (_file(home, relative) for home in homes.values())

    preview = space.inspect_installs()
    assert len(preview["targets"]) == 1
    assert not source.samefile(destination)
    space.inspect_installs(expected=preview["signature"])
    assert source.samefile(destination)

    staged = tmp_path / "staged-version"
    _file(staged, template).write_bytes(b"replacement")
    version = destination.parent.parent
    version.rename(tmp_path / "backed-up-version")
    staged.rename(version)
    assert source.read_bytes() == b"fixture"
    assert destination.read_bytes() == b"replacement"
