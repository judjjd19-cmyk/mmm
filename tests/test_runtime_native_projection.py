"""Native source projections require real callback receivers and typed API edges."""
import pytest

from minecraft_mod_ai.runtime_native_projection import (
    inventory_ingredient_snapshot,
    target_tile_snapshot,
)
from minecraft_mod_ai.source_runtime_values import plan_runtime_value

P = "net.minecraft.world.entity.player.Player"
INVENTORY = "net.minecraft.world.entity.player.Inventory"
L = "net.minecraft.world.level.Level"
H = "net.minecraft.world.phys.BlockHitResult"
B = "net.minecraft.core.BlockPos"
S = "net.minecraft.world.level.block.state.BlockState"
BASE = "net.minecraft.world.level.block.state.BlockBehaviour$BlockStateBase"
BLOCK = "net.minecraft.world.level.block.Block"
BLOCKS = "net.minecraft.world.level.block.Blocks"
KEY = "net.minecraft.resources.ResourceKey"
ID = "net.minecraft.resources.Identifier"
STACK = "net.minecraft.world.item.ItemStack"
ITEM = "net.minecraft.world.item.Item"
REGISTRIES = "net.minecraft.core.registries.BuiltInRegistries"
REG = "net.minecraft.core.DefaultedRegistry"


def abi():
    result = {kind: {"kind": "CLASS", "owner": kind, "access": 1}
              for kind in (P, INVENTORY, L, H, B, S, BASE, BLOCK, BLOCKS, KEY, ID, STACK, ITEM, REGISTRIES, REG)}
    result[S]["superclass"] = BASE
    for owner, name, ret, args in [
        (P, "getInventory", INVENTORY, []), (INVENTORY, "getContainerSize", "int", []),
        (INVENTORY, "getItem", STACK, ["int"]), (STACK, "getItem", ITEM, []),
        (STACK, "getCount", "int", []), (STACK, "isEmpty", "boolean", []),
        (REG, "getKey", ID, ["java.lang.Object"]), (H, "getBlockPos", B, []),
        (L, "getBlockState", S, [B]), (BASE, "getBlock", BLOCK, []),
        (B, "asLong", "long", []), (L, "dimension", KEY, []),
        (KEY, "identifier", ID, []),
    ]:
        result[owner + "#" + name] = {"kind": "METHOD", "owner": owner, "name": name,
                                      "return_type": ret, "parameters": args, "access": 1}
    for owner, name, ret in [(REGISTRIES, "ITEM", REG), (BLOCKS, "FARMLAND", BLOCK), (BLOCKS, "STONE", BLOCK)]:
        result[owner + "#" + name] = {"kind": "FIELD", "owner": owner, "name": name,
                                     "return_type": ret, "access": 25}
    return result


def params():
    return [{"name": "player", "type": P}, {"name": "level", "type": L},
            {"name": "hit", "type": H}]


def behavior(name, trigger, effects):
    return {"behavior_id": "projection", "requirement_id": "req",
            "source_quote": "Implement the original interaction.", "trigger": trigger,
            "effects": effects, "runtime_state_reads": [name], "runtime_state_writes": []}


def recipes():
    return [{"record_ref": "resources_and_ui.data_resources[1]",
             "record": {"kind": "registry", "source_requirement_id": "req",
                        "runtime_conversion_table": {
                            "a": {"ingredients": ["test:crop", "minecraft:egg"], "result": "test:meal"},
                            "b": {"ingredients": ["test:crop"], "result": "test:pie"},
                        }}}]


class NoModel:
    def generate_structured_data(self, *args, **kwargs):
        raise AssertionError("Native projection cannot ask the model for an API or data")


