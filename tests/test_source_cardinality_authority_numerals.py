"""Cardinality is independent of wording, numerals and total source length."""
import pytest
from jsonschema import Draft202012Validator
from minecraft_mod_ai.model_output_atomicity_contract import effective_model_transport_schema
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
    Draft202012Validator(schema).validate(count)
    wire = effective_model_transport_schema(schema)
    Draft202012Validator(wire).validate(str(count))


def test_record_count_uses_the_integer_codec_instead_of_open_text():
    wire = effective_model_transport_schema(source_record_count_schema())
    assert "x-mmm-token-budgeted-text" not in wire
    assert not Draft202012Validator(wire).is_valid("1234" * 1024)


@pytest.mark.parametrize("count", [-1, True, 1.5, "5"])
def test_invalid_counts_rejected(count):
    with pytest.raises(ValueError, match="SOURCE_RECORD_COUNT_INVALID"):
        validate_source_record_total("Create crops.", count)
