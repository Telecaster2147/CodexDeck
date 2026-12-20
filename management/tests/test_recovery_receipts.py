from concurrent.futures import ThreadPoolExecutor

from codex_auto.recovery_receipts import claim, record, recovery_label


def test_separate_windows_cannot_claim_an_interruption_twice(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    with ThreadPoolExecutor(max_workers=6) as pool:
        assert sum(pool.map(lambda _: claim("thread", "turn"), range(12))) == 1
    assert not claim("thread", "turn")
    assert claim("other", "turn") and claim("thread", "new")
    assert not claim("thread", "")
    record("thread", "accepted")
    assert recovery_label("thread", "en") == "Continuation confirmed"
    assert not recovery_label("other", "zh")
    assert all("thread" not in str(p) for p in tmp_path.rglob("*"))


def test_explicit_auto_state_directory_overrides_xdg(tmp_path, monkeypatch):
    monkeypatch.setenv("CODEX_AUTO_DIR", str(tmp_path))
    assert claim("thread", "turn")
    assert (tmp_path / "recovery" / "claims.sqlite").is_file()
