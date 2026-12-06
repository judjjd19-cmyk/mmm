"""Schema-driven causal repair: use guarded effects, not copied conditions."""
from __future__ import annotations

import json
from types import SimpleNamespace

import pytest
from jsonschema import Draft202012Validator

from minecraft_mod_ai.worksheet_causal_effects import (
    causal_effects_schema, render_causal_effects,
)
from minecraft_mod_ai.worksheet_field_semantics import (
    semantic_consequence_anchor,
)


_CANONICAL = {"type": "string", "minLength": 1, "maxLength": 512}
_GUARD = (
    "A caller requests a state change that is not authorized by the "
    "current season, inventory, or server authority."
)


def _candidate(effects, *, basis="condition"):
    return {"basis": basis, "effects": effects}


def test_generic_consequence_schema_is_fully_bounded_without_72_char_subject():
    from minecraft_mod_ai.model_output_atomicity_contract import (
        effective_structured_output_token_ceiling,
    )
    schema = causal_effects_schema("condition")
    assert set(schema["properties"]) == {"basis", "effects"}
    assert schema["properties"]["basis"]["enum"] == ["condition"]
    assert schema["properties"]["effects"]["maxItems"] == 4
    assert schema["properties"]["effects"]["items"]["maxLength"] < 160
    assert effective_structured_output_token_ceiling(
        schema, absolute_ceiling=None,
    ) <= 4096
    assert "subject" not in schema["properties"]


def test_effects_keep_distinct_required_observations_instead_of_512_char_story():
    response = _candidate([
        "Reject the unauthorized operation",
        "Preserve the previous world state",
        "Do not consume any stored resources",
        "Display the reason to the player",
    ])
    value = render_causal_effects(
        response, causal_effects_schema("condition"), _CANONICAL,
        antecedent=_GUARD,
    )
    assert value is not None
    assert all(
        text in value for text in response["effects"]
    )
    assert len(value) < 512


def test_korean_causal_effects_are_not_forced_into_english_svo_grammar():
    assert render_causal_effects(
        _candidate(["작업을 거절한다", "기존 상태를 유지한다", "오류 이유를 표시한다"]),
        causal_effects_schema("condition"), _CANONICAL,
        antecedent="현재 상태에서 허가되지 않은 작업을 요청한다.",
    ) == "작업을 거절한다; 기존 상태를 유지한다; 오류 이유를 표시한다."


def test_closed_effect_at_transport_bound_keeps_its_content():
    schema = causal_effects_schema("condition")
    effect = (
        "Store the verified record into the ledger and report the transfer status "
        "to the caller for later reconciliation."
    )
    assert len(effect) == schema["properties"]["effects"]["items"]["maxLength"]
    assert render_causal_effects(
        _candidate([effect]), schema, _CANONICAL, antecedent=_GUARD,
    ) == effect


@pytest.mark.parametrize("response", [
    _candidate([_GUARD]),
    _candidate(["caller requests a state change"]),
    _candidate(["Reject the operation", "Reject the operation"]),
    _candidate(["Reject the operation because"]),
    _candidate(["X" * 112]),
    _candidate(["TODO"]),
    _candidate(["</think>"]),
    _candidate(["a target is"]),
    _candidate(["Reject", ""]),
    _candidate(["This output is incomplete,"]),
    _candidate(["This output is incomplete;"]),
    _candidate(["This output is incomplete:"]),
    _candidate(["This output is incomplete"] * 5),
    _candidate(["Reject the operation"], basis="invented"),
])
def test_invalid_or_duplicate_or_clipped_effects_never_publish(response):
    schema = causal_effects_schema("condition")
    assert render_causal_effects(
        response, schema, _CANONICAL, antecedent=_GUARD,
    ) is None


