"""Durable journal race/rewind regression for independent and duplicate model tasks.

No model or Minecraft runtime is mocked as "verified"; these tests exercise
the *real* JournaledConstructionRouter persistence and concurrency methods.
"""
from __future__ import annotations

import json
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest

from minecraft_mod_ai.construction_journal import JournaledConstructionRouter


_SPEC = {"target_path": "src/main/java/example/Feature.java", "language": "java"}
_CONTEXT = {"target": {"minecraft": "26.2"}, "prerequisite_hashes": {}}
_MESSAGES = [{"role": "system", "content": "Return a value."}]
_PARAMS = {
    "type": "object",
    "properties": {"answer": {"type": "string"}},
    "required": ["answer"],
    "additionalProperties": False,
}


class _CountingRouter:
    def __init__(self):
        self.calls = 0
        self._lock = threading.Lock()

    def generate_structured_data(self, role, messages, *, data_name, parameters, **kwargs):
        with self._lock:
            self.calls += 1
        return {"answer": "published-once"}


def _journal(router, root):
    return JournaledConstructionRouter(router, root, _SPEC, _CONTEXT)


def _ask(journal, messages=_MESSAGES):
    return journal.generate_structured_data(
        "coder", messages, data_name="sample", parameters=_PARAMS,
    )


def test_identical_concurrent_inference_is_replayed_not_overwritten(tmp_path, monkeypatch):
    monkeypatch.setattr(
        "minecraft_mod_ai.construction_implementation.construction_implementation_fingerprint",
        lambda: "sha256:fixture",
    )
    router = _CountingRouter()
    journals = [_journal(router, tmp_path) for _ in range(20)]
    with ThreadPoolExecutor(max_workers=20) as pool:
        answers = list(pool.map(_ask, journals))
    assert all(answer == {"answer": "published-once"} for answer in answers)
    assert router.calls == 1
    disk = json.loads(journals[0].path.read_text(encoding="utf-8"))
    assert len(disk["rows"]) == 1
    assert journals[-1].position == 1


def test_existing_instance_refreshes_new_committed_row(tmp_path, monkeypatch):
    monkeypatch.setattr(
        "minecraft_mod_ai.construction_implementation.construction_implementation_fingerprint",
        lambda: "sha256:fixture",
    )
    router = _CountingRouter()
    older = _journal(router, tmp_path)
    later = _journal(router, tmp_path)
    assert _ask(later) == {"answer": "published-once"}
    assert _ask(older) == {"answer": "published-once"}
    assert router.calls == 1


def test_different_input_same_journal_fails_without_overwriting(tmp_path, monkeypatch):
    monkeypatch.setattr(
        "minecraft_mod_ai.construction_implementation.construction_implementation_fingerprint",
        lambda: "sha256:fixture",
    )
    router = _CountingRouter()
    first = _journal(router, tmp_path)
    second = _journal(router, tmp_path)
    _ask(first)
    before = first.path.read_bytes()
    with pytest.raises(ValueError, match="CONSTRUCTION_INFERENCE_REPLAY_DRIFT"):
        _ask(second, [{"role": "user", "content": "Different task"}])
    assert first.path.read_bytes() == before
    assert router.calls == 1


def test_external_writer_cannot_be_overwritten_by_stale_instance(tmp_path, monkeypatch):
    monkeypatch.setattr(
        "minecraft_mod_ai.construction_implementation.construction_implementation_fingerprint",
        lambda: "sha256:fixture",
    )
    router = _CountingRouter()
    first = _journal(router, tmp_path)
    stale = _journal(router, tmp_path)
    first._publish("req-first", '{"answer":"first"}')
    before = first.path.read_bytes()
    with pytest.raises(ValueError, match="CONSTRUCTION_INFERENCE_CONCURRENT_CONFLICT"):
        stale._publish("req-stale", '{"answer":"second"}')
    assert stale.path.read_bytes() == before


def test_corruption_detected_before_any_model_call(tmp_path, monkeypatch):
    monkeypatch.setattr(
        "minecraft_mod_ai.construction_implementation.construction_implementation_fingerprint",
        lambda: "sha256:fixture",
    )
    router = _CountingRouter()
    j = _journal(router, tmp_path)
    _ask(j)
    envelope = json.loads(j.path.read_text(encoding="utf-8"))
    envelope["rows"][0]["response_json"] = "{}"
    j.path.write_text(json.dumps(envelope), encoding="utf-8")
    with pytest.raises(ValueError, match="CONSTRUCTION_INFERENCE_JOURNAL_CORRUPT"):
        _ask(j)
    assert router.calls == 1
