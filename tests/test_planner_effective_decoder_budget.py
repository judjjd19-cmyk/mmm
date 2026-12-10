"""Planner model budget is owned by the effective decoder schema, not a logical estimate."""
from __future__ import annotations

import ast
import inspect
from copy import deepcopy

import pytest

from minecraft_mod_ai import authored_structured_design as design
from minecraft_mod_ai import fixed_template_generation
from minecraft_mod_ai.model_output_atomicity_contract import (
    effective_model_transport_schema,
    effective_structured_output_token_ceiling,
    structured_output_token_ceiling,
)
from minecraft_mod_ai.planning_detail_slots import DETAIL_RECORDS
from minecraft_mod_ai.worksheet_atomic_chunker import (
    pack_section_concerns,
    worksheet_chunk_schema,
)


def test_planner_pages_have_one_budget_authority():
    """No planner call site should pre-derive a ceiling from a logical schema."""
    tree = ast.parse(inspect.getsource(design))
    calls = [
        node for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "generate_fixed_template_value"
    ]
    assert len(calls) >= 6
    assert all(
        all(keyword.arg != "output_token_ceiling" for keyword in call.keywords)
        for call in calls
    )


@pytest.mark.parametrize(
    ("section", "concern", "logical_overflow"),
    [
        ("behavior_contract", "actors", False),
        ("integration", "entry_points", True),
        ("verification", "success_cases", False),
    ],
)
def test_redundant_logical_schema_constraints_do_not_block_valid_transport(
    monkeypatch, section, concern, logical_overflow,
):
    """A logical upper bound can exceed 4096 while llama's actual page fits.

    Repeated allOf fragments are redundant logical constraints. The native
    sampler projects them away; the model budget must use that projection too.
    """
    counts = {name: 1 for name in DETAIL_RECORDS[section]}
    chunks = pack_section_concerns(section, record_counts=counts)
    chunk = next(page for page in chunks if page[0] == concern)
    schema = worksheet_chunk_schema(
        section, chunk, record_counts={concern: 1},
    )

    # The same record constraint repeated does not require the model to emit
    # repeated records. The logical conservative estimator intentionally
    # over-counts allOf, while the effective decoder schema does not.
    logical = deepcopy(schema)
    logical["allOf"] = [deepcopy(schema) for _ in range(16)]
    if logical_overflow:
        with pytest.raises(ValueError, match="atomic output (budget|bound)"):
            structured_output_token_ceiling(logical)
    else:
        # The current token-budgeted record schema already caps the logical
        # estimator. Keep a distinct fixture for the real overflow case.
        assert structured_output_token_ceiling(logical) == 4096
    effective_ceiling = structured_output_token_ceiling(
        effective_model_transport_schema(logical)
    )
    assert effective_structured_output_token_ceiling(logical) == effective_ceiling
    assert effective_ceiling <= 4096

    observed = []

    def fake_generate(router, role, messages, **kwargs):
        observed.append(kwargs)
        return {concern: [{}]}

    monkeypatch.setattr(
        fixed_template_generation, "generate_fixed_template_value", fake_generate,
    )
    page = design._PlannerPageRequest(
        section, 1, len(chunks), chunk, {}, (),
    )
    result = design._generate_authored_page_value(
        object(), "Arbitrary user-defined behavior", (), page,
        logical, None,
    )
    assert result == {concern: [{}]}
    assert len(observed) == 1
    assert observed[0]["response_schema"] is logical
    assert "output_token_ceiling" not in observed[0]


def test_real_planner_transport_uses_effective_schema_not_logical_allof():
    """Exercise the actual fixed-template boundary with a schema inflated only by allOf."""
    import json

    base = {
        "type": "object",
        "properties": {"value": {"type": "string", "minLength": 1, "maxLength": 100}},
        "required": ["value"],
        "additionalProperties": False,
    }
    logical = deepcopy(base)
    logical["allOf"] = [deepcopy(base) for _ in range(16)]
    with pytest.raises(ValueError, match="global atomic output bound"):
        structured_output_token_ceiling(logical)

    transport = effective_model_transport_schema(logical)
    limit = effective_structured_output_token_ceiling(logical)
    seen = []

    class CapturingRouter:
        def generate_text(self, role, messages, **kwargs):
            seen.append((role, messages, kwargs))
            return json.dumps({"value": "source-grounded"})

    result = fixed_template_generation.generate_fixed_template_value(
        CapturingRouter(),
        "planner",
        ({"role": "user", "content": "Any user requirement"},),
        response_schema=logical,
        enable_tools=False,
    )
    assert result == {"value": "source-grounded"}
    assert len(seen) == 1
    assert seen[0][0] == "planner"
    assert seen[0][2]["response_schema"] == transport
    assert seen[0][2]["output_token_ceiling"] == limit
    assert limit <= 4096


