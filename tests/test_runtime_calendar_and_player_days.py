"""Regression coverage for the seasonal data, clock, inventory and actor contracts."""
import json
from dataclasses import dataclass

import pytest

from minecraft_mod_ai.block_instance_day_cadence import render_daily_guard, verify_daily_guard
from minecraft_mod_ai.host_action_occurrence import resolve_unbound_source_occurrence, daily_request
from minecraft_mod_ai.host_source_callback_values import callback_runtime_paths
from minecraft_mod_ai.inspected_clock_member import LEVEL, CONSTANTS, SERVER
from minecraft_mod_ai.player_day_cadence import TICK, PLAYER, player_day
from minecraft_mod_ai.runtime_calendar_read import attach_calendar_reads
from minecraft_mod_ai.runtime_native_projection import calendar_tag
from minecraft_mod_ai.runtime_source_authority import explicitly_owned_design_data
from minecraft_mod_ai.sampled_history_compiler import render_history_members
from minecraft_mod_ai.source_occurrence_error import SourceHookUnavailable
from minecraft_mod_ai.source_occurrence_integrity import inspected_event_matches_original
from minecraft_mod_ai.source_owned_custom_event import plan_verified_custom_event
from minecraft_mod_ai.source_runtime_values import plan_runtime_value

LABEL = "seasonal_cooking_recipes (read-only resource reference)"
NAME = "season_calendar"
REF = "resources_and_ui.data_resources[1]"
TABLE = {"kind": "seasonal_cooking_recipes", "owner": "server",
         "purpose": "JSON-driven recipe table mapping ingredients to dishes per season (Spring, Summer, Fall, Winter).",
         "source_requirement_id": "cook"}
RECORD = {"record_ref": REF, "record": TABLE}
COOK = {"behavior_id": "use", "requirement_id": "cook", "source_quote": "계절마다 다른 작물을 재배하고 요리",
        "runtime_state_reads": [LABEL, NAME], "effects": "Queries season_calendar for the current world season tag.",
        "runtime_state_writes": ["player_inventory"], "trigger": "Player right-clicks a placed cooking pot block."}
GROW = {"behavior_id": "growth", "requirement_id": "grow", "state_writes": ["tiles"],
        "source_status": "grounded", "source_quote": COOK["source_quote"],
        "trigger": "crop_growth_tick on the server tick, every in-game day, evaluated after season change detection, with a 1-in-game-day cooldown.",
        "effects": "Entries that do not match the current in-game season do not advance.",
        "runtime_state_reads": ["resources_and_ui.data_resources[0]"]}


def binding(name):
    return {"original_name": name, "observation": name, "binding": "world_state",
            "semantic_status": "host_classified_unbound_read"}


class Registry:
    calls = 0

    def generate_structured_data(self, role, messages, *, data_name, parameters, **kwargs):
        assert data_name.startswith("design_registry_entries_")
        self.calls += 1
        return {"entries": [{"key": "stew", "value": {"fields": [
            {"key": "season", "value": "FALL"}, {"key": "count", "value": {"numeric": "2"}}]}}]}


def test_exact_named_table_replays_through_worksheet_path():
    router = Registry()
    common = dict(router=router, source_records=[RECORD], callback_params=[], symbols={},
                  strict_source=True, allow_source_authoring=True)
    first = plan_runtime_value(**common, behavior=COOK, source_name=LABEL, binding=binding(LABEL))
    assert first["design_source_receipt"]["source_value"] == {"stew": {"season": "FALL", "count": 2}}
    second = plan_runtime_value(**common, behavior={**COOK, "behavior_id": "again", "runtime_state_reads": [REF]},
                                source_name=REF, binding=binding(REF), shared_plan=first)
    assert first["expression"] == second["expression"]
    assert router.calls == 1


@pytest.mark.parametrize("bad", [
    {"source_requirement_id": "different"}, {"source_value_owner": "player"},
    {"kind": "cooking_recipes"}, {"owner": ""}, {"purpose": "Current inventory count"}])
def test_named_read_requires_unique_declared_table(bad):
    def owned(row, records):
        return explicitly_owned_design_data(row, LABEL, binding(LABEL), records)
    assert not owned(COOK, [{**RECORD, "record": {**TABLE, **bad}}])
    assert not owned(COOK, [RECORD, {**RECORD, "record_ref": "resources_and_ui.data_resources[2]"}])
    assert not owned({**COOK, "runtime_state_writes": [REF]}, [RECORD])
    assert not owned({**COOK, "effects": "Update seasonal_cooking_recipes"}, [RECORD])


