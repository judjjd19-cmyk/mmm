"""Real server-to-client transport for source-partitioned action screens."""
from __future__ import annotations

import json
from .source_interaction_partition import PARTITION, validate_partition_rows
from .source_ui_actions import action_record_identity
from .typed_action_contract import action_bindings
from .host_screen_shell import screen_command_name
from .source_occurrence_integrity import occurrence_family


def partitioned_action_bindings(plan, sections):
    rows = sections.get("resources_and_ui", {}).get("specification", {}).get("interactions", ())
    submits = [row for row in rows if row.get(PARTITION, {}).get("part") == "submit"]
    if not submits:
        return []
    validate_partition_rows(rows, sections=sections)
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
            "physical_target": occurrence_family(receipt["native"]) in {"block_use", "block_attack"},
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
    methods = []
    physical = [row for row in bindings if row["physical_target"]]
    for row in bindings:
        action = json.dumps(row["action_id"])
        if row["physical_target"]:
            methods.append(
                f"    public static boolean {row['method']}(ServerPlayer player, BlockPos pos) {{\n"
                "        if (!reachable(player, pos) || !ServerPlayNetworking.canSend(player, Payload.TYPE)) return false;\n"
                "        var level = player.level();\n"
                f"        sessions.put(player, new Session({action}, level, pos.immutable(), level.getBlockState(pos).getBlock()));\n"
                f"        ServerPlayNetworking.send(player, new Payload({action}));\n"
                "        return true;\n    }")
        else:
            methods.append(
                f"    public static boolean {row['method']}(ServerPlayer player) {{\n"
                "        if (player == null || !ServerPlayNetworking.canSend(player, Payload.TYPE)) return false;\n"
                f"        ServerPlayNetworking.send(player, new Payload({action}));\n"
                "        return true;\n    }")
    methods = "\n".join(methods)
    physical_ids = ", ".join(json.dumps(row["action_id"]) for row in physical)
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
import net.minecraft.server.level.ServerLevel;
import net.minecraft.core.BlockPos;
import net.minecraft.world.level.block.Block;
import net.minecraft.commands.CommandSourceStack;

// MMM:ACTION_OPEN_SERVER_OWNER
public final class AuthoredActionOpen {{
    private AuthoredActionOpen() {{}}
    public record Payload(String action) implements CustomPacketPayload {{
        public static final Type<Payload> TYPE = new Type<>(Identifier.parse({json.dumps(mod_id + ":source_action_open")}));
        public static final StreamCodec<RegistryFriendlyByteBuf, Payload> CODEC =
            StreamCodec.composite(ByteBufCodecs.STRING_UTF8, Payload::action, Payload::new);
        @Override public Type<Payload> type() {{ return TYPE; }}
    }}
    // The native callback establishes the actual dimension and coordinate.
    // No player-supplied block identifier or local GUI can establish it.
    private record Session(String action, ServerLevel level, BlockPos position, Block block) {{}}
    private static final java.util.Map<ServerPlayer, Session> sessions = new java.util.WeakHashMap<>();
    private static final java.util.Set<String> PHYSICAL = java.util.Set.of({physical_ids});

    private static boolean reachable(ServerPlayer player, BlockPos position) {{
        return player != null && position != null && player.isAlive() && !player.isSpectator()
            && player.isWithinBlockInteractionRange(position, 0.0)
            && player.level().hasChunkAt(position);
    }}

    public static boolean authorized(String action, Object actor) {{
        if (!PHYSICAL.contains(action)) return true;
        if (!(actor instanceof CommandSourceStack source)) return false;
        var player = source.getPlayer();
        var session = sessions.get(player);
        if (session == null || !session.action().equals(action)) return false;
        if (!reachable(player, session.position()) || player.level() != session.level()
                || session.level().getBlockState(session.position()).getBlock() != session.block()) {{
            sessions.remove(player);
            return false;
        }}
        return true;
    }}

    public static BlockPos target(String action, CommandSourceStack source) {{
        if (!PHYSICAL.contains(action) || !authorized(action, source)) return null;
        return sessions.get(source.getPlayer()).position();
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


def render_physical_open_effect(behavior, event, parameters, api, bindings, *, package):
    """Lower a pure, exact block-open occurrence directly from the inspected SAM.

    The authored condition still owns the original access rules. The opening
    effect itself cannot select a different player, coordinate, or transaction.
    Other effects keep their normal typed authoring route.
    """
    rows = [row for row in bindings if row.get("physical_target")
            and row["requirement_id"] == behavior.get("requirement_id")
            and row["native_trigger"] == behavior.get("trigger")]
    if not rows:
        return None
    if len(rows) != 1:
        raise ValueError("SOURCE_ACTION_OPEN_PHYSICAL_OWNER_AMBIGUOUS")
    if behavior.get("state_writes") or behavior.get("runtime_state_writes"):
        return None
    from .source_occurrence_integrity import inspected_event_matches_original
    from .native_inventory_plan import actor_expression
    from .placed_instance_dispatch import resolve_target
    if not inspected_event_matches_original(behavior, event):
        raise ValueError("SOURCE_ACTION_OPEN_PHYSICAL_EVENT_DRIFT")
    ports = parameters[:len(event["parameters"])]
    if [p["type"] for p in ports] != list(event["parameters"]):
        raise ValueError("SOURCE_ACTION_OPEN_PHYSICAL_ABI_DRIFT")
    inputs = [(p["type"], p["name"]) for p in ports]
    actor = actor_expression(api, inputs)
    target = resolve_target(api, inputs, "callback_block")
    guards = ["__mmmOpenActor == null", "__mmmOpenLevel == null",
              "__mmmOpenActor.level() != __mmmOpenLevel", *target["guards"]]
    return "\n".join([
        "final var __mmmOpenActor = " + actor + ";",
        "final var __mmmOpenLevel = " + target["world"] + ";",
        "if (" + " || ".join(guards) + ") return false;",
        "return " + package + ".AuthoredActionOpen." + rows[0]["method"]
            + "(__mmmOpenActor, " + target["coordinate"] + ");",
    ])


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
