"""A generic source witness is not a physical instance."""
from copy import deepcopy
import json

import pytest
from jsonschema import Draft202012Validator, ValidationError

from minecraft_mod_ai.recipe_source_contract import (
    TransferContractRejected,
    _expand_cases, _source_texts, _unit_schema, _validate_units,
    _binding_schema, _project_rows, author_source_bound_collection,
)


def example():
    owner = "transform"
    operation = {"source_requirement_id": owner, "operation": "form",
                 "input": "matching precursor", "output": "matching product"}
    guard = {"source_requirement_id": owner, "trigger": "form",
             "guard": {"kind": "and", "terms": [{"kind": "compare", "op": "==",
                "left": {"kind": "state_ref", "name": "active_profile"},
                "right": {"kind": "context_ref", "name": "material_profile"}}]}}
    clause = "Consume two matching precursor and create matching product for active_profile."
    source = {"exact_source_record": {"source_requirement_id": owner, "purpose": clause},
              "original_requirement": "Form one matching product for each active_profile.",
              "source_registry_definitions": [],
              "source_execution_behaviors": [{"requirement_id": owner, "record": r}
                  for r in [guard, operation]],
              "materialized_item_targets": []}
    for value in ("amber", "violet"):
        source["materialized_item_targets"].extend([
            {"id": f"{value}_precursor", "kind": "item", "role": f"{value} precursor",
             "requirement_refs": ["producer", "shared"],
             "source_clauses": ["Implement gameplay obligation algorithm.steps[0]: " + json.dumps(operation)]},
            {"id": f"{value}_product", "kind": "item", "role": f"{value} product",
             "requirement_refs": [owner, "shared"], "source_clauses": [clause]}])
    source["materialized_item_targets"].append({"id": "foreign", "kind": "item", "role": "amber precursor",
             "requirement_refs": ["external"], "source_clauses": ["unrelated material"]})
    unit = {"source_ref": "resource.purpose", "clause": clause, "result_quote": "matching product",
            "inputs": [{"quote": "matching precursor", "occurrence": 0, "quantity": 2}],
            "axis_ref": "execution[0].record.guard.terms[0].left.name"}
    cases = {"u0": {"amber_product": [{"value": "amber", "inputs": {"i0": "amber_precursor"}}],
                    "violet_product": [{"value": "violet", "inputs": {"i0": "violet_precursor"}}]}}
    return source, [unit], cases


def domain_for(cases):
    return {u: {r: [x["value"] for x in items] for r, items in targets.items()}
            for u, targets in cases.items()}


def expanded(source, units, cases, domain=None):
    texts = _source_texts(source)
    Draft202012Validator(_unit_schema(texts, source)).validate({"units": units})
    _validate_units(texts, units, source)
    return _expand_cases(source, units, cases, domain_for(cases) if domain is None else domain)


def test_parameterized_exact_proof_instantiates_all_owned_variants():
    source, units, cases = example()
    rows = expanded(source, units, cases)
    assert len(rows) == 2
    schema = _binding_schema(source, rows, True)
    bindings = {f"u{i}": {
        "execution_owner": "runtime_action", "kind": "crafting_recipe",
        "inputs": {"i0": f"{value}_precursor"}, "result": f"{value}_product",
        "runtime_details": "validate material"
    } for i, value in enumerate(("amber", "violet"))}
    Draft202012Validator(schema).validate(bindings)
    projected = _project_rows(rows, bindings, set())
    assert [row["ingredients"] for row in projected] == [
        ["amber_precursor"] * 2, ["violet_precursor"] * 2]
    assert "active_profile" in projected[0]["runtime_details"]
    assert "amber" in projected[0]["runtime_details"]
    assert projected[0]["runtime_details"] != projected[1]["runtime_details"]


@pytest.mark.parametrize("change", ["wrong_value", "foreign", "missing", "duplicate", "ambiguous_axis",
                                    "invented_axis", "no_provenance", "same_condition_conflict"])
def test_invalid_cases_fail_closed(change):
    source, units, cases = example()
    if change == "wrong_value":
        cases["u0"]["amber_product"][0]["inputs"]["i0"] = "violet_precursor"
    elif change == "foreign":
        cases["u0"]["amber_product"][0]["inputs"]["i0"] = "foreign"
    elif change == "missing":
        del cases["u0"]["violet_product"]
    elif change == "duplicate":
        cases["u0"]["amber_product"].append(deepcopy(cases["u0"]["amber_product"][0]))
    elif change == "ambiguous_axis":
        source["source_execution_behaviors"][0]["record"]["guard"]["terms"].append(
            {"kind": "compare", "op": "==", "left": {"kind": "state_ref", "name": "other"},
             "right": {"kind": "context_ref", "name": "different"}})
    elif change == "invented_axis":
        units[0]["axis_ref"] = "resource.purpose"
    elif change == "no_provenance":
        item = source["materialized_item_targets"][0]
        item["source_clauses"] = ["same sounding but not an exact owned record"]
    elif change == "same_condition_conflict":
        source["materialized_item_targets"][3]["role"] = "amber product"
        cases["u0"]["violet_product"] = [deepcopy(cases["u0"]["amber_product"][0])]
    with pytest.raises((TransferContractRejected, ValidationError)) as caught:
        expanded(source, units, cases)
    assert caught.value is not None


