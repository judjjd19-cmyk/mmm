"""End-to-end worksheet merge regression for planning-logs (29).

The page author accepted an unselected string default, but the downstream
worksheet merger used a contradictory untyped placeholder check.
"""

from __future__ import annotations

import pytest

from minecraft_mod_ai import authored_structured_design as design
from minecraft_mod_ai.authored_structured_design import _unresolved_authored_page
from minecraft_mod_ai.planner_checkpoint import PlannerCheckpoint
from minecraft_mod_ai.structured_state_runtime import (
    is_explicit_unselected_string_state_default,
)
from minecraft_mod_ai.worksheet_atomic_chunker import (
    WorksheetConcernChunk,
    merge_worksheet_section_chunks,
    pack_section_concerns,
    worksheet_chunk_schema,
)


def _variable(default, *, kind="string"):
    return {
        "name": "planet_mine",
        "owner": "player",
        "type": kind,
        "unit": "planet_id",
        "default": default,
        "domain": "planet_mining",
    }


def _state_pages(variable):
    chunks = pack_section_concerns("state_model")
    pages = []
    for chunk in chunks:
        concern = str(chunk[0])
        if concern != "variables":
            pages.append({concern: []})
            continue
        fields = chunk.field_projection[concern]
        pages.append({concern: [{field: variable[field] for field in fields}]})
    return chunks, pages


@pytest.mark.parametrize("default", ["none", "", "NONE"])
def test_unselected_string_default_survives_all_merge_stages(default):
    variable = _variable(default)
    chunks, pages = _state_pages(variable)
    default_chunk = next(c for c in chunks if c[0] == "variables"
                         and "default" in c.field_projection["variables"])
    schema = worksheet_chunk_schema(
        "state_model", default_chunk, record_counts={"variables": 1},
    )
    assert _unresolved_authored_page(
        {"variables": [{"default": default}]}, schema,
        section="state_model", section_context={"variables": [variable]},
    ) == ()
    result = merge_worksheet_section_chunks(
        "state_model", pages, set(), page_specs=chunks,
    )
    assert result["specification"]["variables"] == [variable]
    assert is_explicit_unselected_string_state_default(default, variable)


@pytest.mark.parametrize("unit", ["unitless", "none", "TODO"])
def test_unit_and_default_keep_same_type_context_when_replaying_state_pages(tmp_path, monkeypatch, unit):
    monkeypatch.setenv("MMM_PLAN_CHECKPOINT_DIR", str(tmp_path))
    variable = {**_variable("none"), "unit": unit}
    chunks, pages = _state_pages(variable)
    indexed, by_concern, _ = design._index_concern_pages(chunks)
    checkpoint = PlannerCheckpoint(prompt="Choose an object by identifier.", model_id="state-test")
    feature = {"requirement_id": "identifier", "statement": "Choose an object"}
    request = design._PlannerSectionRequest(
        None, "Choose an object by identifier.", "state_model", {}, (), chunks, 1,
        checkpoint=checkpoint, feature=feature,
    )
    stage = "state_model::variables::batch:0"
    inputs = {"count": 1}
    variable_pages = by_concern["variables"]
    saved = [(index, pages[index - 1]) for index, _ in variable_pages]
    design._save_accepted_concern_batch(request, stage=stage, inputs=inputs, pages=saved)
    reloaded = design._load_accepted_concern_batch(
        request, "variables", variable_pages, stage=stage, inputs=inputs, expected_count=1,
    )
    if unit == "TODO":
        assert reloaded is None
        with pytest.raises(ValueError, match=r"state_model\.variables\.unit"):
            merge_worksheet_section_chunks("state_model", pages, set(), page_specs=chunks)
        return

    assert reloaded == saved
    for index, value in reloaded:
        pages[index - 1] = value
    result = merge_worksheet_section_chunks(
        "state_model", pages, set(), page_specs=[projection for _, projection in indexed],
    )
    assert result["specification"]["variables"] == [{**variable, "unit": "unitless"}]


