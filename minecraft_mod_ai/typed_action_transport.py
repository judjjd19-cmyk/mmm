"""Host-owned packet transport for the persisted typed action ABI.

A GUI submission is a bounded Fabric payload, not chat or command text.
The server derives its own actor, retains the command permission policy,
and returns the actual action result to the originating request.
"""
from __future__ import annotations

import json
from .typed_action_contract import action_bindings


def render_action_transport_java(plan, *, package, mod_id, views=None, physical_actions=()):
    bindings = {row["config"]["action"]["id"]: row["config"]
                for row in plan.get("event_bindings", ())
                if "action" in row.get("config", {})}
    permissions = ("LEVEL_ALL", "LEVEL_MODERATORS", "LEVEL_MODERATORS",
                   "LEVEL_GAMEMASTERS", "LEVEL_OWNERS")
    cases = []
    for action in action_bindings(plan):
        identity = json.dumps(action["id"])
        level = permissions[bindings[action["id"]].get("permission_level", 0)]
        cases.append(f"            case {identity} -> Commands.hasPermission(Commands.{level}).test(source);")
    physical = ", ".join(json.dumps(name) for name in sorted(set(physical_actions)))
    physical_guard = ("        if (java.util.Set.of(" + physical + ").contains(action) "
                      "&& !AuthoredActionOpen.authorized(action, source)) return false;\n"
                      if physical else "")
    view_guard = ("        return validateViewInputs(action, player, inputs);"
                  if views else "        return true;")
    source = f"""package {package};

import net.fabricmc.fabric.api.networking.v1.PayloadTypeRegistry;
import net.fabricmc.fabric.api.networking.v1.ServerPlayNetworking;
import net.minecraft.commands.Commands;
import net.minecraft.commands.CommandSourceStack;
import net.minecraft.network.RegistryFriendlyByteBuf;
import net.minecraft.network.codec.StreamCodec;
import net.minecraft.network.protocol.common.custom.CustomPacketPayload;
import net.minecraft.resources.Identifier;

// MMM:TYPED_ACTION_TRANSPORT_OWNER
public final class AuthoredActionTransport {{
    private AuthoredActionTransport() {{}}
    private static final int MAX_TOKENS = 32000;

    public record Request(String action, String requestId, String encoded) implements CustomPacketPayload {{
        public static final Type<Request> TYPE = new Type<>(Identifier.parse({json.dumps(mod_id + ":typed_action_request")}));
        public static final StreamCodec<RegistryFriendlyByteBuf, Request> CODEC = StreamCodec.of(
            (buffer, value) -> {{
                buffer.writeUtf(value.action(), 64);
                buffer.writeUtf(value.requestId(), 36);
                buffer.writeUtf(value.encoded(), MAX_TOKENS);
            }},
            buffer -> new Request(buffer.readUtf(64), buffer.readUtf(36), buffer.readUtf(MAX_TOKENS)));
        @Override public Type<Request> type() {{ return TYPE; }}
    }}

    public record Result(String requestId, int code) implements CustomPacketPayload {{
        public static final Type<Result> TYPE = new Type<>(Identifier.parse({json.dumps(mod_id + ":typed_action_result")}));
        public static final StreamCodec<RegistryFriendlyByteBuf, Result> CODEC = StreamCodec.of(
            (buffer, value) -> {{ buffer.writeUtf(value.requestId(), 36); buffer.writeInt(value.code()); }},
            buffer -> new Result(buffer.readUtf(36), buffer.readInt()));
        @Override public Type<Result> type() {{ return TYPE; }}
    }}

    private static boolean permitted(String action, CommandSourceStack source) {{
        return switch (action) {{
{chr(10).join(cases)}
            default -> false;
        }};
    }}

    public static boolean authorizedInputs(String action, Object actor, java.util.Map<String,Object> inputs) {{
        if (!(actor instanceof CommandSourceStack source) || !permitted(action, source)) return false;
        var player = source.getPlayer();
        if (player == null || !player.isAlive() || player.isSpectator()) return false;
{physical_guard}{view_guard}
    }}

    private record Completed(String fingerprint, int code) {{}}
    private static final java.util.Map<net.minecraft.server.level.ServerPlayer,
            java.util.LinkedHashMap<String, Completed>> completed = new java.util.WeakHashMap<>();

    private static String fingerprint(Request request) {{
        try {{
            return java.util.HexFormat.of().formatHex(java.security.MessageDigest.getInstance("SHA-256")
                .digest((request.action() + "\\n" + request.encoded())
                    .getBytes(java.nio.charset.StandardCharsets.UTF_8)));
        }} catch (java.security.NoSuchAlgorithmException impossible) {{
            throw new IllegalStateException(impossible);
        }}
    }}

    private static int submitOnce(Request request, net.minecraft.server.level.ServerPlayer player) {{
        var history = completed.computeIfAbsent(player, ignored -> new java.util.LinkedHashMap<>());
        String fingerprint = fingerprint(request);
        var old = history.get(request.requestId());
        if (old != null) return old.fingerprint().equals(fingerprint) ? old.code() : 0;
        int code = 0;
        var source = player.createCommandSourceStack();
        if (permitted(request.action(), source)
                && request.encoded().length() <= MAX_TOKENS
                && request.encoded().matches("[A-Za-z0-9_ -]*")) {{
            var tokens = request.encoded().isEmpty() ? java.util.List.<String>of()
                : java.util.Arrays.asList(request.encoded().split(" ", -1));
            code = AuthoredActions.submitEncoded(request.action(), source, tokens);
        }}
        history.put(request.requestId(), new Completed(fingerprint, code));
        if (history.size() > 128) history.remove(history.keySet().iterator().next());
        return code;
    }}

    private static boolean registered;
    public static synchronized void register() {{
        if (registered) return;
        PayloadTypeRegistry.serverboundPlay().register(Request.TYPE, Request.CODEC);
        PayloadTypeRegistry.clientboundPlay().register(Result.TYPE, Result.CODEC);
        ServerPlayNetworking.registerGlobalReceiver(Request.TYPE, (request, context) -> {{
            var player = context.player();
            // No client-supplied actor, permission level, function or world.
            if (!ServerPlayNetworking.canSend(player, Result.TYPE)) return;
            if (!request.requestId().matches("[0-9a-f]{{8}}-[0-9a-f]{{4}}-[0-9a-f]{{4}}-[0-9a-f]{{4}}-[0-9a-f]{{12}}")) return;
            int code = submitOnce(request, player);
            ServerPlayNetworking.send(player, new Result(request.requestId(), code));
        }});
        registered = true;
    }}

    public static String encodeText(String action, java.util.Map<String, String> text) {{
        // Reuse the single exact server action codec, without sending a
        // Minecraft command or reinterpreting user text as command syntax.
        String command = AuthoredActions.commandFromText(action, text);
        int boundary = command.indexOf(' ');
        String encoded = boundary < 0 ? "" : command.substring(boundary + 1);
        if (encoded.length() > MAX_TOKENS)
            throw new IllegalArgumentException("action payload too large");
        return encoded;
    }}
}}
"""

    from .conversion_action_view import augment_transport
    return augment_transport(source, views or {}, mod_id=mod_id, physical_actions=physical_actions)
