from copy import deepcopy
import pytest
from minecraft_mod_ai.material_source_ports import (
    KEY, apply_source_choices, checked_material_source_ports, material_uses,
    producer_records, producer_ports_by_requirement,
)
from minecraft_mod_ai.recipe_item_identity import identity_candidates


def fixture():
    def node(name, owner, kind="item"):
        return {"entity_id": name, "kind": kind, "role": name,
                "requirement_refs": [owner], "source_clauses": [],
                "implementation_obligations": []}
    entities = {"raw": node("raw", "consume"), "meal": node("meal", "consume"),
                "host": node("host", "produce", "block")}
    rows = {"1": [{"ingredients": ["raw", "raw"], "result": "meal",
                    "source_requirement_id": "consume"}]}
    requirements = {"produce": "Acquire the material.", "consume": "Convert the material."}
    sources = producer_records([{"requirement_id": "produce", "source_section": "behavior_contract",
        "source_concern": "outputs", "record": {"source_requirement_id": "produce",
        "side_effect": "Collecting a ready instance grants raw to inventory."}}], requirements)
    return entities, rows, requirements, sources


def test_producer_and_consumer_share_one_registered_identity():
    entities, rows, requirements, sources = fixture()
    original = deepcopy(entities)
    uses = material_uses(entities, rows)
    assert uses == {"raw": ["consume"]}
    refined, ledger = apply_source_choices(entities, uses, sources,
        {"raw": "inventory_grant:" + next(iter(sources))}, requirements)
    assert entities == original
    assert refined["raw"]["requirement_refs"] == ["consume", "produce"]
    assert refined["raw"]["entity_id"] == "raw"
    design = {"_content_entities": list({**entities, **refined}.values()),
              "_runtime_item_conversions": rows, KEY: ledger}
    assert checked_material_source_ports(design) == ledger
    assert producer_ports_by_requirement(design)["produce"][0]["item_id"] == "raw"
    damaged = deepcopy(design)
    damaged[KEY]["raw"]["producer_requirement"] = "consume"
    with pytest.raises(ValueError, match="DRIFT"):
        checked_material_source_ports(damaged)


def test_unresolved_is_not_a_producer_and_invalid_choice_is_atomic():
    entities, rows, requirements, sources = fixture()
    before = deepcopy(entities)
    uses = material_uses(entities, rows)
    refined, ledger = apply_source_choices(entities, uses, sources, {"raw": "unresolved"}, requirements)
    assert refined["raw"]["requirement_refs"] == ["consume"]
    assert "producer_requirement" not in ledger["raw"]
    with pytest.raises(ValueError, match="CHOICE"):
        apply_source_choices(entities, uses, sources, {"raw": "inventory_grant:invented"}, requirements)
    assert entities == before


def test_existing_cross_requirement_material_is_an_identity_candidate():
    entities, rows, requirements, sources = fixture()
    entities["raw"]["requirement_refs"] = ["produce"]
    pending = {"new_raw": {**entities["raw"], "entity_id": "new_raw",
                           "requirement_refs": ["consume"]}}
    assert "raw" in identity_candidates({"source_requirement_id": "consume"},
        {"material_producer_records": sources}, entities, pending)["new_raw"]
