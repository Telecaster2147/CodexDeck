import time
from contextlib import contextmanager
from hashlib import sha256

from codex_auto import quota
from codex_auto.home_wake import Snapshot, Window
from codex_auto.rotation import RotationState


def test_refresh_receipt_is_committed_and_redacted(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    (tmp_path / ".codex").mkdir()
    now = int(time.time())
    identity = sha256(b"fixture-account").hexdigest()
    state = RotationState(tmp_path)
    state.mark_blocked(".codex", now + 3600)

    class Client:
        def initialize(self, home):
            assert home == tmp_path / ".codex"

        def snapshot(self, *, timeout):
            return identity, Snapshot(
                Window(50, now + 1800), Window(80, now + 3000), False, False, True,
                plan_type="promax",
            )

    @contextmanager
    def connection(*args, **kwargs):
        yield None

    monkeypatch.setattr(quota, "probe_connection", connection)
    monkeypatch.setattr(quota, "WakeClient", lambda *args, **kwargs: Client())
    receipts = {}
    results = dict(quota.refresh_quota("fixture", tmp_path, [".codex"], receipts=receipts))
    receipt = receipts[".codex"]
    assert results[".codex"].reason is None
    assert receipt.revision == RotationState(tmp_path).quota_version(".codex")[0]
    assert receipt.revision == quota.load_snapshots(tmp_path)[".codex"]["quota_revision"]
    assert receipt.row.short == 50 and receipt.row.week == 20
    assert receipt.row.plan_type == "promax"
    assert identity not in repr(receipt)
    assert receipt.wake_skip == "本轮 5h 已有用量"

    # Formatting can use the committed observation after another writer changes
    # the persisted marker. The next ordinary refresh still reads current state.
    state.mark_blocked(".codex", None)
    def unexpected_load(*args):
        raise AssertionError("rendering must reuse the committed quota row")

    monkeypatch.setattr(quota, "load_snapshots", unexpected_load)
    output = quota._format_refresh(state, ".codex", *results[".codex"][:3], receipt)
    assert "5h 剩 50%" in output and "套餐 Pro Max" in output


def test_write_failure_does_not_publish_receipt(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    (tmp_path / ".codex").mkdir()
    now = int(time.time())

    class Client:
        def initialize(self, home):
            pass

        def snapshot(self, *, timeout):
            return None, Snapshot(Window(20, now + 1200), None, False, False, True)

    @contextmanager
    def connection(*args, **kwargs):
        yield None

    def fail(*args, **kwargs):
        raise OSError("fixture write failure")

    monkeypatch.setattr(quota, "probe_connection", connection)
    monkeypatch.setattr(quota, "WakeClient", lambda *args, **kwargs: Client())
    monkeypatch.setattr(quota, "save_snapshot", fail)
    receipts = {}
    results = dict(quota.refresh_quota("fixture", tmp_path, [".codex"], receipts=receipts))
    assert "快照写入失败" in results[".codex"].reason
    assert not receipts
