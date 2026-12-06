"""Ordinary semantic worksheet strings must not be clipped by decoder grammar."""
import json
from types import SimpleNamespace
import pytest
from jsonschema import Draft202012Validator
from minecraft_mod_ai import authored_structured_design as design
from minecraft_mod_ai.planning_detail_slots import DETAIL_RECORDS, record_field_schema
from minecraft_mod_ai.worksheet_atomic_chunker import (
    WorksheetConcernChunk, pack_section_concerns, worksheet_chunk_schema,
    worksheet_adaptive_semantic_page_schema,
)
from minecraft_mod_ai.model_output_atomicity_contract import (
    effective_model_transport_schema, effective_structured_output_token_minimum,
)
from minecraft_mod_ai.token_budgeted_text import is_token_budgeted_text
from minecraft_mod_ai.fixed_template_generation import generate_fixed_template_value
from minecraft_mod_ai.llama_finish_reason_contract import (
    OUTPUT_EXHAUSTED, LlamaCompletionBoundaryError,
)

LONG = "The authoritative registered caller delegates the validated operation to its source-owned implementation. " * 14
LONG = LONG.rstrip()

@pytest.mark.parametrize("section,concern,field", [
    ("integration", "responsibilities", "caller"),
    ("integration", "responsibilities", "callee"),
    ("integration", "responsibilities", "contract"),
    ("verification", "success_cases", "given"),
    ("algorithm", "edge_cases", "result"),
])
def test_no_character_cap_at_storage_wire_or_reprojection(section, concern, field):
    page = WorksheetConcernChunk((concern,), {concern: (field,)})
    data = {concern: [{field: LONG}]}
    for schema in (
        worksheet_chunk_schema(section, page, record_counts={concern: 1}, model_transport=False),
        worksheet_chunk_schema(section, page, record_counts={concern: 1}),
        worksheet_adaptive_semantic_page_schema(section, page, record_counts={concern: 1}),
    ):
        for _ in range(3):
            prop = schema["properties"][concern]["items"]["properties"][field]
            assert is_token_budgeted_text(prop)
            assert "maxLength" not in prop
            assert Draft202012Validator(schema).is_valid(data)
            assert not Draft202012Validator(schema).is_valid({concern: [{}]})
            schema = effective_model_transport_schema(schema)
        assert effective_structured_output_token_minimum(schema) < 1024

def test_actual_responsibilities_generation_keeps_long_values_without_repair():
    concern = "responsibilities"
    class Router:
        def __init__(self): self.calls = 0
        def generate_text(self, role, messages, **kwargs):
            self.calls += 1
            assert role == "planner"
            fields = kwargs["response_schema"]["properties"][concern]["items"]["properties"]
            assert all("maxLength" not in schema for schema in fields.values())
            return json.dumps({concern: [
                {field: LONG if field == "caller" else field + " identity." for field in fields}
            ]})
    router = Router()
    counts = {key: 0 for key in DETAIL_RECORDS["integration"]}
    counts[concern] = 1
    chunks = pack_section_concerns("integration", record_counts=counts)
    request = design._PlannerSectionRequest(
        router=router, prompt="Delegate validated operations through the registered owner.",
        section="integration", completed={}, media_paths=(), chunks=chunks,
        slots=1, record_counts=counts,
    )
    pages = [(i, page) for i, page in enumerate(chunks, 1) if page[0] == concern]
    rows, projections = design._generate_concern_pages(request, concern, pages, initial_only=True)
    assert rows[0]["caller"] == LONG
    assert router.calls == 1
    assert any(item[concern][0].get("caller") == LONG for _, item in projections)

def test_real_output_exhaustion_is_not_accepted_as_finished_json():
    class Router:
        def generate_text(self, *args, **kwargs):
            raise LlamaCompletionBoundaryError("actual token exhaustion", kind=OUTPUT_EXHAUSTED)
    schema = {"type": "object", "properties": {
        "value": record_field_schema("integration", "responsibilities", "caller")},
        "required": ["value"], "additionalProperties": False}
    with pytest.raises(LlamaCompletionBoundaryError):
        generate_fixed_template_value(Router(), "planner", (), response_schema=schema)

def test_explicit_fabric_abi_is_not_relaxed():
    page = WorksheetConcernChunk(("entry_points",), {"entry_points": ("trigger",)})
    schema = worksheet_chunk_schema("integration", page, record_counts={"entry_points": 1})
    prop = schema["properties"]["entry_points"]["items"]["properties"]["trigger"]
    assert prop["maxLength"] == 96 and "pattern" in prop
    assert not Draft202012Validator(schema).is_valid({"entry_points": [{"trigger": LONG}]})

def test_lexical_failure_does_not_publish_unresolved_open_prose(monkeypatch):
    from copy import deepcopy
    from minecraft_mod_ai import fixed_template_generation
    from minecraft_mod_ai.worksheet_semantic_completion import complete_saturated_concern_rows
    req = SimpleNamespace(section="algorithm", feature=None,
        prompt="Reject invalid operations and preserve the prior state.",
        budget=None, router=SimpleNamespace(generate_text=lambda *a, **k: ""),
        media_paths=())
    concern = "edge_cases"
    page = WorksheetConcernChunk((concern,), {concern: ("result",)})
    original = [{"condition": "The operation is unauthorized.", "result": "Reject and"}]
    projected = [(0, {concern: [{"result": "Reject and"}]})]
    snapshot = deepcopy((original, projected))
    seen = []
    def model(*args, response_schema, **kwargs):
        seen.append(response_schema)
        assert is_token_budgeted_text(response_schema["properties"]["value"])
        return {"value": "TODO"}
    monkeypatch.setattr(fixed_template_generation, "generate_fixed_template_value", model)
    with pytest.raises(ValueError, match="WORKSHEET_OPEN_PROSE_UNRESOLVED"):
        complete_saturated_concern_rows(req, concern, [(0, page)], original, projected)
    assert (original, projected) == snapshot
    assert len(seen) == 1


def test_open_text_uses_context_token_budget_instead_of_field_size(monkeypatch):
    from minecraft_mod_ai import fixed_template_generation, model_context_budget
    monkeypatch.setattr(fixed_template_generation, "_role_config",
                        lambda *_: SimpleNamespace())
    monkeypatch.setattr(model_context_budget, "effective_context_tokens", lambda *_: 32768)
    class Router:
        def generate_text(self, role, messages, **kwargs):
            assert kwargs["output_token_ceiling"] == 32768
            assert is_token_budgeted_text(kwargs["response_schema"]["properties"]["value"])
            return json.dumps({"value": LONG})
    schema = {"type": "object", "properties": {
        "value": record_field_schema("integration", "responsibilities", "caller")},
        "required": ["value"], "additionalProperties": False}
    assert generate_fixed_template_value(Router(), "planner", (), response_schema=schema) == {"value": LONG}
