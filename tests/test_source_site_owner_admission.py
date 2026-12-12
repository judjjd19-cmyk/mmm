"""Producer admission is a typed ABI decision, independent of feature vocabulary."""
import pytest

from minecraft_mod_ai.construction_file_api_evidence import FileAPIEvidence
from minecraft_mod_ai.host_action_occurrence import resolve_unbound_source_occurrence
from minecraft_mod_ai.host_callback_state_context import callback_state_owner_conflicts, _identity
from minecraft_mod_ai.source_owned_custom_event import (
    inspected_site_callback_contract, plan_verified_custom_event,
)
from minecraft_mod_ai.source_owned_hook import SourceHookUnavailable
from minecraft_mod_ai.source_owned_site_choice import (
    shortlist_verified_sites, choose_verified_sampled_tick_site, choose_verified_source_site,
)

LEVEL = "net.minecraft.server.level.ServerLevel"
BASE = "net.minecraft.world.level.Level"
POS = "net.minecraft.core.BlockPos"
KEY = "net.minecraft.resources.ResourceKey"
ID = "net.minecraft.resources.Identifier"
ENTITY = "net.minecraft.world.level.block.entity.BlockEntity"
DEVICE = "example.machine.MachineEntity"
SERVER = "net.minecraft.server.MinecraftServer"


def _symbols():
    symbols = {kind: {"kind": "CLASS", "owner": kind, "access": 1}
               for kind in (LEVEL, BASE, POS, KEY, ID, ENTITY, DEVICE, SERVER)}
    symbols[LEVEL]["superclass"] = BASE
    symbols[DEVICE]["superclass"] = ENTITY
    def method(owner, name, result, args=()):
        ref = owner + "#" + name + "(" + ",".join(args) + ")"
        symbols[ref] = {"kind": "METHOD", "owner": owner, "name": name,
                        "return_type": result, "parameters": list(args), "access": 1}
        return ref
    method(LEVEL, "dimension", KEY)
    method(KEY, "identifier", ID)
    method(POS, "asLong", "long")
    method(ENTITY, "getLevel", BASE)
    method(ENTITY, "getBlockPos", POS)
    method(LEVEL, "tick", "void")
    method(SERVER, "tickServer", "void")
    method(DEVICE, "process", "void")
    return symbols


def _checker(symbols, owner="block"):
    api = FileAPIEvidence(symbols, target_path="src/main/java/example/Feature.java", owner="example.Feature")
    row = {"behavior_id": "b", "state_reads": ["value"], "state_writes": ["value"]}
    return lambda event: not callback_state_owner_conflicts(event, row, {"value": owner}, api)


class Router:
    def __init__(self, result=None):
        self.result = result
        self.calls = []
    def generate_structured_data(self, role, messages, *, data_name, parameters):
        self.calls.append(parameters)
        if self.result is None:
            raise AssertionError("Unreachable owner must be rejected before inference")
        return self.result


def test_block_instance_scope_uses_same_receiver_for_dimension_and_position():
    symbols = _symbols()
    api = FileAPIEvidence(symbols, target_path="src/main/java/example/Feature.java", owner="example.Feature")
    expression, suffix = _identity(api, [(DEVICE, "machine")], "block")
    assert "machine.getLevel()" in expression and "machine.getBlockPos().asLong()" in expression
    assert "instanceof " + LEVEL in expression
    assert suffix == "toString()"
    assert _identity(api, [(DEVICE, "machine")], "world")[0] in expression
    assert _checker(symbols, "world")({"parameters": [DEVICE]})
    assert callback_state_owner_conflicts({"parameters": [DEVICE]},
        {"state_reads": ["world_value"], "state_writes": ["local_value"]},
        {"world_value": "world", "local_value": "block"}, api) == ()
    assert _identity(api, [(DEVICE, "first"), (DEVICE, "second")], "block") is None
    assert _identity(api, [(LEVEL, "world")], "block") is None
    # A receiver with a real name but no inspected inheritance cannot own the field.
    assert _identity(api, [("example.FakeMachineEntity", "fake")], "block") is None


@pytest.mark.parametrize("missing", [ENTITY + "#getLevel()", ENTITY + "#getBlockPos()", POS + "#asLong()", KEY + "#identifier()"])
def test_missing_receiver_edge_rejects_the_entire_block_identity(missing):
    symbols = _symbols()
    symbols.pop(missing)
    assert not _checker(symbols)({"parameters": [DEVICE]})


def test_sampled_source_never_offers_world_or_server_when_block_owner_required():
    symbols = _symbols()
    router = Router()
    behavior = {"behavior_id": "b", "trigger": "A stored value changes", "state_reads": ["value"]}
    assert choose_verified_sampled_tick_site(router, behavior, symbols, contract_check=_checker(symbols)) is None
    assert router.calls == []
    world = Router({"observation": "world_state"})
    assert choose_verified_sampled_tick_site(world, behavior, symbols, contract_check=_checker(symbols, "world")) == LEVEL + "#tick()"
    assert world.calls[0]["properties"]["observation"]["enum"] == ["world_state", "SOURCE_REQUIRED"]


def test_owner_filter_runs_before_shortlist_limit_and_before_model_selection():
    symbols = _symbols()
    valid = DEVICE + "#process()"
    for i in range(40):
        owner = "example.machine.Aaa" + str(i)
        symbols[owner] = {"kind": "CLASS", "owner": owner, "access": 1}
        symbols[owner + "#process()"] = {"kind": "METHOD", "owner": owner, "name": "process", "parameters": [], "return_type": "void", "access": 1}
    behavior = {"behavior_id": "b", "trigger": "Process"}
    assert valid not in {r["ref"] for r in shortlist_verified_sites(behavior, symbols, limit=3)}
    assert [r["ref"] for r in shortlist_verified_sites(behavior, symbols, limit=3, contract_check=_checker(symbols))] == [valid]
    router = Router({"source_site_ref": valid})
    assert choose_verified_source_site(router, behavior, symbols, contract_check=_checker(symbols)) == valid
    assert router.calls[0]["properties"]["source_site_ref"]["enum"] == [valid, "SOURCE_REQUIRED"]


def test_admitted_receiver_is_exactly_the_generated_mixin_listener_abi():
    symbols = _symbols()
    ref = DEVICE + "#process()"
    admission = inspected_site_callback_contract(symbols, ref)
    plan = plan_verified_custom_event(symbols=symbols, source_site_ref=ref, behavior_id="b",
                                      package="example.generated", mod_id="demomod")
    for field in ("parameters", "return_type", "throws", "type_parameters", "provenance"):
        assert admission[field] == plan["callback"][field]
    assert _checker(symbols)(plan["callback"])
    assert plan["runtime_verified"] is False


def test_explicit_invalid_source_is_rejected_without_choosing_another_event():
    symbols = _symbols()
    router = Router()
    with pytest.raises(SourceHookUnavailable, match="source_site_missing_required_runtime_identity"):
        resolve_unbound_source_occurrence(router, {"behavior_id": "b", "trigger": "Update"},
            source_ref=LEVEL + "#tick()", context={}, symbols=symbols, package="example.generated",
            bindings={}, side="COMMON", contract_check=_checker(symbols))
    assert router.calls == []


@pytest.mark.parametrize("ref", [DEVICE, DEVICE + "#process()"])
def test_planning_only_symbol_cannot_become_a_runtime_producer(ref):
    symbols = _symbols()
    symbols[ref]["provenance"] = "construction_plan"
    with pytest.raises(ValueError, match="NOT_INSPECTED"):
        inspected_site_callback_contract(symbols, DEVICE + "#process()")
