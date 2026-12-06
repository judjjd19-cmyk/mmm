"""Regression for 9B formula truncation and host-owned typed symbolic repair."""
from __future__ import annotations

from copy import deepcopy
from types import SimpleNamespace
import json

import pytest

from minecraft_mod_ai.worksheet_symbolic_expression import (
    is_closed_symbolic_expression, symbolic_segments_schema,
    render_symbolic_segments, symbolic_expression_requires_reauthor,
)
from minecraft_mod_ai.worksheet_atomic_chunker import (
    WorksheetConcernChunk, worksheet_adaptive_semantic_page_schema,
    pack_section_concerns,
)
from minecraft_mod_ai.worksheet_semantic_completion import (
    complete_saturated_concern_rows,
)
from minecraft_mod_ai.planning_detail_slots import (
    DETAIL_RECORDS, record_field_schema,
)
from minecraft_mod_ai.worksheet_field_semantics import semantic_field_kind


def _canonical():
    return record_field_schema("algorithm", "formulae", "expression")


def _answer(segments):
    return {"basis": "unit", "segments": segments}


def test_symbolic_expression_has_its_own_role_across_any_prompt():
    assert semantic_field_kind(
        "algorithm", "formulae", "expression",
    ) == "symbolic"
    assert semantic_field_kind("algorithm", "formulae", "clamping") == "prose"
    assert semantic_field_kind("algorithm", "formulae", "rounding") == "prose"
    assert semantic_field_kind("algorithm", "formulae", "unit") == "literal"
    assert semantic_field_kind(
        "integration", "entry_points", "trigger",
    ) == "literal"
    assert semantic_field_kind(
        "state_model", "transitions", "mutation",
    ) == "typed"



def test_clamping_policy_is_not_rewritten_as_an_executable_formula(
    monkeypatch,
):
    from minecraft_mod_ai import fixed_template_generation
    req = SimpleNamespace(
        section="algorithm",
        feature={"source_span": {"text": "Clamp quantity to valid limits."}},
        router=SimpleNamespace(generate_text=lambda *args, **kwargs: ""),
        prompt="Clamp quantity to valid limits.",
        media_paths=(), budget=None, completed={},
    )
    prior = "clamp(quantity, lower, upper); clamp(duration, " + "x" * 113
    assert len(prior) == 160
    row = {
        "expression": "quantity = inventory_quantity",
        "unit": "items",
        "rounding": "integer",
        "clamping": prior,
    }
    baseline = deepcopy(row)
    result_calls = []
    from minecraft_mod_ai import worksheet_semantic_completion as completion
    from minecraft_mod_ai import worksheet_atomic_chunker as chunker
    old = chunker.worksheet_chunk_schema
    def bounded(*args, **kwargs):
        kwargs["sizing_only"] = True
        return old(*args, **kwargs)
    monkeypatch.setattr(completion, "worksheet_chunk_schema", bounded)

    def model(_router, _role, messages, *, response_schema, **kwargs):
        result_calls.append((messages, response_schema))
        assert set(response_schema["properties"]) == {
            "basis", "subject", "relation", "object",
        }
        assert "previous_truncated_draft_not_evidence" not in messages[-1]["content"]
        return {
            "basis": "unit", "subject": "Quantity",
            "relation": "is limited by",
            "object": "clamp(quantity, lower, upper)",
        }

    monkeypatch.setattr(
        fixed_template_generation, "generate_fixed_template_value", model,
    )
    page = WorksheetConcernChunk(("formulae",), {"formulae": ("clamping",)})
    checkpoint = [(0, {"formulae": [{"clamping": prior}]})]
    original_checkpoint = deepcopy(checkpoint)
    restored, projections = complete_saturated_concern_rows(
        req, "formulae", [(0, page)], [row], checkpoint,
    )
    assert len(result_calls) == 1
    assert restored[0]["clamping"] == "Quantity is limited by clamp(quantity, lower, upper)."
    assert projections[0][1]["formulae"][0]["clamping"] == restored[0]["clamping"]
    assert row == baseline
    assert checkpoint == original_checkpoint


