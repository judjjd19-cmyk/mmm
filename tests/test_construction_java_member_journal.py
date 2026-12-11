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

    def generate_structured_data(self, role, messages, *, data_name, parameters):
        self.calls += 1
        if self.error:
            raise self.error
        return {"nodes": [{"node_id": "done", "op": "return", "typed_result": "void",
                           "input_refs": [], "attributes": {}}]}


def member(router, role, messages, *, data_name, source_frame):
    from minecraft_mod_ai.construction_java import render_task_member
    from minecraft_mod_ai.construction_task import ConstructionTask
    owner = "example.Ping"
    key = owner + "#ping()"
    task = ConstructionTask("ping", ("ping",), "logic", "Return from ping",
                            target_path=SPEC["target_path"], owner_symbol=key)
    symbols = {
        owner: {"kind": "CLASS", "owner": owner, "name": "Ping", "access": 1,
                "superclass": "java.lang.Object", "interfaces": []},
        "java.lang.Object": {"kind": "CLASS", "owner": "java.lang.Object",
                             "name": "Object", "access": 1, "superclass": "", "interfaces": []},
        key: {"kind": "METHOD", "owner": owner, "name": "ping",
              "return_type": "void", "parameters": [], "access": 1},
    }
    schema = {"type": "object", "properties": {"nodes": {"type": "array",
              "items": {"type": "object"}}}, "required": ["nodes"], "additionalProperties": False}
    def lower(value):
        return source_frame["prefix"] + render_task_member(
            task, value["nodes"], symbols, body_only=True, host_source=True) + source_frame["suffix"]
    def infer(backend):
        value = backend.generate_structured_data(role, messages, data_name=data_name, parameters=schema)
        return value, lower(value)
    return router.generate_validated_structured_data(role, messages, data_name=data_name,
        parameters=schema, validate=lower, infer=infer)


def journal(tmp_path, backend):
    return JournaledConstructionRouter(backend, tmp_path, SPEC, CONTEXT)


def test_completed_member_replays_without_model_call(tmp_path, monkeypatch):
    monkeypatch.setattr(
        "minecraft_mod_ai.construction_implementation.construction_implementation_fingerprint",
        lambda: "test-fingerprint")
    first_backend = Backend()
    output = member(journal(tmp_path, first_backend), 
        "coder", MESSAGES, data_name="ping_body", source_frame=FRAME)
    second_backend = Backend(error=AssertionError("model must not run"))
    assert member(journal(tmp_path, second_backend), 
        "coder", MESSAGES, data_name="ping_body", source_frame=FRAME) == output
    assert first_backend.calls == 1
    assert second_backend.calls == 0


def test_member_replay_rejects_changed_prompt(tmp_path, monkeypatch):
    monkeypatch.setattr(
        "minecraft_mod_ai.construction_implementation.construction_implementation_fingerprint",
        lambda: "test-fingerprint")
    member(journal(tmp_path, Backend()), 
        "coder", MESSAGES, data_name="ping_body", source_frame=FRAME)
    with pytest.raises(ValueError, match="CONSTRUCTION_INFERENCE_REPLAY_DRIFT"):
        member(journal(tmp_path, Backend()), 
            "coder", [{"role": "user", "content": "Different behavior"}],
            data_name="ping_body", source_frame=FRAME)


def test_failed_member_is_not_checkpointed(tmp_path, monkeypatch):
    monkeypatch.setattr(
        "minecraft_mod_ai.construction_implementation.construction_implementation_fingerprint",
        lambda: "test-fingerprint")
    first = journal(tmp_path, Backend(error=RuntimeError("degenerate output")))
    with pytest.raises(RuntimeError, match="degenerate output"):
        member(first, 
            "coder", MESSAGES, data_name="ping_body", source_frame=FRAME)
    second = Backend()
    assert "return;" in member(journal(tmp_path, second), 
        "coder", MESSAGES, data_name="ping_body", source_frame=FRAME)
    assert second.calls == 1


