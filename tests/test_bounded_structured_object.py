"""Generic fixed-object paging contracts; independent of game prompts."""
from __future__ import annotations

import pytest
from jsonschema import ValidationError

from minecraft_mod_ai.bounded_structured_object import (
    bounded_object_pages,
    generate_bounded_fixed_object,
)
from minecraft_mod_ai.model_output_atomicity_contract import (
    structured_output_token_ceiling,
)
from minecraft_mod_ai import fixed_template_generation


def _large_schema():
    # Deliberately exceeds a single atomic page without one oversized field.
    sizes = (300, 160, 160, 160)
    properties = {
        f"field_{i}": {"type": "string", "maxLength": size}
        for i, size in enumerate(sizes)
    }
    return {
        "type": "object",
        "properties": properties,
        "required": list(properties),
        "additionalProperties": False,
    }


def test_oversized_fixed_object_is_partitioned_without_changing_field_schemas():
    schema = _large_schema()
    with pytest.raises(ValueError, match="global atomic output bound"):
        structured_output_token_ceiling(schema)
    pages = bounded_object_pages(schema)
    assert len(pages) >= 2
    assert [key for page in pages for key in page["properties"]] == list(
        schema["properties"]
    )
    assert all(
        page["properties"][key] == schema["properties"][key]
        for page in pages
        for key in page["properties"]
    )
    assert all(structured_output_token_ceiling(page) <= 4096 for page in pages)


def test_bounded_generation_reassembles_every_field_and_keeps_original_user_input(
    monkeypatch,
):
    schema = _large_schema()
    model_requests = []
    def generate(_router, _role, messages, *, response_schema, **kwargs):
        model_requests.append((
            tuple(response_schema["properties"]),
            messages,
            kwargs["output_token_ceiling"],
        ))
        assert messages[-1]["content"] == "original requirement"
        return {key: f"value_for_{key}" for key in response_schema["properties"]}
    monkeypatch.setattr(
        fixed_template_generation, "generate_fixed_template_value", generate,
    )
    value = generate_bounded_fixed_object(
        object(), "planner",
        ({"role": "system", "content": "Extract exact source fields."},
         {"role": "user", "content": "original requirement"}),
        response_schema=schema,
        description="Generic fixed-schema request",
    )
    assert len(model_requests) >= 2
    assert value == {
        key: f"value_for_{key}" for key in schema["properties"]
    }
    assert all(ceiling <= 4096 for _, _, ceiling in model_requests)
    assert "value_for_field_0" in str(model_requests[-1][1])


def test_one_atomic_field_over_limit_is_detected_before_model_inference(monkeypatch):
    called = []
    monkeypatch.setattr(
        fixed_template_generation, "generate_fixed_template_value",
        lambda *_a, **_kw: called.append(True),
    )
    schema = {
        "type": "object",
        "properties": {"a": {"type": "string", "maxLength": 800}},
        "required": ["a"],
        "additionalProperties": False,
    }
    with pytest.raises(ValueError, match="ATOMIC_FIELD_EXCEEDS_LIMIT"):
        generate_bounded_fixed_object(
            object(), "planner", (), response_schema=schema,
            description="Oversized indivisible field",
        )
    assert not called


def test_missing_page_field_never_counts_as_accepted(monkeypatch):
    schema = _large_schema()
    def fake(_router, _role, messages, *, response_schema, **kwargs):
        if "field_3" in response_schema["properties"]:
            return {}
        return {key: "approved" for key in response_schema["properties"]}
    monkeypatch.setattr(
        fixed_template_generation, "generate_fixed_template_value", fake,
    )
    with pytest.raises(ValidationError):
        generate_bounded_fixed_object(
            object(), "planner", (),
            response_schema=schema,
            description="Must preserve full field coverage",
        )


@pytest.mark.parametrize("broken", (
    {"type": "object", "properties": {"a": {"type": "string", "maxLength": 1}},
     "required": [], "additionalProperties": False},
    {"type": "object", "properties": {"a": {"type": "string", "maxLength": 1}},
     "required": ["a"], "additionalProperties": True},
    {"type": "object", "properties": {},
     "required": [], "additionalProperties": False},
))
def test_non_fixed_or_open_objects_are_never_silently_truncated(broken):
    with pytest.raises(ValueError, match="BOUNDED_OBJECT_"):
        bounded_object_pages(broken)


def test_large_field_count_does_not_impose_total_record_limit():
    # Pagination is driven by the proven byte/JSON bound, not an arbitrary
    # first-N-record or number-of-prompts restriction.
    schema = {
        "type": "object",
        "properties": {
            f"field_{i}": {"type": "string", "maxLength": 32}
            for i in range(120)
        },
        "required": [f"field_{i}" for i in range(120)],
        "additionalProperties": False,
    }
    pages = bounded_object_pages(schema)
    assert len(pages) > 1
    assert sum(len(page["properties"]) for page in pages) == 120
    assert all(structured_output_token_ceiling(page) <= 4096 for page in pages)


def test_fixed_object_pager_does_not_project_away_extra_model_fields(monkeypatch):
    schema = _large_schema()
    from minecraft_mod_ai import fixed_template_generation

    def generate(_router, _role, messages, *, response_schema, **kwargs):
        return {
            **{key: "value" for key in response_schema["properties"]},
            "unbound_original_requirement": "important",
        }

    monkeypatch.setattr(
        fixed_template_generation, "generate_fixed_template_value", generate,
    )
    with pytest.raises(ValidationError, match="Additional properties"):
        generate_bounded_fixed_object(
            object(), "planner", (),
            response_schema=schema,
            description="No silent semantic projection",
        )
