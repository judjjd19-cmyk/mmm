import pytest
from minecraft_mod_ai.recipe_source_contract import (
    _unit_schema,
    _validate_units,
    _project_unit,
    TransferContractRejected,
)
from jsonschema import Draft202012Validator


def unit(clause, inputs, result="plate"):
    return {
        "source_ref": "resource.purpose",
        "clause": clause,
        "result_quote": result,
        "inputs": inputs,
    }


def inp(quote, quantity, occurrence=0):
    return {"quote": quote, "quantity": quantity, "occurrence": occurrence}


def validate(clause, inputs, result="plate"):
    u = unit(clause, inputs, result)
    texts = {"resource.purpose": clause}
    Draft202012Validator(_unit_schema(texts)).validate({"units": [u]})
    _validate_units(texts, [u])
    return u


def test_source_cardinality_closed_before_decode():
    schema = _unit_schema({"resource.purpose": "consume one ore to make plate"})
    a = schema["properties"]["units"]
    assert a["maxItems"] > 0
    s = a["items"]["properties"]["inputs"]
    assert s["maxItems"] > 0
    assert not Draft202012Validator(schema).is_valid(
        {"units": [unit("consume one ore to make plate", [inp("ore", 1)] * 189)]}
    )


def test_quantity_not_repeat_array_and_exact_host_count():
    a = validate("consume 3 raw ore to make plate", [inp("raw ore", 3)])
    row, _ = _project_unit(
        a,
        {
            "execution_owner": "runtime_action",
            "kind": "crafting_recipe",
            "inputs": {"i0": "ore"},
            "result": "plate",
            "runtime_details": "station",
        },
        set(),
    )
    assert row["ingredients"] == ["ore"] * 3
    for wrong in (1, 2, 4, 189):
        with pytest.raises(TransferContractRejected):
            _validate_units(
                {"resource.purpose": a["clause"]},
                [unit(a["clause"], [inp("raw ore", wrong)])],
            )


def test_unique_occurrences_and_absent_quote():
    c = "consume one ore and one ore to make plate"
    a = validate(c, [inp("ore", 1, 0), inp("ore", 1, 1)])
    row, _ = _project_unit(
        a,
        {
            "execution_owner": "runtime_action",
            "kind": "crafting_recipe",
            "inputs": {"i0": "ore"},
            "result": "plate",
            "runtime_details": "station",
        },
        set(),
    )
    assert row["ingredients"] == ["ore", "ore"]
    for bad in ([inp("ore", 1)] * 2, [inp("nonexistent", 1)], [inp("ore", 1, 3)]):
        with pytest.raises(TransferContractRejected):
            _validate_units({"resource.purpose": c}, [unit(c, bad)])


def test_korean_and_wrong_adjacent_number():
    validate("사과 3개를 소비하여 과자 제작", [inp("사과", 3)], "과자")
    c = "5초 후 ore를 소비해서 plate 제작"
    assert not Draft202012Validator(_unit_schema({"resource.purpose": c})).is_valid(
        {"units": [unit(c, [inp("ore", 5)])]}
    )
    with pytest.raises(TransferContractRejected):
        _validate_units({"resource.purpose": c}, [unit(c, [inp("ore", 5)])])
    with pytest.raises(TransferContractRejected):
        validate("consume 2 or 3 ore to make plate", [inp("ore", 3)])


def test_source_quote_not_model_material_context():
    c = "Each entry binds exactly one crop to exactly one dish."
    with pytest.raises(TransferContractRejected):
        _validate_units(
            {"resource.purpose": c}, [unit(c, [inp("spring_harvest", 1)], "dish")]
        )


def test_source_optional_layout_proof_does_not_weaken_normal_fixed_array():
    from minecraft_mod_ai.model_output_atomicity_contract import (
        effective_model_transport_schema,
        effective_structured_output_token_ceiling,
        effective_structured_output_token_minimum,
    )
    from minecraft_mod_ai.token_budgeted_text import (
        token_budgeted_array,
        TOKEN_BUDGETED_ARRAY,
    )

    plain = {
        "type": "array",
        "items": {"type": "string", "enum": ["one", "two"]},
        "minItems": 12,
        "maxItems": 12,
    }
    assert effective_structured_output_token_minimum(plain) > 64
    tagged = token_budgeted_array(
        {"type": "string", "enum": ["one", "two"]}, min_items=1, source_max_items=500
    )
    eff = effective_model_transport_schema(tagged)
    assert eff["maxItems"] == 500
    assert effective_structured_output_token_ceiling(tagged) == 4096
    # Merely setting the old open-array marker on a fixed array does not make it optional.
    assert effective_structured_output_token_minimum(
        {**plain, TOKEN_BUDGETED_ARRAY: True}
    ) == effective_structured_output_token_minimum(plain)
    with pytest.raises(ValueError):
        token_budgeted_array({"type": "boolean"}, min_items=2, source_max_items=2)


def test_source_schema_has_finite_actual_wire_budget():
    from minecraft_mod_ai.model_output_atomicity_contract import (
        effective_model_transport_schema,
        effective_structured_output_token_minimum,
        effective_structured_output_token_ceiling,
    )

    texts = {f"ref{i}": ("consume two raw ore to make plate. " * 20) for i in range(50)}
    schema = _unit_schema(texts)
    wire = effective_model_transport_schema(schema)
    assert (
        wire["properties"]["units"]["maxItems"]
        == schema["properties"]["units"]["maxItems"]
    )
    assert effective_structured_output_token_minimum(schema) < 4096
    assert effective_structured_output_token_ceiling(schema) == 4096


