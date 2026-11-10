"""Content discovery splits only after exact model token exhaustion."""

import pytest

from minecraft_mod_ai.content_design_graph import (
    SlotFillError, _author_content_entity_records,
)
from minecraft_mod_ai.llama_finish_reason_contract import (
    CONTEXT_PRESSURE, OUTPUT_EXHAUSTED, LlamaCompletionBoundaryError,
)


def _rows(n):
    return [{"source_id": f"source_{i}", "purpose": f"ore variant {i}"} for i in range(n)]


def test_exact_context_boundary_splits_every_source_once():
    source = _rows(17)
    calls = []

    def generate(identifier, context):
        assert identifier == "design/content_entity"
        rows = context["source_records"]
        calls.append(([r["source_id"] for r in rows], context["minimum_entity_count"]))
        if len(rows) > 2:
            raise LlamaCompletionBoundaryError("active llama context limit", kind=CONTEXT_PRESSURE)
        return [
            {"entity_id": r["source_id"], "kind": "item", "role": r["purpose"]}
            for r in rows
        ]

    context = {"requirement": "mine 17 varieties of ore", "source_records": source,
               "minimum_entity_count": 1}
    result = _author_content_entity_records(generate, context)
    assert [r["entity_id"] for r in result] == [r["source_id"] for r in source]
    assert context["source_records"] == source
    assert len(calls) > 1
    assert all(minimum == 0 for ids, minimum in calls[1:])


def test_large_context_is_not_rejected_by_arbitrary_byte_guard():
    ctx = {"requirement": "x" * 100_000, "source_records": _rows(1)}
    called = []
    def generate(_identifier, context):
        called.append(context)
        return [{"entity_id": "ore", "kind": "item", "role": "mine ore"}]
    assert _author_content_entity_records(generate, ctx)[0]["entity_id"] == "ore"
    assert called == [ctx]


def test_output_exhaustion_and_semantic_errors_do_not_trigger_replanning():
    def wrong_boundary(*_args):
        raise LlamaCompletionBoundaryError("not a context error", kind=OUTPUT_EXHAUSTED)
    with pytest.raises(LlamaCompletionBoundaryError):
        _author_content_entity_records(wrong_boundary, {"source_records": _rows(3)})

    def other_error(*_args):
        raise RuntimeError("semantic contract broken")
    with pytest.raises(RuntimeError, match="semantic contract broken"):
        _author_content_entity_records(other_error, {"source_records": _rows(3)})


def test_single_indivisible_source_gives_explicit_context_error():
    def overflow(*_args):
        raise LlamaCompletionBoundaryError("too large", kind=CONTEXT_PRESSURE)
    with pytest.raises(SlotFillError, match="CONTEXT_INDIVISIBLE"):
        _author_content_entity_records(overflow, {"source_records": _rows(1)})


def test_distinct_source_semantics_are_not_deduped_by_id_only():
    def generate(_identifier, _context):
        return [
            {"entity_id": "ore", "kind": "item", "role": "item for trading"},
            {"entity_id": "ore", "kind": "item", "role": "item for equipment"},
        ]
    assert len(_author_content_entity_records(generate, {})) == 2


def test_requirement_minimum_checked_after_all_partitions():
    def generate(_identifier, context):
        if len(context["source_records"]) > 1:
            raise LlamaCompletionBoundaryError("needs split", kind=CONTEXT_PRESSURE)
        return []
    with pytest.raises(SlotFillError, match="MINIMUM_UNRESOLVED"):
        _author_content_entity_records(generate, {
            "source_records": _rows(5), "minimum_entity_count": 1,
        })


def test_large_source_list_is_transport_paged_before_cardinality_can_cap_it():
    rows = _rows(70)
    accepted = []
    def generate(_identifier, context):
        source = context["source_records"]
        assert 1 <= len(source) <= 8
        accepted.extend(r["source_id"] for r in source)
        return [{"entity_id": r["source_id"], "kind": "item", "role": r["purpose"]}
                for r in source]
    result = _author_content_entity_records(generate, {
        "source_records": rows, "minimum_entity_count": 1,
    })
    assert len(result) == len(rows)
    assert accepted == [row["source_id"] for row in rows]


def test_model_content_context_does_not_duplicate_original_user_request():
    from minecraft_mod_ai.content_design_graph import _content_entity_model_context

    source = {
        "requirement": "Create precisely the source-authored recipe assets",
        "source_records": [{"kind": "item", "purpose": "recipe output"}],
        "design_context": {
            "requested_prompt": "the full multi-feature source " * 10_000,
            "source_section": "resources_and_ui",
            "source_concern": "assets",
            "gameplay_record": {"activation": "craft item"},
        },
    }
    scoped = _content_entity_model_context(source)
    assert scoped["source_records"] == source["source_records"]
    assert scoped["requirement"] == source["requirement"]
    assert scoped["design_context"]["gameplay_record"] == source["design_context"]["gameplay_record"]
    assert "requested_prompt" not in scoped["design_context"]
    assert source["design_context"]["requested_prompt"].startswith("the full")


def test_many_source_owned_interactions_can_be_handled_by_existing_runtime_owner():
    """The production (11) failure: both source partitions elect zero NEW entities.

    Count zero does not erase interaction requirements: source records are
    retained by the content catalog and must be implemented downstream.
    """
    original = _rows(19)
    examined = []
    def identify(identifier, context):
        assert identifier == "design/content_entity"
        assert context["minimum_entity_count"] == 0
        examined.extend(row["source_id"] for row in context["source_records"])
        return []
    result = _author_content_entity_records(identify, {
        "requirement_id": "interaction_source_123",
        "requirement": "Update a bound runtime owner when its event fires",
        "coverage_ref": "resources_and_ui.interactions",
        "minimum_entity_count": 0,
        "source_records": original,
    })
    assert result == []
    assert examined == [row["source_id"] for row in original]


def test_explicit_minimum_still_fails_when_no_authorized_content_identity():
    """Do not weaken an independently proven positive entity obligation."""
    sources = _rows(23)
    examined = []
    def no_entity(identifier, context):
        examined.extend(x["source_id"] for x in context["source_records"])
        return []
    with pytest.raises(SlotFillError, match="CONTENT_ENTITY_MINIMUM_UNRESOLVED"):
        _author_content_entity_records(no_entity, {
            "source_records": sources, "minimum_entity_count": 1,
        })
    assert examined == [row["source_id"] for row in sources]
