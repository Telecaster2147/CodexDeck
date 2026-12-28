from contextlib import contextmanager

import pytest

from codex_auto import local_server
from codex_auto.model_probe import Support


@pytest.mark.parametrize(("response", "expected"), [
    (TimeoutError("private"), Support.TIMEOUT),
    (OSError("private"), Support.TRANSPORT),
    (None, Support.UNVERIFIED),
    ({}, Support.INCOMPLETE),
    ({"data": []}, Support.INCOMPLETE),
    ({"data": [{"model": "model"}]}, Support.INCOMPLETE),
    ({"data": [{"model": "other"}], "nextCursor": "same"}, Support.INCOMPLETE),
    ({"data": [{"model": "other"}]}, Support.NO),
    ({"data": [{"model": "model", "supportedReasoningEfforts": []}]}, Support.NO),
    ({"data": [{"model": "model", "supportedReasoningEfforts": [
        {"reasoningEffort": "persistent"}]}]}, Support.YES),
])
def test_positive_negative_and_inconclusive(monkeypatch, response, expected):
    @contextmanager
    def probe(binary, env, timeout, *, quiet):
        def request(*args):
            if isinstance(response, Exception):
                raise response
            return response
        yield request if response is not None else None

    monkeypatch.setattr(local_server, "probe_session", probe)
    assert local_server.resume_model_support("fixture", {}, "model", "persistent") is expected
    assert local_server.supports_resume_model("fixture", {}, "model", "persistent") is (
        expected is Support.YES
    )
    if expected in (Support.TIMEOUT, Support.TRANSPORT):
        assert local_server.supports_resume_model("fixture", {}, "model", "high")
