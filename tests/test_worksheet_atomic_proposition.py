"""Model-content atomicity is independent of feature wording and field names."""
from __future__ import annotations

from types import SimpleNamespace

import pytest
from jsonschema import Draft202012Validator

from minecraft_mod_ai.planning_detail_slots import DETAIL_RECORDS, record_field_schema
from minecraft_mod_ai.worksheet_atomic_proposition import (
    atomic_proposition_schema,
    render_atomic_proposition,
    stable_sibling_evidence,
    render_semantic_evidence,
)


def _atom(basis="original_user_source", **override):
    return {
        "basis": basis,
        "subject": "The authoritative game server",
        "relation": "updates",
        "object": "the relevant host-owned state",
        **override,
    }


def test_every_canonical_prose_field_can_accept_same_small_proposition():
    """Prove compatibility against the complete current concern catalog."""
    schema = atomic_proposition_schema(["original_user_source"])
    assert all(
        schema["properties"][field]["maxLength"] < 200
        for field in ("subject", "relation", "object")
    )
    passed = 0
    for section, concerns in DETAIL_RECORDS.items():
        if section == "state_model":
            continue
        for concern, string in concerns.items():
            for field in string.split():
                canonical = record_field_schema(section, concern, field)
                if (canonical.get("type") != "string"
                        or any(x in canonical for x in ("enum", "const", "pattern"))
                        or canonical.get("maxLength", 0) < 400):
                    continue
                rendered = render_atomic_proposition(
                    _atom(), schema, canonical,
                )
                assert rendered is not None, (section, concern, field)
                assert Draft202012Validator(canonical).is_valid(rendered)
                assert len(rendered) < 400
                passed += 1
    assert passed >= 30


def test_atom_schema_is_single_immutable_json_provenance_reference():
    schema = atomic_proposition_schema(["consumer", "condition", "consumer"])
    assert schema["properties"]["basis"]["enum"] == ["consumer", "condition"]
    assert schema["additionalProperties"] is False
    assert set(schema["required"]) == set(schema["properties"])
    assert render_atomic_proposition(
        _atom("invented"), schema, {"type": "string", "maxLength": 512},
    ) is None


@pytest.mark.parametrize("part", ["subject", "relation", "object"])
def test_each_independent_atom_has_strict_decoder_bound(part):
    schema = atomic_proposition_schema(["original_user_source"])
    cap = schema["properties"][part]["maxLength"]
    assert render_atomic_proposition(
        _atom(**{part: "Z" * cap}),
        schema, {"type": "string", "maxLength": 512},
    ) is None
    assert render_atomic_proposition(
        _atom(**{part: "Z" * (cap - 1)}),
        schema, {"type": "string", "maxLength": 512},
    ) is None


@pytest.mark.parametrize("part", ["subject", "relation", "object"])
@pytest.mark.parametrize("bad", ["TODO", "TBD", "</think>", "<|im_start|>"])
def test_model_internals_and_placeholders_never_survive_composition(part, bad):
    schema = atomic_proposition_schema(["original_user_source"])
    assert render_atomic_proposition(
        _atom(**{part: bad}), schema,
        {"type": "string", "maxLength": 512},
    ) is None


def test_non_saturated_but_long_complete_sibling_is_not_arbitrarily_discarded():
    complete = (
        "A complete source-scoped design element states that the model may "
        "retain this already authored information while another field is written."
    )
    assert 128 < len(complete) < 200
    keep, excluded = stable_sibling_evidence(
        {"previous": complete, "pending": "A" * 160},
        field="pending", transport_bounds={"previous": 512},
    )
    assert keep == {"previous": complete}
    assert not excluded


def test_saturated_sibling_is_excluded_even_if_forced_punctuation():
    # A 9B decoder can put a period at the exact maxLength. Punctuation does
    # not prove semantic completion; a truncated sibling is not source proof.
    clipped = "X" * 165 + "."
    evidence, excluded = stable_sibling_evidence(
        {"condition": clipped, "target": "TheServer", "pending": "A" * 166},
        field="pending", transport_bounds={"condition": 166},
    )
    assert "condition" not in evidence
    assert evidence["target"] == "TheServer"
    assert excluded == ("condition",)


def test_duplicate_rows_cannot_claim_distinct_semantic_source_anchor():
    req = SimpleNamespace(
        section="algorithm",
        feature={"statement": "Build a robust generic mechanic."},
    )
    row = {
        "condition": "A pending interaction is invalid.",
        "result": "A" * 160,
    }
    with pytest.raises(ValueError, match="ROW_IDENTITY_UNPROVEN"):
        render_semantic_evidence(
            req, concern="edge_cases", field="result", row_index=0,
            row_count=2, record=row, all_rows=[row, row],
            original_source="Implement a world interaction.",
        )


