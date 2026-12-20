"""Regression: required canonical state transitions are host-owned compiler work."""

import pytest

from minecraft_mod_ai.host_callback_body import author_callback_body


class Router:
    def __init__(self, rows):
        self.rows = iter(rows)
        self.calls = []

    def generate_structured_data(self, role, messages, *, data_name, parameters):
        self.calls.append(data_name)
        return next(self.rows)


def effect_frame(*, declared=("credits",), required=("credits",)):
    methods = [
        {"name": "writeState_" + name,
         "signature": "public static void writeState_" + name + "(long value) { }"}
        for name in declared
    ]
    return {
        "kind": "method",
        "prefix": "private boolean apply(Target target) {\n",
        "suffix": "\n}",
        "host_state_access": [{"owner": "example.AuthoredStateModel", "methods": methods}],
        "host_behavior_contract": {
            "behavior_id": "trade", "intent": "purchase a ship upgrade",
            "state_reads": ["credits"], "state_writes": list(required),
        },
    }


def test_required_state_write_is_lowered_with_exact_owner_and_before_receipt_return():
    router = Router([{"value": 19}])
    source = author_callback_body(
        router, [], data_name="ship_purchase", frame=effect_frame(),
        effect_receipt=True,
    )
    writer = "example.AuthoredStateModel.writeState_credits(19L);"
    assert writer in source
    assert source.index(writer) < source.index("return __mmmHostEffectApplied;")
    assert router.calls[-1] == "ship_purchase_required_state_credits_try_0"


def test_missing_declared_state_is_rejected_before_any_model_work():
    router = Router([])
    with pytest.raises(ValueError, match="CALLBACK_REQUIRED_STATE_ACCESSOR_UNDECLARED: credits"):
        author_callback_body(router, [], data_name="unowned", frame=effect_frame(declared=()),
                             effect_receipt=True)
    assert router.calls == []


def test_write_into_different_state_cannot_satisfy_original_obligation():
    router = Router([])
    with pytest.raises(ValueError, match="CALLBACK_REQUIRED_STATE_ACCESSOR_UNDECLARED: credits"):
        author_callback_body(router, [], data_name="wrong_state",
                             frame=effect_frame(declared=("ship_level",)),
                             effect_receipt=True)
    assert router.calls == []


def test_model_does_not_choose_writable_state_identifier():
    router = Router([{"value": 21}, {"value": 22}])
    source = author_callback_body(
        router, [], data_name="two_state", frame=effect_frame(
            declared=("credits", "ship_level"), required=("credits", "ship_level")),
        effect_receipt=True,
    )
    assert "example.AuthoredStateModel.writeState_credits(21L);" in source
    assert "example.AuthoredStateModel.writeState_ship_level(22L);" in source
    assert router.calls[-2:] == [
        "two_state_required_state_credits_try_0", "two_state_required_state_ship_level_try_0",
    ]



def test_late_required_state_writer_never_bypasses_an_effect_condition():
    # Earlier host lowering appended the required mutation after the closing
    # brace, so an effect hidden behind if(false) still changed canonical
    # state. Reject the semantic ownership mismatch rather than silently
    # converting a conditional effect into an unconditional one.
    from minecraft_mod_ai.host_callback_body import (
        _complete_required_state_effects, _required_state_write_slots,
    )
    frame = effect_frame()
    router = Router([])
    statements = ["boolean __mmmHostEffectApplied = false;",
                  "if (false) {", "target.amount = 5;", "}"]
    with pytest.raises(ValueError, match="CALLBACK_REQUIRED_STATE_WRITE_CONTROL_FLOW_UNRESOLVED"):
        _complete_required_state_effects(
            router, [], data_name="conditional_purchase", frame=frame,
            statements=statements, semantic_statements=statements[1:],
            receipt_name="__mmmHostEffectApplied", effect_receipt=True,
            slots=_required_state_write_slots(frame),
        )
    assert router.calls == []



