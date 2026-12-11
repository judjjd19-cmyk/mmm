from types import SimpleNamespace
from minecraft_mod_ai.source_interaction_partition import apply_partition
from minecraft_mod_ai.source_ui_actions import action_record_identity
from minecraft_mod_ai.source_action_open_transport import render_action_open_files, bind_action_screen_spec


def test_partitioned_action_has_real_registered_transport_and_screen():
    source = {"source_requirement_id": "work",
              "trigger": "Player right-clicks a placed processing block; The player opens the ProcessingUI. Pressing Confirm sends the chosen entryId to the server.",
              "server_action": {"intent": "Process the selected input.", "inputs": [
                  {"name": "entryId", "type": "string", "label": "Entry", "max_length": 40, "choices": []}]},
              "client_feedback": "Show the result."}
    rows = apply_partition(source, {"decision": "partition", "native": "0",
                                   "opening": "1", "submission": "2", "input": "entryId"})
    action = action_record_identity(rows[1])
    sections = {"resources_and_ui": {"specification": {"interactions": rows}}}
    ir = {"functions": [{"id": "execute", "return_type": "int", "parameters": [
        {"name": "actor", "type": "object"}, {"name": "entryId", "type": "string"}]}],
          "event_bindings": [{"event": "command", "function": "execute", "config": {
              "literal": "do_work", "action": {"id": action,
              "label": "Process", "inputs": source["server_action"]["inputs"]}}}]}
    files = render_action_open_files(ir, sections, package="demo", mod_id="demo",
                                     minecraft_version="26.2")
    assert len(files) == 2
    assert "clientboundPlay().register(Payload.TYPE, Payload.CODEC)" in files[
        "src/main/java/demo/AuthoredActionOpen.java"]
    assert "ServerPlayNetworking.send(player, new Payload" in files[
        "src/main/java/demo/AuthoredActionOpen.java"]
    assert "AuthoredActionsClient.open(payload.action())" in files[
        "src/client/java/demo/AuthoredActionOpenClient.java"]
    from minecraft_mod_ai.source_action_open_transport import partitioned_action_bindings
    bindings = partitioned_action_bindings(ir, sections)
    owner = SimpleNamespace(kind="gui", module_id="screen", config={"requirement_refs": ["work"]})
    spec = {"bindings": {"package_name": "demo.client.generated", "class_name": "ScreenRegistration",
                         "minecraft_version": "26.2"}}
    paths = ["src/client/java/demo/AuthoredActionsClient.java", "src/main/java/demo/AuthoredActions.java"]
    assert bind_action_screen_spec(spec, owner, [owner], bindings, package="demo", mod_id="demo",
                                   runtime_source_paths=paths)
    assert "AuthoredActionsClient.open(" in spec["render_mold"]
    assert "Planned:" not in spec["render_mold"]
    assert spec["bindings"]["source_screen_action_id"] == action
