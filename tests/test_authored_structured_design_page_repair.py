"""Generic worksheet field repair with no invented gameplay defaults."""
from __future__ import annotations

from minecraft_mod_ai import authored_structured_design as design
from minecraft_mod_ai.worksheet_atomic_chunker import worksheet_chunk_schema, pack_section_concerns


def test_blank_fields_are_unfulfilled_even_when_shape_is_schema_valid():
    page = next(p for p in pack_section_concerns("behavior_contract") if "actors" in p)
    schema = worksheet_chunk_schema("behavior_contract", page, record_counts={"actors": 1})
    fields = page.field_projection["actors"]
    row = {f: "grounded specific value" for f in fields}
    row[fields[0]] = "TODO"
    assert any(fields[0] in item for item in design._unresolved_authored_page({"actors": [row]}, schema))
    row[fields[0]] = "new concrete value"
    assert design._unresolved_authored_page({"actors": [row]}, schema) == ()


def test_model_reauthors_only_failed_page_with_host_provenance(monkeypatch):
    page_spec = next(p for p in pack_section_concerns("behavior_contract") if "actors" in p)
    fields = page_spec.field_projection["actors"]
    requests = []
    def fake(router, prompt, messages, page, schema, state_symbols, *, section_context, on_additional_call):
        requests.append(messages)
        row = {name: "original user requested role" for name in fields}
        if len(requests) == 1:
            row[fields[0]] = "none"
        return {"actors": [row]}
    monkeypatch.setattr(design, "_generate_authored_page_value", fake)
    budget = []
    page = design._PlannerPageRequest(
        "behavior_contract", 1, 3, page_spec, {}, (),
    )
    value = design._generate_authored_chunk(
        object(), "User asks for explicit player action", page=page,
        record_counts={"actors": 1}, on_additional_call=lambda: budget.append(1),
    )
    assert len(requests) == 2 and len(budget) == 1
    assert any("omitted required semantic fields" in m["content"] for m in requests[1])
    assert value["actors"][0][fields[0]] != "none"


def test_persistent_blank_response_is_not_misreported_as_implemented(monkeypatch):
    import pytest
    page_spec = next(p for p in pack_section_concerns("behavior_contract") if "actors" in p)
    def fake(router, prompt, messages, page, schema, state_symbols, *, section_context, on_additional_call):
        fields = page_spec.field_projection["actors"]
        return {"actors": [{name: "TBD" for name in fields}]}
    monkeypatch.setattr(design, "_generate_authored_page_value", fake)
    page = design._PlannerPageRequest("behavior_contract", 1, 3, page_spec, {}, ())
    with pytest.raises(ValueError, match="PAGE_UNAUTHORED"):
        design._generate_authored_chunk(object(), "task", page=page, record_counts={"actors": 1})
