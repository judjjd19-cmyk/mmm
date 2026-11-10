"""Semantic state-transfer source gate: never infer copying from a worksheet."""
from __future__ import annotations

import pytest

from minecraft_mod_ai.source_transfer_intent import (
    classify_source_transfer_intent,
)
from minecraft_mod_ai import fixed_template_generation as fixed


@pytest.mark.parametrize("source", [
    "Add a crop system where each season unlocks different crops.",
    "Add recipes that deduct ingredients and give finished dishes.",
    "Save the active season and farm plots to world storage.",
    "A weather change updates the existing world's temperature.",
])
def test_ordinary_state_updates_and_saving_do_not_prove_identity_copy(monkeypatch, source):
    captured = []
    def fake(_router, _role, messages, *, response_schema, **_kwargs):
        captured.append(messages[-1]["content"])
        return {
            "classification": "not_a_state_transfer",
            "source_quote": "", "old_runtime_owner": "",
            "new_runtime_owner": "", "copied_state": "",
        }
    monkeypatch.setattr(fixed, "generate_fixed_template_value", fake)
    assert classify_source_transfer_intent(object(), source) == "not_a_state_transfer"
    assert captured == [source]


def test_positive_nonrespawn_copy_requires_source_quote_and_distinct_owners(monkeypatch):
    source = "On character replacement, copy the old avatar's gold to the new avatar."
    def fake(*_args, **_kwargs):
        return {
            "classification": "other_state_transfer",
            "source_quote": "copy the old avatar's gold to the new avatar",
            "old_runtime_owner": "old avatar",
            "new_runtime_owner": "new avatar",
            "copied_state": "gold",
        }
    monkeypatch.setattr(fixed, "generate_fixed_template_value", fake)
    assert classify_source_transfer_intent(object(), source) == "other_state_transfer"


def test_positive_claim_cannot_invent_source_authority(monkeypatch):
    def fake(*_args, **_kwargs):
        return {
            "classification": "other_state_transfer",
            "source_quote": "copy the old avatar into the new avatar",
            "old_runtime_owner": "old avatar",
            "new_runtime_owner": "new avatar",
            "copied_state": "gold",
        }
    monkeypatch.setattr(fixed, "generate_fixed_template_value", fake)
    with pytest.raises(ValueError, match="SOURCE_PROOF_INVALID"):
        classify_source_transfer_intent(
            object(), "Add a calendar that changes the current season."
        )


def test_positive_claim_cannot_copy_to_same_runtime_owner(monkeypatch):
    source = "Move existing state to another user on replacement."
    monkeypatch.setattr(
        fixed, "generate_fixed_template_value",
        lambda *_a, **_k: {
            "classification": "other_state_transfer",
            "source_quote": source,
            "old_runtime_owner": "same user",
            "new_runtime_owner": "same user",
            "copied_state": "balance",
        },
    )
    with pytest.raises(ValueError, match="SOURCE_PROOF_INVALID"):
        classify_source_transfer_intent(object(), source)
