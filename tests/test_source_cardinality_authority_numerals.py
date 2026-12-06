"""Cardinality is independent of wording, numerals and total source length."""
import pytest
from jsonschema import Draft202012Validator
from minecraft_mod_ai.source_cardinality_authority import (
    source_record_count_schema, validate_source_record_total,
)


@pytest.mark.parametrize("text", [
    "Create seasonal crops.",
    "Give one item. Configuration serial number 900.",
    "작물을 계절에 맞게 재배.",
])
@pytest.mark.parametrize("count", [0, 15, 60, 512, 1025, 10000])
def test_semantic_counts_are_not_capped_by_source_length(text, count):
    assert validate_source_record_total(text, count, existing_count=1) == count
    schema = source_record_count_schema()
    assert "maxLength" not in schema
    Draft202012Validator(schema).validate(str(count))


@pytest.mark.parametrize("count", [-1, True, 1.5, "5"])
def test_invalid_counts_rejected(count):
    with pytest.raises(ValueError, match="SOURCE_RECORD_COUNT_INVALID"):
        validate_source_record_total("Create crops.", count)
