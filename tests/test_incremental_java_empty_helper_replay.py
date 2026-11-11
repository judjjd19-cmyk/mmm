"""Regressions for empty helper acceptance and generated-call progress.

These checks are feature-independent: no seasonal-calendar special cases.
"""
from __future__ import annotations

from types import SimpleNamespace

from minecraft_mod_ai.incremental_java_author import IncrementalJavaBuilder
from minecraft_mod_ai.incremental_java_dependency_guard import selectable_generated_call
from test_incremental_java_recovery import _builder


def test_nonvoid_helper_cannot_complete_without_authoring_a_body(monkeypatch):
    from minecraft_mod_ai import incremental_java_operations

    builder = _builder(None)
    member = builder.member
    member.pop("registrar", None)
    member["metadata"]["return_type"] = "int"
    member["body"] = []

    class Coder:
        def generate_structured_data(self, role, messages, *, data_name, parameters):
            assert data_name.endswith("_kind")
            assert "complete" not in parameters["properties"]["op"]["enum"]
            return {"op": "return"}

    monkeypatch.setattr(incremental_java_operations, "author_operation",
        lambda b, op: {"id": b.allocate("n"), "op": op, "value": "1"})
    builder.router = Coder()
    body = builder.author_block(member, builder.scope, [], body=member["body"])
    assert body == member["body"]
    assert len(body) == 1 and body[0]["op"] == "return"


def test_empty_completed_nonvoid_helper_is_not_selectable():
    helper = {"id": "m2", "kind": "method", "owner": "Feature",
              "name": "compute", "implementation_status": "complete",
              "metadata": {"return_type": "int", "parameters": []},
              "body": []}
    caller = {"id": "m1", "kind": "method", "owner": "Feature",
              "name": "listener", "implementation_status": "authoring",
              "metadata": {"return_type": "int", "parameters": []}, "body": []}
    builder = SimpleNamespace(member=caller, program={"members": [caller, helper]})
    candidate = {"id": "m2", "kind": "METHOD", "owner": "Feature",
                 "name": "compute", "return_type": "int", "parameters": []}
    assert not selectable_generated_call(builder, candidate)
    helper["body"] = [{"id": "n1", "op": "return", "value": "1"}]
    assert selectable_generated_call(builder, candidate)


def test_call_to_empty_helper_does_not_claim_semantic_progress():
    builder = _builder(None)
    member = builder.member
    helper = {"id": "m2", "kind": "method", "owner": member["owner"],
              "name": "emptyHelper", "implementation_status": "complete",
              "metadata": {"return_type": "int", "parameters": []},
              "body": []}
    builder.program["members"].append(helper)
    call = {"id": "n1", "op": "call", "receiver": "this",
            "method": "emptyHelper", "target_member_id": "m2",
            "arguments": [], "result_type": "int", "name": "mmmValue1"}
    builder._record_operation_progress(member, call, builder.scope)
    assert builder._progress_epoch.get(member["id"], 0) == 0
    assert builder._nonprogress_choices[member["id"]] == 1
    helper["body"] = [{"id": "n2", "op": "assign",
                       "target": "this.worldState", "value": "1"}]
    builder._record_operation_progress(member, call, builder.scope)
    assert builder._progress_epoch.get(member["id"], 0) == 1
    assert builder._nonprogress_choices[member["id"]] == 0


def test_generated_return_only_helper_does_not_certify_world_mutation():
    from minecraft_mod_ai.incremental_java_author import _member_has_potential_effect

    helper = {"id": "m2", "kind": "method", "owner": "Feature",
              "metadata": {"return_type": "int"}, "body": [
                  {"id": "n1", "op": "return", "value": "0"}]}
    entrypoint = {"id": "m1", "kind": "method", "registrar": True,
                  "metadata": {"return_type": "void"}, "body": [
                      {"id": "n2", "op": "call", "target_member_id": "m2"}]}
    program = {"members": [entrypoint, helper]}
    assert not _member_has_potential_effect(entrypoint, program=program)


def test_source_ui_action_requires_more_than_success_return_code():
    from minecraft_mod_ai.incremental_java_author import _member_has_potential_effect

    action = {"id": "m1", "kind": "method", "metadata": {"return_type": "int"},
              "event": {"source_ui_record": {"server_action": {"intent": "Trade resources", "inputs": []}}},
              "body": [{"id": "n1", "op": "return", "value": "1"}]}
    assert not _member_has_potential_effect(action, program={"members": [action]})
    action["body"].insert(0, {"id": "n2", "op": "assign",
                               "target": "this.balance", "value": "5"})
    assert _member_has_potential_effect(action, program={"members": [action]})


def test_native_boolean_event_decision_is_not_discarded():
    from minecraft_mod_ai.incremental_java_author import _member_has_potential_effect

    veto = {"id": "m1", "kind": "method", "event": {"event_id": "world#canAct"},
            "metadata": {"return_type": "boolean"},
            "body": [{"id": "n1", "op": "return", "value": "false"}]}
    assert _member_has_potential_effect(veto, program={"members": [veto]})
