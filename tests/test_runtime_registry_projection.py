"""Regression: real runtime registry membership, not a fixed substitute list."""
from __future__ import annotations

import copy
import json
import shutil
import subprocess

import pytest

from minecraft_mod_ai.host_prerequisite_api import java_api_declarations
from minecraft_mod_ai.runtime_registry_projection import verify_clock_registry_projection
from minecraft_mod_ai.runtime_source_graph import RuntimeSourceWorkRequired
from minecraft_mod_ai.runtime_source_scheduler import verify_runtime_source_execution_receipt
from minecraft_mod_ai.source_runtime_values import plan_runtime_value


def fixture():
    behavior = {
        "behavior_id": "feature-observer", "requirement_id": "feature-owner",
        "source_quote": "Unlock distinct groups of tokens during successive game-time phases.",
        "intent": "Periodic token availability",
        "trigger": "A new time phase begins",
        "effects": "Permit use of the tokens for the active phase",
        "runtime_state_reads": ["available token list"], "runtime_state_writes": [],
    }
    records = [{
        "record_ref": "resources_and_ui.registries[0]",
        "record": {"kind": "registry", "purpose": "Token registry for periodic groups",
                   "source_requirement_id": "feature-owner"},
    }]
    symbols = {
        "example.World": {"kind": "CLASS", "owner": "example.World"},
        "example.World#getGameTime": {
            "kind": "METHOD", "owner": "example.World", "name": "getGameTime",
            "access": 1, "parameters": [], "return_type": "long",
        },
    }
    src = """package example;
import net.minecraft.core.Registry;
public final class Tokens {
    public static final Token A = Registry.register(new Token("A"));
    public static final Token B = Registry.register(new Token("B"));
    public static final Token C = Registry.register(new Token("C"));
    public static final Token UNUSED = null;
}"""
    unrelated = """package example;
import net.minecraft.core.Registry;
public final class Decorations {
    public static final Token D = Registry.register(new Token("D"));
    public static final Token E = Registry.register(new Token("E"));
}"""
    pages = [
        java_api_declarations(src, path="src/main/java/example/Tokens.java"),
        java_api_declarations(unrelated, path="src/main/java/example/Decorations.java"),
        java_api_declarations("package example; public record Token(String name) {}",
                              path="src/main/java/example/Token.java"),
    ]
    return {
        "behavior": behavior, "source_name": "available token list",
        "callback_params": [{"name": "world", "type": "example.World"}],
        "symbols": symbols, "source_records": records,
        "materialized_prerequisite_api": pages,
        "strict_source": True, "allow_source_authoring": True,
        "required_java_type": "java.util.List",
        "binding": {"binding": "world_state", "original_name": "available token list",
                    "observation": "available token list",
                    "semantic_status": "host_classified_unbound_read"},
    }


class Router:
    def __init__(self, masks=None, *, rule="pairwise_distinct", evidence_source="original_source"):
        self.calls = []
        self.masks = masks or [1, 2, 4]
        self.membership = {"rule": rule, "evidence_source": evidence_source}
        self.rule_request = None

    def generate_structured_data(self, role, messages, *, data_name, parameters):
        from minecraft_mod_ai.model_output_atomicity_contract import assert_atomic_model_schema
        assert_atomic_model_schema(parameters, surface=data_name)
        self.calls.append(data_name)
        evidence = json.loads(messages[-1]["content"])
        if data_name.startswith("registry_projection_kind_"):
            raise AssertionError("A unique executable source must not be reclassified")
        if data_name.startswith("registry_projection_membership_rule_"):
            self.rule_request = evidence
            return self.membership
        if data_name.startswith("registry_projection_timing_"):
            assert [row["name"] for row in evidence["registered_fields"]] == ["A", "B", "C"]
            assert evidence["membership_rule"] == self.membership["rule"]
            if evidence["recurrence_evidence"]["unit"] == "day":
                assert "ticks_per_phase" not in parameters["properties"]
                return {"phase_count": 3}
            return {"phase_count": 3, "ticks_per_phase": 100}
        if data_name.startswith("registry_projection_member_"):
            index = int(data_name.rsplit("_", 1)[1])
            allowed = parameters["properties"]["mask"]["enum"]
            assert self.masks[index] in allowed, "model choice outside constrained domain"
            return {"mask": self.masks[index]}
        raise AssertionError(data_name)