def test_clamping_role_manifest_is_host_owned_and_audited():
    from minecraft_mod_ai.worksheet_field_semantics import verify_field_role_manifest
    assert verify_field_role_manifest() > 0
    assert semantic_field_kind("algorithm", "formulae", "clamping") == "prose"

def test_actual_9b_multi_statement_160_char_decoder_cap_no_longer_starves_formula():
    counts = {name: 0 for name in DETAIL_RECORDS["algorithm"]}
    counts["formulae"] = 1
    pages = [
        p for p in pack_section_concerns("algorithm", record_counts=counts)
        if "formulae" in p
    ]
    wire_cap = {}
    for page in pages:
        props = worksheet_adaptive_semantic_page_schema(
            "algorithm", page, record_counts={"formulae": 1},
        )["properties"]["formulae"]["items"]["properties"]
        wire_cap.update({name: spec.get("maxLength") for name, spec in props.items()})
    assert all(wire_cap[name] is None for name in ("expression", "unit", "rounding", "clamping"))


@pytest.mark.parametrize("item", [
    "season_index = (season_index + 1) mod 4",
    "unlocked_crops = seasonal_crop_registry[active_season]",
    "target = clamp((value + bonus) / 2, 0, 100)",
    "gate = (kind ∈ {봄, 여름}) ∧ (crop.unlock_season == active_season)",
    "crops = [봄, 여름, 가을, 겨울][season_index]",
])
def test_balanced_symbolic_expressions_are_not_natural_language_sentences(item):
    assert is_closed_symbolic_expression(item, 512)


@pytest.mark.parametrize("bad", [
    "active_season = (season_index + 1",
    "active_season = [봄, 여름, 가을",
    "x = (a + b))",
    "x = foo(",
    "x = a +",
    "x = foo and",
    "available_recipе = recipes",  # mixed Latin/Cyrillic word from real trace
    "x = \"unfinished",
    "x = known; ",
    "x = 1; x =",
    "x = TODO;",
    "z = Z" * 55,
    "x = ...",
])
def test_unfinished_or_confusable_or_filler_is_not_published(bad):
    assert not is_closed_symbolic_expression(bad, 512)


def test_one_generic_typed_model_call_replaces_clipped_formula_without_splitting_words(
    monkeypatch,
):
    from minecraft_mod_ai import fixed_template_generation

    req = SimpleNamespace(
        section="algorithm",
        feature={"source_span": {"text": (
            "Implement a system with state-dependent derived values."
        )}},
        router=SimpleNamespace(generate_text=lambda *a, **kw: ""),
        prompt="Implement a system with state-dependent derived values.",
        media_paths=(), budget=None, completed={},
    )
    # The recorded 9B output ended mid-symbol after exactly 160 chars.
    prior = (
        "season_index = (season_index + 1) mod 4; "
        "active_season = seasons[season_index]; "
        "unlocked_values = registry[active_season]; "
        "available_recip"
    ).ljust(160, "e")
    row = {
        "expression": prior, "unit": "season", "rounding": "none",
        "clamping": "none",
    }
    baseline = deepcopy(row)
    model_calls = []
    from minecraft_mod_ai import worksheet_semantic_completion as completion
    from minecraft_mod_ai import worksheet_atomic_chunker as chunker
    old = chunker.worksheet_chunk_schema
    def bounded(*args, **kwargs):
        kwargs["sizing_only"] = True
        return old(*args, **kwargs)
    monkeypatch.setattr(completion, "worksheet_chunk_schema", bounded)
    def model(_router, _role, messages, *, response_schema, **kwargs):
        model_calls.append((messages, response_schema))
        assert set(response_schema["properties"]) == {"basis", "segments"}
        assert "available_recip" not in messages[-1]["content"]
        return _answer([
            "season_index = (season_index + 1) mod 4",
            "active_season = seasons[season_index]",
            "unlocked_values = registry[active_season]",
        ])
    monkeypatch.setattr(
        fixed_template_generation, "generate_fixed_template_value", model,
    )
    page = WorksheetConcernChunk(("formulae",), {"formulae": ("expression",)})
    checkpoint = [(0, {"formulae": [{"expression": prior}]})]
    checkpoint_before = deepcopy(checkpoint)
    restored, projections = complete_saturated_concern_rows(
        req, "formulae", [(0, page)], [row], checkpoint,
    )
    assert len(model_calls) == 1
    assert restored[0]["expression"] == (
        "season_index = (season_index + 1) mod 4; "
        "active_season = seasons[season_index]; "
        "unlocked_values = registry[active_season]"
    )
    assert restored[0]["unit"] == "season"
    assert projections[0][1]["formulae"][0]["expression"] == restored[0]["expression"]
    assert checkpoint == checkpoint_before
    assert row == baseline


