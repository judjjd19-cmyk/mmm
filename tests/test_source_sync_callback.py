"""Regression: structured operations have a real verified callback and transfer."""
import pytest
from minecraft_mod_ai.source_sync_callback import (
    plan_sync_callback, sync_callback_parts, sync_registration,
    validate_sync_callback_body, verify_sync_binding,
)
from minecraft_mod_ai.java_region_parser import _parse, _name

ATOM = {"atomic_ref": "authority_and_network.synchronization[0]",
        "record_ref": "authority_and_network.synchronization[0]",
        "record": {"state": "score", "recipients": ["ScorePanel"], "trigger": "updated"},
        "responsibility": "deliver current score when updated"}
EVENT = {"event_id": "net.fabricmc.fabric.api.event.lifecycle.v1.ServerTickEvents#END_SERVER_TICK",
         "event_owner": "net.fabricmc.fabric.api.event.lifecycle.v1.ServerTickEvents",
         "event_field": "END_SERVER_TICK", "return_type": "void",
         "event_interface": "test.Listener", "parameters": ["net.minecraft.server.MinecraftServer"]}

def test_host_binds_real_callback_signature():
    class Router:
        def generate_structured_data(self, *args, **kwargs):
            return {"event_binding": EVENT["event_id"]}
    plan = plan_sync_callback(Router(), ATOM, [EVENT])
    parts = sync_callback_parts(plan)
    assert parts["parameters"][0]["type"] == EVENT["parameters"][0]
    assert sync_registration("Owner", plan).endswith("Owner::" + parts["name"] + ");")

@pytest.mark.parametrize("body", ["", "Registry.register(new Object());",
    "if (false) Panel.update(1);", "return; Panel.update(1);"])
def test_registration_or_unreachable_transfer_is_not_sync(body):
    with pytest.raises(ValueError, match="SOURCE_SYNC_CALLBACK_TRANSFER_REQUIRED"):
        validate_sync_callback_body(body, {})

def test_state_value_must_be_delivered_not_just_read():
    frame = {"host_state_access": [{"owner": "example.State", "methods": [
        {"name": "readState_score", "signature": "public static int readState_score();"}]}]}
    with pytest.raises(ValueError, match="SOURCE_SYNC_STATE_NOT_DELIVERED"):
        validate_sync_callback_body("int score = example.State.readState_score(); Panel.update(0);", frame)
    validate_sync_callback_body("int score = example.State.readState_score(); Panel.update(score);", frame)

def test_replay_requires_actual_registered_callback_body():
    class Router:
        def generate_structured_data(self, *args, **kwargs):
            return {"event_binding": EVENT["event_id"]}
    plan = plan_sync_callback(Router(), ATOM, [EVENT])
    def candidate(body):
        return _parse("class Owner { private static void produce() { " + sync_registration("Owner", plan)
                      + " } private static void " + plan["method"] + "(MinecraftServer server) { " + body + " } }")
    for body, expected in [("Panel.update(1);", True), ("", False)]:
        raw, root = candidate(body)
        nested = root.named_children[0]
        producer = next(n for n in nested.child_by_field_name("body").named_children if _name(n, raw) == "produce")
        if expected:
            assert verify_sync_binding(raw, nested, producer, ATOM)["transfer_structurally_present"]
        else:
            with pytest.raises(ValueError, match="SOURCE_SYNC_CALLBACK_TRANSFER_REQUIRED"):
                verify_sync_binding(raw, nested, producer, ATOM)


def test_deferred_callback_consumes_actual_upstream_storage_value():
    frame = {"host_source_producer_owner": "Consumer",
             "host_required_source_readers": [
                 {"owner": "Producer", "name": "readSourcePartA", "atomic_ref": "a"}]}
    validate_sync_callback_body(
        "var v = Producer.readSourcePartA(); Panel.update(v);", frame)
    with pytest.raises(ValueError, match="SOURCE_SYNC_STATE_NOT_DELIVERED"):
        validate_sync_callback_body(
            "var v = Producer.readSourcePartA(); Panel.update(0);", frame)


