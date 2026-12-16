import pytest

from codex_auto.cli import parse_wrapper_args, resolve_real_codex


def test_native_resolution_skips_wrappers_and_recursive_links(tmp_path, monkeypatch):
    script = "#!/bin/sh\nexit 0\n"
    native, managed, intermediate, loop = (tmp_path / name for name in (
        "native", "managed", "intermediate", "loop",
    ))
    for directory in (native, managed, intermediate, loop):
        directory.mkdir()
    official = native / "codex"
    official.write_text(script)
    official.chmod(0o700)
    wrapper = intermediate / "codex-a"
    wrapper.write_text(script)
    wrapper.chmod(0o700)
    (managed / "codex").symlink_to(wrapper)
    (loop / "codex").symlink_to("codex")
    monkeypatch.setenv("PATH", f"{managed}:{loop}:{native}")
    assert resolve_real_codex() == str(official)
    with pytest.raises(FileNotFoundError, match="接管入口"):
        resolve_real_codex(str(managed / "codex"))
    wrapper = managed / "shell-wrapper"
    wrapper.write_text("#!/bin/sh\nexec codex-auto \"$@\"\n")
    wrapper.chmod(0o700)
    with pytest.raises(FileNotFoundError, match="接管入口"):
        resolve_real_codex(str(wrapper))


@pytest.mark.parametrize(
    "args",
    [
        ["--auto-models", "old"],
        ["--auto-pool", "show"],
        ["--auto-overload-switch"],
        ["--auto-max-restarts", "3"],
        ["--auto-bell"],
        ["--auto-continue-prompt", "continue"],
    ],
)
def test_removed_options_are_rejected(args):
    with pytest.raises(ValueError, match="不支持的选项"):
        parse_wrapper_args(args)


def test_native_model_and_resume_flags_are_forwarded():
    args = ["-m", "native-model", "resume", "--last", "-C", "/project"]
    assert parse_wrapper_args(args)[1] == args


def test_auto_help_version_and_complete_config_menu_summary(capsys):
    import codexdeck_management
    from codex_auto import runner
    from codex_auto.cli import print_help

    print_help()
    help_text = capsys.readouterr().out
    assert f"codex-auto v{codexdeck_management.__version__}" in help_text
    assert "v2.0.0" not in help_text
    for item in ("第 1 项", "第 2 项", "第 3 项", "第 4 项", "第 5 项", "第 6 项", "第 7 项"):
        assert item in help_text
    assert "清除额度标记" in help_text and "查看配置" in help_text

    assert runner.main(["--auto-help"]) == 0
    assert f"codex-auto v{codexdeck_management.__version__}" in capsys.readouterr().out
