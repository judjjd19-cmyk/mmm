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


def test_same_kind_but_distinct_role_receives_unique_owner_id() -> None:
    existing = {
        "ore": {"entity_id": "ore", "kind": "item", "role": "trade currency"}
    }
    next_owner = {"entity_id": "ore", "kind": "item", "role": "reactor ingredient"}
    assigned = content_graph._collision_safe_entity_id(next_owner, "req_reactor", existing)
    assert assigned != "ore"
    assert assigned == content_graph._collision_safe_entity_id(next_owner, "req_reactor", existing)


def test_global_semantic_owner_is_reused_without_model_visible_entity_ledger() -> None:
    entities = {
        "ore_coin": {"entity_id": "ore_coin", "kind": "item", "role": "trade currency"},
        "ore_ingot": {"entity_id": "ore_ingot", "kind": "item", "role": "metal ingredient"},
    }
    authored = {"entity_id": "currency_item", "kind": "item", "role": "trade currency"}
    assert (
        content_graph._collision_safe_entity_id(authored, "req_market", entities)
        == "ore_coin"
    )


def test_host_semantic_reuse_does_not_merge_same_named_but_different_role() -> None:
    entities = {
        "ore_coin": {"entity_id": "ore_coin", "kind": "item", "role": "trade currency"},
    }
    authored = {"entity_id": "ore_coin", "kind": "item", "role": "crafting ingredient"}
    result = content_graph._collision_safe_entity_id(authored, "req_recipe", entities)
    assert result != "ore_coin"


def test_content_graph_does_not_embed_all_prior_owners_in_each_model_context() -> None:
    import inspect
    source = inspect.getsource(content_graph.compile_content_graph)
    assert 'entity_context = dict(context)' in source
    assert '"existing_entities": [' not in source
