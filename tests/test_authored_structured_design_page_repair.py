"""Generic worksheet field repair with no invented gameplay defaults."""
from __future__ import annotations

import pytest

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
    page_spec = next(p for p in pack_section_concerns("behavior_contract") if "actors" in p)
    def fake(router, prompt, messages, page, schema, state_symbols, *, section_context, on_additional_call):
        fields = page_spec.field_projection["actors"]
        return {"actors": [{name: "TBD" for name in fields}]}
    monkeypatch.setattr(design, "_generate_authored_page_value", fake)
    page = design._PlannerPageRequest("behavior_contract", 1, 3, page_spec, {}, ())
    with pytest.raises(ValueError, match="PAGE_UNAUTHORED"):
        design._generate_authored_chunk(object(), "task", page=page, record_counts={"actors": 1})


def test_model_none_is_explicit_absence_only_for_nullable_field():
    from minecraft_mod_ai.planning_detail_slots import record_field_schema
    from minecraft_mod_ai.worksheet_atomic_chunker import worksheet_chunk_schema, WorksheetConcernChunk
    input_default = record_field_schema("behavior_contract", "inputs", "default")
    assert "null" in input_default["type"]
    page = WorksheetConcernChunk(("inputs",), {"inputs": ("default",)})
    schema = worksheet_chunk_schema("behavior_contract", page, record_counts={"inputs": 1})
    raw = {"inputs": [{"default": "none"}]}
    normalized = design._normalize_authored_nullable_absence(raw, schema)
    assert normalized == {"inputs": [{"default": None}]}
    assert raw["inputs"][0]["default"] == "none"  # no in-place mutation
    assert design._unresolved_authored_page(normalized, schema) == ()
    assert design._unresolved_authored_page({"inputs": [{}]}, schema)
    assert design._unresolved_authored_page({"inputs": [{"default": "TODO"}]}, schema)
    assert design._unresolved_authored_page({"inputs": [{"default": ""}]}, schema)
    assert design._unresolved_authored_page({"inputs": [{"default": "free"}]}, schema) == ()


def test_model_none_in_nonnullable_field_is_not_silently_accepted():
    from minecraft_mod_ai.worksheet_atomic_chunker import worksheet_chunk_schema, WorksheetConcernChunk
    page = WorksheetConcernChunk(("inputs",), {"inputs": ("name",)})
    schema = worksheet_chunk_schema("behavior_contract", page, record_counts={"inputs": 1})
    result = design._normalize_authored_nullable_absence({"inputs": [{"name": "none"}]}, schema)
    assert result["inputs"][0]["name"] == "none"
    assert design._unresolved_authored_page(result, schema)
    assert design._unresolved_authored_page({"inputs": [{"name": None}]}, schema)


def test_actual_trace_shape_does_not_trigger_repeated_authored_page_retry(monkeypatch):
    from minecraft_mod_ai.worksheet_atomic_chunker import WorksheetConcernChunk
    page = WorksheetConcernChunk(("inputs",), {"inputs": ("range", "default", "source")})
    section_page = design._PlannerPageRequest(
        "behavior_contract", 1, 3, page, {}, (),
    )
    calls = []
    def model(router, prompt, messages, page, schema, state_symbols,
              *, section_context, on_additional_call):
        calls.append(schema)
        return {"inputs": [{"range": "section_id", "default": "none", "source": "player"}]}
    monkeypatch.setattr(design, "_generate_authored_page_value", model)
    result = design._generate_authored_chunk(
        object(), "A game mod with modular spacecraft sections.",
        page=section_page, record_counts={"inputs": 1},
        on_additional_call=lambda: pytest.fail("a semantic no-default must not retry"),
    )
    assert calls and len(calls) == 1
    assert result["inputs"][0]["default"] is None


@pytest.mark.parametrize("feature", (
    "Support configurable object operations.",
    "Apply user-selected properties to existing entities.",
    "Build a stateful service with an event-driven trigger.",
    "Provide an executable behavior with observable results.",
))
def test_entry_condition_prompt_contains_no_unrequested_domain_examples(feature):
    # Source-plus-schema input, not past-failure examples or one game feature.
    from minecraft_mod_ai.worksheet_atomic_chunker import pack_section_concerns
    page = next(
        p for p in pack_section_concerns("behavior_contract")
        if p[0] == "entry_conditions"
    )
    messages = design._authored_chunk_messages(
        feature,
        section="behavior_contract",
        chunk_index=1, chunk_count=1,
        concerns=page,
        completed={},
        record_counts={"entry_conditions": 1},
    )
    joined = "\n".join(item["content"].lower() for item in messages)
    assert feature.lower() in joined
    assert "screen-opening event" not in joined
    assert "do not invent a ui merely" not in joined


def test_all_canonical_concerns_share_one_semantic_authority_with_first_page():
    """No section may rely on a different semantic contract during repair."""
    from minecraft_mod_ai.planning_detail_slots import DETAIL_RECORDS
    from minecraft_mod_ai.task_template_catalog import load_record_template

    for section, concerns in DETAIL_RECORDS.items():
        chunks = pack_section_concerns(
            section, record_counts={name: 1 for name in concerns},
        )
        for concern in concerns:
            page = next(chunk for chunk in chunks if chunk[0] == concern)
            template = load_record_template(f"feature/{section}/{concern}")
            messages = design._authored_chunk_messages(
                "Original source requirement without domain assumptions",
                section=section,
                chunk_index=1,
                chunk_count=len(chunks),
                concerns=page,
                completed={},
                record_counts={concern: 1},
            )
            authoring = messages[-1]["content"]
            assert template["task"] in authoring, (section, concern)
            assert "Active concern semantic contract" in authoring
            assert "Original source requirement" in authoring


def test_generic_concern_contract_prevents_unrelated_result_as_activation():
    from minecraft_mod_ai.task_template_catalog import load_record_template
    contract = load_record_template("feature/behavior_contract/entry_conditions")
    rules = " ".join(contract.get("rules", ())).lower()
    assert "distinct activation event" in rules
    assert "operation's output" in rules


def test_ordering_and_timing_semantics_define_distinct_temporal_records():
    from minecraft_mod_ai.task_template_catalog import load_record_template
    contract = load_record_template(
        "feature/behavior_contract/ordering_and_timing"
    )
    rules = " ".join(contract["rules"]).lower()
    assert "independently meaningful activation" in rules
    assert "different resulting state" in rules
    assert "distinct source-required event" in rules
