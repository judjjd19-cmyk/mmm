"""Cross-layer regression: model-authored atomic state transaction is representable
by the exact schema and Java compiler after host page assembly.
"""
from __future__ import annotations

import pytest
from jsonschema import Draft202012Validator, ValidationError

from minecraft_mod_ai.structured_state_runtime import (
    StateSymbolTable, state_concern_schema, mutations_schema,
    validate_mutation_ir, compile_mutation_ir, validate_state_concern,
)


def _symbols():
    return StateSymbolTable([
        {"name": name, "type": "int", "owner": "ship",
         "unit": "units", "domain": "0..100", "default": "0"}
        for name in ("fuel", "heat", "shield", "hull")
    ])


def _mutation(name):
    return {"target": name, "operator": "=",
            "value": {"kind": "number", "value": "1"}}


@pytest.mark.parametrize("size", [3, 4])
def test_author_supported_atomic_transaction_survives_schema_and_java(size):
    symbols = _symbols()
    rows = [_mutation(name) for name in ("fuel", "heat", "shield", "hull")[:size]]
    schema = state_concern_schema("updates", allowed_state_symbols=symbols)
    record = {"trigger": "launch", "owner": "ship", "mutation": rows}
    Draft202012Validator.check_schema(schema)
    Draft202012Validator(schema).validate(record)
    validate_state_concern("updates", [record], symbols=symbols)
    validate_mutation_ir(rows, symbols=symbols)
    generated = compile_mutation_ir(rows, declared=symbols.declared_names)
    for name in ("fuel", "heat", "shield", "hull")[:size]:
        assert 'setState("' + name + '"' in generated


def test_unlimited_atomic_schema_does_not_allow_undeclared_state_mutation():
    symbols = _symbols()
    schema = state_concern_schema("updates", allowed_state_symbols=symbols)
    with pytest.raises(ValidationError):
        Draft202012Validator(schema).validate({
            "trigger": "launch", "owner": "ship",
            "mutation": [_mutation("fuel"), _mutation("invented")],
        })


def test_explicitly_empty_state_inventory_still_requires_empty_mutation():
    empty = StateSymbolTable([])
    schema = mutations_schema(empty)
    assert schema["maxItems"] == 0
    Draft202012Validator(schema).validate([])
    with pytest.raises(ValidationError):
        Draft202012Validator(schema).validate([_mutation("invented")])