def test_bounded_object_pager_retains_all_host_fields_with_combinator_constraints():
    from minecraft_mod_ai.bounded_structured_object import bounded_object_pages

    leaf = {"type": "string", "maxLength": 100}
    host_leaf = deepcopy(leaf)
    host_leaf["allOf"] = [deepcopy(leaf) for _ in range(16)]
    schema = {
        "type": "object",
        "properties": {
            "first": host_leaf,
            "second": {"type": "string", "maxLength": 100},
        },
        "required": ["first", "second"],
        "additionalProperties": False,
    }
    with pytest.raises(ValueError, match="global atomic output bound"):
        structured_output_token_ceiling(schema)
    pages = bounded_object_pages(schema)
    assert [name for part in pages for name in part["properties"]] == [
        "first", "second",
    ]
    assert all(effective_structured_output_token_ceiling(page) <= 4096 for page in pages)


def test_advisory_planner_packs_using_effective_budget(monkeypatch):
    from minecraft_mod_ai import central_intelligence_amplifier as research

    leaf = {"type": "string", "maxLength": 100}
    host_leaf = deepcopy(leaf)
    host_leaf["allOf"] = [deepcopy(leaf) for _ in range(16)]
    schema = {
        "type": "object",
        "properties": {
            "analysis": {
                "type": "object",
                "properties": {"first": host_leaf, "second": leaf},
                "required": ["first", "second"],
                "additionalProperties": False,
            }
        },
        "required": ["analysis"],
        "additionalProperties": False,
    }
    seen = []

    def fake(_router, role, _messages, *, response_schema, **kwargs):
        assert role == "planner"
        seen.append(response_schema)
        return {name: f"value-for-{name}" for name in response_schema["properties"]}

    monkeypatch.setattr(research, "generate_fixed_template_value", fake)
    result = research._generate_atomic_research_object(
        object(), "planner", ({"role": "user", "content": "Generic source"},),
        schema=schema, wrapper="analysis",
    )
    assert result == {"first": "value-for-first", "second": "value-for-second"}
    assert len(seen) == 1
    assert list(seen[0]["properties"]) == ["first", "second"]



def test_compound_profile_has_one_common_proven_budget_authority():
    """Ordinary pages remain capped, pre-paged finite compound values may fit."""
    import json
    from minecraft_mod_ai.execution_contract_policy import (
        SCHEMA_PLANNER_BUDGET_PROFILE_KEY,
        PLANNER_BUDGET_PROFILE_COMPOUND,
        PLANNER_RECORD_PAGE_OUTPUT_TOKEN_CEILING,
        PLANNER_COMPOUND_PAGE_OUTPUT_TOKEN_CEILING,
    )
    from minecraft_mod_ai.fixed_template_generation import generate_fixed_template_value
    from minecraft_mod_ai.model_output_atomicity_contract import (
        effective_structured_output_token_ceiling,
    )

    compound = {
        "type": "object",
        "properties": {
            "entries": {
                "type": "array", "minItems": 1, "maxItems": 6,
                "items": {
                    "type": "object",
                    "properties": {
                        "key": {"type": "string", "maxLength": 64},
                        "value": {"type": "string", "maxLength": 64},
                    },
                    "required": ["key", "value"], "additionalProperties": False,
                },
            }
        },
        "required": ["entries"], "additionalProperties": False,
    }
    derived = effective_structured_output_token_ceiling(
        compound, absolute_ceiling=None,
    )
    assert PLANNER_RECORD_PAGE_OUTPUT_TOKEN_CEILING < derived
    assert derived <= PLANNER_COMPOUND_PAGE_OUTPUT_TOKEN_CEILING
    class Router:
        def generate_text(self, role, messages, **kwargs):
            assert kwargs["output_token_ceiling"] == derived
            assert SCHEMA_PLANNER_BUDGET_PROFILE_KEY not in kwargs["response_schema"]
            return json.dumps({"entries": [{"key": "a", "value": "b"}]})
    from copy import deepcopy
    with pytest.raises(ValueError, match="MODEL_TRANSPORT_NOT_FINITE"):
        generate_fixed_template_value(Router(), "planner", (),
                                      response_schema=compound)
    marked = deepcopy(compound)
    marked[SCHEMA_PLANNER_BUDGET_PROFILE_KEY] = PLANNER_BUDGET_PROFILE_COMPOUND
    assert generate_fixed_template_value(
        Router(), "planner", (), response_schema=marked,
    ) == {"entries": [{"key": "a", "value": "b"}]}
