"""Production record paging preserves the full source record with fewer turns."""
from copy import deepcopy

from jsonschema import Draft202012Validator

from minecraft_mod_ai import single_record_template as single


def _scalar_schema(n, *, max_length=8):
    fields = [f"field_{i}" for i in range(n)]
    return {
        "type": "object",
        "properties": {
            name: {"type": "string", "minLength": 1, "maxLength": max_length}
            for name in fields
        },
        "required": fields,
        "additionalProperties": False,
    }


def test_small_twelve_field_record_is_single_model_page():
    schema = _scalar_schema(12)
    pages = single._atomic_record_schema_slices(schema, identifier="synthetic/compact")
    assert len(pages) == 1
    assert pages[0]["required"] == schema["required"]
    Draft202012Validator(pages[0]).validate({
        key: "value" for key in schema["required"]
    })


def test_page_packing_is_source_order_preserving_and_never_drops_fields():
    schema = _scalar_schema(11, max_length=240)
    pages = single._atomic_record_schema_slices(schema, identifier="synthetic/large")
    assert len(pages) > 1
    emitted = [field for page in pages for field in page["required"]]
    assert emitted == schema["required"]
    for page in pages:
        assert page["additionalProperties"] is False
        assert page["required"] == list(page["properties"])
        from minecraft_mod_ai.model_output_atomicity_contract import (
            effective_structured_output_token_ceiling,
        )
        assert effective_structured_output_token_ceiling(page) <= 4096


def test_packed_record_is_single_atomic_checkpoint_and_replay_no_model(monkeypatch):
    schema = _scalar_schema(8)
    template = {
        "id": "synthetic/compact",
        "task": "Fill the 8 distinct fields.",
        "rules": ["Each field must have its source-owned value."],
        "record_schema": deepcopy(schema),
    }
    monkeypatch.setattr(single, "load_record_template", lambda _name: template)
    monkeypatch.setattr(single, "task_context", lambda _template, context: context)
    monkeypatch.setattr(
        single, "context_bound_record_schema",
        lambda _name, _schema, _ctx: deepcopy(schema),
    )
    monkeypatch.setattr(single, "task_binding", lambda _template, _ctx, _refs: "stable-record")

    calls, checkpoints = [], []
    def generate(_router, role, messages, *, response_schema, **kwargs):
        assert role == "planner"
        assert kwargs["enable_tools"] is False
        assert len(response_schema["required"]) == 8
        calls.append(kwargs["tool_name"])
        return {key: "good" for key in response_schema["required"]}
    value = single.run_single_record_template(
        object(), "synthetic/compact",
        context={"original": "Every required field is distinct"},
        generator=generate,
        checkpoint=lambda key, content: checkpoints.append((key, content)),
    )
    assert value == {key: "good" for key in schema["required"]}
    assert len(calls) == 1
    assert checkpoints == [("single:stable-record", value)]

    def must_not_call(*_args, **_kwargs):
        raise AssertionError("replay must use the complete validated record")
    again = single.run_single_record_template(
        object(), "synthetic/compact",
        context={"original": "Every required field is distinct"},
        generator=must_not_call,
        progress=dict(checkpoints),
    )
    assert again == value


def test_atomically_rejects_partial_response_without_saving_checkpoint(monkeypatch):
    schema = _scalar_schema(7)
    template = {"id": "synthetic/broken", "task": "Fill fields",
                "rules": ["All fields required"], "record_schema": schema}
    monkeypatch.setattr(single, "load_record_template", lambda _id: template)
    monkeypatch.setattr(single, "task_context", lambda _template, ctx: ctx)
    monkeypatch.setattr(single, "context_bound_record_schema",
                        lambda _id, _schema, _ctx: deepcopy(schema))
    monkeypatch.setattr(single, "task_binding", lambda *_: "broken")
    saved = []
    from jsonschema import ValidationError
    import pytest
    with pytest.raises(ValidationError):
        single.run_single_record_template(
            object(), "synthetic/broken", context={},
            generator=lambda _r, _role, _msgs, **_kw: {"field_0": "value"},
            checkpoint=lambda *args: saved.append(args),
        )
    assert saved == []