def test_review_refusal_does_not_checkpoint(monkeypatch):
    source, units, cases = example()
    seen = []
    expanded(source, units, cases)
    bindings = {f"u{i}": {
        "execution_owner": "runtime_action", "kind": "crafting_recipe",
        "inputs": {"i0": f"{value}_precursor"}, "result": f"{value}_product",
        "runtime_details": "validate material"
    } for i, value in enumerate(("amber", "violet"))}
    answers = iter([{"units": units}, domain_for(cases), cases, bindings,
                    {"coverage": "incomplete", "u0": "exact", "u1": "exact"}] * 2)
    def generate(*args, **kwargs):
        seen.append(kwargs["description"])
        return next(answers)
    progress = {}
    with pytest.raises(TransferContractRejected, match="REVIEW_REJECTED"):
        author_source_bound_collection(None, source, {}, generate=generate, runtime_only=True, progress=progress)
    assert not progress and len(seen) == 10


def test_case_count_cannot_silently_drop_independently_attested_variant():
    source, units, cases = example()
    domain = domain_for(cases)
    cases["u0"]["violet_product"] = []
    with pytest.raises(TransferContractRejected, match="DOMAIN_COVERAGE_DRIFT"):
        expanded(source, units, cases, domain)


def test_same_physical_ports_distinct_actual_guards_preserved():
    source, units, cases = example()
    source["materialized_item_targets"] = source["materialized_item_targets"][:2]
    source["materialized_item_targets"][0]["role"] = "amber or violet precursor"
    source["materialized_item_targets"][1]["role"] = "amber or violet product"
    cases = {"u0": {"amber_product": [
        {"value": "amber", "inputs": {"i0": "amber_precursor"}},
        {"value": "violet", "inputs": {"i0": "amber_precursor"}}
    ]}}
    rows = expanded(source, units, cases)
    bindings = {f"u{i}": {"execution_owner": "runtime_action", "kind": "crafting_recipe",
                          "inputs": {"i0": "amber_precursor"}, "result": "amber_product",
                          "runtime_details": "validate"} for i in range(2)}
    actual = _project_rows(rows, bindings, set())
    assert len(actual) == 2
    assert actual[0]["ingredients"] == actual[1]["ingredients"]
    assert actual[0]["result"] == actual[1]["result"]
    assert actual[0]["runtime_details"] != actual[1]["runtime_details"]


def test_replay_pins_domain_and_rejects_stale_receipt():
    from minecraft_mod_ai.recipe_source_contract import _replay, digest, VERSION
    source, units, cases = example()
    domain = domain_for(cases)
    bindings = {f"u{i}": {
        "execution_owner": "runtime_action", "kind": "crafting_recipe",
        "inputs": {"i0": f"{value}_precursor"}, "result": f"{value}_product",
        "runtime_details": "validate material"
    } for i, value in enumerate(("amber", "violet"))}
    answers = iter([{"units": units}, domain, cases, bindings,
                    {"coverage": "complete", "u0": "exact", "u1": "exact"}])
    progress = {}
    actual = author_source_bound_collection(None, source, {}, generate=lambda *a, **kw: next(answers),
                                             runtime_only=True, progress=progress)
    assert len(actual) == 2
    assert author_source_bound_collection(None, source, {}, generate=lambda *a, **kw: pytest.fail("replay called model"),
                                          runtime_only=True, progress=progress) == actual
    receipt = deepcopy(next(iter(progress.values())))
    receipt["sha256"] = digest(["recipe-source-contract-v3", source, True, [], receipt["contract"]])
    with pytest.raises(TransferContractRejected, match="RECEIPT_DRIFT"):
        _replay(source, _source_texts(source), True, set(), receipt)
    receipt["contract"]["cases"]["u0"]["violet_product"] = []
    receipt["sha256"] = digest([VERSION, source, True, [], receipt["contract"]])
    with pytest.raises(TransferContractRejected, match="DOMAIN_COVERAGE_DRIFT"):
        _replay(source, _source_texts(source), True, set(), receipt)


def test_explicit_source_enum_controls_exact_case_spelling():
    source, units, cases = example()
    source["source_registry_definitions"].append({
        "source_requirement_id": "transform", "name": "active_profile",
        "type": "string", "domain": '["Amber", "Violet"]', "default": "Amber"
    })
    with pytest.raises(TransferContractRejected, match="CASE_SCHEMA_REJECTED"):
        expanded(source, units, cases)
    cases["u0"]["amber_product"][0]["value"] = "Amber"
    cases["u0"]["violet_product"][0]["value"] = "Violet"
    rows = expanded(source, units, cases)
    assert [r["_case"]["value"] for r in rows] == ["Amber", "Violet"]



