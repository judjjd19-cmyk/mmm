"""Source rows own topology, quantity and material identity before publication."""
from copy import deepcopy
import json
from types import SimpleNamespace

import pytest

from minecraft_mod_ai import fixed_template_generation
from minecraft_mod_ai.recipe_source_contract import TransferContractRejected
from minecraft_mod_ai.source_recipe_collection import materialize_recipe_collection


CLAUSES = ("A: consumes 2 raw copper to make Copper Plate.",
           "B: consumes 3 raw tin to make Tin Plate.")
RECORD = {"kind": "registry", "purpose": " ".join(CLAUSES), "source_requirement_id": "r"}
ENTITIES = {name: {"entity_id": name, "kind": "item", "role": name,
                   "requirement_refs": ["r"], "source_clauses": ["Process materials"],
                   "implementation_obligations": [name]}
            for name in ("copper_plate", "tin_plate")}
UNITS = [{"source_ref": "resource.purpose", "clause": clause, "result_quote": result,
          "inputs": [{"quote":raw,"occurrence":0,"quantity":count}]}
         for clause, result, raw, count in zip(CLAUSES, ("Copper Plate", "Tin Plate"),
                                               ("raw copper", "raw tin"), (2, 3), strict=True)]
BINDINGS = {"u" + str(i): {"execution_owner": "runtime_action", "kind": "crafting_recipe",
                          "inputs": {"i0": {"new_item_id": raw, "role": "Unprocessed material"}},
                          "result": result, "runtime_details": "Process at station"}
            for i, (raw, result) in enumerate((("raw_copper", "copper_plate"), ("raw_tin", "tin_plate")))}


def run(entities, progress, transfers):
    return materialize_recipe_collection(RECORD, "Process materials", entities,
        router=SimpleNamespace(generate_text=lambda: None), source_record_index=0,
        require_resource_authority=True, runtime_only=True, runtime_conversions=transfers,
        progress=progress)


def test_source_contract_repairs_whole_conflated_collection_before_registration(monkeypatch):
    calls = []
    conflated = {"source_ref": "resource.purpose", "clause": RECORD["purpose"],
                 "result_quote": "Copper Plate", "inputs": [{"quote":"raw copper","occurrence":0,"quantity":2},{"quote":"raw tin","occurrence":0,"quantity":3}]}
    bad_binding = deepcopy(BINDINGS["u0"])
    bad_binding["inputs"]["i1"] = {"new_item_id": "raw_tin", "role": "Raw tin"}
    answers = iter([{"resource_role": "material_transfer"}, {"units": [conflated]},
                    {"u0": bad_binding}, {"coverage": "incomplete", "u0": "conflated"},
                    {"units": UNITS}, BINDINGS,
                    {"coverage": "complete", "u0": "exact", "u1": "exact"}])
    def answer(router, role, messages, **kwargs):
        calls.append((kwargs["description"], json.loads(messages[-1]["content"])))
        return next(answers)
    monkeypatch.setattr(fixed_template_generation, "generate_fixed_template_value", answer)
    entities, progress, transfers = deepcopy(ENTITIES), {}, {}
    assert run(entities, progress, transfers) == []
    assert [r["result"] for r in transfers["0"]] == ["copper_plate", "tin_plate"]
    assert [r["ingredients"] for r in transfers["0"]] == [["raw_copper"] * 2, ["raw_tin"] * 3]
    assert set(entities) == {*ENTITIES, "raw_copper", "raw_tin"}
    assert len(calls) == 7
    assert "conflated" in calls[4][1]["prior_rejection"]
    replay = {}
    assert run(deepcopy(ENTITIES), progress, replay) == []
    assert replay == transfers and len(calls) == 7
    assert not any(k.startswith("recipe-material-identities-v1") for k in progress)


def test_failed_source_contract_cannot_publish_items_or_transfer_rows(monkeypatch):
    invalid = deepcopy(UNITS)
    invalid[0]["clause"] = "A fabricated source quote"
    answers = iter([{"resource_role": "material_transfer"}, {"units": invalid}, {"units": invalid}])
    monkeypatch.setattr(fixed_template_generation, "generate_fixed_template_value", lambda *a, **k: next(answers))
    entities, progress, transfers = deepcopy(ENTITIES), {}, {}
    with pytest.raises(TransferContractRejected, match="WITNESS_NOT_UNIQUE"):
        run(entities, progress, transfers)
    assert entities == ENTITIES and transfers == {}
    assert not any(k.startswith("recipe-source-contract") for k in progress)