def test_storage_graph_consumes_deferred_callback_not_registration():
    from minecraft_mod_ai.source_producer_abi import verify_connected_storage_consumers
    raw, root = _parse("""class Example {
        static class Producer {
            static java.util.List<String> readSourcePartA() { return java.util.List.of("a"); }
        }
        static class Consumer {
            static void register() { Event.register(Consumer::callback); }
            static void callback() { Panel.update(Producer.readSourcePartA()); }
        }
    }""")
    outer = root.named_children[0]
    consumer = next(n for n in outer.child_by_field_name("body").named_children if _name(n, raw) == "Consumer")
    methods = { _name(n, raw): n for n in consumer.child_by_field_name("body").named_children }
    outputs = [{"owner": "Producer", "plan": {"field": "__mmmSourceSlotA", "reader": "readSourcePartA",
                  "atomic_ref": "a"}, "index": 0, "requirement_id": "r", "consumer_atomic_ref": "b"}]
    row = {"owner": "Consumer", "method": methods["callback"], "index": 1,
           "atomic_ref": "b", "requirement_id": "r", "deferred_transfer": True}
    verify_connected_storage_consumers(raw, root, outputs, [row])
    with pytest.raises(ValueError, match="SOURCE_STORAGE_CONSUMER_UNCONNECTED"):
        verify_connected_storage_consumers(raw, root, outputs, [{**row, "method": methods["register"]}])


def test_sync_rejects_callback_without_required_state_owner():
    from minecraft_mod_ai.generation_source_recovery import SourceDependencyFailure
    contracts = [{"owner": "example.State", "state_owners": {"score": "world"},
                  "methods": [{"name": "readState_score",
                               "signature": "public static int readState_score(java.util.Map<String,Object> context);"}]}]
    class Router:
        def generate_structured_data(self, *args, **kwargs):
            raise AssertionError("Unreachable state owner must not reach event selection")
    with pytest.raises(SourceDependencyFailure, match="SOURCE_SYNC_CALLBACK_STATE_OWNER_UNREACHABLE"):
        plan_sync_callback(Router(), ATOM, [EVENT], state_contracts=contracts)


def test_sync_binds_global_state_to_real_no_argument_reader():
    contracts = [{"owner": "example.State", "state_owners": {"score": "server"},
                  "methods": [{"name": "readState_score",
                               "signature": "public static int readState_score();"},
                              {"name": "readState_score",
                               "signature": "public static int readState_score(java.util.Map<String,Object> context);"}]}]
    class Router:
        def generate_structured_data(self, *args, **kwargs):
            return {"event_binding": EVENT["event_id"]}
    plan = plan_sync_callback(Router(), ATOM, [EVENT], state_contracts=contracts)
    assert plan["bound_state_reads"]["score"]["expression"] == "example.State.readState_score()"
    assert plan["unbound_state_names"] == []


def test_exact_scoped_value_expression_not_another_owner():
    frame = {"host_source_producer_owner": "Consumer",
             "host_sync_value_sources": {"score": {"expression": 'State.readState_score(java.util.Map.of("world", level.dimension().toString()))'}}}
    with pytest.raises(ValueError, match="SOURCE_SYNC_VALUE_NOT_DELIVERED"):
        validate_sync_callback_body('Panel.update(State.readState_score(java.util.Map.of("world", "wrong")));', frame)
    validate_sync_callback_body('var score = State.readState_score(java.util.Map.of("world", level.dimension().toString())); Panel.update(score);', frame)


def test_materialize_sync_values_uses_real_runtime_producer(monkeypatch):
    from minecraft_mod_ai.source_sync_callback import materialize_sync_values
    from minecraft_mod_ai import source_runtime_values
    class Router:
        def generate_structured_data(self, *args, **kwargs):
            return {"event_binding": EVENT["event_id"]}
    plan = plan_sync_callback(Router(), ATOM, [EVENT])
    called = []
    def producer(router, **kwargs):
        called.append(kwargs)
        assert kwargs["strict_source"] is True
        return {"expression": "Producer.getScore()", "java_type": "int",
                "source_name": kwargs["source_name"], "provenance": "checked_materialized_static_member_unverified"}
    monkeypatch.setattr(source_runtime_values, "plan_runtime_value", producer)
    values = materialize_sync_values(Router(), plan, original_requirement="Deliver score")
    assert values["score"]["expression"] == "Producer.getScore()"
    assert called[0]["source_name"] == "score"
    assert called[0]["behavior"]["source_quote"] == "Deliver score"


def test_host_fixed_sync_read_prelude_is_consumed():
    from minecraft_mod_ai.source_sync_callback import install_sync_value_frame
    frame = {"prefix": "private static void sync() {\n", "suffix": "\n}",
             "host_source_producer_owner": "Consumer"}
    values = {"score": {"java_type": "int", "expression": "Producer.getScore()"}}
    rows = install_sync_value_frame(frame, values)
    assert rows[0]["local"] == "__mmmSyncValue0"
    assert "final var __mmmSyncValue0 = Producer.getScore();" in frame["prefix"]
    validate_sync_callback_body("Panel.update(__mmmSyncValue0);", frame)
    with pytest.raises(ValueError, match="SOURCE_SYNC_VALUE_NOT_DELIVERED"):
        validate_sync_callback_body("Panel.update(0);", frame)


