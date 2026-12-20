"""Checked callback coordinates and real detached inventory observation."""
import pytest

from minecraft_mod_ai.runtime_native_projection import inventory_contents_snapshot
from minecraft_mod_ai.source_runtime_values import (
    render_runtime_value_dispatch, runtime_value_method, runtime_value_local,
)


def inventory_fixture():
    player = "net.minecraft.world.entity.player.Player"
    server = "net.minecraft.server.level.ServerPlayer"
    source = "net.minecraft.commands.CommandSourceStack"
    inv = "net.minecraft.world.entity.player.Inventory"
    stack = "net.minecraft.world.item.ItemStack"
    symbols = {k: {"kind": "CLASS", "owner": k, "access": 1}
               for k in (player, server, source, inv, stack)}
    symbols[server]["superclass"] = player
    for owner, method, result, args in (
        (source, "getPlayer", server, []), (player, "getInventory", inv, []),
        (inv, "getContainerSize", "int", []), (inv, "getItem", stack, ["int"]),
        (stack, "copy", stack, []),
    ):
        symbols[owner + "#" + method] = {"kind": "METHOD", "owner": owner,
            "name": method, "return_type": result, "parameters": args, "access": 1}
    return player, source, stack, symbols


def test_inventory_snapshot_preserves_slots_and_copies():
    player, source, stack, symbols = inventory_fixture()
    name = "the interacting player's inventory contents (native observation)"
    b = {"behavior_id": "read", "runtime_state_reads": [name], "runtime_state_writes": []}
    params = [{"type": source, "name": "source"}]
    plan = inventory_contents_snapshot(b, name, params, symbols, None)
    assert plan["java_type"] == "java.util.List"
    assert plan["item_types"] == [stack]
    assert "source.getPlayer().getInventory()" in plan["expression"]
    assert ".getItem(__mmmInventorySlot).copy()" in plan["expression"]
    assert len(plan["source_symbol_refs"]) == 5
    assert plan["runtime_verified"] is False
    assert inventory_contents_snapshot(b, name, params, symbols, "java.util.Map") is None
    assert inventory_contents_snapshot(b, "other player inventory contents", params, symbols, None) is None
    assert inventory_contents_snapshot(b, name, params + [{"type": player, "name": "p"}], symbols, None) is None
    assert inventory_contents_snapshot(b, name, params, {
        k: v for k, v in symbols.items() if k != stack + "#copy"}, None) is None
    assert inventory_contents_snapshot({**b, "runtime_state_writes": [name]},
                                       name, params, symbols, None) is None
    direct = inventory_contents_snapshot(b, name, [{"type": player, "name": "p"}], symbols, None)
    assert "p.getInventory()" in direct["expression"]
    assert len(direct["source_symbol_refs"]) == 4
    local = runtime_value_local("read", name)
    calls, names = render_runtime_value_dispatch([{
        "behavior_id": "read", "source_name": name, "local_name": local,
        "plan": {**plan, "name": runtime_value_method("read", name)},
    }], "source", unhandled="0")
    assert names == [local]
    assert calls[-1] == f"if ({local} == null) return 0;"


def test_block_identity_requires_matching_actual_hit_and_position(monkeypatch):
    from minecraft_mod_ai import host_callback_state_context as context
    pos, hit = context._BLOCK_POSITIONS[0], context._BLOCK_HITS[0]
    monkeypatch.setattr(context, "_identity", lambda api, inputs, scope: ("level", "dimensionId()"))
    def getter(api, kind, names, returns):
        if kind == pos and "asLong" in names:
            return "asLong", "long"
        if kind == hit and "getBlockPos" in names:
            return "getBlockPos", pos
        return None
    monkeypatch.setattr(context, "_getter", getter)
    identity = context._direct_block_identity(None, [], [(hit, "hit"), (pos, "pos")])
    assert identity[1] == "toString()"
    assert "pos.asLong() != hit.getBlockPos().asLong()" in identity[0]
    assert 'level.dimensionId() + ":" + pos.asLong()' in identity[0]
    assert context._direct_block_identity(None, [], [(pos, "a"), (pos, "b")]) is None
    assert context._direct_block_identity(None, [], [(pos, "a"), (hit, "b"), (hit, "c")]) is None


