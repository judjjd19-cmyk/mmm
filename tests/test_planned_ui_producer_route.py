from minecraft_mod_ai.feature_execution_route import select_feature_execution_route
from minecraft_mod_ai.incremental_java_work_order import (
    host_member_route_for_missing_producers, build_host_member_source_graph,
)


def test_ui_route_cannot_be_replaced_by_native_tick():
    behavior = {"behavior_id": "ui", "requirement_id": "feature", "trigger": "Player confirms",
                "runtime_state_writes": ["world effect"], "runtime_state_reads": []}
    event = {"event_id": "example.AuthoredSourceActions#EVENT_a", "event_owner": "example.AuthoredSourceActions",
             "event_field": "EVENT_a", "event_interface": "example.Listener", "method": "onAction",
             "parameters": ["net.minecraft.commands.CommandSourceStack"], "return_type": "int",
             "source_requirement_id": "feature", "provenance": "host_source_ui_action"}
    events = {"ui": event}
    route = select_feature_execution_route([behavior], {}, {}, [], source_ui_events=events)
    assert route["route"] == "source_owned_java"
    assert route["verified_behavior_ids"] == []
    assert [o["reason"] for o in route["producer_obligations"]] == ["runtime_mutation_requires_verified_effect"]
    graph = host_member_route_for_missing_producers([behavior], {}, {}, [], source_ui_events=events)
    assert graph == build_host_member_source_graph([behavior], {}, {}, [], source_ui_events=events)
    assert any(task["kind"] == "runtime_mutation" for task in graph["tasks"])


def test_command_reads_a_named_held_object_with_real_item_identity():
    import pytest
    from minecraft_mod_ai.runtime_source_graph import RuntimeSourceWorkRequired
    from minecraft_mod_ai.source_runtime_values import plan_runtime_value

    actor = "net.minecraft.commands.CommandSourceStack"
    player = "net.minecraft.server.level.ServerPlayer"
    stack = "net.minecraft.world.item.ItemStack"
    item = "net.minecraft.world.item.Item"
    symbols = {}
    for owner, name, result in ((actor, "getPlayer", player),
                                (player, "getMainHandItem", stack),
                                (stack, "getItem", item)):
        symbols[owner + "#" + name] = dict(kind="METHOD", owner=owner, name=name,
                                            return_type=result, access=1, parameters=[])
    symbols[stack + "#EMPTYLnet/minecraft/world/item/ItemStack;"] = dict(
        kind="FIELD", owner=stack, name="EMPTY", return_type=stack, access=25)
    name = "charged crystal type"
    behavior = dict(behavior_id="repair", requirement_id="power", source_quote="Add a repair station.",
                    trigger="Player opens the station while holding a charged crystal",
                    runtime_state_reads=[name], runtime_state_writes=[])
    args = dict(behavior=behavior, source_name=name, symbols=symbols,
                callback_params=[dict(name="source", type=actor)], strict_source=True)
    plan = plan_runtime_value(None, **args)
    assert plan["java_type"] == item
    assert plan["expression"] == (
        "(source.getPlayer() == null ? net.minecraft.world.item.ItemStack.EMPTY"
        " : source.getPlayer().getMainHandItem()).getItem()")
    assert plan_runtime_value(None, prior_plan=plan, **args) == plan

    # Another object mentioned later in the action isn't its held operand.
    args["behavior"] = {**behavior,
                        "trigger": "Player opens the station holding a wrench and reads a charged crystal"}
    with pytest.raises(RuntimeSourceWorkRequired):
        plan_runtime_value(None, **args)
