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