def test_nullable_guard_cannot_be_deleted_after_source_generation():
    from minecraft_mod_ai.java_region_parser import _parse
    from minecraft_mod_ai.source_runtime_values import _verify_nullable_source_guard

    def method(body):
        raw, root = _parse("class C { int run() { " + body + " } }")
        todo = [root]
        while todo:
            node = todo.pop()
            if node.type == "method_declaration":
                return raw, node
            todo.extend(node.named_children)
        raise AssertionError("method missing")

    local = "__mmmRuntimeValueX"
    decl = f"Object {local} = read(); "
    guard = f"if ({local} == null) return 0; "
    _verify_nullable_source_guard(*method(decl + guard + "return 1;"), local)
    for body in (decl + "return 1;",
                 decl + f"if ({local} != null) return 0; return 1;",
                 decl + "consume(); " + guard + "return 1;"):
        with pytest.raises(ValueError, match="NULL_GUARD_MISSING"):
            _verify_nullable_source_guard(*method(body), local)


def _transaction_fixture(name):
    from minecraft_mod_ai.construction_behavior_state import _resolve_unbound_state
    from minecraft_mod_ai.native_inventory_plan import _receipt, BINDING
    from minecraft_mod_ai.placed_instance_dispatch import OWNER
    import json

    behavior = {"behavior_id": "submit", "requirement_id": "factory",
                "source_quote": "Exchange stored materials at a station.",
                "intent": "Exchange components", "trigger": "Player activates the station",
                "effects": "Consume selected stacks and grant the result.",
                "runtime_state_reads": ["resources_and_ui.data_resources[1]", name],
                "runtime_state_writes": [name]}
    binding = _resolve_unbound_state(None, name, [{"access": "state_reads"}, {"access": "state_writes"}], {}, [])
    receipt = _receipt(behavior, ["consume_inventory", "grant_inventory"], delivery="inventory_only")
    feature = {OWNER: "example.AuthoredStateModel", BINDING: json.dumps({"submit": receipt}),
               "runtime_state_bindings_json": json.dumps({name: binding})}
    contracts = [{"owner": feature[OWNER], "inventory_transaction": True}]
    return behavior, binding, feature, contracts


@pytest.mark.parametrize("name", [
    "player_inventory_snapshot", "player.inventory_items", "playerInventoryStacks", "player_inventory_items",
])
def test_checked_inventory_snapshot_has_one_observer_and_one_physical_writer(name):
    from minecraft_mod_ai.native_inventory_plan import resolve_inventory_bindings
    from minecraft_mod_ai.conversion_player_effects import _writes
    from minecraft_mod_ai.source_runtime_values import plan_runtime_value

    b, binding, feature, contracts = _transaction_fixture(name)
    plan = resolve_inventory_bindings(feature, [b], contracts)["submit"]
    assert plan["inventory_write_aliases"] == [name]
    assert plan["operations"] == ["consume_inventory", "grant_inventory"]
    assert not _writes(b, {"behavior_state_bindings": {name: binding}})
    assert _writes(b, {}) == [name]
    player, _, stack, symbols = inventory_fixture()
    inv = "net.minecraft.world.entity.player.Inventory"
    params = [{"type": player, "name": "actor"}]
    assert inventory_contents_snapshot(b, name, params, symbols, None, binding=binding) is None
    symbols[inv + "#INVENTORY_SIZE"] = {"kind": "FIELD", "owner": inv, "name": "INVENTORY_SIZE",
                                        "access": 25, "static": True, "return_type": "int"}
    assert inventory_contents_snapshot(b, name, params, symbols, None, binding={}) is None
    observed = plan_runtime_value(None, behavior=b, source_name=name, binding=binding, strict_source=True,
                                  callback_params=params, symbols=symbols, source_records=[])
    assert observed["java_type"] == "java.util.List"
    assert observed["item_types"] == [stack]
    assert inv + ".INVENTORY_SIZE" in observed["expression"]
    assert "actor.getInventory().getItem(__mmmInventorySlot).copy()" in observed["expression"]