def test_declared_domain_unmaterialized_case_is_not_silently_omitted():
    source, units, cases = example()
    source["source_registry_definitions"].append({
        "source_requirement_id": "transform", "name": "active_profile",
        "type": "string", "domain": '["amber", "violet", "cerulean"]', "default": "amber"
    })
    with pytest.raises(TransferContractRejected, match="DECLARED_DOMAIN_INCOMPLETE"):
        expanded(source, units, cases)


def fixed_result_example():
    source, units, _ = example()
    clause = "Consume two matching precursor and create fixed_product for active_profile."
    source["exact_source_record"]["purpose"] = clause
    source["original_requirement"] = "Create one fixed_product for each active_profile."
    units[0].update(clause=clause, result_quote="fixed_product")
    source["materialized_item_targets"] = [
        item for item in source["materialized_item_targets"] if item["id"].endswith("_precursor")
    ] + [{"id": "fixed_product", "kind": "item", "role": "Finished product made from matching precursor.",
          "requirement_refs": ["transform", "shared"], "source_clauses": [clause]},
         {"id": "foreign_precursor", "kind": "item", "role": "crimson precursor",
          "requirement_refs": ["unrelated"], "source_clauses": ["unrelated"]}]
    cases = {"u0": {"fixed_product": [
        {"value": value, "inputs": {"i0": value + "_precursor"}}
        for value in ("amber", "violet")
    ]}}
    return source, units, cases


def test_fixed_result_inherits_axis_values_from_owned_varying_materials():
    from minecraft_mod_ai.recipe_source_contract import _case_schema
    source, units, cases = fixed_result_example()
    values = _case_schema(source, units)["properties"]["u0"]["properties"]["fixed_product"][
        "items"]["properties"]["value"]["enum"]
    assert values == ["amber", "violet"]
    rows = expanded(source, units, cases)
    assert {row["_case"]["value"] for row in rows} == {"amber", "violet"}
    assert {row["_case"]["result"] for row in rows} == {"fixed_product"}


def test_fixed_result_rejects_generic_and_wrong_material_witnesses():
    source, units, cases = fixed_result_example()
    generic = deepcopy(cases)
    generic["u0"]["fixed_product"][0]["value"] = "precursor"
    with pytest.raises((TransferContractRejected, ValidationError)):
        expanded(source, units, generic)
    wrong = deepcopy(cases)
    wrong["u0"]["fixed_product"][0]["inputs"]["i0"] = "violet_precursor"
    with pytest.raises(TransferContractRejected, match="VALUE_PORT_DRIFT"):
        expanded(source, units, wrong)


def test_fixed_result_case_decoder_uses_independently_admitted_exact_domain():
    from minecraft_mod_ai.recipe_source_contract import _case_mapping_schema
    source, units, cases = fixed_result_example()
    domain = domain_for(cases)
    schema = _case_mapping_schema(source, units, domain)
    Draft202012Validator(schema).validate(cases)
    short = {"u0": {"fixed_product": cases["u0"]["fixed_product"][:1]}}
    with pytest.raises(ValidationError):
        Draft202012Validator(schema).validate(short)


def test_fixed_result_author_uses_exact_domain_before_binding_and_keeps_receipt():
    source, units, cases = fixed_result_example()
    domain = domain_for(cases)
    bindings = {f"u{i}": {
        "execution_owner": "runtime_action", "kind": "crafting_recipe",
        "inputs": {"i0": value + "_precursor"}, "result": "fixed_product",
        "runtime_details": "validate source state",
    } for i, value in enumerate(("amber", "violet"))}
    answers = iter([{"units": units}, domain, cases, bindings,
                    {"coverage": "complete", "u0": "exact", "u1": "exact"}])
    progress = {}

    def generate(_router, _role, messages, **kwargs):
        answer = next(answers)
        if kwargs["description"] == "Instantiate exact source transfer cases":
            assert json.loads(messages[-1]["content"])["admitted_case_domain"] == domain
            entry = kwargs["response_schema"]["properties"]["u0"]["properties"]["fixed_product"]
            assert entry["minItems"] == entry["maxItems"] == 2
        return answer

    result = author_source_bound_collection(
        None, source, {}, generate=generate, runtime_only=True, progress=progress,
    )
    assert len(result) == 2 and len(progress) == 1
    assert [row["ingredients"] for row in result] == [["amber_precursor"] * 2, ["violet_precursor"] * 2]
    assert [row["result"] for row in result] == ["fixed_product"] * 2
    assert author_source_bound_collection(
        None, source, {}, generate=lambda *_a, **_kw: pytest.fail("replay called model"),
        runtime_only=True, progress=progress,
    ) == result
