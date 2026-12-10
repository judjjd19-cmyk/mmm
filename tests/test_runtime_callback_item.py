"""Native interaction identity must come from the callback's actual hand."""
import copy

import pytest

from minecraft_mod_ai.runtime_callback_item import interaction_held_item_id
from minecraft_mod_ai.runtime_source_graph import RuntimeSourceWorkRequired
from minecraft_mod_ai.source_runtime_values import plan_runtime_value

PLAYER = "net.minecraft.world.entity.player.Player"
LIVING = "net.minecraft.world.entity.LivingEntity"
HAND = "net.minecraft.world.InteractionHand"
STACK = "net.minecraft.world.item.ItemStack"
ITEM = "net.minecraft.world.item.Item"
REGISTRIES = "net.minecraft.core.registries.BuiltInRegistries"
REGISTRY = "net.minecraft.core.Registry"
IDENT = "net.minecraft.resources.Identifier"


def symbols():
    out = {kind: {"kind": "CLASS", "owner": kind, "access": 1}
           for kind in (PLAYER, LIVING, HAND, STACK, ITEM, REGISTRIES, REGISTRY, IDENT)}
    out[PLAYER]["superclass"] = LIVING
    for ref, owner, name, args, result in [
        ("hand_read", LIVING, "getItemInHand", [HAND], STACK),
        ("item_read", STACK, "getItem", [], ITEM),
        ("key_read", REGISTRY, "getKey", ["java.lang.Object"], IDENT),
    ]:
        out[ref] = {"kind": "METHOD", "owner": owner, "name": name,
                    "parameters": args, "return_type": result, "access": 1}
    out["registry_field"] = {"kind": "FIELD", "owner": REGISTRIES, "name": "ITEM",
                             "return_type": REGISTRY, "access": 25, "static": True}
    return out


def params():
    return [{"name": "actor", "type": PLAYER},
            {"name": "eventHand", "type": HAND}]


def behavior(domain):
    name = f"{domain} item id held by the player"
    return {"behavior_id": "native-identity", "requirement_id": "req",
            "source_quote": "Make the requested game mechanic.",
            "trigger": f"Player right-clicks a target while holding a {domain} item.",
            "runtime_state_reads": [name], "runtime_state_writes": []}


class NeverInfer:
    def generate_structured_data(self, *_args, **_kwargs):
        raise AssertionError("a host-checked item identity must not use a model")


@pytest.mark.parametrize("domain", ["crop seed", "magic key", "copper tool"])
def test_native_hand_to_registry_identity_and_replay(domain):
    spec = behavior(domain)
    name = spec["runtime_state_reads"][0]
    kwargs = {"router": NeverInfer(), "behavior": spec, "source_name": name,
              "callback_params": params(), "symbols": symbols(), "strict_source": True}
    plan = plan_runtime_value(**kwargs)
    assert plan["java_type"] == "java.lang.String"
    assert plan["expression"] == (
        REGISTRIES + ".ITEM.getKey(actor.getItemInHand(eventHand).getItem()).toString()")
    assert plan["source_symbol_refs"] == ["hand_read", "item_read", "registry_field", "key_read"]
    assert plan["runtime_verified"] is False
    assert plan_runtime_value(**kwargs, prior_plan=plan)["expression"] == plan["expression"]
    bad = copy.deepcopy(kwargs["symbols"])
    bad.pop("key_read")
    with pytest.raises(RuntimeSourceWorkRequired):
        plan_runtime_value(**{**kwargs, "symbols": bad}, prior_plan=plan)


@pytest.mark.parametrize("variant", ["absent_hand", "ambiguous_hand", "unrelated",
                                     "missing_registry", "static_method", "wrong_type",
                                     "main_hand", "multiple_items", "write"])
def test_reject_missing_or_wrong_source_authority(variant):
    spec = behavior("crop seed")
    name = spec["runtime_state_reads"][0]
    p, api, typ = params(), symbols(), None
    if variant == "absent_hand":
        p.pop()
    elif variant == "ambiguous_hand":
        p.append({"name": "anotherHand", "type": HAND})
    elif variant == "unrelated":
        spec["trigger"] = "Player right-clicks while holding a magic key item."
    elif variant == "missing_registry":
        api.pop("registry_field")
    elif variant == "static_method":
        api["hand_read"]["access"] = 9
    elif variant == "wrong_type":
        typ = "int"
    elif variant == "main_hand":
        spec["trigger"] = "Player right-clicks while holding a crop seed item in main hand."
    elif variant == "multiple_items":
        spec["trigger"] = "Player right-clicks while holding a crop seed item and a sword."
    else:
        spec["runtime_state_writes"] = [name]
    assert interaction_held_item_id(spec, name, p, api, typ) is None


def test_archived_fabric_interaction_source():
    # Exact source label, trigger and receiver ABI from the failed run.
    spec = behavior("crop seed")
    spec["behavior_id"] = "behavior_b42174447eebc8436420"
    spec["requirement_id"] = "request_63222b1f9fcc901d"
    spec["source_quote"] = "계절마다 다른 작물을 재배하고 요리하는 모드를 만들어줘."
    spec["trigger"] = ("Player right-clicks a tilled soil tile while holding a seasonal "
                       "crop seed item, initiating the planting action through the "
                       "farm_tile_interaction_handler.")
    name = spec["runtime_state_reads"][0]
    cb = [{"name": "player", "type": PLAYER},
          {"name": "level", "type": "net.minecraft.world.level.Level"},
          {"name": "hand", "type": HAND},
          {"name": "hit", "type": "net.minecraft.world.phys.BlockHitResult"}]
    api = symbols()
    registry = "net.minecraft.core.DefaultedRegistry"
    api[registry] = {"kind": "CLASS", "owner": registry, "access": 1,
                     "interfaces": [REGISTRY]}
    api["registry_field"]["return_type"] = registry
    api["key_read"]["owner"] = registry
    binding = {"binding": "world_state", "observation": name, "original_name": name,
               "semantic_status": "host_classified_unbound_read"}
    plan = plan_runtime_value(
        NeverInfer(), behavior=spec, source_name=name, callback_params=cb,
        symbols=api, binding=binding, strict_source=True)
    assert plan["expression"] == (
        REGISTRIES + ".ITEM.getKey(player.getItemInHand(hand).getItem()).toString()")