def test_runtime_scheduler_produces_live_registry_projection_and_replays():
    args = fixture()
    router = Router()
    plan = plan_runtime_value(router, **args)
    assert plan["java_type"] == "java.util.List"
    assert plan["runtime_verified"] is False
    assert "world.getGameTime()" in plan["expression"]
    assert "example.Tokens.A" in plan["expression"]
    assert "example.Tokens.B" in plan["expression"]
    assert "example.Tokens.C" in plan["expression"]
    assert "UNUSED" not in plan["expression"]
    assert "Decorations" not in plan["expression"]
    assert "example.World#getGameTime" in plan["source_symbol_refs"]
    assert plan["item_types"] == ["example.Token"]
    assert plan["clock_registry_projection"]["membership_rule"] == router.membership
    assert len(router.calls) == 5
    verify_runtime_source_execution_receipt(
        plan, behavior_id="feature-observer", source_name="available token list")
    assert plan_runtime_value(router, prior_plan=plan, **args) == plan
    assert len(router.calls) == 5
    changed = copy.deepcopy(plan)
    changed["clock_registry_projection"]["masks"][0] = 2
    with pytest.raises(ValueError, match="CLOCK_REGISTRY"):
        verify_runtime_source_execution_receipt(
            changed, behavior_id="feature-observer", source_name="available token list")
    removed = copy.deepcopy(plan)
    removed.pop("clock_registry_projection")
    with pytest.raises(ValueError, match="CLOCK_REGISTRY"):
        verify_runtime_source_execution_receipt(
            removed, behavior_id="feature-observer", source_name="available token list")


def test_command_observer_reuses_policy_with_authoritative_level():
    args = fixture()
    router = Router()
    level = "net.minecraft.server.level.ServerLevel"
    actor = "net.minecraft.commands.CommandSourceStack"
    args["symbols"].update({
        level: {"kind": "CLASS", "superclass": "example.World"},
        actor: {"kind": "CLASS"},
        actor + "#getLevel": {"kind": "METHOD", "owner": actor, "name": "getLevel",
                              "access": 1, "parameters": [], "return_type": level},
        actor + "#getEntity": {"kind": "METHOD", "owner": actor, "name": "getEntity",
                               "access": 1, "parameters": [], "return_type": "example.Entity"},
        "example.Entity": {"kind": "CLASS"},
        "example.Entity#getLevel": {"kind": "METHOD", "owner": "example.Entity", "name": "getLevel",
                                     "access": 1, "parameters": [], "return_type": level},
    })
    original = plan_runtime_value(router, **args)
    viewer = {**args["behavior"], "behavior_id": "viewer", "trigger": "Player opens the panel",
              "source_quote": "Show the available tokens in the panel."}
    shared = {**original, "policy_behavior": args["behavior"]}
    consumer = {**args, "behavior": viewer, "callback_params": [{"name": "command", "type": actor}]}
    from minecraft_mod_ai.host_rule_source_plan import RuntimeSourcePlanner
    paths = RuntimeSourcePlanner(args["symbols"]).plans("game_time", [actor])
    assert [path["symbol_refs"] for path in paths] == [
        [actor + "#getLevel", "example.World#getGameTime"],
    ]
    rebound = plan_runtime_value(router, shared_plan=shared, **consumer)
    assert len(router.calls) == 5
    fact = rebound["clock_registry_projection"]
    assert fact["masks"] == original["clock_registry_projection"]["masks"]
    assert "command.getLevel().getGameTime()" in rebound["expression"]
    assert "getEntity" not in rebound["expression"]
    assert plan_runtime_value(router, prior_plan=rebound, **consumer) == rebound
    entity_only = {key: value for key, value in args["symbols"].items()
                   if key != actor + "#getLevel"}
    with pytest.raises(RuntimeSourceWorkRequired, match="SHARED_REGISTRY_POLICY_CLOCK_UNAVAILABLE"):
        plan_runtime_value(router, shared_plan=shared, **{**consumer, "symbols": entity_only})