def test_absent_original_user_source_never_becomes_a_model_summary():
    req = SimpleNamespace(section="algorithm", feature={"statement": "A summary"})
    row = {"condition": "The action has an invalid precondition."}
    with pytest.raises(ValueError, match="ORIGINAL_SOURCE_REQUIRED"):
        render_semantic_evidence(
            req, concern="edge_cases", field="result", row_index=0,
            row_count=1, record=row, all_rows=[row], original_source="",
        )


def test_atomic_proposition_is_a_single_bounded_model_call(monkeypatch):
    from minecraft_mod_ai import fixed_template_generation
    from minecraft_mod_ai.worksheet_atomic_proposition import (
        generate_atomic_semantic_field,
    )
    req = SimpleNamespace(
        section="algorithm",
        router=SimpleNamespace(generate_text=lambda *_a, **_k: ""),
        feature={"statement": "Describe a valid action."},
        budget=SimpleNamespace(consume=lambda _s: None),
        media_paths=(),
    )
    prior = {"condition": "The requested action is allowed."}
    calls = []
    def generate(*args, **kwargs):
        calls.append(kwargs["response_schema"])
        return _atom(basis="condition")
    monkeypatch.setattr(
        fixed_template_generation, "generate_fixed_template_value",
        generate,
    )
    value = generate_atomic_semantic_field(
        req, concern="edge_cases", field="result", row_index=0,
        row_count=1, record=prior, all_rows=[prior],
        canonical_field={"type": "string", "minLength": 1, "maxLength": 512},
        original_source="Implement a world interaction.",
    )
    assert value == (
        "The authoritative game server updates the relevant host-owned state."
    )
    assert len(calls) == 1
    assert "complete_field" not in calls[0]["properties"]
    assert "clauses" not in calls[0]["properties"]



def test_field_role_registry_covers_real_concern_catalog_and_nongame_prompts():
    from minecraft_mod_ai.worksheet_field_semantics import (
        semantic_field_kind, verify_field_role_manifest,
    )
    assert verify_field_role_manifest() >= 70
    assert semantic_field_kind("algorithm", "edge_cases", "result") == "prose"
    assert semantic_field_kind("algorithm", "randomness", "determinism") == "prose"
    assert semantic_field_kind("integration", "module_interfaces", "input") == "prose"
    assert semantic_field_kind("integration", "module_interfaces", "output") == "prose"
    assert semantic_field_kind("verification", "success_cases", "then") == "prose"
    assert semantic_field_kind("algorithm", "formulae", "expression") == "literal"
    assert semantic_field_kind("algorithm", "steps", "operation") == "literal"
    assert semantic_field_kind("integration", "entry_points", "trigger") == "literal"
    assert semantic_field_kind("resources_and_ui", "registries", "identifier") == "literal"
    assert semantic_field_kind("authority_and_network", "payloads", "field") == "literal"
    assert semantic_field_kind("behavior_contract", "inputs", "type") == "literal"


def test_saturated_expression_does_not_become_model_authored_narrative(
    monkeypatch,
):
    from minecraft_mod_ai import fixed_template_generation
    from minecraft_mod_ai.worksheet_atomic_chunker import WorksheetConcernChunk
    from minecraft_mod_ai.worksheet_semantic_completion import (
        complete_saturated_concern_rows,
    )
    req = SimpleNamespace(
        section="algorithm",
        router=SimpleNamespace(generate_text=lambda *_a, **_kw: ""),
        feature={"source_span": {"text": "Calculate a user-selected value."}},
        prompt="Calculate a user-selected value.",
        budget=None, media_paths=(),
    )
    expression = "x" * 160
    original = [{"expression": expression}]
    projection = [(0, {"formulae": [{"expression": expression}]})]
    monkeypatch.setattr(
        fixed_template_generation, "generate_fixed_template_value",
        lambda *_a, **_kw: (_ for _ in ()).throw(
            AssertionError("An expression must never be rewritten as prose")),
    )
    with pytest.raises(ValueError, match="WORKSHEET_NONPROSE_SATURATION"):
        complete_saturated_concern_rows(
            req, "formulae",
            [(0, WorksheetConcernChunk(
                ("formulae",), {"formulae": ("expression",)},
            ))],
            original, projection,
        )
    assert original[0]["expression"] == expression
    assert projection[0][1]["formulae"] == original


def test_every_declared_role_maps_to_real_canonical_fields():
    from minecraft_mod_ai.worksheet_field_semantics import semantic_field_kind
    count = 0
    for section, concerns in DETAIL_RECORDS.items():
        for concern, fields in concerns.items():
            for field in fields.split():
                role = semantic_field_kind(section, concern, field)
                assert role in {"prose", "literal", "typed"}
                if section == "state_model":
                    assert role == "typed"
                count += 1
    assert count >= 200



def test_short_copula_relation_is_not_mistaken_for_truncated_prose():
    schema = atomic_proposition_schema(["original_user_source"])
    assert render_atomic_proposition(
        _atom(subject="The validation state", relation="is", object="ready"),
        schema, {"type": "string", "maxLength": 512},
    ) == "The validation state is ready."
