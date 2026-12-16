from copy import deepcopy

import pytest

from minecraft_mod_ai.source_interaction_partition import (
    apply_partition,
    partition_candidates,
    validate_partition_rows,
)
from minecraft_mod_ai.typed_action_authoring import _received_selection_fields


def worksheet():
    return {
        "source_requirement_id": "work",
        "trigger": "Player right-clicks placed work block while sneaking, opening WorkScreen menu",
        "server_action": {"intent": (
            "Server checks inventory, then sends a PatternListPacket containing entries "
            "(pattern ID, ingredient list with consumed counts) to the client; "
            "on receiving a MakePatternServerMessage the server validates the pattern, consumes inputs"
        ), "inputs": []},
        "client_feedback": "A Make button activates only on hovered pattern cards with available inputs",
    }


def test_packet_cut_preserves_effects_and_uses_a_server_owned_position():
    from minecraft_mod_ai.source_ui_actions import source_ui_callback
    row = worksheet()
    parts = apply_partition(row, {"decision": "partition", "native": "0", "opening": "1",
                                      "submission": "2", "input": ""})
    opening, submit = parts
    validate_partition_rows(parts)
    assert "consumes inputs" not in opening["server_action"]["intent"]
    assert "consumes inputs" in submit["server_action"]["intent"]
    fields = _received_selection_fields(submit)
    assert [(f["name"], f["type"]) for f in fields] == [("selected_pattern_id", "string")]
    submit["server_action"]["inputs"] = fields
    callback = source_ui_callback(submit, package="example")
    assert callback["parameters"] == ["net.minecraft.commands.CommandSourceStack",
                                      "java.lang.String", "net.minecraft.core.BlockPos"]
    assert callback["inputs"] == fields
    from minecraft_mod_ai.first_pass_java_declarations import (
        callback_parameter_metadata,
    )
    from minecraft_mod_ai.host_source_callback_values import _ui_input_paths
    callback["provenance"] = "host_source_ui_action"
    parameters = callback_parameter_metadata(callback)
    assert _ui_input_paths(callback, "selected_pattern_id", parameters)[0]["input_index"] == 1
    assert not _ui_input_paths(callback, "targetPos", parameters)


@pytest.mark.parametrize("old,new", [
    ("MakePattern", "MakeItem"), ("pattern ID", "pattern name"),
    ("checks", "consumes"), ("sends", "never sends"),
    ("on receiving", "on sending"), ("the server validates", "the server never validates"),
    ("consumes inputs", "consumes inputs; upon receiving a CancelPatternServerMessage the server stops"),
])
def test_no_split_on_missing_ambiguous_or_mutating_evidence(old, new):
    row = worksheet()
    row["server_action"]["intent"] = row["server_action"]["intent"].replace(old, new)
    assert partition_candidates(row) is None


def test_feedback_cannot_create_an_unwitnessed_submission():
    row = worksheet()
    row["client_feedback"] = "Confirm button activates only on selected item cards."
    assert partition_candidates(row) is None
    row = worksheet()
    row["server_action"]["intent"] = row["server_action"]["intent"].split(";")[0]
    assert partition_candidates(row) is None