@pytest.mark.parametrize("kind", ["int", "long", "double", "boolean"])
def test_unselected_default_cannot_masquerade_as_other_types(kind):
    variable = _variable("none", kind=kind)
    chunks, pages = _state_pages(variable)
    assert not is_explicit_unselected_string_state_default("none", variable)
    with pytest.raises(ValueError, match="DETAILED_PLAN_WORKSHEET_FIELD_UNAUTHORED"):
        merge_worksheet_section_chunks(
            "state_model", pages, set(), page_specs=chunks,
        )


@pytest.mark.parametrize("bad", ["TODO", "TBD", "unknown", "same as above"])
def test_string_placeholders_remain_rejected_in_merge(bad):
    variable = _variable(bad)
    chunks, pages = _state_pages(variable)
    assert not is_explicit_unselected_string_state_default(bad, variable)
    with pytest.raises(ValueError, match="DETAILED_PLAN_WORKSHEET_FIELD_UNAUTHORED"):
        merge_worksheet_section_chunks(
            "state_model", pages, set(), page_specs=chunks,
        )


def test_not_an_exception_for_untyped_or_other_fields():
    assert not is_explicit_unselected_string_state_default(
        "none", {"name": "planet_mine"},
    )
    assert not is_explicit_unselected_string_state_default(
        "none", {"type": "boolean"},
    )
    assert not is_explicit_unselected_string_state_default(
        "none", {"type": "string", "name": "planet_mine", "default": []},
    )



@pytest.mark.parametrize("kind,default,java_default", [
    ("map", "{}", "java.util.Map.of()"),
    ("map", "empty_map", "java.util.Map.of()"),
    ("list", "[]", "java.util.List.of()"),
    ("list", "empty_list", "java.util.List.of()"),
])
def test_collection_default_survives_page_checkpoint_merge_and_java_lowering(
        kind, default, java_default, tmp_path, monkeypatch):
    from jsonschema import Draft202012Validator
    from minecraft_mod_ai.structured_state_runtime import (
        _default_value, state_variable_default_schema,
        validate_state_concern,
    )
    from minecraft_mod_ai.planner_state_authoring import _mutation_value_source_choices
    monkeypatch.setenv("MMM_PLAN_CHECKPOINT_DIR", str(tmp_path))
    variable = {**_variable(default, kind=kind), "unit": "unitless"}
    chunks, pages = _state_pages(variable)
    assert Draft202012Validator(state_variable_default_schema(kind)).is_valid(default)
    assert Draft202012Validator(state_variable_default_schema()).is_valid(default)
    indexed, by_concern, _ = design._index_concern_pages(chunks)
    checkpoint = PlannerCheckpoint(prompt="Store keyed or ordered data.", model_id="collection-test")
    request = design._PlannerSectionRequest(
        None, "Store keyed or ordered data.", "state_model", {}, (), chunks, 1,
        checkpoint=checkpoint, feature={"requirement_id": "collection", "statement": "Store data."},
    )
    stage, inputs = "state_model::variables::batch:0", {"count": 1}
    variable_pages = by_concern["variables"]
    saved = [(index, pages[index - 1]) for index, _ in variable_pages]
    design._save_accepted_concern_batch(request, stage=stage, inputs=inputs, pages=saved)
    assert design._load_accepted_concern_batch(
        request, "variables", variable_pages, stage=stage, inputs=inputs, expected_count=1,
    ) == saved
    result = merge_worksheet_section_chunks(
        "state_model", pages, set(), page_specs=[projection for _, projection in indexed],
    )
    assert result["specification"]["variables"] == [variable]
    assert _default_value(variable) == java_default
    assert "empty_" + kind in _mutation_value_source_choices(kind, has_compatible_state=False)
    with pytest.raises(ValueError, match="STRUCTURED_STATE_VARIABLE_DEFAULT"):
        validate_state_concern("variables", [{**variable, "default": "invalid"}])
