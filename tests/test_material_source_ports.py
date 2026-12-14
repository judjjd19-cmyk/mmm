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


def test_native_inventory_producer_is_bound_to_same_registered_material(monkeypatch):
    from types import SimpleNamespace
    from minecraft_mod_ai import fixed_template_generation
    from minecraft_mod_ai.native_inventory_plan import _receipt
    from minecraft_mod_ai.material_source_inventory import bind_source_inventory_ports, material_grant_value

    entities, rows, requirements, sources = fixture()
    refined, ledger = apply_source_choices(entities, material_uses(entities, rows), sources,
        {"raw": "inventory_grant:" + next(iter(sources))}, requirements)
    design = {"_mod_id": "demo", "_content_entities": list({**entities, **refined}.values()),
              "_runtime_item_conversions": rows, KEY: ledger}
    plan = SimpleNamespace(content_design=design, request_scope={})
    acquire = {"behavior_id": "acquire", "requirement_id": "produce",
               "trigger": "Collect from ready instance", "effects": "Grant raw"}
    consume = {"behavior_id": "consume", "requirement_id": "consume",
               "trigger": "Submit materials", "effects": "Consume raw"}
    receipts = {"acquire": _receipt(acquire, []), "consume": _receipt(consume, ["consume_inventory"])}
    candidates = {"acquire": acquire, "consume": consume}
    def answer(*args, **kwargs):
        assert kwargs["response_schema"]["properties"]["demo:raw"]["enum"] == ["SOURCE_REQUIRED", "acquire"]
        return {"demo:raw": "acquire"}
    monkeypatch.setattr(fixed_template_generation, "generate_fixed_template_value", answer)
    result = bind_source_inventory_ports(None, plan, candidates, receipts)
    assert result["acquire"]["operations"] == ["grant_inventory"]
    assert result["acquire"]["material_outputs"] == {"demo:raw": ledger["raw"]["source_sha256"]}
    assert result["consume"] == receipts["consume"]
    assert receipts["acquire"]["operations"] == []
    expression = material_grant_value("actualStacks()", result["acquire"]["material_outputs"])
    assert expression.count("actualStacks()") == 1
    assert '"demo:raw"' in expression
    assert '"demo:meal"' not in expression
    monkeypatch.setattr(fixed_template_generation, "generate_fixed_template_value",
                        lambda *a, **kw: pytest.fail("Accepted material source must replay"))
    assert bind_source_inventory_ports(None, plan, candidates, result) == result


def test_material_output_objects_are_host_resolved():
    from minecraft_mod_ai.material_source_inventory import (
        MATERIAL_ITEMS, material_value_inputs, bound_material_value, material_grant_value,
    )
    outputs = {"demo:raw": "a" * 64}
    assert material_value_inputs({"prefix": "boolean run() {"})[0][0] == MATERIAL_ITEMS
    expression = bound_material_value("makeStacks(" + MATERIAL_ITEMS + ")", outputs)
    assert expression.count("makeStacks(") == 1
    assert 'Identifier.parse("demo:raw")' in expression
    assert "BuiltInRegistries.ITEM.getValue" in expression
    assert 'Identifier.parse("demo:other")' not in expression
    assert "makeStacks(" in material_grant_value(expression, outputs)
    with pytest.raises(ValueError, match="COLLISION"):
        material_value_inputs({"prefix": "boolean run(Object " + MATERIAL_ITEMS + ") {"})


def test_replay_checks_the_registered_material_map_and_not_only_the_outer_guard():
    from minecraft_mod_ai.material_source_inventory import (
        MATERIAL_ITEMS, bound_material_value, material_grant_value, verify_material_grant,
    )
    from minecraft_mod_ai.java_region_parser import _parse, _walk_named
    outputs = {"demo:raw": "a" * 64}
    value = bound_material_value("makeStacks(" + MATERIAL_ITEMS + ")", outputs)
    stage = "if (!(State.stageInventoryGrant(" + material_grant_value(value, outputs) + "))) return false;"
    def verify(code):
        raw, root = _parse("class Probe { boolean run() { " + code + " return true; } }")
        guard = next(node for node in _walk_named(root) if node.type == "if_statement")
        return verify_material_grant(raw, guard, outputs, "State", "stageInventoryGrant")
    verify(stage)
    with pytest.raises(ValueError, match="BINDING_DRIFT"):
        verify(stage.replace('Map.entry("demo:raw"', 'Map.entry("demo:wrong"'))
    with pytest.raises(ValueError, match="BINDING_DRIFT"):
        verify(stage.replace('Identifier.parse("demo:raw")', 'Identifier.parse("demo:wrong")', 1))
    with pytest.raises(ValueError, match="BINDING_DRIFT"):
        verify("if (!(State.stageInventoryGrant(" + material_grant_value(
            "makeStacks()", outputs) + "))) return false;")