@pytest.mark.parametrize("masks", [[1, 1, 1], [7, 7, 7], [0, 0, 0]])
def test_no_empty_phase_or_constant_list_is_admitted(masks):
    from minecraft_mod_ai.registry_membership_constraints import validate_complete_membership
    with pytest.raises(ValueError, match="CLOCK_REGISTRY_(EMPTY_PHASE|NOT_A_CHANGING_VALUE)"):
        validate_complete_membership(3, 3, masks)
    # The same invalid sequence cannot even be authored with the closed
    # domains: a test router attempting the prohibited choice is rejected.
    with pytest.raises(AssertionError, match="outside constrained domain"):
        plan_runtime_value(Router(masks), **fixture())


def test_distinct_phase_contract_rejects_masks_that_only_change_one_phase():
    args = fixture()
    # Nine universal memberships and one phase-specific member left three
    # of four phases identical in production. Exercise the same shape.
    plan = plan_runtime_value(Router([1, 2, 4]), **args)
    invalid = copy.deepcopy(plan)
    invalid["clock_registry_projection"]["masks"] = [7, 7, 1]
    with pytest.raises(ValueError, match="CLOCK_REGISTRY_PHASE_MEMBERSHIP_DUPLICATE"):
        verify_clock_registry_projection(invalid, graph=plan["source_work_receipt"]["graph"])
    with pytest.raises(AssertionError, match="outside constrained domain"):
        plan_runtime_value(Router([7, 7, 1]), **args)


def vendor_offers(quote, purpose="Registry of vendor offers refreshed each game day."):
    args = fixture()
    name = "available offer list"
    args["behavior"].update({
        "source_quote": quote, "intent": "Refresh the available vendor offers",
        "trigger": "A new day begins", "effects": "Make the day's offers available",
        "runtime_state_reads": [name],
    })
    args["source_name"] = name
    args["binding"].update(original_name=name, observation=name)
    args["source_records"][0]["record"]["purpose"] = purpose
    args["symbols"].update({
        "example.World#getOverworldClockTime()J": {
            "kind": "METHOD", "owner": "example.World", "name": "getOverworldClockTime",
            "access": 1, "parameters": [], "return_type": "long",
        },
        "net.minecraft.SharedConstants#TICKS_PER_GAME_DAYI": {
            "kind": "FIELD", "owner": "net.minecraft.SharedConstants",
            "name": "TICKS_PER_GAME_DAY", "access": 25, "return_type": "int",
        },
    })
    source = """package example;
import net.minecraft.core.Registry;
public final class VendorOffers {
    public static final TradeOffer A = Registry.register(new TradeOffer("A"));
    public static final TradeOffer B = Registry.register(new TradeOffer("B"));
    public static final TradeOffer C = Registry.register(new TradeOffer("C"));
}
"""
    args["materialized_prerequisite_api"] = [
        java_api_declarations(source, path="src/main/java/example/VendorOffers.java"),
        java_api_declarations("package example; public record TradeOffer(String name) {}",
                              path="src/main/java/example/TradeOffer.java"),
    ]
    return args


