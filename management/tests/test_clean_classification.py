import os
from collections import Counter

from codexdeck_management import clean


def test_cleanup_classifies_once_and_preserves_home_ancestry(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    primary, secondary, independent = (tmp_path / name for name in (".codex", "secondary", "other"))
    package = "packages/app-server-daemon/releases/v1/bin"
    daemon = ("codex", "app-server", "--managed-daemon")
    uid = os.getuid()
    processes = {
        20: clean.Process(20, 1, uid, 1, "codex", str(primary / package / "codex"), daemon),
        21: clean.Process(21, 20, uid, 1, "helper", str(primary / package / "codex-code-mode-host"), ()),
        22: clean.Process(22, 20, uid, 1, "helper", str(primary / package / "codex-code-mode-host"), ()),
        23: clean.Process(23, 1, uid, 1, "codex", str(independent / package / "codex"), daemon),
        24: clean.Process(24, 1, uid, 1, "python", "/usr/bin/python", ()),
    }
    classified = Counter()
    homes_read = Counter()
    classify = clean.package_location

    def count(item):
        classified[item.pid] += 1
        return classify(item)

    def home(item):
        homes_read[item.pid] += 1
        return primary if item.pid == 22 else secondary

    monkeypatch.setattr(clean, "package_location", count)
    monkeypatch.setattr(clean, "process_home", home)
    assert clean.all_targets(processes, (primary, secondary, independent)) == {
        20: "managed app-server", 21: "daemon code-mode-host",
    }
    assert classified == {pid: 1 for pid in processes}
    assert homes_read == {pid: 1 for pid in (20, 21, 22, 23)}