def test_known_result_cannot_be_replaced_by_unrelated_material(monkeypatch):
    bad = deepcopy(BINDINGS)
    bad["u0"]["result"] = "tin_plate"
    answers = iter([{"resource_role": "material_transfer"}, {"units": UNITS}, bad,
                    {"units": UNITS}, BINDINGS,
                    {"coverage": "complete", "u0": "exact", "u1": "exact"}])
    monkeypatch.setattr(fixed_template_generation, "generate_fixed_template_value", lambda *a, **k: next(answers))
    entities, transfers = deepcopy(ENTITIES), {}
    assert run(entities, {}, transfers) == []
    assert transfers["0"][0]["result"] == "copper_plate"


def test_source_witnesses_never_cross_requirement_owners():
    from minecraft_mod_ai.recipe_source_contract import _source_texts

    source = {
        "exact_source_record": {"kind": "registry", "source_requirement_id": "r"},
        "original_requirement": "Transform material A into material B.",
        "source_registry_definitions": [
            {"definition": "Owned source definition", "source_requirement_id": "r"},
            {"definition": "Unowned definition"},
            {"definition": "Foreign definition", "source_requirement_id": "foreign"},
        ],
        "source_execution_behaviors": [
            {"requirement_id": "r", "record": {"source_requirement_id": "r", "server_action": "Exact owned transfer"}},
            {"requirement_id": "foreign", "record": {"source_requirement_id": "r", "server_action": "Foreign wrapper"}},
            {"requirement_id": "r", "record": {"source_requirement_id": "foreign", "server_action": "Foreign record"}},
            {"requirement_id": "r", "runtime_state_reads": ["Inferred model state"]},
        ],
    }
    texts = _source_texts(source)
    assert texts["requirement"] == source["original_requirement"]
    assert texts["registry[0].definition"] == "Owned source definition"
    assert texts["execution[0].record.server_action"] == "Exact owned transfer"
    assert not any(k.startswith(("registry[1]", "registry[2]", "execution[1]", "execution[2]", "execution[3]")) for k in texts)


def test_new_item_identity_cannot_declare_two_different_materials(monkeypatch):
    bad = deepcopy(BINDINGS)
    bad["u1"]["inputs"]["i0"] = {"new_item_id": "raw_copper", "role": "Different material"}
    answers = iter([{"resource_role": "material_transfer"}, {"units": UNITS}, bad,
                    {"units": UNITS}, bad])
    monkeypatch.setattr(fixed_template_generation, "generate_fixed_template_value", lambda *a, **k: next(answers))
    entities, progress, transfers = deepcopy(ENTITIES), {}, {}
    with pytest.raises(TransferContractRejected, match="NEW_ITEM_DECLARATION_DRIFT"):
        run(entities, progress, transfers)
    assert entities == ENTITIES and transfers == {}
    assert not any(k.startswith("recipe-source-contract") for k in progress)


def test_rejected_counted_material_witness_returns_exact_owner_feedback(monkeypatch):
    invalid = deepcopy(UNITS)
    invalid[0]["inputs"][0]["quote"] = "2 raw copper"
    calls = []
    answers = iter([{"resource_role": "material_transfer"}, {"units": invalid},
                    {"units": UNITS}, BINDINGS,
                    {"coverage": "complete", "u0": "exact", "u1": "exact"}])

    def answer(router, role, messages, **kwargs):
        context = json.loads(messages[-1]["content"])
        calls.append((kwargs["description"], context))
        if len(calls) == 3:
            assert context["prior_rejection"] == "SOURCE_TRANSFER_QUANTITY_WITNESS_MUST_BE_SEPARATE"
            feedback = context["prior_repair_evidence"]
            assert feedback["stage"] == "Partition source-owned transfer units"
            assert feedback["rejected_candidate"] == {"units": invalid}
            diagnostic = feedback["diagnostic"]
            assert diagnostic["field"] == "quote"
            assert diagnostic["unit_index"] == 0 and diagnostic["input_index"] == 0
            assert diagnostic["source_ref"] == "resource.purpose"
            assert diagnostic["clause"] == CLAUSES[0]
            assert diagnostic["candidate_input"] == invalid[0]["inputs"][0]
            assert diagnostic["source_span"] == [12, 24]
            assert diagnostic["expected"]
        return next(answers)

    monkeypatch.setattr(fixed_template_generation, "generate_fixed_template_value", answer)
    entities, progress, transfers = deepcopy(ENTITIES), {}, {}
    assert run(entities, progress, transfers) == []
    assert [r["ingredients"] for r in transfers["0"]] == [["raw_copper"] * 2, ["raw_tin"] * 3]
    assert len(calls) == 5 and set(entities) == {*ENTITIES, "raw_copper", "raw_tin"}
