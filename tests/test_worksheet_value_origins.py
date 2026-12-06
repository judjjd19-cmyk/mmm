"""Value-source is a typed origin contract, never an owner paraphrase."""
from __future__ import annotations
import json
from types import SimpleNamespace

import pytest
from jsonschema import Draft202012Validator

from minecraft_mod_ai.worksheet_value_origins import (
    value_origin_schema, render_value_origin,
)
from minecraft_mod_ai.worksheet_field_semantics import semantic_origin_anchor

_CANONICAL = {"type": "string", "minLength": 1, "maxLength": 512}
_OWNER = (
    "The authoritative manager owns the season index and stable registry; "
    "player input does not seed randomness."
)


def _answer(kind="deterministic_state", reference="active_season",
            derivation="lookup the fixed source registry by season"):
    return {
        "basis": "seed_owner", "kind": kind,
        "reference": reference, "derivation": derivation,
    }


def test_origins_are_typed_and_have_no_freeform_actor_subject():
    schema = value_origin_schema("seed_owner")
    assert set(schema["properties"]) == {
        "basis", "kind", "reference", "derivation",
    }
    assert schema["properties"]["basis"]["enum"] == ["seed_owner"]
    assert "subject" not in schema["properties"]
    assert "seeded_random" in schema["properties"]["kind"]["enum"]


def test_deterministic_and_seeded_sources_render_as_compact_machine_identifiable_data():
    schema = value_origin_schema("seed_owner")
    result = render_value_origin(
        _answer(), schema, _CANONICAL, owner_evidence=_OWNER,
    )
    assert result == (
        "kind=deterministic_state; origin=active_season; "
        "derivation=lookup the fixed source registry by season."
    )
    rng = render_value_origin(
        _answer("seeded_random", "seeded_generator", "advance the seed state"),
        schema, _CANONICAL, owner_evidence=_OWNER,
    )
    assert rng is not None
    assert "kind=seeded_random" in rng
    assert Draft202012Validator(_CANONICAL).is_valid(rng)


def test_origin_derivation_accepts_closed_text_at_transport_bound():
    schema = value_origin_schema("seed_owner")
    derivation = (
        "Use the authorized selection from the input receipt and look up its validated "
        "entry in the active configuration before planning."
    )
    assert len(derivation) == schema["properties"]["derivation"]["maxLength"]
    assert render_value_origin(
        _answer(derivation=derivation), schema, _CANONICAL, owner_evidence=_OWNER,
    ) == "kind=deterministic_state; origin=active_season; derivation=" + derivation


@pytest.mark.parametrize("bad", [
    _answer(derivation=_OWNER),
    _answer(reference=_OWNER),
    _answer(kind="unknown"),
    _answer(reference="TODO"),
    _answer(derivation="because"),
    _answer(reference="R" * 96),
    _answer(derivation="D" * 128),
    _answer(derivation="</think>"),
    _answer(reference="  active_season"),
    _answer(reference=""),
])
def test_source_origin_rejects_missing_or_saturated_or_owner_only_values(bad):
    assert render_value_origin(
        bad, value_origin_schema("seed_owner"),
        _CANONICAL, owner_evidence=_OWNER,
    ) is None


def test_only_semantic_source_with_existing_owner_is_origin_ir():
    assert semantic_origin_anchor(
        "algorithm", "randomness", "source",
        {"seed_owner": _OWNER},
    ) == "seed_owner"
    assert semantic_origin_anchor(
        "algorithm", "randomness", "determinism",
        {"seed_owner": _OWNER},
    ) is None
    assert semantic_origin_anchor(
        "behavior_contract", "inputs", "source",
        {"owner": _OWNER},
    ) is None


def test_actual_source_field_model_must_provide_origin_not_owner_sentence(
    monkeypatch,
):
    from minecraft_mod_ai import fixed_template_generation
    from minecraft_mod_ai.worksheet_atomic_proposition import (
        generate_atomic_semantic_field,
    )
    req = SimpleNamespace(
        section="algorithm",
        feature={"source_span": {
            "text": "Implement a dynamic mechanic from changing world state.",
        }},
        router=SimpleNamespace(generate_text=lambda *a, **k: ""),
        budget=None, media_paths=(),
    )
    record = {"seed_owner": _OWNER, "source": "S" * 160}
    observed = []
    def model(_router, _role, messages, *, response_schema, **kwargs):
        evidence = json.loads(messages[-1]["content"])
        observed.append((evidence, response_schema))
        assert evidence["field_semantic_relation"] == "origin_of_value"
        assert evidence["accepted_sibling_candidates"]["seed_owner"] == _OWNER
        assert "subject" not in response_schema["properties"]
        return _answer()
    monkeypatch.setattr(
        fixed_template_generation, "generate_fixed_template_value", model,
    )
    value = generate_atomic_semantic_field(
        req, concern="randomness", field="source", row_index=0,
        row_count=1, record=record, all_rows=[record],
        canonical_field=_CANONICAL,
        original_source="Implement a dynamic mechanic from changing world state.",
    )
    assert value.startswith("kind=deterministic_state;")
    assert len(observed) == 1
