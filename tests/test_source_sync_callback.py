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
