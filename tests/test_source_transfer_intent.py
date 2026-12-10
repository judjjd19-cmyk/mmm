"""Semantic state-transfer source gate: never infer copying from a worksheet."""
from __future__ import annotations

import pytest

from minecraft_mod_ai.source_transfer_intent import (
    classify_source_transfer_intent,
)
from minecraft_mod_ai import fixed_template_generation as fixed


def _page(schema, values):
    from jsonschema import Draft202012Validator

    assert schema["additionalProperties"] is False
    assert set(schema["required"]) == set(schema["properties"])
    if "classification" in schema["properties"]:
        assert set(schema["properties"]) == {"classification"}
    result = {key: values[key] for key in schema["required"]}
    Draft202012Validator(schema).validate(result)
    return result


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
    def fake(*_args, response_schema, **_kwargs):
        return _page(response_schema, {
            "classification": "other_state_transfer",
            "source_quote": "copy the old avatar's gold to the new avatar",
            "old_runtime_owner": "old avatar",
            "new_runtime_owner": "new avatar",
            "copied_state": "gold",
        })
    monkeypatch.setattr(fixed, "generate_fixed_template_value", fake)
    assert classify_source_transfer_intent(object(), source) == "other_state_transfer"


def test_positive_claim_cannot_invent_source_authority(monkeypatch):
    def fake(*_args, response_schema, **_kwargs):
        return _page(response_schema, {
            "classification": "other_state_transfer",
            "source_quote": "copy the old avatar into the new avatar",
            "old_runtime_owner": "old avatar",
            "new_runtime_owner": "new avatar",
            "copied_state": "gold",
        })
    monkeypatch.setattr(fixed, "generate_fixed_template_value", fake)
    with pytest.raises(ValueError, match="SOURCE_PROOF_INVALID"):
        classify_source_transfer_intent(
            object(), "Add a calendar that changes the current season."
        )


def test_positive_claim_cannot_copy_to_same_runtime_owner(monkeypatch):
    source = "Move existing state to another user on replacement."
    monkeypatch.setattr(
        fixed, "generate_fixed_template_value",
        lambda *_a, response_schema, **_k: _page(response_schema, {
            "classification": "other_state_transfer",
            "source_quote": source,
            "old_runtime_owner": "same user",
            "new_runtime_owner": "same user",
            "copied_state": "balance",
        }),
    )
    with pytest.raises(ValueError, match="SOURCE_PROOF_INVALID"):
        classify_source_transfer_intent(object(), source)


def test_planner_source_gate_zeroes_false_transfer_counts_without_erasing_other_work(monkeypatch):
    from minecraft_mod_ai import authored_structured_design as design
    from minecraft_mod_ai import model_concurrency
    from minecraft_mod_ai import planning_section_dependencies
    from minecraft_mod_ai.planning_detail_slots import DETAIL_RECORDS
    from minecraft_mod_ai import source_transfer_intent as intent

    monkeypatch.setattr(design, "WORKSHEET_SECTIONS", ("persistence",))
    monkeypatch.setitem(planning_section_dependencies.SECTION_DEPENDENCIES, "persistence", ())
    monkeypatch.setattr(model_concurrency, "router_native_model_parallelism", lambda *_a, **_k: 1)
    monkeypatch.setattr(design, "_generate_section_record_counts", lambda *_a, **_k: {
        name: (1 if name in ("transfers", "stored_state") else 0)
        for name in DETAIL_RECORDS["persistence"]
    })
    observed_source = []
    def classify(_router, source):
        observed_source.append(source)
        return "not_a_state_transfer"
    monkeypatch.setattr(intent, "classify_source_transfer_intent", classify)
    captured = []
    def author(request, *, allow_parallel):
        captured.append(request.record_counts)
        return {"specification": {}, "constraint_evidence_refs": []}
    monkeypatch.setattr(design, "_author_section", author)
    monkeypatch.setattr(design, "normalize_structured_sections", lambda row: row)
    design.author_structured_sections(
        object(), "Seasonal farming",
    )
    assert observed_source == ["Seasonal farming"]
    assert captured[0]["transfers"] == 0
    assert captured[0]["stored_state"] == 1


def test_planner_source_gate_preserves_required_real_transfer_when_count_model_says_zero(monkeypatch):
    from minecraft_mod_ai import authored_structured_design as design
    from minecraft_mod_ai import model_concurrency
    from minecraft_mod_ai import planning_section_dependencies
    from minecraft_mod_ai.planning_detail_slots import DETAIL_RECORDS
    from minecraft_mod_ai import source_transfer_intent as intent

    monkeypatch.setattr(design, "WORKSHEET_SECTIONS", ("persistence",))
    monkeypatch.setitem(planning_section_dependencies.SECTION_DEPENDENCIES, "persistence", ())
    monkeypatch.setattr(model_concurrency, "router_native_model_parallelism", lambda *_a, **_k: 1)
    monkeypatch.setattr(design, "_generate_section_record_counts", lambda *_a, **_k: {
        name: 0 for name in DETAIL_RECORDS["persistence"]
    })
    monkeypatch.setattr(
        intent, "classify_source_transfer_intent",
        lambda _router, source: "other_state_transfer",
    )
    captured = []
    monkeypatch.setattr(
        design, "_author_section",
        lambda request, *, allow_parallel: (
            captured.append(request.record_counts)
            or {"specification": {}, "constraint_evidence_refs": []}
        ),
    )
    monkeypatch.setattr(design, "normalize_structured_sections", lambda row: row)
    design.author_structured_sections(
        object(), "Copy state across replacement owners",
    )
    assert captured[0]["transfers"] == 1