@pytest.mark.parametrize("scope", ["team", "custom_team"])
def test_scoped_sync_uses_guarded_exact_owner_and_membership(monkeypatch, scope):
    from minecraft_mod_ai import host_callback_state_context
    from minecraft_mod_ai.source_sync_callback import materialize_sync_values, sync_value_prelude
    event = {**EVENT, "parameters": ["net.minecraft.server.level.ServerPlayer"]}
    contract = {"owner": "example.State", "state_owners": {"score": scope, "custom_team_id": "player"},
                "methods": [{"name": "readState_score", "signature":
                             "public static int readState_score(java.util.Map<String,Object> context);"},
                            {"name": "readState_custom_team_id", "signature":
                             "public static String readState_custom_team_id(java.util.Map<String,Object> context);"}]}
    monkeypatch.setattr(host_callback_state_context, "_identity", lambda api, inputs, value:
        ("player.getTeam()", "getName()") if value == "team" else ("player", "getUUID()"))
    class Router:
        def generate_structured_data(self, *args, **kwargs):
            return {"event_binding": event["event_id"]}
    plan = plan_sync_callback(Router(), ATOM, [event], state_contracts=[contract])
    values = materialize_sync_values(Router(), plan)
    _, prelude = sync_value_prelude(values)
    assert "== null) return;" in prelude
    assert ('java.util.Map.of("team",' if scope == "team" else 'java.util.Map.of("player",') in prelude
    if scope == "custom_team":
        assert "readState_custom_team_id" in prelude
        assert "isBlank()) return;" in prelude
    else:
        assert "readState_custom_team_id" not in prelude
    assert "readState_score" in prelude


def test_declared_state_without_materialized_reader_is_not_replaced_by_other_source():
    from minecraft_mod_ai.generation_source_recovery import SourceDependencyFailure
    class Router:
        def generate_structured_data(self, *args, **kwargs):
            return {"event_binding": EVENT["event_id"]}
    with pytest.raises(SourceDependencyFailure, match="SOURCE_SYNC_STATE_READER_UNREACHABLE"):
        plan_sync_callback(Router(), ATOM, [EVENT], state_contracts=[
            {"owner": "example.State", "state_owners": {"score": "server"}, "methods": []}])


def test_sync_output_rebinds_only_to_the_exact_storage_consumer():
    from minecraft_mod_ai.source_sync_callback import exact_sync_source_output
    from minecraft_mod_ai.source_consumer_inputs import required_storage_readers
    from minecraft_mod_ai.source_platform_member_units import source_platform_units
    from minecraft_mod_ai.source_owned_producers import source_producer_owner, source_producer_method
    from minecraft_mod_ai.source_producer_abi import compile_storage
    units = source_platform_units([
        {"record_ref": "resources_and_ui.assets[0]",
         "record": {"kind": "data", "name": "score", "purpose": "Produce score", "source_requirement_id": "r"}},
        {"record_ref": ATOM["record_ref"], "record": {**ATOM["record"], "source_requirement_id": "r"}},
    ], side="COMMON")
    producer, consumer = units
    atom = producer["source_platform_atomic"]
    ref = atom["atomic_ref"]
    target = consumer["source_platform_atomic"]["atomic_ref"]
    plan = compile_storage({**atom, "method": source_producer_method(atom)},
                           "scalar", ["java.lang.Integer"], [0])
    plan["consumer_atomic_ref"] = target
    owner = source_producer_owner(producer["source_platform_record_ref"], producer["source_platform_record"])
    plans = {ref: {"owner": owner, "plan": plan}}
    readers = required_storage_readers(units, plans, target)
    atoms = [{**unit["source_platform_atomic"], "record": unit["source_platform_record"]} for unit in units]
    assert exact_sync_source_output("score", readers, atoms, consumer_ref=target) == {
        "kind": "source_output", "java_type": "java.lang.Integer",
        "expression": owner + "." + plan["reader"] + "()", "atomic_ref": ref,
    }
    assert exact_sync_source_output("score", readers, atoms, consumer_ref="another") is None
    assert exact_sync_source_output("unrelated", readers, atoms, consumer_ref=target) is None
    with pytest.raises(ValueError, match="SOURCE_STORAGE_INPUT_OWNER_DRIFT"):
        required_storage_readers(units, {ref: {"owner": "Other", "plan": plan}}, target)