def registry_inputs():
    from minecraft_mod_ai.host_prerequisite_api import java_api_declarations
    api = java_api_declarations("""package example;
import net.minecraft.world.item.Item;
import net.minecraft.core.Registry;
import net.minecraft.resources.Identifier;
import net.minecraft.core.registries.BuiltInRegistries;
public final class Tokens {
    public static final Item RED_TOKEN = Registry.register(BuiltInRegistries.ITEM, Identifier.fromNamespaceAndPath("test", "red_token"), new Item());
    public static final Item BLUE_TOKEN = Registry.register(BuiltInRegistries.ITEM, Identifier.fromNamespaceAndPath("test", "blue_token"), new Item());
}""", path="src/main/java/example/Tokens.java")
    name = "token registry item color tag bindings (red_token, blue_token) registered at mod initialization"
    writer = {"behavior_id": "setup", "requirement_id": "work", "runtime_state_writes": [name],
                  "trigger": "The mod initializer runs at mod initialization.",
                  "effects": "Items (red_token, blue_token) are registered, each tagged with a color enum value (RED, BLUE)."}
    behavior = {"behavior_id": "use", "requirement_id": "work", "source_quote": "Use colored tokens",
                    "runtime_state_reads": [name], "_source_policy_behaviors": [writer]}
    records = [
        {"record_ref": "resources_and_ui.registries[0]", "record": {
            "identifier": "token_registry", "source_requirement_id": "work",
            "binding_requirement": "Mappings (BLUE, RED) bind each item identifier to exactly one color tag. Read-only lookup."}},
        {"record_ref": "resources_and_ui.data_resources[0]", "record": {
            "source_requirement_id": "work", "purpose": "Registers items (red_token, blue_token) each tagged with a color enum at mod initialization."}},
    ]
    return {"behavior": behavior, "source_name": name, "callback_params": [], "symbols": {},
                "binding": {"binding": "world_state", "semantic_status": "model_authored_unverified", "original_name": name},
                "source_records": records, "materialized_prerequisite_api": [api], "strict_source": True,
                "allow_source_authoring": True}


def test_registered_tags_are_bound_by_identity_and_rechecked():
    from minecraft_mod_ai.source_runtime_values import plan_runtime_value
    args = registry_inputs()
    plan = plan_runtime_value(None, **args)
    assert 'Tokens.RED_TOKEN, "RED"' in plan["expression"]
    assert 'Tokens.BLUE_TOKEN, "BLUE"' in plan["expression"]
    assert not plan["runtime_verified"]
    assert plan_runtime_value(None, **args, prior_plan=plan) == plan
    for mutate in ("source", "owner", "duplicate", "write", "claim", "key", "pin", "quote"):
        other = deepcopy(args)
        if mutate == "source":
            other["materialized_prerequisite_api"][0]["types"][0]["registered_fields"].pop()
        elif mutate == "key":
            keys = other["materialized_prerequisite_api"][0]["types"][0]["registration_keys"]
            keys["RED_TOKEN"] = keys["BLUE_TOKEN"]
        elif mutate == "pin":
            other["binding"]["verified_symbol_ref"] = "explicit#other"
        elif mutate == "quote":
            other["behavior"]["source_quote"] = "Different requirement"
        elif mutate == "owner":
            other["source_records"][0]["record"]["source_requirement_id"] = "another"
        elif mutate == "duplicate":
            other["behavior"]["_source_policy_behaviors"] *= 2
        elif mutate == "write":
            other["behavior"]["runtime_state_writes"] = [args["source_name"]]
        else:
            other["source_records"][0]["record"]["binding_requirement"] += " RED_TOKEN maps to BLUE."
        with pytest.raises(ValueError, match="REGISTERED_TAG_SOURCE_DRIFT"):
            plan_runtime_value(None, **other, prior_plan=plan)