def test_inventory_receipt_does_not_authorize_detached_or_unrelated_writes():
    import json
    from minecraft_mod_ai.native_inventory_plan import resolve_inventory_bindings
    name = "player_inventory_snapshot"
    row, binding, feature, contracts = _transaction_fixture(name)
    for invalid in ({}, {**binding, "observation": "other"}, {**binding, "semantic_status": "model_authored"}):
        altered = {**feature, "runtime_state_bindings_json": json.dumps({name: invalid})}
        with pytest.raises(ValueError, match="NATIVE_INVENTORY_UNSUPPORTED_SIDE_EFFECT.*player_inventory_snapshot"):
            resolve_inventory_bindings(altered, [row], contracts)
    for changes in ({"runtime_state_reads": []}, {"runtime_state_writes": [name, "player.health"]},
                    {"runtime_state_writes": ["other_player_inventory_snapshot"]}):
        with pytest.raises(ValueError, match="NATIVE_INVENTORY_UNSUPPORTED_SIDE_EFFECT"):
            resolve_inventory_bindings(feature, [{**row, **changes}], contracts)
    with pytest.raises(ValueError, match="TRANSACTION_NOT_MATERIALIZED"):
        resolve_inventory_bindings(feature, [row], [])


@pytest.mark.parametrize("noun", ["crops", "crystals", "copper_ingots"])
def test_consumed_inventory_collection_requires_source_and_transfer(noun):
    import json
    from minecraft_mod_ai.native_inventory_plan import _receipt, resolve_inventory_bindings, BINDING
    name = "player_inventory_" + noun
    row, binding, feature, contracts = _transaction_fixture(name)
    words = noun.replace("_", " ")
    effect = f"Validates inputs, deducts matched {words} from inventory, then grants the output."

    def resolve(text, operations=("consume_inventory", "grant_inventory"), **changes):
        behavior = {**row, "effects": text, **changes}
        receipt = _receipt(behavior, list(operations), delivery="inventory_only")
        data = {**feature, BINDING: json.dumps({"submit": receipt})}
        return resolve_inventory_bindings(data, [behavior], contracts)["submit"]

    assert resolve(effect)["inventory_write_aliases"] == [name]
    params = [{"type": "net.minecraft.server.level.ServerPlayer", "name": "actor"}]
    _, _, _, symbols = inventory_fixture()
    inv = "net.minecraft.world.entity.player.Inventory"
    symbols[inv + "#INVENTORY_SIZE"] = {"kind": "FIELD", "owner": inv, "name": "INVENTORY_SIZE",
                                        "access": 25, "static": True, "return_type": "int"}
    plan = inventory_contents_snapshot({**row, "effects": effect}, name, params, symbols, None, binding=binding)
    assert ".INVENTORY_SIZE" in plan["expression"] and ".copy()" in plan["expression"]
    for bad in (effect.replace(words, "coins"), effect.replace("deducts", "never deducts"),
                effect.replace("inventory", "other inventory"), "Only reads inventory."):
        with pytest.raises(ValueError, match=name):
            resolve(bad)
    with pytest.raises(ValueError, match=name):
        resolve(effect, runtime_state_reads=[])
    with pytest.raises(ValueError, match=name):
        resolve(effect, operations=("grant_inventory",))
    with pytest.raises(ValueError, match="player_inventory_capacity"):
        resolve(effect, runtime_state_writes=[name, "player_inventory_capacity"])
