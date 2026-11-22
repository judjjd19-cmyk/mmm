"""Regression contracts for durable member-level Java generation."""
from __future__ import annotations

import json

import pytest

from minecraft_mod_ai.construction_journal import JournaledConstructionRouter

FRAME = {"kind": "method", "prefix": "public void ping() {\n",
         "suffix": "\n}"}
MESSAGES = [{"role": "user", "content": "Implement ping"}]
SPEC = {"language": "java", "target_path": "src/main/java/example/Ping.java"}
CONTEXT = {"target": {"loader": "fabric", "minecraft": "26.2"},
           "prerequisite_hashes": {}, "authoring_contract": {}}


class Backend:
    def __init__(self, *, error=None):
        self.calls = 0
        self.error = error

    def generate_java_source(self, role, messages, *, data_name, source_frame):
        self.calls += 1
        if self.error:
            raise self.error
        return source_frame["prefix"] + "    return;" + source_frame["suffix"]


def journal(tmp_path, backend):
    return JournaledConstructionRouter(backend, tmp_path, SPEC, CONTEXT)


def test_completed_member_replays_without_model_call(tmp_path, monkeypatch):
    monkeypatch.setattr(
        "minecraft_mod_ai.construction_implementation.construction_implementation_fingerprint",
        lambda: "test-fingerprint")
    first_backend = Backend()
    output = journal(tmp_path, first_backend).generate_java_source(
        "coder", MESSAGES, data_name="ping_body", source_frame=FRAME)
    second_backend = Backend(error=AssertionError("model must not run"))
    assert journal(tmp_path, second_backend).generate_java_source(
        "coder", MESSAGES, data_name="ping_body", source_frame=FRAME) == output
    assert first_backend.calls == 1
    assert second_backend.calls == 0


def test_member_replay_rejects_changed_prompt(tmp_path, monkeypatch):
    monkeypatch.setattr(
        "minecraft_mod_ai.construction_implementation.construction_implementation_fingerprint",
        lambda: "test-fingerprint")
    journal(tmp_path, Backend()).generate_java_source(
        "coder", MESSAGES, data_name="ping_body", source_frame=FRAME)
    with pytest.raises(ValueError, match="CONSTRUCTION_INFERENCE_REPLAY_DRIFT"):
        journal(tmp_path, Backend()).generate_java_source(
            "coder", [{"role": "user", "content": "Different behavior"}],
            data_name="ping_body", source_frame=FRAME)


def test_failed_member_is_not_checkpointed(tmp_path, monkeypatch):
    monkeypatch.setattr(
        "minecraft_mod_ai.construction_implementation.construction_implementation_fingerprint",
        lambda: "test-fingerprint")
    first = journal(tmp_path, Backend(error=RuntimeError("degenerate output")))
    with pytest.raises(RuntimeError, match="degenerate output"):
        first.generate_java_source(
            "coder", MESSAGES, data_name="ping_body", source_frame=FRAME)
    second = Backend()
    assert "return;" in journal(tmp_path, second).generate_java_source(
        "coder", MESSAGES, data_name="ping_body", source_frame=FRAME)
    assert second.calls == 1


def test_failed_member_can_retry_on_the_same_journal_without_a_cursor_gap(tmp_path, monkeypatch):
    monkeypatch.setattr(
        "minecraft_mod_ai.construction_implementation.construction_implementation_fingerprint",
        lambda: "test-fingerprint")
    backend = Backend(error=RuntimeError("invalid model response"))
    current = journal(tmp_path, backend)
    with pytest.raises(RuntimeError, match="invalid model response"):
        current.generate_java_source("coder", MESSAGES, data_name="ping_body", source_frame=FRAME)
    backend.error = None
    assert "return;" in current.generate_java_source(
        "coder", MESSAGES, data_name="ping_body", source_frame=FRAME)
    assert backend.calls == 2