def test_source_quote_must_come_from_original_user_text_not_model_summary(monkeypatch):
    summary = "Copy persistent crop state to a new world owner."
    original = "계절마다 다른 작물을 재배하고 요리하는 모드를 만들어줘."
    monkeypatch.setattr(
        fixed, "generate_fixed_template_value",
        lambda *_a, response_schema, **_kw: _page(response_schema, {
            "classification": "other_state_transfer",
            "source_quote": summary,
            "old_runtime_owner": "prior world owner",
            "new_runtime_owner": "new world owner",
            "copied_state": "crop state",
        }),
    )
    with pytest.raises(ValueError, match="SOURCE_PROOF_INVALID"):
        classify_source_transfer_intent(
            object(), summary, original_source_excerpt=original,
        )


def test_source_only_prompt_carries_original_span_without_draft_worksheet(monkeypatch):
    summary = "Preserve player experience on respawn."
    original = "Upon respawn copy experience from the old player to the new player."
    observed = []
    def fake(_router, _role, messages, *, response_schema, **_kwargs):
        import json
        observed.append(json.loads(messages[-1]["content"]))
        return _page(response_schema, {
            "classification": "player_respawn_transfer",
            "source_quote": original,
            "old_runtime_owner": "old player",
            "new_runtime_owner": "new player",
            "copied_state": "experience",
        })
    monkeypatch.setattr(fixed, "generate_fixed_template_value", fake)
    assert classify_source_transfer_intent(
        object(), summary, original_source_excerpt=original,
    ) == "player_respawn_transfer"
    assert len(observed) >= 2  # classification plus bounded proof pages
    assert all(value == {
        "active_feature_statement": summary,
        "original_user_source_excerpt": original,
    } for value in observed)


def test_negative_classification_with_positive_copy_claim_fails_closed(monkeypatch):
    monkeypatch.setattr(
        fixed, "generate_fixed_template_value",
        lambda *_a, **_kw: {
            "classification": "not_a_state_transfer",
            "source_quote": "copy state into a distinct context",
            "old_runtime_owner": "A",
            "new_runtime_owner": "B",
            "copied_state": "energy",
        },
    )
    with pytest.raises(ValueError, match="SOURCE_CONTRADICTORY_DECISION"):
        classify_source_transfer_intent(
            object(), "copy state into a distinct context",
        )


@pytest.mark.parametrize("source,target,payload", [
    ("tenant A", "tenant B", "credit balance"),
    ("world instance old", "world instance new", "quest progress"),
    ("robot controller previous", "robot controller successor", "task memory"),
    ("actor epoch 1", "actor epoch 2", "remaining resource"),
    ("entity original", "entity clone", "mod-owned attributes"),
    ("session old", "session restored", "persistent counters"),
    ("simulation branch left", "simulation branch right", "owned vectors"),
])
def test_transfer_semantics_accept_multiple_unrelated_runtime_contexts(
    monkeypatch, source, target, payload,
):
    # The contract is structural and does not depend on named game objects.
    statement = f"Copy {payload} from {source} into {target}."
    def fake(*_a, response_schema, **_kw):
        return _page(response_schema, {
            "classification": "other_state_transfer",
            "source_quote": statement,
            "old_runtime_owner": source,
            "new_runtime_owner": target,
            "copied_state": payload,
        })
    monkeypatch.setattr(fixed, "generate_fixed_template_value", fake)
    assert classify_source_transfer_intent(object(), statement) == "other_state_transfer"


def test_prompt_includes_no_prior_gameplay_regression_fixtures(monkeypatch):
    source = "Transfer counter X from runtime context A into context B."
    seen = []
    def fake(_router, _role, messages, *, response_schema, **_kw):
        seen.append(messages[0]["content"].lower())
        return _page(response_schema, {
            "classification": "other_state_transfer",
            "source_quote": source,
            "old_runtime_owner": "context A",
            "new_runtime_owner": "context B",
            "copied_state": "counter X",
        })
    monkeypatch.setattr(fixed, "generate_fixed_template_value", fake)
    assert classify_source_transfer_intent(object(), source) == "other_state_transfer"
    assert all(
        forbidden not in seen[0]
        for forbidden in ("season", "crop", "recipe", "cooking", "farm")
    )
