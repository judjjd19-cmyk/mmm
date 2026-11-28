from minecraft_mod_ai.host_callback_state_context import (
    typed_state_context_bindings, validate_typed_state_context_graph,
)
import pytest


def test_scoped_reader_requires_actual_callback_owner_context():
    world = ("State", "readState_quota", ("java.util.Map",))
    unsafe = ("State", "readState_quota", ())
    player = ("State", "readState_flag", ("java.util.Map",))
    global_ = ("State", "readState_limit", ())
    frame = {"host_callback_state_owners": {"quota": "world", "flag": "player", "limit": "global"},
             "host_callback_state_contexts": {"world": ("world", "dimension()")},
             "host_typed_state_context": "__mmmStateContext"}
    available, bound = typed_state_context_bindings({world, unsafe, player, global_}, frame)
    assert available == {world, global_}
    assert bound == {world: "__mmmStateContext"}
    frame["host_typed_state_context"] = None
    assert typed_state_context_bindings({world, global_}, frame) == ({global_}, {})


def test_state_call_cannot_compose_or_replace_owner_map():
    symbols = {"read": {"host_state_context_parameter": "ctx"}}
    call = {"node_id": "c", "op": "call", "attributes": {"symbol_ref": "read"}, "input_refs": ["p"]}
    param = {"node_id": "p", "op": "parameter", "attributes": {"name": "ctx"}, "typed_result": "java.util.Map"}
    validate_typed_state_context_graph([call, param], symbols)
    for bad in ({**param, "op": "call"}, {**param, "attributes": {"name": "other"}}):
        with pytest.raises(ValueError, match="CALLBACK_STATE_CONTEXT_OPERAND_DRIFT"):
            validate_typed_state_context_graph([call, bad], symbols)
    with pytest.raises(ValueError, match="CALLBACK_STATE_CONTEXT_REASSIGNMENT"):
        validate_typed_state_context_graph([call, param, {"node_id": "a", "op": "assign", "input_refs": ["p", "q"]}], symbols)
