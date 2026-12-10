"""Guard the production regression: 484405 API candidates, 241 reads, zero nodes."""
from __future__ import annotations

import pytest
from jsonschema import Draft202012Validator

from minecraft_mod_ai.construction_operation_choices import (
    operation_context_branches,
    operation_next_schema,
)
from minecraft_mod_ai.construction_state import ConstructionState, PAGE_SIZE


def _state():
    state = ConstructionState({}, "example.Owner", "src/main/java/example/Owner.java")
    state.enter("operation_graph")
    state.selection_goal = {
        "node_id": "operation_0",
        "purpose": "Register an entity",
        "excluded_operations": [],
    }
    return state


def _actions(branches):
    return {
        action
        for branch in branches
        for action in (
            [branch["properties"]["action"]["const"]]
            if "const" in branch["properties"].get("action", {})
            else branch["properties"].get("action", {}).get("enum", [])
        )
    }


def test_operation_selection_does_not_page_global_symbols():
    state = _state()
    branches = operation_context_branches(
        state, nodes=[], source_units={}, pinned_source="", api_resolution=False,
    )
    assert not _actions(branches) & {"symbols", "more_symbols", "scopes"}
    # API navigation is allowed only once a typed operation was selected.
    bind_branches = operation_context_branches(
        state, nodes=[], source_units={}, pinned_source="", api_resolution=True,
    )
    assert "symbols" in _actions(bind_branches)


def test_operation_evidence_cannot_replay_consumed_queries_or_declaration_pages():
    state = _state()
    for offset in range(6):
        state.requests.add(("symbols", f"symbol_{offset}", 0))
    state.lookup_declarations(0)
    branches = operation_context_branches(
        state, nodes=[], source_units={}, pinned_source="", api_resolution=True,
    )
    assert "declarations" not in _actions(branches)
    symbol_schema = next(row for row in branches if "symbols" in _actions([row]))
    validator = Draft202012Validator(symbol_schema)
    for term in ("symbol_0", "SyMbOl_5"):
        assert not validator.is_valid({"action": "symbols", "query": term})
    assert validator.is_valid({"action": "symbols", "query": "new_unread_api"})


def test_reconsider_clears_search_window_without_losing_slot_exclusions():
    state = _state()
    state.requests.add(("symbols", "example", 0))
    state.symbol_goal = "old_query"
    state.selection_goal["excluded_operations"].append("call")
    state.operation_goal = {
        "action": "call", "node_id": "operation_0", "purpose": "Register an entity",
    }
    state.reconsider_operation()
    assert not state.requests
    assert state.symbol_goal is None
    assert state.operation_goal is None
    assert state.selection_goal["excluded_operations"] == ["call"]
    restored = _state()
    restored.restore(state.export())
    assert restored.selection_goal == state.selection_goal


def test_rejected_operation_not_offered_again_for_same_slot():
    state = _state()
    state.selection_goal["excluded_operations"] = ["call", "new"]
    member = {
        "kind": "METHOD", "owner": "example.Owner",
        "name": "registerAlien", "return_type": "void",
        "static": True, "parameters": [],
    }
    schema = operation_next_schema(state, nodes=[], declaration=member, can_complete=False)
    actions = _actions(schema["oneOf"])
    assert "call" not in actions
    assert "new" not in actions
    assert "return" in actions


def test_active_revision_cannot_reselect_identical_revision_forever():
    state = _state()
    state.selection_goal['revising'] = True
    state.validation_observation = {'status': 'rejected'}
    member = {
        'kind': 'METHOD', 'owner': 'example.Owner',
        'name': 'registerAlien', 'return_type': 'void',
        'static': True, 'parameters': [],
    }
    node = {'node_id': 'operation_0', 'op': 'return',
            'typed_result': 'void', 'input_refs': [], 'attributes': {}}
    schema = operation_next_schema(state, nodes=[node], declaration=member, can_complete=False)
    assert 'revise_node' not in _actions(schema['oneOf'])
    assert 'call' in _actions(schema['oneOf'])


def test_memory_navigation_requires_recall_before_revisiting_directory_again():
    state = _state()
    state.operation_reads = 6
    saved = state.export()
    restored = _state()
    restored.restore(saved)
    assert restored.operation_reads == 6
    restored.reconsider_operation()
    assert restored.operation_reads == 0

    memory = state.memory
    memory.remember("source", "declared-source", 0, {
        "source": [{"signature": f"record_{i}"} for i in range(PAGE_SIZE * 3)],
    })
    def visible():
        return operation_context_branches(
            state, nodes=[], source_units={}, pinned_source="", api_resolution=True,
        )
    memory.select_index(PAGE_SIZE)
    memory.select_index(0)
    memory.select_index(PAGE_SIZE)
    assert "memory_index" not in _actions(visible())
    assert "recall" in _actions(visible())
    with pytest.raises(ValueError, match="CONSTRUCTION_MEMORY_INDEX_INVALID"):
        memory.select_index(0)
    record = next(row["evidence_id"] for row in memory.catalogue()["records"] if not row["active"])
    memory.recall(record)
    assert "memory_index" in _actions(visible())
    assert memory.records[record]["record"]["signature"] == f"record_{PAGE_SIZE}"
