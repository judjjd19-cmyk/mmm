"""Unrelated source numbers are not evidence of unbounded record counts."""
import pytest

from minecraft_mod_ai.source_cardinality_authority import (
    source_owned_record_limit, validate_source_record_total,
)


@pytest.mark.parametrize("text", [
    "Give one item. Configuration serial number 900.",
    "Give one item. Configuration serial number 1023.",
    "Give one item. World height 600.",
    "Give one item. Model revision 1000.",
])
def test_unrelated_original_number_cannot_authorize_many_more_jobs(text):
    assert source_owned_record_limit(text) < 512
    with pytest.raises(ValueError, match="SOURCE_RECORD_WORK_EXCEEDS_ORIGINAL_SOURCE"):
        validate_source_record_total(text, 512, existing_count=1)


def test_more_original_concepts_allow_more_work_without_using_a_scalar_number():
    small = "Give one item."
    large = (
        "Create a sword, shield, inventory, progress dialog, crafting recipe, "
        "sleep system, warp gate, sprint, and player stamina mechanic."
    )
    assert source_owned_record_limit(large) > source_owned_record_limit(small)


def test_exact_small_bounded_batch_remains_accepted():
    text = "Create an original player item and register it in the game."
    assert validate_source_record_total(text, 2, existing_count=1) == 2
