"""Regression from planning-logs (27): valid 'none' string state default."""

from __future__ import annotations

import pytest

from minecraft_mod_ai import authored_structured_design as design
from minecraft_mod_ai.worksheet_atomic_chunker import (
    WorksheetConcernChunk,
    worksheet_chunk_schema,
)


def _schema():
    chunk = WorksheetConcernChunk(("variables",), {"variables": ("default",)})
    return worksheet_chunk_schema(
        "state_model", chunk, record_counts={"variables": 1},
    )


def _context(family="string"):
    return {"variables": [{
        "name": "planet_mine",
        "owner": "player",
        "type": family,
        "unit": "planet_id",
        "domain": "planet_mining",
    }]}


@pytest.mark.parametrize("literal", ["none", "", "NONE"])
def test_scalar_string_default_absence_is_preserved(literal):
    value = {"variables": [{"default": literal}]}
    assert design._unresolved_authored_page(
        value, _schema(),
        section="state_model",
        section_context=_context(),
    ) == ()
    # This is not JSON null or an invented concrete planet.
    assert value["variables"][0]["default"] == literal


@pytest.mark.parametrize("literal", ["none", "", "TODO", "unknown"])
def test_nonstring_state_default_is_not_exempt(literal):
    for family in ("int", "boolean", "map", "list"):
        assert design._unresolved_authored_page(
            {"variables": [{"default": literal}]}, _schema(),
            section="state_model", section_context=_context(family),
        )


@pytest.mark.parametrize("literal", ["TODO", "TBD", "unknown", "same as above"])
def test_placeholder_string_defaults_are_still_rejected(literal):
    assert design._unresolved_authored_page(
        {"variables": [{"default": literal}]}, _schema(),
        section="state_model", section_context=_context(),
    )


def test_absence_requires_fixed_symbol_type_and_correct_section():
    payload = {"variables": [{"default": "none"}]}
    assert design._unresolved_authored_page(payload, _schema())
    assert design._unresolved_authored_page(
        payload, _schema(), section="state_model",
    )
    assert design._unresolved_authored_page(
        payload, _schema(), section="behavior_contract", section_context=_context(),
    )
    assert design._unresolved_authored_page(
        payload, _schema(), section="state_model", section_context={"variables": []},
    )


def test_real_state_page_accepts_none_without_regeneration(monkeypatch):
    page = design._PlannerPageRequest(
        section="state_model",
        chunk_index=1,
        chunk_count=1,
        concerns=WorksheetConcernChunk(("variables",), {"variables": ("default",)}),
        completed={},
        media_paths=(),
    )
    requests = []

    def fake(*args, **kwargs):
        requests.append((args, kwargs))
        return {"variables": [{"default": "none"}]}

    monkeypatch.setattr(design, "_generate_authored_page_value", fake)
    result = design._generate_authored_chunk(
        object(), "Mine minerals on selected planets",
        page=page,
        section_context=_context(),
        record_counts={"variables": 1},
        on_additional_call=lambda: pytest.fail("valid default must not retry"),
    )
    assert result == {"variables": [{"default": "none"}]}
    assert len(requests) == 1


def test_bad_default_does_not_bypass_existing_page_gate(monkeypatch):
    page = design._PlannerPageRequest(
        "state_model", 1, 1,
        WorksheetConcernChunk(("variables",), {"variables": ("default",)}),
        {}, (),
    )
    monkeypatch.setattr(
        design, "_generate_authored_page_value",
        lambda *args, **kwargs: {"variables": [{"default": "TODO"}]},
    )
    with pytest.raises(ValueError, match="AUTHORED_STRUCTURED_PAGE_UNAUTHORED"):
        design._generate_authored_chunk(
            object(), "Build a modular spacecraft", page=page,
            section_context=_context(), record_counts={"variables": 1},
        )