def test_failed_member_can_retry_on_the_same_journal_without_a_cursor_gap(tmp_path, monkeypatch):
    monkeypatch.setattr(
        "minecraft_mod_ai.construction_implementation.construction_implementation_fingerprint",
        lambda: "test-fingerprint")
    backend = Backend(error=RuntimeError("invalid model response"))
    current = journal(tmp_path, backend)
    with pytest.raises(RuntimeError, match="invalid model response"):
        member(current, "coder", MESSAGES, data_name="ping_body", source_frame=FRAME)
    backend.error = None
    assert "return;" in member(current, 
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


def test_typed_graph_rejection_does_not_publish_raw_source(tmp_path):
    class InvalidGraph(Backend):
        def generate_structured_data(self, *args, **kwargs):
            return {"nodes": [{"node_id": "bad", "op": "raw_java",
                               "typed_result": "void", "input_refs": [],
                               "attributes": {"source": "return;"}}]}
    current = journal(tmp_path, InvalidGraph())
    with pytest.raises(ValueError):
        member(current, "coder", MESSAGES, data_name="ping_body", source_frame=FRAME)
    assert current.rows == []
    assert "return;" in member(journal(tmp_path, Backend()), "coder", MESSAGES,
                               data_name="ping_body", source_frame=FRAME)



def test_metadata_key_order_after_reload_does_not_change_member_request_identity(tmp_path, monkeypatch):
    monkeypatch.setattr(
        "minecraft_mod_ai.construction_implementation.construction_implementation_fingerprint",
        lambda: "test-fingerprint")

    class MetadataBackend(Backend):
        def generate_structured_data(self, *args, **kwargs):
            if kwargs.get("data_name") == "metadata":
                return {"visibility": "public", "static": False, "return_type": "void"}
            return super().generate_structured_data(*args, **kwargs)

    parameters = {"type": "object"}
    first = journal(tmp_path, MetadataBackend())
    metadata = first.generate_structured_data(
        "coder", MESSAGES, data_name="metadata", parameters=parameters)
    expected = member(first, "coder", [{"role": "user", "content": json.dumps(metadata)}],
        data_name="ping_body", source_frame=FRAME)
    backend = MetadataBackend(error=AssertionError("completed member must replay"))
    second = journal(tmp_path, backend)
    reloaded = second.generate_structured_data(
        "coder", MESSAGES, data_name="metadata", parameters=parameters)
    assert list(metadata) != list(reloaded)  # Durable JSON is key-sorted.
    assert member(second, "coder", [{"role": "user", "content": json.dumps(reloaded)}],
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
    accepted = member(first, 
        "coder", MESSAGES, data_name="ping_body", source_frame=FRAME)
    assert member(stale, 
        "coder", MESSAGES, data_name="ping_body", source_frame=FRAME) == accepted
    assert stale_backend.calls == 0
    assert member(journal(tmp_path, Backend(error=AssertionError("replayed"))), 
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
    accepted = member(original, 
        "coder", MESSAGES, data_name="ping_body", source_frame=FRAME)
    original_bytes = original.path.read_bytes()

    class Degenerate:
        def generate_structured_data(self, *args, **kwargs):
            raise LlamaDegenerateOutputError("LLAMA_DEGENERATE_REPEATED_OUTPUT")

    failed = journal(tmp_path, Degenerate())
    assert member(failed, 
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
    assert member(retried, 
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


@pytest.mark.parametrize("schema,answer", [
    ({"type": "object", "properties": {"count": {"type": "integer", "minimum": 0, "maximum": 16}},
      "required": ["count"], "additionalProperties": False}, {"count": 3}),
    ({"type": "string", "enum": ["left", "right"]}, "right"),
    ({"type": "array", "items": {"type": "boolean"}, "maxItems": 3}, [True, False]),
])
def test_fixed_planner_template_uses_real_construction_journal(tmp_path, monkeypatch, schema, answer):
    from minecraft_mod_ai.fixed_template_generation import generate_fixed_template_value

    monkeypatch.setattr(
        "minecraft_mod_ai.construction_implementation.construction_implementation_fingerprint",
        lambda: "fixed-template-test")

    class Planner:
        calls = 0

        def generate_text(self, role, messages, **kwargs):
            self.calls += 1
            assert role == "planner"
            assert kwargs["response_format"] == "json"
            assert kwargs["response_schema"]
            assert kwargs["enable_tools"] is False
            return json.dumps(answer)

    backend = Planner()
    current = journal(tmp_path, backend)
    assert not hasattr(current, "generate_text")
    assert generate_fixed_template_value(current, "planner", MESSAGES,
                                         response_schema=schema) == answer
    assert backend.calls == 1
    replay = Planner()
    assert generate_fixed_template_value(journal(tmp_path, replay), "planner", MESSAGES,
                                         response_schema=schema) == answer
    assert replay.calls == 0
    with pytest.raises(ValueError, match="CONSTRUCTION_INFERENCE_REPLAY_DRIFT"):
        generate_fixed_template_value(journal(tmp_path, replay), "planner",
                                      [{"role": "user", "content": "different"}],
                                      response_schema=schema)
