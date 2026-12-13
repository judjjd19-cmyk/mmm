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
