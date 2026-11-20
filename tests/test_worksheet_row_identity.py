"""Small-model duplicate transport regressions, with no live model dependency."""
import pytest
from minecraft_mod_ai.worksheet_row_identity import compact_identical_completed_rows


def test_three_repeated_multi_field_records_compact_transactionally():
    rows = [{"requirement": "same", "verified_symbol": "same", "evidence_ref": "same"} for _ in range(3)]
    pages = [(1, {"target_bindings": [{"requirement": "same"} for _ in range(3)]}),
             (2, {"target_bindings": [{"verified_symbol": "same"} for _ in range(3)]}),
             (3, {"target_bindings": [{"evidence_ref": "same"} for _ in range(3)]})]
    compact, projected, removed = compact_identical_completed_rows(
        "target_bindings", rows, pages,
        required_fields=("requirement", "verified_symbol", "evidence_ref"),
    )
    assert removed == 2
    assert len(compact) == 1
    assert all(len(v["target_bindings"]) == 1 for _, v in projected)
    assert len(pages[0][1]["target_bindings"]) == 3


def test_shared_evidence_not_confused_with_duplicate_unique_operations():
    rows = [{"rule": "plant crop", "source_id": "same"},
            {"rule": "harvest crop", "source_id": "same"}]
    pages = [(1, {"operations": [{"rule": row["rule"]} for row in rows]}),
             (2, {"operations": [{"source_id": "same"} for _ in rows]})]
    compact, projected, removed = compact_identical_completed_rows(
        "operations", rows, pages, required_fields=("rule", "source_id"),
    )
    assert removed == 0
    assert len(compact) == 2
    assert all(len(value["operations"]) == 2 for _, value in projected)


@pytest.mark.parametrize("records,pages", [
    ([{"rule": "only"}], [(1, {"operations": [{"rule": "only"}, {"rule": "extra"}]})]),
    ([{"rule": "only"}, {}], [(1, {"operations": [{"rule": "only"}, {}]})]),
])
def test_incomplete_or_misaligned_rows_are_rejected(records, pages):
    with pytest.raises(ValueError, match="WORKSHEET_ROW_IDENTITY_"):
        compact_identical_completed_rows(
            "operations", records, pages, required_fields=("rule",),
        )


def test_no_rows_no_duplicate_and_no_partial_mutation():
    rows, pages, removed = compact_identical_completed_rows(
        "operations", [], [(1, {"operations": []})], required_fields=("rule",),
    )
    assert rows == [] and pages == [(1, {"operations": []})] and removed == 0


def test_many_records_are_neither_page_capped_nor_reordered():
    size = 1027
    rows = [{"action": f"action_{i}", "shared_source": "one user request"}
            for i in range(size)]
    pages = [(1, {"operations": [{"action": row["action"]} for row in rows]}),
             (2, {"operations": [{"shared_source": row["shared_source"]}
                                  for row in rows]})]
    retained, result_pages, removed = compact_identical_completed_rows(
        "operations", rows, pages,
        required_fields=("action", "shared_source"),
    )
    assert removed == 0 and len(retained) == size
    assert retained[0]["action"] == "action_0"
    assert retained[-1]["action"] == f"action_{size-1}"
    assert len(result_pages[0][1]["operations"]) == size


def test_partial_duplicate_subsets_preserve_first_occurrence_order():
    actions = ["a", "a", "b", "c", "b", "d", "d", "e"]
    rows = [{"action": action, "source": "shared"} for action in actions]
    pages = [(1, {"ops": [{"action": action} for action in actions]}),
             (2, {"ops": [{"source": "shared"} for action in actions]})]
    kept, result_pages, removed = compact_identical_completed_rows(
        "ops", rows, pages, required_fields=("action", "source"),
    )
    assert removed == 3
    assert [r["action"] for r in kept] == ["a", "b", "c", "d", "e"]
    assert [r["action"] for r in result_pages[0][1]["ops"]] == ["a", "b", "c", "d", "e"]


def test_partial_shared_source_page_does_not_deduplicate_before_completion():
    # A single field is shared, but the eventual records have distinct actions.
    rows = [{"action": "plant", "source": "one request"},
            {"action": "harvest", "source": "one request"}]
    pages = [(1, {"ops": [{"source": "one request"}, {"source": "one request"}]}),
             (2, {"ops": [{"action": "plant"}, {"action": "harvest"}]})]
    compact, page_results, removed = compact_identical_completed_rows(
        "ops", rows, pages, required_fields=("action", "source"),
    )
    assert removed == 0
    assert len(compact) == 2
    assert all(len(value["ops"]) == 2 for _, value in page_results)

def test_repair_row_slot_distinguishes_duplicate_edges_but_not_identical_rows():
    from minecraft_mod_ai.worksheet_row_identity import (
        semantic_repair_row_scope, assert_repaired_row_is_distinct,
    )
    rows = [
        {"caller": "Farmer", "callee": "Service", "contract": "A" * 512},
        {"caller": "Farmer", "callee": "Service",
         "contract": "The farmer cooks crops."},
    ]
    siblings = [{"caller": "Farmer", "callee": "Service"}] * 2
    proof = semantic_repair_row_scope(
        rows, row_index=0, field="contract", accepted_siblings=siblings,
        transport_bounds={"contract": 512},
    )
    assert proof["record_slot"] == 0
    assert proof["draft_locator_not_source_evidence"] == "A" * 120
    assert len(proof["other_same_sibling_slots_not_source_evidence"]) == 1
    assert_repaired_row_is_distinct(
        rows, row_index=0, field="contract", candidate="Enable farm planting.",
    )
    with pytest.raises(ValueError, match="REPAIR_DUPLICATE_RESULT"):
        assert_repaired_row_is_distinct(
            rows, row_index=0, field="contract",
            candidate="The farmer cooks crops.",
        )
    with pytest.raises(ValueError, match="REPAIR_AMBIGUOUS"):
        semantic_repair_row_scope(
            [rows[0], rows[0]], row_index=0, field="contract",
            accepted_siblings=siblings,
        )

def test_repair_rejects_multiple_decoder_capped_fields_with_shared_edges():
    from minecraft_mod_ai.worksheet_row_identity import semantic_repair_row_scope
    rows = [
        {"owner": "same", "contract": "A" * 160},
        {"owner": "same", "contract": "B" * 160},
    ]
    with pytest.raises(ValueError, match="REPAIR_AMBIGUOUS_PEER"):
        semantic_repair_row_scope(
            rows, row_index=0, field="contract",
            accepted_siblings=[{"owner": "same"}] * 2,
            transport_bounds={"contract": 160},
        )
