"""Render the fail-closed Fabric Event transport for source-authored UI bodies."""
from __future__ import annotations

import json

from .source_ui_actions import (
    _source_ui_delegate_body, _source_ui_event_abi, source_ui_success_callback,
)
from .typed_action_contract import action_bindings

SOURCE_UI_OWNER_MARKER = "// MMM:SOURCE_UI_ACTIONS_OWNER"


def _source_actions(plan):
    functions = {row["id"]: row for row in plan.get("functions", ())}
    return [
        action for action in action_bindings(plan)
        if action["actor_parameter"] == "source"
        and functions[action["function"]].get("body") == _source_ui_delegate_body(
            action["id"], action["inputs"])
    ]


def _event_declaration(abi):
    listener = abi["event_interface"].rsplit(".", 1)[-1]
    parameters = ", ".join(
        typ + " " + name for typ, name in zip(abi["parameters"], abi["parameter_names"], strict=True)
    )
    arguments = ", ".join(abi["parameter_names"])
    return f'''    @FunctionalInterface
    public interface {listener} {{
        int onAction({parameters});
    }}

    public static final net.fabricmc.fabric.api.event.Event<{listener}> {abi["event_field"]} =
            net.fabricmc.fabric.api.event.EventFactory.createArrayBacked(
                    {listener}.class, listeners -> ({arguments}) -> {{
                        if (listeners.length != 1)
                            throw new IllegalStateException("source action requires exactly one listener");
                        return listeners[0].onAction({arguments});
                    }});
'''


def _success_declaration(abi):
    after = source_ui_success_callback(abi)
    listener = after["event_interface"].rsplit(".", 1)[-1]
    parameters = ", ".join(
        typ + " " + name for typ, name in zip(abi["parameters"], abi["parameter_names"], strict=True))
    arguments = ", ".join(abi["parameter_names"])
    return f'''    @FunctionalInterface
    public interface {listener} {{
        void afterAction({parameters});
    }}

    public static final net.fabricmc.fabric.api.event.Event<{listener}> {after["event_field"]} =
            net.fabricmc.fabric.api.event.EventFactory.createArrayBacked(
                    {listener}.class, listeners -> ({arguments}) -> {{
                        for (var listener : listeners) listener.afterAction({arguments});
                    }});
'''


def _input_value(row):
    boxed = {"boolean": "Boolean", "int": "Integer", "long": "Long",
             "double": "Double", "string": "String"}[row["type"]]
    return f"(({boxed}) inputs.get({json.dumps(row['name'])}))"


def _invocation_case(action, abi):
    guard, arguments = _invocation_arguments(action, abi)
    after = source_ui_success_callback(abi)
    return f'''            case {json.dumps(action["id"])}: {{
{guard}                int result = {abi["event_field"]}.invoker().onAction({arguments});
                if (result > 0) {after["event_field"]}.invoker().afterAction({arguments});
                return result;
            }}'''


def render_source_ui_action_files(plan, *, package, minecraft_version, server_transport=False,
                                  sections=None) -> dict[str, str]:
    """Render only persisted exact host delegates, never guessed source effects."""
    actions = _source_actions(plan)
    if not actions:
        return {}
    physical = _physical_actions(plan, sections, server_transport)
    declarations, invocations = [], []
    for action in actions:
        abi = _source_ui_event_abi(action["id"], action["inputs"], package,
                                   physical=action["id"] in physical)
        declarations.append(_event_declaration(abi))
        declarations.append(_success_declaration(abi))
        invocations.append(_invocation_case(action, abi))
    guard = ("        if (!AuthoredActionTransport.authorizedInputs(action, source, inputs)) return 0;\n"
             if server_transport else "")
    source = f'''package {package};

{SOURCE_UI_OWNER_MARKER}
public final class AuthoredSourceActions {{
    private AuthoredSourceActions() {{}}

{chr(10).join(declarations)}
    // Read-only predicate registration is separate from every effect event.
    @FunctionalInterface
    public interface PreviewListener {{
        boolean matches(net.minecraft.commands.CommandSourceStack source, java.util.Map<String,Object> inputs);
    }}
    private static final java.util.Map<String, PreviewListener> previews = new java.util.HashMap<>();
    public static void registerPreview(String action, PreviewListener listener) {{
        if (previews.putIfAbsent(action, listener) != null)
            throw new IllegalStateException("source action preview already registered");
    }}
    public static boolean previewSourceAction(String action, net.minecraft.commands.CommandSourceStack source,
            java.util.Map<String,Object> inputs) {{
        var listener = previews.get(action);
        if (listener == null || source == null) return false;
        try {{ return listener.matches(source, AuthoredActions.normalize(action, inputs)); }}
        catch (IllegalArgumentException rejected) {{ return false; }}
    }}

    public static int invokeSourceAction(String action, Object actor, java.util.Map<String, Object> inputs) {{
        if (!(actor instanceof net.minecraft.commands.CommandSourceStack source))
            throw new IllegalArgumentException("server command source required");
        // The source bridge is callable from generated server code as well
        // as the encoded command. Both paths must enforce the same ABI.
        inputs = AuthoredActions.normalize(action, inputs);
{guard}        switch (action) {{
{chr(10).join(invocations)}
            default: throw new IllegalArgumentException("unknown source action");
        }}
    }}
}}
'''
    return {f"src/main/java/{package.replace('.', '/')}/AuthoredSourceActions.java": source}


def materialize_source_ui_action_files(plan, *, root, package, minecraft_version, assert_owned,
                                       server_transport=False, sections=None):
    """Apply the production backend's strict ownership check before replacement."""
    files = render_source_ui_action_files(plan, package=package, minecraft_version=minecraft_version,
                                          server_transport=server_transport, sections=sections)
    for path in files:
        assert_owned(root, path, marker=SOURCE_UI_OWNER_MARKER)
    return files


def _invocation_arguments(action, abi):
    arguments = ", ".join(["source", *(_input_value(row) for row in action["inputs"])])
    guard = ""
    if abi["parameter_names"][-1] == "targetPos":
        guard = ("                var targetPos = AuthoredActionOpen.target(action, source);\n"
                 "                if (targetPos == null) return 0;\n")
        arguments += ", targetPos"
    return guard, arguments


def _physical_actions(plan, sections, server_transport):
    from .source_action_open_transport import partitioned_action_bindings
    physical = {row["action_id"] for row in partitioned_action_bindings(plan, sections or {})
                if row["physical_target"]}
    if physical and not server_transport:
        raise ValueError("SOURCE_UI_PHYSICAL_SESSION_TRANSPORT_REQUIRED")
    return physical


def render_scaffold_actions(program, saved, package, minecraft_version):
    return render_source_ui_action_files(
        program, package=package, minecraft_version=minecraft_version,
        sections=saved.get("structured_sections", {}), server_transport=str(minecraft_version) == "26.2")
