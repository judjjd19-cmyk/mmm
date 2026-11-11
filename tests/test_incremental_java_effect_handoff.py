"""Generalized regression tests for effectful work, resume and source admission."""
from __future__ import annotations

from types import SimpleNamespace

from minecraft_mod_ai.incremental_java_author import IncrementalJavaBuilder
from minecraft_mod_ai.incremental_java_dependency_guard import selectable_generated_call
from minecraft_mod_ai.incremental_java_model import method_metadata
from test_incremental_java_recovery import _builder


def _method(identity, *, status="complete", body=(), return_type="void"):
    return {"id": identity, "kind": "method", "name": "helper" + identity,
            "owner": "Feature", "metadata": method_metadata(return_type),
            "implementation_status": status, "body": list(body)}


def test_inert_completed_helper_not_available_for_statement_effect():
    caller = _method("m1", status="authoring")
    inert = _method("m2", body=[{"id": "n1", "op": "return", "value": ""}])
    b = SimpleNamespace(member=caller, program={"members": [caller, inert]})
    selected = {"id": "m2", "kind": "METHOD", "name": inert["name"],
                "owner": "Feature", **inert["metadata"]}
    assert selectable_generated_call(b, selected)
    assert not selectable_generated_call(b, selected, require_effect=True)
    inert["body"] = [{"id": "n2", "op": "assign",
                      "target": "this.progress", "value": "1"}]
    assert selectable_generated_call(b, selected, require_effect=True)


def test_pure_value_helper_remains_callable_but_not_a_world_effect():
    caller = _method("m1", status="authoring")
    pure = _method("m2", return_type="int",
                   body=[{"id": "n1", "op": "return", "value": "42"}])
    b = SimpleNamespace(member=caller, program={"members": [caller, pure]})
    row = {"id": "m2", "kind": "METHOD", "owner": "Feature", "name": pure["name"],
           **pure["metadata"]}
    assert selectable_generated_call(b, row)
    assert not selectable_generated_call(b, row, require_effect=True)


def test_unimplemented_forward_declaration_cannot_count_as_effect():
    caller = _method("m1", status="authoring")
    pending = _method("m2", status="pending")
    b = SimpleNamespace(member=caller, program={"members": [caller, pending]})
    row = {"id": "m2", "kind": "METHOD", "owner": "Feature", "name": pending["name"],
           **pending["metadata"]}
    assert selectable_generated_call(b, row)
    # Forward calls remain representable. They are checked after the pending
    # helper has been implemented; they do not prove progress themselves.
    assert selectable_generated_call(b, row, require_effect=True)


def test_old_checkpoint_reopens_inert_void_method(monkeypatch):
    from minecraft_mod_ai import source_ui_callback_authoring as callbacks
    monkeypatch.setattr(callbacks, "seed_source_ui_callbacks", lambda *a, **k: None)
    inert = _method("m2", status="complete")
    effectful = _method("m3", status="complete",
                        body=[{"id": "n1", "op": "assign", "target": "this.value",
                               "value": "4"}])
    program = {"schema": "mmm/incremental-java-v1", "package": "demo",
               "class_name": "Feature", "members": [inert, effectful]}
    b = IncrementalJavaBuilder(None, {}, [], {"incremental_state": {"api": object()}},
                               [{"intent": "any"}], program=program, resume_partial=True)
    assert [m["id"] for m in b.pending] == ["m2"]
    assert next(m for m in b.program["members"] if m["id"] == "m3")["implementation_status"] == "complete"


def test_stalled_statement_does_not_remove_effect_construction_operations():
    from minecraft_mod_ai.incremental_java_schema import operation_options
    options = operation_options(
        {"id": "m1", "kind": "method"}, {"loop_depth": 0, "switch_depth": 0},
        [], set())
    assert {"field", "method", "if", "assign", "register"} <= set(options)


