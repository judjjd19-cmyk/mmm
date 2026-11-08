"""End-to-end worksheet merge regression for planning-logs (29).

The page author accepted an unselected string default, but the downstream
worksheet merger used a contradictory untyped placeholder check.
"""

from __future__ import annotations

import pytest

from minecraft_mod_ai.authored_structured_design import _unresolved_authored_page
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
