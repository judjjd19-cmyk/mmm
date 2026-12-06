"""Exact-scalar recovery under the original finite-page planner contract."""
import json
from copy import deepcopy
from types import SimpleNamespace

import pytest

from minecraft_mod_ai.worksheet_atomic_chunker import WorksheetConcernChunk
from minecraft_mod_ai.worksheet_semantic_completion import complete_saturated_concern_rows


@pytest.fixture(autouse=True)
def explicit_bounded_contract_for_legacy_repair_tests(monkeypatch):
    """Exercise the bounded-schema repair branch, not ordinary worksheet generation."""
    from minecraft_mod_ai import worksheet_atomic_chunker as chunker
    from minecraft_mod_ai import worksheet_semantic_completion as completion

    old_chunk = chunker.worksheet_chunk_schema
    old_adaptive = chunker.worksheet_adaptive_semantic_page_schema
    def bounded_chunk(*args, **kwargs):
        kwargs["sizing_only"] = True
        return old_chunk(*args, **kwargs)
    def bounded_adaptive(*args, **kwargs):
        kwargs["sizing_only"] = True
        return old_adaptive(*args, **kwargs)
    monkeypatch.setattr(chunker, "worksheet_chunk_schema", bounded_chunk)
    monkeypatch.setattr(chunker, "worksheet_adaptive_semantic_page_schema", bounded_adaptive)
    monkeypatch.setattr(completion, "worksheet_chunk_schema", bounded_chunk)
    if "worksheet_chunk_schema" in globals():
        monkeypatch.setitem(globals(), "worksheet_chunk_schema", bounded_chunk)



def _request():
    return SimpleNamespace(
        section="integration",
        router=type("Router", (), {"generate_text": lambda *a, **k: ""})(),
        prompt="Implement a source-owned lifecycle", budget=None,
        feature={"source_span": {"text": "Implement a source-owned lifecycle"}},
    )


def _page(draft):
    page = WorksheetConcernChunk(
        ("initialization_order",), {"initialization_order": ("order",)},
    )
    return (page, [{"order": draft}],
            [(0, {"initialization_order": [{"order": draft}]})])


@pytest.mark.parametrize("full_row_authored", [False, True])
def test_saturated_literal_has_one_typed_reauthor_without_page_mutation(monkeypatch, full_row_authored):
    from minecraft_mod_ai import fixed_template_generation
    calls = []
    def model(_router, _role, _messages, *, response_schema, **kwargs):
        calls.append(response_schema)
        assert list(response_schema["properties"]) == ["value"]
        assert response_schema["properties"]["value"]["maxLength"] == 512
        return {"value": "before_content_registration"}
    monkeypatch.setattr(fixed_template_generation, "generate_fixed_template_value", model)
    page, rows, projections = _page("x" * 160)
    updated, checkpoints = complete_saturated_concern_rows(
        _request(), "initialization_order", [(0, page)], rows, projections,
        full_row_authored=full_row_authored,
    )
    assert updated == [{"order": "before_content_registration"}]
    assert checkpoints[0][1]["initialization_order"] == updated
    assert rows == [{"order": "x" * 160}]
    assert len(calls) == 1


def test_short_literal_no_reauthor_and_same_value_fails_closed(monkeypatch):
    from minecraft_mod_ai import fixed_template_generation
    page, rows, projections = _page("before_registry")
    updated, _ = complete_saturated_concern_rows(
        _request(), "initialization_order", [(0, page)], rows, projections,
    )
    assert updated == rows
    page, rows, projections = _page("x" * 160)
    monkeypatch.setattr(
        fixed_template_generation, "generate_fixed_template_value",
        lambda *a, **k: {"value": "x" * 160},
    )
    with pytest.raises(ValueError, match="WORKSHEET_LITERAL_ATOM_UNRESOLVED"):
        complete_saturated_concern_rows(
            _request(), "initialization_order", [(0, page)], rows, projections,
        )


def test_canonical_literal_atom_has_proven_finite_compound_budget():
    from minecraft_mod_ai.fixed_template_generation import generate_fixed_template_value
    calls = []
    class Router:
        def generate_text(self, _role, _messages, **kwargs):
            calls.append(kwargs["output_token_ceiling"])
            return json.dumps({"value": "before_registration"})
    schema = {
        "type": "object",
        "properties": {"value": {
            "type": "string", "minLength": 1, "maxLength": 512,
        }},
        "required": ["value"], "additionalProperties": False,
    }
    assert generate_fixed_template_value(
        Router(), "planner", (), response_schema=schema, enable_tools=False,
    ) == {"value": "before_registration"}
    assert len(calls) == 1 and 0 < calls[0] <= 4096


@pytest.mark.parametrize("unresolved", ["TODO", "<|im_end|>"])
def test_literal_repair_cannot_publish_invalid_semantics(monkeypatch, unresolved):
    from minecraft_mod_ai import fixed_template_generation

    monkeypatch.setattr(fixed_template_generation, "generate_fixed_template_value",
                        lambda *a, **k: {"value": unresolved})
    page, rows, projections = _page("x" * 160)
    with pytest.raises(ValueError, match="WORKSHEET_LITERAL_ATOM_UNRESOLVED"):
        complete_saturated_concern_rows(_request(), "initialization_order", [(0, page)],
                                        rows, projections)