def test_required_writer_ignores_context_overload_and_exposes_exact_value_type():
    from minecraft_mod_ai.host_callback_body import _required_state_write_slots
    frame = effect_frame()
    frame["host_state_access"][0]["methods"].insert(0, {
        "name": "writeState_credits",
        "signature": "public static void writeState_credits(long value, java.util.Map<String, Object> context) { }",
    })
    slot = _required_state_write_slots(frame)["credits"]
    assert slot["value_type"] == "long"
    assert "(long value)" in slot["signature"]
    router = Router([{"value": 25}])
    author_callback_body(router, [], data_name="typed_write", frame=frame,
                         effect_receipt=True)
    request = None
    # Router records actions by name. A separate capture router can verify
    # exact contextual Java type in the mandatory writer request.
    class CaptureRouter(Router):
        def generate_structured_data(self, role, messages, *, data_name, parameters):
            if "required_state_credits" in data_name:
                nonlocal request
                request = json.loads(messages[-1]["content"])
            return super().generate_structured_data(
                role, messages, data_name=data_name, parameters=parameters)
    import json
    capture = CaptureRouter([{"value": 25}])
    author_callback_body(capture, [], data_name="typed_write", frame=frame,
                         effect_receipt=True)
    assert request["required_java_value_type"] == "long"


def test_required_state_write_needs_an_owner_input_for_context_only_overload():
    from minecraft_mod_ai.host_callback_body import _required_state_write_slots
    frame = effect_frame()
    frame["host_state_access"][0]["methods"] = [{
        "name": "writeState_credits",
        "signature": "public static void writeState_credits(long value, java.util.Map<String, Object> context) { }",
    }]
    with pytest.raises(ValueError, match="CALLBACK_REQUIRED_STATE_OWNER_INPUT_UNBOUND"):
        _required_state_write_slots(frame)


def test_fabric_level_input_can_resolve_world_state_only_on_a_server_level():
    from minecraft_mod_ai.construction_file_api_evidence import FileAPIEvidence
    from minecraft_mod_ai.host_callback_state_context import (
        bind_callback_state_context, render_callback_state_context,
    )
    from minecraft_mod_ai.host_callback_body import _required_state_write_slots

    world = "net.minecraft.server.level.ServerLevel"
    base = "net.minecraft.world.level.Level"
    key = "net.minecraft.resources.ResourceKey"
    identifier = "net.minecraft.resources.Identifier"
    symbols = {name: {"kind": "CLASS", "owner": name, "access": 1}
               for name in (world, base, key, identifier)}
    symbols[world]["superclass"] = base
    for owner, name, result in ((base, "dimension", key), (key, "identifier", identifier)):
        symbols[owner + "#" + name] = {"kind": "METHOD", "owner": owner, "name": name,
                                       "access": 1, "parameters": [], "return_type": result}
    frame = effect_frame()
    frame["prefix"] = "private boolean apply(" + base + " level) {\n"
    frame["host_state_access"][0]["methods"] = [{
        "name": "writeState_credits",
        "signature": "public static void writeState_credits(long value, java.util.Map<String, Object> context);",
    }]
    api = FileAPIEvidence(symbols, target_path="src/main/java/example/Feature.java", owner="example.Feature")
    bind_callback_state_context(frame, api, owners={"credits": "world"})
    assert _required_state_write_slots(frame)["credits"]["contextual"]
    code, _ = render_callback_state_context(frame)
    assert f"level instanceof {world} ? ({world}) level : null" in code[0]
    assert "return false" in code[1]



