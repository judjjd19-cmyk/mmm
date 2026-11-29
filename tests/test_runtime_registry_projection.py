"""Regression: real runtime registry membership, not a fixed substitute list."""
from __future__ import annotations

import copy
import json
import shutil
import subprocess

import pytest

from minecraft_mod_ai.host_prerequisite_api import java_api_declarations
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
    def __init__(self, masks=None, mode="clock_indexed_list"):
        self.calls = []
        self.masks = masks or [1, 2, 4]
        self.mode = mode

    def generate_structured_data(self, role, messages, *, data_name, parameters):
        from minecraft_mod_ai.model_output_atomicity_contract import assert_atomic_model_schema
        assert_atomic_model_schema(parameters, surface=data_name)
        self.calls.append(data_name)
        evidence = json.loads(messages[-1]["content"])
        if data_name.startswith("registry_projection_kind_"):
            raise AssertionError("A unique executable source must not be reclassified")
        if data_name.startswith("registry_projection_timing_"):
            assert [row["name"] for row in evidence["registered_fields"]] == ["A", "B", "C"]
            assert evidence["recurrence_evidence"]["unit"] == "phase"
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
    assert len(router.calls) == 4
    verify_runtime_source_execution_receipt(
        plan, behavior_id="feature-observer", source_name="available token list")
    assert plan_runtime_value(router, prior_plan=plan, **args) == plan
    assert len(router.calls) == 4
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
    from minecraft_mod_ai.runtime_registry_projection import verify_clock_registry_projection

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
    router = Router(mode="not_applicable")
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