def test_invalid_symbolic_reauthor_keeps_original_rows_and_checkpoint(
    monkeypatch,
):
    from minecraft_mod_ai import fixed_template_generation
    req = SimpleNamespace(
        section="algorithm",
        feature={"source_span": {"text": "Compute valid derived state."}},
        router=SimpleNamespace(generate_text=lambda *a, **kw: ""),
        prompt="Compute valid derived state.",
        media_paths=(), budget=None, completed={},
    )
    page = WorksheetConcernChunk(("formulae",), {"formulae": ("expression",)})
    original = [{"expression": "x" * 160, "unit": "tick"}]
    checkpoint = [(0, {"formulae": [{"expression": "x" * 160}]})]
    before_o, before_c = deepcopy(original), deepcopy(checkpoint)
    monkeypatch.setattr(
        fixed_template_generation, "generate_fixed_template_value",
        lambda *a, **kw: _answer(["x = (1 +"]),
    )
    with pytest.raises(ValueError, match="WORKSHEET_SYMBOLIC_UNRESOLVED"):
        complete_saturated_concern_rows(
            req, "formulae", [(0, page)], original, checkpoint,
        )
    assert original == before_o
    assert checkpoint == before_c


def test_model_unavailable_rejects_expression_instead_of_stealth_truncation():
    req = SimpleNamespace(
        section="algorithm", feature=None, router=None,
        prompt="Compute derived world state.", budget=None, completed={},
    )
    page = WorksheetConcernChunk(("formulae",), {"formulae": ("expression",)})
    with pytest.raises(ValueError, match="WORKSHEET_SYMBOLIC_MODEL_UNAVAILABLE"):
        complete_saturated_concern_rows(
            req, "formulae", [(0, page)],
            [{"expression": "x" * 160}],
            [(0, {"formulae": [{"expression": "x" * 160}]})],
        )


@pytest.mark.parametrize("bad_segments", [
    ["x = (1 +"],
    ["x = 1", "x = 1"],
    ["x = foo("],
    ["x = 1;" ],
    ["z = Z" * 40],
    ["x = 1"] * 5,
    ["x = 1", "x = 2" + " " * 113],
])
def test_symbolic_transport_rejects_invalid_atom_without_dropping_content(
    bad_segments,
):
    assert render_symbolic_segments(
        _answer(bad_segments), symbolic_segments_schema(["unit"]),
        _canonical(),
    ) is None


def test_compact_symbolic_transport_preserves_korean_identifiers_and_units():
    schema = symbolic_segments_schema(["unit"])
    val = render_symbolic_segments(
        _answer(["계절_상태 = (현재_계절 + 1) mod 4",
                 "작물목록 = 시즌표[계절_상태]"]),
        schema, _canonical(),
    )
    assert val == (
        "계절_상태 = (현재_계절 + 1) mod 4; "
        "작물목록 = 시즌표[계절_상태]"
    )


def test_symbolic_decoder_exhaustion_is_detected_independently_of_punctuation():
    schema = {"type": "string", "maxLength": 160}
    assert symbolic_expression_requires_reauthor(
        "x" * 159 + ";", schema, _canonical(),
    )
    assert symbolic_expression_requires_reauthor(
        "x = (1 +", schema, _canonical(),
    )
    assert not symbolic_expression_requires_reauthor(
        "x = foo[bar] + 2", schema, _canonical(),
    )