def test_real_prerequisite_header_without_method_body_is_accepted():
    # java_api_declarations strips bodies and persists a semicolon signature,
    # not a hand-written full Java method as in most synthetic tests.
    from minecraft_mod_ai.host_callback_body import _required_state_write_slots
    frame = effect_frame()
    frame["host_state_access"][0]["methods"] = [
        {"name": "writeState_credits",
         "signature": "public static synchronized void writeState_credits(long value);"},
        {"name": "writeState_credits",
         "signature": "public static synchronized void writeState_credits(long value, java.util.Map<String,Object> context);"},
    ]
    slots = _required_state_write_slots(frame)
    assert slots["credits"]["value_type"] == "long"
    assert slots["credits"]["signature"].endswith("(long value);")


def test_state_writer_uses_context_only_for_its_own_scope():
    """Mixed owner inputs must not redirect a different state's write."""
    from minecraft_mod_ai.host_callback_body import _required_state_write_slots

    frame = effect_frame(declared=("world_count", "player_count"),
                         required=("world_count", "player_count"))
    frame["host_callback_state_owners"] = {
        "world_count": "world", "player_count": "player",
    }
    frame["host_callback_state_contexts"] = {
        "world": ("level", "dimension().location().toString()"),
    }
    frame["host_state_access"][0]["methods"] = [
        method
        for name in ("world_count", "player_count")
        for method in (
            {"name": "writeState_" + name,
             "signature": "public static void writeState_" + name + "(long value);"},
            {"name": "writeState_" + name,
             "signature": "public static void writeState_" + name +
                          "(long value, java.util.Map<String, Object> context);"},
        )
    ]
    slots = _required_state_write_slots(frame)
    assert slots["world_count"]["contextual"]
    assert not slots["player_count"]["contextual"]

    frame["host_callback_state_contexts"]["player"] = ("player", "getUUID()")
    slots = _required_state_write_slots(frame)
    assert slots["world_count"]["contextual"]
    assert slots["player_count"]["contextual"]


def test_unrelated_owner_context_cannot_authorize_context_only_write():
    from minecraft_mod_ai.host_callback_body import _required_state_write_slots

    frame = effect_frame()
    frame["host_callback_state_owners"] = {"credits": "player"}
    frame["host_callback_state_contexts"] = {
        "world": ("level", "dimension().location().toString()"),
    }
    frame["host_state_access"][0]["methods"] = [{
        "name": "writeState_credits",
        "signature": "public static void writeState_credits("
                     "long value, java.util.Map<String, Object> context);",
    }]
    with pytest.raises(ValueError, match="CALLBACK_REQUIRED_STATE_OWNER_INPUT_UNBOUND"):
        _required_state_write_slots(frame)


def test_callback_owner_evidence_is_shared_with_final_state_binding():
    from minecraft_mod_ai.construction_file_api_evidence import FileAPIEvidence
    from minecraft_mod_ai.host_callback_state_context import (
        callback_state_owner_conflicts, require_callback_state_owner_contract,
    )

    server = "net.minecraft.server.MinecraftServer"
    player = "net.minecraft.server.level.ServerPlayer"
    uuid = "java.util.UUID"
    symbols = {
        server: {"kind": "CLASS", "owner": server, "access": 1},
        player: {"kind": "CLASS", "owner": player, "access": 1},
        uuid: {"kind": "CLASS", "owner": uuid, "access": 1},
        "player_uuid": {"kind": "METHOD", "owner": player, "name": "getUUID",
                        "access": 1, "return_type": uuid, "parameters": []},
    }
    api = FileAPIEvidence(symbols, target_path="src/main/java/example/Test.java",
                          owner="example.Test")
    behavior = {"behavior_id": "fixture", "state_reads": ["per_actor"],
                "state_writes": ["per_actor"]}
    owners = {"per_actor": "player"}
    server_event = {"event_id": "server#tick", "parameters": [server]}
    player_event = {"event_id": "player#action", "parameters": [player]}
    assert callback_state_owner_conflicts(server_event, behavior, owners, api) == ("player",)
    assert callback_state_owner_conflicts(player_event, behavior, owners, api) == ()
    with pytest.raises(ValueError, match="CALLBACK_STATE_OWNER_SOURCE_REQUIRED"):
        require_callback_state_owner_contract(server_event, behavior, owners, api)
    require_callback_state_owner_contract(player_event, behavior, owners, api)
    # Global storage remains legal without fabricating a player identity.
    assert callback_state_owner_conflicts(
        server_event, behavior, {"per_actor": "server"}, api) == ()