def symbols():
    result = {k: {"kind": "CLASS", "owner": k} for k in (PLAYER, LEVEL, SERVER, CONSTANTS)}
    for owner, name, typ, desc in [
        (PLAYER, "tick", "void", "()V"), (PLAYER, "getUUID", "java.util.UUID", "()Ljava/util/UUID;"),
        (PLAYER, "level", LEVEL, "()Lnet/minecraft/server/level/ServerLevel;"),
        (LEVEL, "getServer", SERVER, "()Lnet/minecraft/server/MinecraftServer;"),
        (LEVEL, "getOverworldClockTime", "long", "()J"), (CONSTANTS, "TICKS_PER_GAME_DAY", "int", "I")]:
        field = owner == CONSTANTS
        result[owner + "#" + name + desc] = dict(owner=owner, name=name, kind="FIELD" if field else "METHOD",
            access=25 if field else 1, static=field, parameters=[], return_type=typ, descriptor=desc)
    return result


def test_player_tick_has_real_owner_and_daily_guard_survives_replay():
    abi = symbols()
    bindings = {"shared_state_contract_json": json.dumps(
        {"specification": {"variables": [{"name": "tiles", "owner": "player"}]}})}
    def choose(check):
        return resolve_unbound_source_occurrence(None, GROW, source_ref=None, context={}, symbols=abi,
            package="demo", bindings=bindings, side="COMMON", contract_check=check)
    assert choose(lambda event: event["parameters"] == [PLAYER]) == (TICK, True, None)
    event = plan_verified_custom_event(symbols=abi, source_site_ref=TICK, behavior_id="growth",
                                       package="demo", mod_id="example", at="RETURN")["callback"]
    assert player_day(GROW, event)
    assert not player_day(GROW, {**event, "sampled_state_tick": False})
    fields = list(render_history_members({}, {}, [GROW], {"growth": event}))
    assert len(fields) == 1 and "java.util.UUID" in fields[0]
    guard = render_daily_guard(GROW, event, ["actor"])
    java = "class Test {void grow(Player actor) {" + guard + "advance();}}"
    verify_daily_guard(java, GROW, event, "grow")
    with pytest.raises(ValueError, match="GUARD_DRIFT"):
        verify_daily_guard(java.replace("<=", "<"), GROW, event, "grow")
    assert not daily_request(GROW, {}, "COMMON")
    assert not daily_request({**GROW, "trigger": "Player opens a menu every game day"}, bindings, "COMMON")
    with pytest.raises(SourceHookUnavailable):
        choose(lambda event: False)
    del abi[TICK]
    with pytest.raises(SourceHookUnavailable):
        choose(lambda event: True)


@dataclass
class Plan:
    request_scope: dict
    structured_sections: dict


def test_existing_calendar_read_is_shared_only_with_matching_consumers():
    registry = {**TABLE, "kind": "seed_registry", "source_requirement_id": "grow",
                "purpose": "Valid season enum (SPRING, SUMMER, FALL, WINTER)"}
    plan = Plan({"behavior_state_bindings": {NAME: binding(NAME)}, "behavior_requirements": [COOK, GROW]},
                {"resources_and_ui": {"specification": {"data_resources": [registry, TABLE]}}})
    updated = attach_calendar_reads(plan)
    row = updated.request_scope["behavior_requirements"][1]
    assert NAME in row["runtime_state_reads"] and NAME not in GROW["runtime_state_reads"]
    assert attach_calendar_reads(updated) is updated
    registry["purpose"] = "no calendar"
    assert attach_calendar_reads(plan) is plan


def test_world_calendar_requires_live_inspected_clock_and_consistent_cycle():
    abi = symbols()
    def resolve(record, row=COOK):
        return calendar_tag(row, NAME, [{"type": PLAYER, "name": "actor"}], abi,
                            [{**RECORD, "record": record}], None, None, binding(NAME))
    assert "7L *" in resolve(TABLE)["expression"]
    assert "actor.level().getOverworldClockTime()" in resolve(TABLE)["expression"]
    assert "3L *" in resolve({**TABLE, "purpose": TABLE["purpose"] + " 3 days per season"})["expression"]
    assert resolve(TABLE, {**COOK, "runtime_state_writes": [NAME]}) is None
    assert resolve({**TABLE, "source_requirement_id": "foreign"}) is None
    del abi[LEVEL + "#getOverworldClockTime()J"]
    assert resolve(TABLE) is None


def test_inventory_transfer_and_harvest_observe_only_the_physical_source():
    class Planner:
        def plans(self, name, types):
            return [{"return_type": "net.minecraft.world.entity.player." + suffix}
                    for suffix in ("InventoryMenu", "Inventory", "PlayerEnderChestContainer")]
    name = "player_inventory"
    native = {**binding(name), "semantic_status": "host_native_runtime_owner"}
    assert callback_runtime_paths(Planner(), {"parameters": []}, COOK, name, [], {name: native}) == [
        {"return_type": "net.minecraft.world.entity.player.Inventory"}]
    behavior = {"trigger": "Player harvests a crop on a farmland tile whose entry is mature."}
    event = "net.fabricmc.fabric.api.event.player.PlayerBlockBreakEvents#"
    assert inspected_event_matches_original(behavior, event + "AFTER")
    assert not inspected_event_matches_original(behavior, event + "CANCELED")
    assert not inspected_event_matches_original(behavior, event + "BEFORE")