def test_failed_structured_transport_can_retry_without_advancing_the_cursor(tmp_path):
    class DataBackend:
        attempts = 0

        def generate_structured_data(self, *args, **kwargs):
            self.attempts += 1
            if self.attempts == 1:
                raise RuntimeError("interrupted data request")
            return {"value": 42}

    current = journal(tmp_path, DataBackend())
    kwargs = {"data_name": "data", "parameters": {"type": "object"}}
    with pytest.raises(RuntimeError, match="interrupted data request"):
        current.generate_structured_data("coder", MESSAGES, **kwargs)
    assert current.generate_structured_data("coder", MESSAGES, **kwargs) == {"value": 42}


def test_callback_correction_replays_only_the_accepted_value(tmp_path):
    from minecraft_mod_ai.host_callback_body import author_callback_body

    class Backend:
        def __init__(self, replies):
            self.replies = iter(replies)
            self.calls = []

        def generate_structured_data(self, *args, data_name, **kwargs):
            self.calls.append(data_name)
            return next(self.replies)

    frame = {**FRAME, "prefix": "private boolean check(Target target) {\n"}
    backend = Backend([{"expression": "return true;"}, {"expression": "target.active"}])
    current = journal(tmp_path, backend)
    expected = author_callback_body(current, [], data_name="predicate", frame=frame, predicate=True)
    assert backend.calls == ["predicate_predicate_try_0", "predicate_predicate_try_1"]
    assert len(current.rows) == 1
    assert "return true;" not in current.rows[0]["response_json"]
    reloaded = Backend([])
    assert author_callback_body(journal(tmp_path, reloaded), [], data_name="predicate",
                                frame=frame, predicate=True) == expected
    assert reloaded.calls == []


def test_metadata_key_order_after_reload_does_not_change_member_request_identity(tmp_path, monkeypatch):
    monkeypatch.setattr(
        "minecraft_mod_ai.construction_implementation.construction_implementation_fingerprint",
        lambda: "test-fingerprint")

    class MetadataBackend(Backend):
        def generate_structured_data(self, *args, **kwargs):
            return {"visibility": "public", "static": False, "return_type": "void"}

    parameters = {"type": "object"}
    first = journal(tmp_path, MetadataBackend())
    metadata = first.generate_structured_data(
        "coder", MESSAGES, data_name="metadata", parameters=parameters)
    expected = first.generate_java_source("coder", [{"role": "user", "content": json.dumps(metadata)}],
        data_name="ping_body", source_frame=FRAME)
    backend = MetadataBackend(error=AssertionError("completed member must replay"))
    second = journal(tmp_path, backend)
    reloaded = second.generate_structured_data(
        "coder", MESSAGES, data_name="metadata", parameters=parameters)
    assert list(metadata) != list(reloaded)  # Durable JSON is key-sorted.
    assert second.generate_java_source("coder", [{"role": "user", "content": json.dumps(reloaded)}],
        data_name="ping_body", source_frame=FRAME) == expected
    assert backend.calls == 0



def test_stale_independent_journal_instances_cannot_overwrite_committed_data(tmp_path):
    """Replicate two notebook kernels loading an empty journal before either writes."""
    class DataBackend:
        def __init__(self, value):
            self.value = value
            self.calls = 0

        def generate_structured_data(self, *args, **kwargs):
            self.calls += 1
            return {"value": self.value}

    first_model = DataBackend(11)
    stale_model = DataBackend(22)
    first = journal(tmp_path, first_model)
    stale = journal(tmp_path, stale_model)
    kwargs = {
        "data_name": "shared",
        "parameters": {
            "type": "object",
            "properties": {"value": {"type": "integer"}},
            "required": ["value"], "additionalProperties": False,
        },
    }
    assert first.generate_structured_data("coder", MESSAGES, **kwargs) == {"value": 11}
    assert stale.generate_structured_data("coder", MESSAGES, **kwargs) == {"value": 11}
    assert stale_model.calls == 0
    replay_model = DataBackend(999)
    assert journal(tmp_path, replay_model).generate_structured_data(
        "coder", MESSAGES, **kwargs) == {"value": 11}
    assert replay_model.calls == 0