@pytest.mark.parametrize("quote", [
    "Each in-game day unlocks a distinct set of offers.",
    "Each in-game day refreshes offers. No two days may expose identical offers.",
    "게임 속 날짜가 바뀔 때마다 상점 상품이 갱신된다. 주기 안에 구성 전체가 같은 날은 없어야 한다.",
])
def test_explicit_rule_enforces_the_same_constraint_across_phrasings(quote):
    args = vendor_offers(quote)
    router = Router([7, 3, 2])
    plan = plan_runtime_value(router, **args)
    assert router.rule_request["approved_texts"]["original_source"] == quote
    assert router.rule_request["recurrence_unit"] == "day"
    assert plan["item_types"] == ["example.TradeOffer"]
    assert plan_runtime_value(router, prior_plan=plan, **args) == plan
    with pytest.raises(AssertionError, match="outside constrained domain"):
        plan_runtime_value(Router([7, 7, 1]), **args)


def test_explicit_repeat_permission_uses_varying_rule_and_binds_exact_original_source():
    args = vendor_offers(
        "상점 상품은 주기마다 바뀌지만, 둘 이상의 날에 같은 목록을 써도 된다.",
        "Offer registry with a distinct group each game day.",
    )
    router = Router([7, 7, 1], rule="varying")
    plan = plan_runtime_value(router, **args)
    assert plan["clock_registry_projection"]["masks"] == [7, 7, 1]
    assert plan_runtime_value(router, prior_plan=plan, **args) == plan
    args["behavior"]["source_quote"] = "상점 상품은 주기 내 모든 날짜에 다른 구성이어야 한다."
    with pytest.raises(ValueError, match="CLOCK_REGISTRY_ORIGINAL_REQUIREMENT_DRIFT"):
        plan_runtime_value(router, prior_plan=plan, **args)


def test_invalid_rule_cannot_be_saved_or_replayed():
    args = fixture()
    plan = plan_runtime_value(Router(), **args)
    plan["clock_registry_projection"]["membership_rule"]["evidence_source"] = "unowned_text"
    with pytest.raises(ValueError, match="CLOCK_REGISTRY_MEMBERSHIP_RULE_INVALID"):
        verify_clock_registry_projection(plan, graph=plan["source_work_receipt"]["graph"])
    del plan["clock_registry_projection"]["membership_rule"]
    with pytest.raises(ValueError, match="CLOCK_REGISTRY_MEMBERSHIP_RULE_INVALID"):
        verify_clock_registry_projection(plan, graph=plan["source_work_receipt"]["graph"])


def test_legacy_policy_is_reauthored_on_active_resume(monkeypatch):
    from minecraft_mod_ai import runtime_registry_projection as projection

    args = fixture()
    lower = projection._lower

    def lower_legacy(fact):
        legacy = {key: value for key, value in fact.items() if key != "membership_rule"}
        return lower({**legacy, "schema": projection.LEGACY_CLOCK_REGISTRY_PROJECTION})

    with monkeypatch.context() as patch:
        patch.setattr(projection, "_lower", lower_legacy)
        old = plan_runtime_value(Router([7, 7, 1], rule="varying"), **args)
    router = Router()
    assert plan_runtime_value(router, prior_plan=old,
                              **{**args, "allow_source_authoring": False}) == old
    assert not router.calls
    upgraded = plan_runtime_value(router, prior_plan=old, **args)
    assert upgraded["clock_registry_projection"]["membership_rule"] == router.membership
    assert upgraded["clock_registry_projection"]["masks"] == [1, 2, 4]
    assert plan_runtime_value(router, prior_plan=upgraded, **args) == upgraded
    assert len(router.calls) == 5


def test_membership_rule_and_fixed_calendar_replay_as_one_journal_transaction(tmp_path):
    from minecraft_mod_ai.construction_journal import JournaledConstructionRouter

    args = vendor_offers("Refresh offers every game day. Identical lists may recur.")
    spec = {"language": "java", "target_path": "src/main/java/example/Offers.java"}
    context = {"target": {"loader": "fabric", "minecraft": "26.2"}, "prerequisite_hashes": {}}
    first = Router([7, 7, 1], rule="varying")
    plan = plan_runtime_value(JournaledConstructionRouter(first, tmp_path, spec, context), **args)
    second = Router()
    assert plan_runtime_value(
        JournaledConstructionRouter(second, tmp_path, spec, context), **args) == plan
    assert len(first.calls) == 5
    assert not second.calls


