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