def test_stale_member_journal_reloads_other_process_source(tmp_path):
    first = journal(tmp_path, Backend())
    stale_backend = Backend(error=AssertionError("must reuse committed source"))
    stale = journal(tmp_path, stale_backend)
    accepted = first.generate_java_source(
        "coder", MESSAGES, data_name="ping_body", source_frame=FRAME)
    assert stale.generate_java_source(
        "coder", MESSAGES, data_name="ping_body", source_frame=FRAME) == accepted
    assert stale_backend.calls == 0
    assert journal(tmp_path, Backend(error=AssertionError("replayed"))).generate_java_source(
        "coder", MESSAGES, data_name="ping_body", source_frame=FRAME) == accepted



def test_inflight_competing_inference_cannot_overwrite_disk_commit(tmp_path):
    """Interleave kernels after first reader checked an empty journal but before publish."""
    parameters = {
        "type": "object",
        "properties": {"value": {"type": "integer"}},
        "required": ["value"], "additionalProperties": False,
    }
    class First:
        def generate_structured_data(self, *args, **kwargs):
            return {"value": 11}
    first = journal(tmp_path, First())

    class Race:
        def generate_structured_data(self, *args, **kwargs):
            first.generate_structured_data(
                "coder", MESSAGES, data_name="race", parameters=parameters)
            return {"value": 22}

    contender = journal(tmp_path, Race())
    with pytest.raises(ValueError, match="CONSTRUCTION_INFERENCE_CONCURRENT_CONFLICT"):
        contender.generate_structured_data(
            "coder", MESSAGES, data_name="race", parameters=parameters)

    class ShouldNotInfer:
        def generate_structured_data(self, *args, **kwargs):
            raise AssertionError("accepted result was lost")

    assert journal(tmp_path, ShouldNotInfer()).generate_structured_data(
        "coder", MESSAGES, data_name="race", parameters=parameters) == {"value": 11}


def test_known_decoder_repetition_forks_failed_journal_without_dropping_prior_bytes(
    tmp_path, monkeypatch,
):
    from minecraft_mod_ai.llama_completion_liveness_contract import LlamaDegenerateOutputError
    monkeypatch.setattr(
        "minecraft_mod_ai.construction_implementation.construction_implementation_fingerprint",
        lambda: "test-fingerprint")
    original = journal(tmp_path, Backend())
    accepted = original.generate_java_source(
        "coder", MESSAGES, data_name="ping_body", source_frame=FRAME)
    original_bytes = original.path.read_bytes()

    class Degenerate:
        def generate_java_source(self, *args, **kwargs):
            raise AssertionError("the prefix should replay")

        def generate_structured_data(self, *args, **kwargs):
            raise LlamaDegenerateOutputError("LLAMA_DEGENERATE_REPEATED_OUTPUT")

    failed = journal(tmp_path, Degenerate())
    assert failed.generate_java_source(
        "coder", MESSAGES, data_name="ping_body", source_frame=FRAME) == accepted
    with pytest.raises(LlamaDegenerateOutputError):
        failed.generate_structured_data(
            "coder", MESSAGES, data_name="new_member_choice",
            parameters={"type": "object"},
        )

    retried_backend = Backend()
    retried = journal(tmp_path, retried_backend)
    assert retried.path != original.path
    assert retried.rows == []
    assert retried.generate_java_source(
        "coder", [{"role": "user", "content": "Changed after decoder failure"}],
        data_name="ping_body", source_frame=FRAME) == accepted
    assert retried_backend.calls == 1
    assert original.path.read_bytes() == original_bytes
    assert retried.path.is_file()


def test_decode_fork_marker_rejects_corruption(tmp_path, monkeypatch):
    monkeypatch.setattr(
        "minecraft_mod_ai.construction_implementation.construction_implementation_fingerprint",
        lambda: "test-fingerprint")
    original = journal(tmp_path, Backend())
    original._decode_recovery_marker.write_text(
        '{"base_binding":"invalid","epoch":1}', encoding="utf-8")
    with pytest.raises(ValueError, match="CONSTRUCTION_DECODE_RECOVERY_MARKER_INVALID"):
        journal(tmp_path, Backend())