@pytest.mark.parametrize("removed", [
    "example.World#getOverworldClockTime()J",
    "net.minecraft.SharedConstants#TICKS_PER_GAME_DAYI",
])
def test_calendar_source_cannot_fall_back_to_server_uptime_or_invent_a_day_length(removed):
    args = vendor_offers("Each in-game day unlocks a distinct set of offers.")
    args["symbols"].pop(removed)
    router = Router()
    with pytest.raises(RuntimeSourceWorkRequired):
        plan_runtime_value(router, **args)
    assert not router.calls


def test_game_day_calendar_rejects_model_ticks_and_runs_at_full_day_boundaries(tmp_path):
    args = vendor_offers("Each in-game day unlocks a distinct set of offers.")
    plan = plan_runtime_value(Router(), **args)
    assert "world.getOverworldClockTime()" in plan["expression"]
    assert "world.getGameTime()" not in plan["expression"]
    assert "net.minecraft.SharedConstants#TICKS_PER_GAME_DAYI" in plan["source_symbol_refs"]
    assert plan["clock_registry_projection"]["ticks_per_phase"] is None
    changed = copy.deepcopy(plan)
    changed["clock_registry_projection"]["ticks_per_phase"] = 24
    with pytest.raises(ValueError, match="CLOCK_REGISTRY_GAME_DAY_CLOCK_INVALID"):
        verify_clock_registry_projection(changed, graph=plan["source_work_receipt"]["graph"])
    if not shutil.which("javac") or not shutil.which("java"):
        pytest.skip("Java compiler/runtime not installed")
    constants = tmp_path / "SharedConstants.java"
    constants.write_text("package net.minecraft; public class SharedConstants { "
                         "public static final int TICKS_PER_GAME_DAY = 24000; }", encoding="utf-8")
    source = tmp_path / "Calendar.java"
    source.write_text("""package example;
import java.util.List;
record TradeOffer(String name) {}
class VendorOffers {
    static final TradeOffer A = new TradeOffer("A"), B = new TradeOffer("B"), C = new TradeOffer("C");
}
class World {
    long date;
    public long getOverworldClockTime() { return date; }
    public long getGameTime() { return 90_000_000; }
}
public class Calendar {
    static List<TradeOffer> actual(World world) { return EXPRESSION; }
    public static void main(String[] args) {
        World world = new World();
        long[] dates = {0, 24, 23_999, 24_000, 47_999, 48_000, 71_999, 72_000, -1};
        TradeOffer[] expected = {VendorOffers.A, VendorOffers.A, VendorOffers.A,
            VendorOffers.B, VendorOffers.B, VendorOffers.C, VendorOffers.C, VendorOffers.A, VendorOffers.C};
        for (int i = 0; i < dates.length; i++) {
            world.date = dates[i];
            if (!actual(world).equals(List.of(expected[i]))) {
                throw new AssertionError("Wrong offers at calendar tick " + dates[i]);
            }
        }
    }
}
""".replace("EXPRESSION", plan["expression"]), encoding="utf-8")
    subprocess.run(["javac", "-d", str(tmp_path), str(constants), str(source)],
                   check=True, capture_output=True, text=True)
    subprocess.run(["java", "-cp", str(tmp_path), "example.Calendar"],
                   check=True, capture_output=True, text=True)


def test_no_clock_or_owned_registry_does_not_invent_a_source():
    for key in ("symbols", "source_records", "materialized_prerequisite_api"):
        args = fixture()
        args[key] = {} if key == "symbols" else []
        router = Router()
        with pytest.raises(RuntimeSourceWorkRequired):
            plan_runtime_value(router, **args)
        assert not router.calls