def test_embedded_count_cannot_masquerade_as_item_name():
    with pytest.raises(TransferContractRejected):
        validate("consume 3 raw ore to make plate", [inp("3 raw ore", 1)])
    with pytest.raises(TransferContractRejected):
        validate("사과 3개를 소비하여 과자 제작", [inp("사과 3개", 1)], "과자")


def test_source_schema_real_fixed_planner_transport_admission():
    import json
    from types import SimpleNamespace
    from minecraft_mod_ai.model_registry import ModelRegistry
    from minecraft_mod_ai.fixed_template_generation import generate_fixed_planner_value

    clause = "consume 3 raw ore to make plate"
    texts = {
        "resource.purpose": clause,
        **{f"r{i}": ("consume two raw ore to make plate. " * 10) for i in range(40)},
    }
    schema = _unit_schema(texts)
    expected = {"units": [unit(clause, [inp("raw ore", 3)])]}
    seen = []

    def generate(role, messages, **kwargs):
        seen.append(kwargs)
        assert (
            kwargs["response_schema"]["properties"]["units"]["maxItems"]
            == schema["properties"]["units"]["maxItems"]
        )
        assert (
            kwargs["response_schema"]["properties"]["units"]["items"]["properties"][
                "inputs"
            ]["maxItems"]
            == schema["properties"]["units"]["items"]["properties"]["inputs"][
                "maxItems"
            ]
        )
        assert kwargs["output_token_ceiling"] > 0
        return json.dumps(expected)

    router = SimpleNamespace(
        registry=ModelRegistry(),
        profile="Muse-Glimmer-1.5-30B-Nagi-v2",
        generate_text=generate,
    )
    assert (
        generate_fixed_planner_value(
            router,
            ({"role": "user", "content": "Parse exact transfer witnesses."},),
            response_schema=schema,
        )
        == expected
    )
    assert len(seen) == 1


@pytest.mark.parametrize(
    "phrase",
    [
        "2.5 ore",
        "-2 ore",
        "at least 3 ore",
        "about 3 ore",
        "two hundred ore",
        "2-3 ore",
    ],
)
def test_unsupported_or_ambiguous_quantity_is_not_one(phrase):
    clause = "consume " + phrase + " to make plate"
    with pytest.raises(TransferContractRejected):
        _validate_units({"resource.purpose": clause}, [unit(clause, [inp("ore", 1)])])


def test_supported_compound_and_grouped_integers_preserve_count():
    validate("consume twenty-one ore to make plate", [inp("ore", 21)])
    validate("consume 1,000 ore to make plate", [inp("ore", 1000)])
    with pytest.raises(TransferContractRejected):
        validate("consume twenty-one ore to make plate", [inp("ore", 1)])


def test_subword_or_broad_quantity_quote_rejected():
    with pytest.raises(TransferContractRejected):
        validate("consume one sting to make plate", [inp("tin", 1)])
    with pytest.raises(TransferContractRejected):
        validate("consume 3 raw ore to make plate", [inp("consume 3 raw ore", 1)])


def test_large_valid_source_count_requires_real_runtime_memory(monkeypatch):
    from minecraft_mod_ai import model_runtime_performance, runtime_memory_watchdog

    monkeypatch.setattr(
        model_runtime_performance, "_available_memory_bytes", lambda: 1024 * 1024
    )
    monkeypatch.setattr(
        runtime_memory_watchdog, "_cgroup_memory", lambda: (0, 1024 * 1024, {})
    )
    a = validate(
        "consume 1000000000 raw ore to make plate", [inp("raw ore", 1000000000)]
    )
    with pytest.raises(TransferContractRejected, match="CAPACITY_INSUFFICIENT"):
        _project_unit(
            a,
            {
                "execution_owner": "runtime_action",
                "kind": "crafting_recipe",
                "inputs": {"i0": "ore"},
                "result": "plate",
                "runtime_details": "station",
            },
            set(),
        )


def test_korean_compound_cardinal_and_noun_prefix():
    validate("세상 조각 3개를 소비하여 과자 제작", [inp("세상 조각", 3)], "과자")
    validate("사과 스물한 개를 소비하여 과자 제작", [inp("사과", 21)], "과자")


def test_declared_numbered_item_identity_preserves_adjacent_count():
    c = "consume 2 Tier 2 Gear to make plate"
    x = unit(c, [inp("Tier 2 Gear", 2)])
    src = {
        "exact_source_record": {"source_requirement_id": "r"},
        "materialized_item_targets": [{"id": "tier_2_gear", "requirement_refs": ["r"]}],
    }
    _validate_units({"resource.purpose": c}, [x], src)
    with pytest.raises(TransferContractRejected):
        _validate_units(
            {"resource.purpose": c}, [unit(c, [inp("Tier 2 Gear", 1)])], src
        )
    with pytest.raises(TransferContractRejected):
        _validate_units(
            {"resource.purpose": c},
            [x],
            {
                **src,
                "materialized_item_targets": [
                    {"id": "tier_2_gear", "requirement_refs": ["foreign"]}
                ],
            },
        )
