"""Real server-to-client transport for source-partitioned action screens."""
from __future__ import annotations

import json
from .source_interaction_partition import PARTITION, validate_partition_rows
from .source_ui_actions import action_record_identity
from .typed_action_contract import action_bindings
from .host_screen_shell import screen_command_name


def partitioned_action_bindings(plan, sections):
    rows = sections.get("resources_and_ui", {}).get("specification", {}).get("interactions", ())
    submits = [row for row in rows if row.get(PARTITION, {}).get("part") == "submit"]
    if not submits:
        return []
    validate_partition_rows(rows)
    actions = {row["id"]: row for row in action_bindings(plan)}
    result = []
    for row in submits:
        identity = action_record_identity(row)
        receipt = row[PARTITION]
        if identity not in actions:
            # Never synthesize a command or a screen for a missing action.
            continue
        result.append({
            "requirement_id": row["source_requirement_id"],
            "original_sha256": receipt["original_sha256"],
            "native_trigger": receipt["native"],
            "submission_trigger": receipt["submission"],
            "action_id": identity,
            "method": "open_" + receipt["original_sha256"][:20],
        })
    return result


def retired_action_open_source(package):
    return (f"package {package};\n// MMM:ACTION_OPEN_SERVER_OWNER\n"
            "public final class AuthoredActionOpen {\n"
            "    private AuthoredActionOpen() {}\n"
            "    public static void register() {}\n}\n")


def render_action_open_files(plan, sections, *, package, mod_id, minecraft_version):
    if minecraft_version != "26.2":
        return {}
    bindings = partitioned_action_bindings(plan, sections)
    if not bindings:
        return {}
    methods = "\n".join(
        f"    public static boolean {row['method']}(ServerPlayer player) {{\n"
        "        if (player == null || !ServerPlayNetworking.canSend(player, Payload.TYPE)) return false;\n"
        f"        ServerPlayNetworking.send(player, new Payload({json.dumps(row['action_id'])}));\n"
        "        return true;\n    }"
        for row in bindings
    )
    allowed = ", ".join(json.dumps(row["action_id"]) for row in bindings)
    server = f"""package {package};
import net.fabricmc.fabric.api.networking.v1.PayloadTypeRegistry;
import net.fabricmc.fabric.api.networking.v1.ServerPlayNetworking;
import net.minecraft.network.RegistryFriendlyByteBuf;
import net.minecraft.network.codec.ByteBufCodecs;
import net.minecraft.network.codec.StreamCodec;
import net.minecraft.network.protocol.common.custom.CustomPacketPayload;
import net.minecraft.resources.Identifier;
import net.minecraft.server.level.ServerPlayer;

// MMM:ACTION_OPEN_SERVER_OWNER
public final class AuthoredActionOpen {{
    private AuthoredActionOpen() {{}}
    public record Payload(String action) implements CustomPacketPayload {{
        public static final Type<Payload> TYPE = new Type<>(Identifier.parse({json.dumps(mod_id + ":source_action_open")}));
        public static final StreamCodec<RegistryFriendlyByteBuf, Payload> CODEC =
            StreamCodec.composite(ByteBufCodecs.STRING_UTF8, Payload::action, Payload::new);
        @Override public Type<Payload> type() {{ return TYPE; }}
    }}
    private static boolean registered;
    public static synchronized void register() {{
        if (registered) return;
        PayloadTypeRegistry.clientboundPlay().register(Payload.TYPE, Payload.CODEC);
        registered = true;
    }}
{methods}
}}
"""
    client = f"""package {package};
import net.fabricmc.api.ClientModInitializer;
import net.fabricmc.fabric.api.client.networking.v1.ClientPlayNetworking;

// MMM:ACTION_OPEN_CLIENT_OWNER
public final class AuthoredActionOpenClient implements ClientModInitializer {{
    @Override public void onInitializeClient() {{
        ClientPlayNetworking.registerGlobalReceiver(AuthoredActionOpen.Payload.TYPE, (payload, context) -> {{
            if (!java.util.Set.of({allowed}).contains(payload.action())) return;
            context.client().execute(() -> AuthoredActionsClient.open(payload.action()));
        }});
    }}
}}
"""
    path = package.replace(".", "/")
    return {f"src/main/java/{path}/AuthoredActionOpen.java": server,
            f"src/client/java/{path}/AuthoredActionOpenClient.java": client}


def bind_action_screen_spec(spec, owner, modules, bindings, *, package, mod_id, runtime_source_paths):
    """Replace a placeholder only for an unambiguous real action owner."""
    if owner.kind != "gui" or spec.get("bindings", {}).get("minecraft_version") != "26.2":
        return False
    refs = set(owner.config.get("requirement_refs", ()))
    choices = [row for row in bindings if row["requirement_id"] in refs]
    if len(choices) != 1:
        return False
    choice = choices[0]
    if sum(module.kind == "gui" and choice["requirement_id"] in module.config.get("requirement_refs", ())
           for module in modules) != 1:
        return False
    path = package.replace(".", "/")
    prerequisites = [f"src/client/java/{path}/AuthoredActionsClient.java",
                     f"src/main/java/{path}/AuthoredActions.java"]
    if not set(prerequisites) <= set(runtime_source_paths):
        return False
    spec_bindings = spec["bindings"]
    generated = spec_bindings["package_name"]
    cls = spec_bindings["class_name"]
    command = screen_command_name(mod_id, owner.module_id)
    spec["render_mold"] = f"""package {generated};
import net.fabricmc.api.ClientModInitializer;
import net.fabricmc.fabric.api.client.command.v2.ClientCommands;
import net.fabricmc.fabric.api.client.command.v2.ClientCommandRegistrationCallback;
import net.minecraft.client.Minecraft;

// MMM:BOUND_ACTION_SCREEN
public final class {cls} implements ClientModInitializer {{
    public static void open() {{ {package}.AuthoredActionsClient.open({json.dumps(choice["action_id"])}); }}
    @Override public void onInitializeClient() {{
        ClientCommandRegistrationCallback.EVENT.register((dispatcher, registryAccess) ->
            dispatcher.register(ClientCommands.literal({json.dumps(command)}).executes(context -> {{
                Minecraft.getInstance().execute({cls}::open);
                return 1;
            }})));
    }}
}}
"""
    spec["slots"] = []
    spec_bindings["host_screen_capability"] = "source_bound_action_screen"
    spec_bindings["host_screen_command"] = command
    spec_bindings["source_screen_action_id"] = choice["action_id"]
    for key in ("content_dependency_paths_json", "required_content_source_paths_json"):
        spec_bindings[key] = json.dumps(list(dict.fromkeys([
            *json.loads(spec_bindings.get(key, "[]")), *prerequisites])))
    return True