def test_javac_and_jvm_confirm_actual_clock_membership(tmp_path):
    if not shutil.which("javac") or not shutil.which("java"):
        pytest.skip("Java compiler/runtime not installed")
    expression = plan_runtime_value(Router(), **fixture())["expression"]
    source = """package example;
import java.util.List;
record Token(String name) {}
class World { long time; long getGameTime() { return time; } }
class Tokens {
    static final Token A = new Token("A");
    static final Token B = new Token("B");
    static final Token C = new Token("C");
}
public class Projection {
    static List<Token> actual(World world) {
        return EXPRESSION;
    }
    public static void main(String[] args) {
        World world = new World();
        long[] ticks = {0,99,100,199,200,299,300,-1};
        Token[] expected = {Tokens.A,Tokens.A,Tokens.B,Tokens.B,
                            Tokens.C,Tokens.C,Tokens.A,Tokens.C};
        for (int i = 0; i < ticks.length; i++) {
            world.time = ticks[i];
            if (!actual(world).equals(List.of(expected[i]))) {
                throw new AssertionError("Clock-dependent membership incorrect at " + ticks[i]);
            }
        }
    }
}
""".replace("EXPRESSION", expression)
    path = tmp_path / "Projection.java"
    path.write_text(source, encoding="utf-8")
    subprocess.run(["javac", "-d", str(tmp_path), str(path)],
                   check=True, capture_output=True, text=True)
    subprocess.run(["java", "-cp", str(tmp_path), "example.Projection"],
                   check=True, capture_output=True, text=True)


def test_untyped_named_collection_does_not_reask_route():
    args = fixture()
    args["required_java_type"] = None
    router = Router()
    plan = plan_runtime_value(router, **args)
    assert plan["java_type"] == "java.util.List"
    assert all("registry_projection_kind_" not in name for name in router.calls)
    assert plan["clock_registry_projection"]["recurrence_evidence"]["unit"] == "phase"


def test_registry_and_clock_alone_do_not_prove_recurrence():
    args = fixture()
    args["behavior"].update({
        "source_quote": "Show currently available tokens from the player's inventory.",
        "intent": "Display available tokens",
        "trigger": "Player opens a menu",
        "effects": "Show current inventory",
    })
    router = Router()
    with pytest.raises(RuntimeSourceWorkRequired):
        plan_runtime_value(router, **args)
    assert not router.calls


def test_replay_rejects_changed_recurrence():
    args = fixture()
    router = Router()
    plan = plan_runtime_value(router, **args)
    args["behavior"]["trigger"] = "Player opens a menu"
    with pytest.raises(ValueError, match="CLOCK_REGISTRY_"):
        plan_runtime_value(router, prior_plan=plan, **args)


def test_canonical_registry_definition_reuses_compiled_projection_without_second_model_plan():
    from minecraft_mod_ai.producer_port_graph import checked_projection_value_port
    from minecraft_mod_ai.source_runtime_reuse import select_source_runtime_bindings
    from minecraft_mod_ai.source_platform_member_units import source_platform_units
    args = fixture()
    record = {"identifier": "token_registry",
              "purpose": "Define token membership for each timed phase, so the active values are available.",
              "binding_requirement": "feature-owner", "source_requirement_id": "feature-owner"}
    args["source_records"][0]["record"] = record
    router = Router()
    plan = plan_runtime_value(router, **args)
    units = source_platform_units(args["source_records"], side="COMMON")
    assert checked_projection_value_port(units[0], plan=plan,
                                        source_name=args["source_name"])
    count = len(router.calls)
    heads = select_source_runtime_bindings(
        router, units, {"feature-observer": [{"plan": plan, "source_name": args["source_name"]}]},
        {"feature-observer": {"parameters": ["example.World"], "return_type": "void"}})
    assert heads == {plan["name"]: units[0]["name"]}
    assert len(router.calls) == count
    changed = copy.deepcopy(plan)
    changed["expression"] = "java.util.List.of()"
    assert checked_projection_value_port(units[0], plan=changed,
                                        source_name=args["source_name"]) is None
    for purpose in ("Register tokens", "Define tokens; publish a network message",
                    "Define tokens and register a listener"):
        alternate = copy.deepcopy(args["source_records"])
        alternate[0]["record"]["purpose"] = purpose
        alternate_units = source_platform_units(alternate, side="COMMON")
        assert checked_projection_value_port(alternate_units[0], plan=plan,
                                            source_name=args["source_name"]) is None