@pytest.mark.parametrize("noun,field", [("tilled soil tile", "FARMLAND"), ("stone", "STONE")])
def test_actual_target_position_and_block_check(noun, field):
    name = "target tile id and whether it is a " + noun
    b = behavior(name, "Player clicks a " + noun, "Read the targeted block.")
    plan = plan_runtime_value(NoModel(), behavior=b, source_name=name,
                              callback_params=params(), symbols=abi(), strict_source=True)
    assert plan["java_type"] == "java.util.Map"
    assert "level.dimension().identifier().toString()" in plan["expression"]
    assert "hit.getBlockPos().asLong()" in plan["expression"]
    assert ".getBlock() == " + BLOCKS + "." + field in plan["expression"]
    assert len(plan["source_symbol_refs"]) == 7
    assert plan["runtime_verified"] is False
    assert plan_runtime_value(NoModel(), behavior=b, source_name=name,
                              callback_params=params(), symbols=abi(), strict_source=True,
                              prior_plan=plan)["expression"] == plan["expression"]


def test_target_rejects_ambiguous_receiver_and_uninspected_constant():
    name = "target tile id and whether it is a tilled soil tile"
    b = behavior(name, "Player clicks tilled soil", "Read the clicked block.")
    p = params() + [{"name": "otherHit", "type": H}]
    assert target_tile_snapshot(b, name, p, abi(), None) is None
    symbols = abi()
    symbols.pop(BLOCKS + "#FARMLAND")
    assert target_tile_snapshot(b, name, params(), symbols, None) is None
    assert target_tile_snapshot({**b, "trigger": "Player logs in"}, name, params(), abi(), None) is None


def test_actual_inventory_aggregate_uses_exact_conversion_ingredients():
    name = "player inventory snapshot of harvested seasonal crop item stacks and counts"
    b = behavior(name, "Player interacts with a cooking station",
                 "Validate the selected recipe against the actual inventory.")
    binding = {"binding": "world_state", "original_name": name,
               "semantic_status": "host_native_runtime_owner"}
    plan = plan_runtime_value(NoModel(), behavior=b, source_name=name, binding=binding,
                              callback_params=params(), symbols=abi(), source_records=recipes(),
                              strict_source=True)
    assert plan["key_types"] == {"minecraft:egg": "long", "test:crop": "long"}
    assert "test:meal" not in plan["expression"]
    assert "getContainerSize()" in plan["expression"]
    assert ".getCount()).sum()" in plan["expression"]
    assert "isEmpty()" in plan["expression"]
    assert len(plan["source_symbol_refs"]) == 8
    assert plan["runtime_verified"] is False
    assert plan_runtime_value(NoModel(), behavior=b, source_name=name, binding=binding,
                              callback_params=params(), symbols=abi(), source_records=recipes(),
                              strict_source=True, prior_plan=plan)["expression"] == plan["expression"]


def test_inventory_does_not_guess_missing_or_ambiguous_recipe_source():
    name = "player inventory snapshot of item stacks and counts"
    b = behavior(name, "Player interacts", "Validate the recipe using inventory.")
    assert inventory_ingredient_snapshot(b, name, params(), abi(), [], None) is None
    assert inventory_ingredient_snapshot(b, name, params(), abi(), recipes() * 2, None) is None
    assert inventory_ingredient_snapshot({**b, "effects": "Draw the menu"}, name,
                                         params(), abi(), recipes(), None) is None
    symbols = abi()
    symbols.pop(STACK + "#getCount")
    assert inventory_ingredient_snapshot(b, name, params(), symbols, recipes(), None) is None

@pytest.mark.parametrize("name", [
    "clicked block identifier and stone predicate",
    "target block key and check stone",
    "stone type test with selected block identity",
])
def test_native_projection_is_independent_of_source_sentence(name):
    b = behavior(name, "Player clicks stone", "Read the targeted block.")
    plan = target_tile_snapshot(b, name, params(), abi(), None)
    assert plan is not None
    assert plan["key_types"] == {"block_id": "java.lang.String", "is_stone": "boolean"}
    assert ".getBlock() == " + BLOCKS + ".STONE" in plan["expression"]


def test_projection_does_not_drop_unrelated_source_fields():
    name = "clicked block identifier and stone predicate and player inventory"
    b = behavior(name, "Player clicks stone", "Read the targeted block.")
    assert target_tile_snapshot(b, name, params(), abi(), None) is None