def test_repeated_call_does_not_reset_progress_watchdog(monkeypatch):
    import pytest
    from minecraft_mod_ai import incremental_java_operations as operations

    class Repeater:
        def generate_structured_data(self, _role, _messages, *, data_name, parameters):
            options = parameters["properties"]["op"]["enum"]
            return {"op": "call" if "call" in options else options[0]}

    b = _builder(Repeater())
    member = b.member
    def repeated(_builder, _operation):
        return {"id": _builder.allocate("n"), "op": "call",
                "receiver": "world", "method": "setBlock",
                "arguments": ["position", "state"]}
    monkeypatch.setattr(operations, "author_operation", repeated)
    with pytest.raises(RuntimeError, match="INCREMENTAL_JAVA_NO_SEMANTIC_PROGRESS"):
        b.author_block(member, b.scope, [], body=member.setdefault("body", []))
    calls = [n for n in member["body"] if n.get("op") == "call"]
    # Keep semantically possible repeat calls rather than silently erasing
    # gameplay effects. Repetitions do not reset the progress watchdog.
    assert len(calls) > 1
    assert b._progress_epoch.get(member["id"], 0) == 1


def test_generated_selection_filters_inert_statement_helpers(monkeypatch):
    from minecraft_mod_ai.incremental_java_values_members import _generated_page
    from minecraft_mod_ai.incremental_java_values_model import JavaReceiver
    from minecraft_mod_ai import incremental_java_values_members as member_module

    caller = _method("m1", status="authoring")
    inert = _method("m2", status="complete")
    active = _method("m3", status="complete",
                     body=[{"id": "n1", "op": "assign",
                            "target": "this.progress", "value": "1"}])
    b = SimpleNamespace(member=caller, program={"members": [caller, inert, active]})
    monkeypatch.setattr(member_module, "_generated", lambda _b, _owner, _kind: [
        {"id": m["id"], "kind": "METHOD", "owner": m["owner"],
         "name": m["name"], **m["metadata"]}
        for m in (inert, active)])
    chosen, total = _generated_page(
        b, JavaReceiver("this", "Feature"), "METHOD", "", 0,
        {"nonvoid": False, "writable": False, "require_effect": True})
    assert total == 1
    assert list(chosen) == ["m3"]


def test_resumed_call_graph_processes_dependencies_first():
    from minecraft_mod_ai.incremental_java_author import _pending_dependencies_first
    from collections import deque

    caller = _method("m1", status="pending",
                     body=[{"id": "n1", "op": "call", "target_member_id": "m2"}])
    child = _method("m2", status="pending")
    unrelated = _method("m3", status="pending")
    arranged = _pending_dependencies_first(
        {"members": [caller, child, unrelated]}, deque([caller, child, unrelated]))
    assert [m["id"] for m in arranged] == ["m2", "m1", "m3"]


def test_unreachable_state_write_after_return_is_not_effect():
    from minecraft_mod_ai.incremental_java_author import _member_has_potential_effect

    dead = _method("m2", body=[
        {"id": "n1", "op": "return", "value": ""},
        {"id": "n2", "op": "assign", "target": "this.progress", "value": "1"},
    ])
    assert not _member_has_potential_effect(dead, program={"members": [dead]})
    dead["body"] = [
        {"id": "n3", "op": "if", "condition": "conditional",
         "body": [{"id": "n4", "op": "return", "value": ""}], "otherwise": []},
        {"id": "n5", "op": "assign", "target": "this.progress", "value": "1"},
    ]
    assert _member_has_potential_effect(dead, program={"members": [dead]})


def test_indexed_alias_of_inert_generated_helper_cannot_bypass_effect_gate():
    caller = _method("m1", status="authoring")
    inert = _method("m2", status="complete")
    b = SimpleNamespace(member=caller, program={"members": [caller, inert]})
    # No host id: the symbol was discovered through the external API index.
    alias = {"kind": "METHOD", "owner": "Feature", "name": inert["name"],
             "parameters": [], "return_type": "void"}
    assert not selectable_generated_call(b, alias, require_effect=True)
    assert selectable_generated_call(b, alias, require_effect=False)
    inert["body"] = [{"id": "n4", "op": "assign",
                      "target": "this.progress", "value": "4"}]
    assert selectable_generated_call(b, alias, require_effect=True)