def test_ui_consumer_can_sample_original_registry_policy_without_own_clock_trigger():
    args = fixture()
    owner = args["behavior"]
    args["behavior"] = {
        **owner, "behavior_id": "panel",
        "source_quote": "Display the available token list in the panel.",
        "trigger": "Player opens the panel",
        "intent": "Display available tokens",
        "effects": "Show the live list",
        "_source_policy_behaviors": [owner],
    }
    router = Router()
    plan = plan_runtime_value(router, **args)
    assert "world.getGameTime()" in plan["expression"]
    fact = plan["clock_registry_projection"]
    assert fact["source_quote"] == owner["source_quote"]
    assert fact["consumer_source_quote"] == args["behavior"]["source_quote"]
    assert fact["policy_behavior"]["trigger"] == owner["trigger"]
    assert len(router.calls) == 5
    assert plan_runtime_value(router, prior_plan=plan, **args) == plan
    assert len(router.calls) == 5


def test_ui_snapshot_reuses_registered_item_policy_without_new_inference():
    from minecraft_mod_ai.source_ui_runtime_provider import materialize_ui_runtime_provider
    args = fixture()
    native = "net.minecraft.world.item.Item"
    level = "net.minecraft.server.level.ServerLevel"
    player = "net.minecraft.server.level.ServerPlayer"
    src = """package example;
import net.minecraft.core.Registry;
import net.minecraft.world.item.Item;
public final class Tokens {
    public static final Item A = Registry.register(new Item());
    public static final Item B = Registry.register(new Item());
    public static final Item C = Registry.register(new Item());
}"""
    args["materialized_prerequisite_api"] = [
        java_api_declarations(src, path="src/main/java/example/Tokens.java")]
    args["symbols"].update({
        level: {"kind": "CLASS", "superclass": "example.World"},
        player: {"kind": "CLASS"},
        player+"#level": {"kind": "METHOD", "owner": player, "name": "level",
                          "access": 1, "parameters": [], "return_type": level},
    })
    router = Router()
    original = plan_runtime_value(router, **args)
    assert original["item_types"] == [native]
    source = args["source_name"]
    req = args["behavior"]["requirement_id"]
    provider = {
        "atom": {"atomic_ref": "ui-read", "record": {"source_requirement_id": req},
                 "responsibility": "Publish available tokens"},
        "work": {"trigger": "change"},
        "callback_event": {"parameters": [player]},
        "unbound_state_names": [source],
    }
    result = materialize_ui_runtime_provider(router, provider, symbols=args["symbols"],
        original_requirement="Display the currently available tokens.",
        source_records=args["source_records"],
        prerequisite_api=args["materialized_prerequisite_api"],
        runtime_bindings={source: args["binding"]},
        runtime_plans={args["behavior"]["behavior_id"]: {source: original}},
        source_behaviors=[args["behavior"]])
    assert len(router.calls) == 5
    assert "serverPlayer.level().getGameTime()" in result[source]["expression"]
    fact = result[source]["producer"]["clock_registry_projection"]
    assert fact["masks"] == original["clock_registry_projection"]["masks"]
    assert fact["fields"] == original["clock_registry_projection"]["fields"]