def test_recovered_action_java_uses_session_target_and_rejects_missing_session(tmp_path):
    import shutil
    import subprocess

    from test_source_ui_actions import source_sections
    from test_source_ui_actions_java import _event_fixture, source_plan

    from minecraft_mod_ai.source_interaction_partition import (
        needs_exact_interaction_partition,
        partition_interactions,
    )
    from minecraft_mod_ai.source_ui_actions import (
        _source_ui_delegate_body,
        source_ui_callback,
    )
    from minecraft_mod_ai.source_ui_actions_java import render_source_ui_action_files
    from minecraft_mod_ai.typed_action_authoring import promote_action_sections
    sections = source_sections()
    sections["resources_and_ui"]["specification"]["interactions"] = [worksheet()]
    assert needs_exact_interaction_partition(sections)
    migrated = partition_interactions(None, sections, {"work"}, exact_only=True)
    assert not needs_exact_interaction_partition(migrated)
    promoted = promote_action_sections(None, migrated, minecraft_version="26.2")
    submit = promoted["resources_and_ui"]["specification"]["interactions"][1]
    cb = source_ui_callback(submit, package="test")
    key, fields = cb["action_id"], cb["inputs"]
    plan, _, _ = source_plan()
    plan["functions"][0]["parameters"][1] = {"name": fields[0]["name"], "type": "string"}
    plan["functions"][0]["body"] = _source_ui_delegate_body(key, fields)
    plan["event_bindings"][0]["config"]["action"].update(id=key, inputs=fields)
    files = render_source_ui_action_files(plan, package="test", minecraft_version="26.2",
                                         sections=promoted, server_transport=True)
    files.update(_event_fixture())
    files["net/minecraft/core/BlockPos.java"] = "package net.minecraft.core; public record BlockPos(int x) {}"
    files["test/Harness.java"] = '''package test;
import net.minecraft.core.BlockPos;
import java.util.Map;
class AuthoredActions {
 static Map<String,Object> normalize(String action, Map<String,Object> inputs) { return inputs; }
}
class AuthoredActionTransport {
 static boolean authorizedInputs(String a, Object s, Object i) { return true; }
}
class AuthoredActionOpen {
 static BlockPos position;
 static BlockPos target(String action, Object actor) { return position; }
}
public class Harness {
 public static void main(String[] args) {
  var source = new net.minecraft.commands.CommandSourceStack();
  var values = Map.<String,Object>of("selected_pattern_id", "square");
  AuthoredSourceActions.FIELD.register((actor, id, pos) -> {
    if (!id.equals("square") || pos != AuthoredActionOpen.position) throw new AssertionError();
    actor.effect++;
    return 1;
  });
  if (AuthoredSourceActions.invokeSourceAction("KEY", source, values) != 0 || source.effect != 0)
    throw new AssertionError();
  AuthoredActionOpen.position = new BlockPos(7);
  if (AuthoredSourceActions.invokeSourceAction("KEY", source, values) != 1 || source.effect != 1)
    throw new AssertionError();
 }
}'''.replace("FIELD", cb["event_field"]).replace("KEY", key)
    for path, text in files.items():
        target = tmp_path / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text)
    java = shutil.which("java")
    assert java
    subprocess.run([java, "-m", "jdk.compiler/com.sun.tools.javac.Main", "-d", str(tmp_path),
                    *map(str, tmp_path.rglob("*.java"))], check=True, timeout=30)
    subprocess.run([java, "-cp", str(tmp_path), "test.Harness"], check=True, timeout=30)


def test_planner_and_runtime_share_read_only_port_without_a_synthetic_writer():
    from minecraft_mod_ai.authored_plan import AuthoredPlan
    from minecraft_mod_ai.construction_planner import (
        bind_worksheet_occurrence_contracts,
    )
    from minecraft_mod_ai.source_runtime_values import plan_runtime_value

    args = registry_inputs()
    reg, data = (r["record"] for r in args["source_records"])
    spec = {"registries": [reg], "data_resources": [data]}
    plan = AuthoredPlan(requested_prompt="Use colored tokens", text="plan",
                        structured_sections={"resources_and_ui": {"specification": spec}},
                        request_scope={"requirements": [{"requirement_id": "work"}]})
    scope = bind_worksheet_occurrence_contracts(plan).request_scope
    port, = scope["approved_state_access_contract"]["registered_item_indexes"]
    assert port["items"] == {"blue_token": "BLUE", "red_token": "RED"}
    name = port["source_name"]
    args["source_name"] = name
    args["binding"].update(original_name=name, semantic_status="host_classified_unbound_read")
    args["behavior"].update(runtime_state_reads=[name], _source_policy_behaviors=[])
    result = plan_runtime_value(None, **args)
    assert result["registered_tag_projection"]["contract"] == port
    assert result["java_type"] == "java.util.Map"
    assert "Tokens.RED_TOKEN" in result["expression"]
