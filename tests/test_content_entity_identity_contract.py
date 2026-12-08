from __future__ import annotations

import re

from minecraft_mod_ai import content_design_graph as content_graph
from minecraft_mod_ai.task_template_catalog import load_record_template


_COLLIDING_ID = "space_mode_market_trade_gui_rec_"


def test_entity_id_schema_does_not_force_32_character_prefix_collisions() -> None:
    template = load_record_template("design/content_entity")
    entity_id = template["record_schema"]["properties"]["entity_id"]

    assert entity_id["maxLength"] == 64


def test_host_deterministically_splits_cross_kind_entity_id_collisions() -> None:
    entities = {
        _COLLIDING_ID: {
            "entity_id": _COLLIDING_ID,
            "kind": "gui",
            "role": "market trading screen",
        }
    }
    node = {
        "entity_id": _COLLIDING_ID,
        "kind": "recipe",
        "role": "market trade recipe",
    }

    first = content_graph._collision_safe_entity_id(node, "req_trade_recipe", entities)
    second = content_graph._collision_safe_entity_id(node, "req_trade_recipe", entities)

    assert first == second
    assert first != _COLLIDING_ID
    assert len(first) <= 64
    assert re.fullmatch(r"[a-z][a-z0-9_]+", first)
    assert first.startswith("space_mode_market_trade_gui_rec")


def test_same_kind_reuse_keeps_the_authored_entity_id() -> None:
    entities = {
        _COLLIDING_ID: {
            "entity_id": _COLLIDING_ID,
            "kind": "gui",
            "role": "market trading screen",
        }
    }
    node = {
        "entity_id": _COLLIDING_ID,
        "kind": "gui",
        "role": "market trading screen",
    }

    assert (
        content_graph._collision_safe_entity_id(node, "req_trade_gui", entities)
        == _COLLIDING_ID
    )


def test_same_registered_item_keeps_identity_across_roles() -> None:
    existing = {
        "ore": {"entity_id": "ore", "kind": "item", "role": "trade currency"}
    }
    next_owner = {"entity_id": "ore", "kind": "item", "role": "reactor ingredient"}
    assigned = content_graph._collision_safe_entity_id(next_owner, "req_reactor", existing)
    assert assigned == "ore"
    assert assigned == content_graph._collision_safe_entity_id(next_owner, "req_reactor", existing)


def test_same_role_different_entity_ids_are_never_silently_merged() -> None:
    entities = {
        "moon_ore": {"entity_id": "moon_ore", "kind": "item", "role": "crafting material"},
        "mars_ore": {"entity_id": "mars_ore", "kind": "item", "role": "crafting material"},
    }
    authored = {"entity_id": "venus_ore", "kind": "item", "role": "crafting material"}
    assert (
        content_graph._collision_safe_entity_id(authored, "req_venus", entities)
        == "venus_ore"
    )


def test_host_semantic_reuse_preserves_same_registered_item() -> None:
    entities = {
        "ore_coin": {"entity_id": "ore_coin", "kind": "item", "role": "trade currency"},
    }
    authored = {"entity_id": "ore_coin", "kind": "item", "role": "crafting ingredient"}
    result = content_graph._collision_safe_entity_id(authored, "req_recipe", entities)
    assert result == "ore_coin"


def test_content_graph_keeps_shared_entity_and_all_source_obligations(monkeypatch):
    class RelationBoundary(Exception):
        pass

    entity_calls = []
    def records(_router, identifier, *, context, **kwargs):
        if identifier == "design/content_entity":
            entity_calls.append(context)
            return {"records": [{"entity_id": "ore", "kind": "item",
                                 "role": context["requirement"]}]}
        assert identifier == "design/content_relation"
        assert context["entity_ids"] == ["ore"]
        assert context["entities"][0]["implementation_obligations"] == [
            "Use ore as trade currency", "Use ore as reactor fuel"]
        assert context["entities"][0]["requirement_refs"] == ["trade", "fuel"]
        assert [row["requirement_id"] for row in context["requirements"]] == ["trade", "fuel"]
        raise RelationBoundary()

    monkeypatch.setattr(content_graph, "run_record_template", records)
    import pytest
    with pytest.raises(RelationBoundary):
        content_graph.compile_content_graph("Use the same ore for trading and fuel", object(),
            request_catalog={"requirements": [
                {"requirement_id": "trade", "statement": "Use ore as trade currency",
                 "design_context": {"requested_prompt": "duplicated original source"}},
                {"requirement_id": "fuel", "statement": "Use ore as reactor fuel"}]})
    assert len(entity_calls) == 2
    assert entity_calls[0]["design_context"] == {}
    assert entity_calls[1]["existing_content_entities"] == [
        {"entity_id": "ore", "kind": "item", "role": "Use ore as trade currency"}]