@pytest.mark.parametrize("section,concern,field,guard,expect", [
    ("algorithm", "edge_cases", "result", "condition", True),
    ("algorithm", "branches", "on_false", "predicate", True),
    ("failure_and_limits", "invalid_inputs", "rejection", "condition", True),
    ("behavior_contract", "preconditions", "rejection", "condition", True),
    ("behavior_contract", "rejection_postconditions", "preserved_state", "condition", False),
    ("algorithm", "randomness", "source", "seed_owner", False),
    ("integration", "module_interfaces", "input", "consumer", False),
    ("algorithm", "formulae", "expression", "condition", False),
])
def test_causal_role_is_derived_from_canonical_fields_not_game_prompt(
    section, concern, field, guard, expect,
):
    if section == "algorithm" and concern == "formulae":
        # Executable fields must never receive explanatory repairs.
        assert semantic_consequence_anchor(
            section, concern, field, {guard: "A stable condition"},
        ) is None
        return
    result = semantic_consequence_anchor(
        section, concern, field, {guard: "A stable condition"},
    )
    assert (result == guard) is expect


def test_model_response_repair_is_single_call_with_guard_not_new_subject(
    monkeypatch,
):
    from minecraft_mod_ai import fixed_template_generation
    from minecraft_mod_ai.worksheet_atomic_proposition import (
        generate_atomic_semantic_field,
    )
    router = SimpleNamespace(generate_text=lambda *a, **k: "")
    req = SimpleNamespace(
        section="algorithm",
        feature={"statement": "Implement authorized world interactions."},
        router=router, budget=None, media_paths=(),
    )
    row = {"condition": _GUARD, "result": "A" * 160}
    calls = []
    def model(_router, _role, messages, *, response_schema, **kwargs):
        evidence = json.loads(messages[-1]["content"])
        calls.append((evidence, response_schema))
        assert evidence["accepted_sibling_candidates"]["condition"] == _GUARD
        assert evidence["field_semantic_relation"] == "consequence_of_existing_guard"
        return _candidate(["Reject the unauthorized operation",
                           "Keep existing state unchanged"])
    monkeypatch.setattr(
        fixed_template_generation, "generate_fixed_template_value", model,
    )
    value = generate_atomic_semantic_field(
        req, concern="edge_cases", field="result", row_index=0,
        row_count=1, record=row, all_rows=[row],
        canonical_field=_CANONICAL,
        original_source="Build a mod with guarded world interactions.",
    )
    assert value == (
        "Reject the unauthorized operation; Keep existing state unchanged."
    )
    assert len(calls) == 1


def test_causal_bad_model_does_not_modify_input_checkpoint(monkeypatch):
    from minecraft_mod_ai import fixed_template_generation
    from minecraft_mod_ai.worksheet_semantic_completion import (
        complete_saturated_concern_rows,
    )
    from minecraft_mod_ai.worksheet_atomic_chunker import WorksheetConcernChunk
    from minecraft_mod_ai import worksheet_atomic_chunker as chunker
    from minecraft_mod_ai import worksheet_semantic_completion as completion
    old = chunker.worksheet_chunk_schema
    def bounded(*args, **kwargs):
        kwargs["sizing_only"] = True
        return old(*args, **kwargs)
    monkeypatch.setattr(completion, "worksheet_chunk_schema", bounded)
    original = [{"condition": _GUARD, "result": "A" * 160}]
    before = [row.copy() for row in original]
    pages = [(0, {"edge_cases": [{"result": original[0]["result"]}]})]
    req = SimpleNamespace(
        section="algorithm", feature={"source_span": {
            "text": "Create a guarded state operation.",
        }}, prompt="Create a guarded state operation.",
        media_paths=(), budget=None,
        router=SimpleNamespace(generate_text=lambda *a, **k: ""),
    )
    monkeypatch.setattr(
        fixed_template_generation, "generate_fixed_template_value",
        lambda *a, **k: _candidate([_GUARD]),
    )
    with pytest.raises(ValueError, match="WORKSHEET_ATOM_UNRESOLVED"):
        complete_saturated_concern_rows(
            req, "edge_cases", [(
                0, WorksheetConcernChunk(
                    ("edge_cases",), {"edge_cases": ("result",)},
                ),
            )], original, pages,
        )
    assert original == before
    assert pages == [(0, {"edge_cases": [{"result": "A" * 160}]})]