def test_owner_contract_rejects_unproven_custom_scope_even_with_real_callback():
    from minecraft_mod_ai.construction_file_api_evidence import FileAPIEvidence
    from minecraft_mod_ai.host_callback_state_context import callback_state_owner_conflicts

    server = "net.minecraft.server.MinecraftServer"
    api = FileAPIEvidence(
        {server: {"kind": "CLASS", "owner": server, "access": 1}},
        target_path="src/main/java/example/Test.java", owner="example.Test")
    behavior = {"behavior_id": "any", "state_writes": ["stock"]}
    assert callback_state_owner_conflicts(
        {"parameters": [server]}, behavior, {"stock": "guild"}, api) == ("guild",)


def test_writer_contract_is_checked_before_small_model_body_generation():
    from minecraft_mod_ai.construction_file_api_evidence import FileAPIEvidence
    from minecraft_mod_ai.host_callback_state_context import (
        require_callback_state_write_accessors,
    )
    world = "net.minecraft.server.MinecraftServer"
    api = FileAPIEvidence(
        {world: {"kind": "CLASS", "owner": world, "access": 1}},
        target_path="src/main/java/example/Bridge.java",
        owner="example.Bridge")
    event = {"event_id": "e#tick", "parameters": [world]}
    behavior = {"behavior_id": "b", "state_writes": ["global_counter"]}
    writer = {
        "owner": "example.AuthoredStateModel",
        "methods": [{
            "name": "writeState_global_counter",
            "signature": "public static void writeState_global_counter(long value);",
        }],
    }
    slots = require_callback_state_write_accessors(
        event, behavior, {"global_counter": "server"}, api, [writer])
    assert slots["global_counter"]["value_type"] == "long"
    assert not slots["global_counter"]["contextual"]
    with pytest.raises(ValueError, match="CALLBACK_REQUIRED_STATE_ACCESSOR_UNDECLARED"):
        require_callback_state_write_accessors(
            event, behavior, {"global_counter": "server"}, api,
            [{"owner": writer["owner"], "methods": []}])
    # Context-only state cannot be written with a fabricated global context.
    scoped_writer = {
        **writer, "methods": [{
            "name": "writeState_global_counter",
            "signature": "public static void writeState_global_counter("
                         "long value, java.util.Map<String, Object> context);",
        }],
    }
    with pytest.raises(ValueError, match="CALLBACK_REQUIRED_STATE_OWNER_INPUT_UNBOUND"):
        require_callback_state_write_accessors(
            event, behavior, {"global_counter": "player"}, api,
            [scoped_writer])


def test_relative_update_uses_current_value_for_exact_player_and_type():
    frame = effect_frame()
    frame["host_behavior_contract"]["state_reads"] = []
    frame["host_callback_state_owners"] = {"credits": "player"}
    frame["host_callback_state_contexts"] = {"player": ("target", "getUUID()")}
    frame["host_state_access"][0]["methods"] = [
        {"name": "readState_credits", "signature":
         "public static long readState_credits(java.util.Map<String, Object> context) { }"},
        {"name": "writeState_credits", "signature":
         "public static void writeState_credits(long value, java.util.Map<String, Object> context) { }"},
    ]
    router = Router([{"delta": -7}])
    source = author_callback_body(router, [], data_name="purchase", frame=frame, effect_receipt=True)
    assert "writeState_credits(example.AuthoredStateModel.readState_credits(__mmmStateContext) + (-7L), __mmmStateContext);" in source
    assert len(router.calls) == 1