def test_end_to_end_effect_path_requires_reachable_leaf_action():
    from minecraft_mod_ai.incremental_java_author import _assert_live_behavior_entrypoints

    registration = _method("m1", body=[
        {"id": "n1", "op": "register", "handler": "listener"}])
    registration["registrar"] = True
    listener = _method("m2", body=[
        {"id": "n2", "op": "call", "target_member_id": "m3"}])
    listener["event"] = {"event_id": "sample.Events#ACTION"}
    leaf = _method("m3", body=[
        {"id": "n3", "op": "return", "value": ""},
        {"id": "n4", "op": "assign", "target": "this.progress", "value": "1"}])
    program = {"members": [registration, listener, leaf]}
    import pytest
    with pytest.raises(RuntimeError, match="NO_OBSERVABLE_ACTION"):
        _assert_live_behavior_entrypoints(program)
    leaf["body"] = [{"id": "n5", "op": "assign",
                     "target": "this.progress", "value": "1"}]
    _assert_live_behavior_entrypoints(program)


def test_compiler_repair_does_not_mutate_existing_candidate_source(monkeypatch):
    from minecraft_mod_ai import source_ui_callback_authoring as callbacks
    monkeypatch.setattr(callbacks, "seed_source_ui_callbacks", lambda *a, **k: None)

    old = _method("m2", status="complete", body=[
        {"id": "n1", "op": "return", "value": ""}])
    program = {"schema": "mmm/incremental-java-v1", "package": "demo",
               "class_name": "Feature", "members": [old]}
    context = {"incremental_state": {"api": object()}}
    b = IncrementalJavaBuilder(None, {}, [], context,
                               [{"intent": "any"}], program=program)
    retained = b.program["members"][0]
    assert retained["body"] == old["body"]
    assert retained["implementation_status"] == "complete"
    assert not b.pending

    resumed = IncrementalJavaBuilder(None, {}, [], context,
                                     [{"intent": "any"}], program=program,
                                     resume_partial=True)
    assert [m["id"] for m in resumed.pending] == ["m2"]
    assert resumed.program["members"][0]["body"] == []
    assert program["members"][0]["body"] == old["body"]


def test_void_method_cannot_exit_through_noop_return(monkeypatch):
    import pytest
    from jsonschema import ValidationError

    class ReturningCoder:
        def generate_structured_data(self, _role, _messages, *, data_name, parameters):
            assert data_name.endswith("_kind")
            options = parameters["properties"]["op"]["enum"]
            assert "complete" not in options
            assert "return" not in options
            return {"op": "return"}

    b = _builder(ReturningCoder())
    member = b.member
    with pytest.raises(ValidationError):
        b.author_block(member, b.scope, [], body=member.setdefault("body", []))
    assert member["body"] == []


def test_two_identical_nonidempotent_writes_are_preserved():
    b = _builder(None)
    member = b.member
    first = {"id": "n1", "op": "assign", "target": "this.counter",
             "operator": "+=", "value": "1"}
    second = {"id": "n2", "op": "assign", "target": "this.counter",
              "operator": "+=", "value": "1"}
    assert b._record_operation_progress(member, first, b.scope)
    assert b._record_operation_progress(member, second, b.scope)
    assert b._progress_epoch[member["id"]] == 1
    assert b._nonprogress_choices[member["id"]] == 1


def test_impossible_if_branch_cannot_certify_a_world_effect():
    from minecraft_mod_ai.incremental_java_author import _member_has_potential_effect
    member = _method("m1", body=[{
        "id": "n1", "op": "if", "condition": "false",
        "body": [{"id": "n2", "op": "assign",
                  "target": "this.value", "value": "1"}],
        "otherwise": [],
    }])
    assert not _member_has_potential_effect(member, program={"members": [member]})
    member["body"][0]["condition"] = "true"
    assert _member_has_potential_effect(member, program={"members": [member]})
