from __future__ import annotations

"""Minecraft 26.1+ typed-state network renderer.

Changed 2026-10-08: 26.1 uses Mojang names and Fabric's registered,
object-based CustomPacketPayload transport; legacy PacketByteBufs +
Identifier channel callbacks are not valid on this target.
"""

import json
from collections.abc import Mapping


def render_mojang_network_policy_files(
    *,
    package_name: str,
    mod_id: str,
    field_types: Mapping[str, str],
    interval: int,
    max_bytes: int,
    ui_deliveries: Mapping[str, dict] | None = None,
    field_scopes: Mapping[str, str] | None = None,
) -> dict[str, str]:
    ui_deliveries = ui_deliveries or {}
    # Existing direct callers can only use the old player/global context.
    scopes = dict(field_scopes) if field_scopes is not None else {name: "player" for name in field_types}
    if set(scopes) != set(field_types) or set(scopes.values()) - {
            "player", "server", "system", "global", "world", "dimension", "team", "custom_team"}:
        raise ValueError("TYPED_NETWORK_FIELD_SCOPE_INVALID")
    if (not field_types and not ui_deliveries) or interval < 1 or max_bytes < 1:
        raise ValueError("TYPED_MOJANG_NETWORK_CONFIG_INVALID")
    if set(field_types) & {"__mmm_ui_route", "__mmm_ui_values"}:
        raise ValueError("SOURCE_UI_DELIVERY_RESERVED_FIELD")
    from .source_ui_delivery_java import render_ui_delivery_members
    ui = render_ui_delivery_members(ui_deliveries, minecraft_objects=True)
    package_path = package_name.replace(".", "/")
    identifier = f"{mod_id}:typed_state_sync"
    write_lines = []
    guards = []
    scoped = set(scopes.values()) & {"world", "dimension", "team", "custom_team"}
    context_lines = ['        Map<String, Object> context = Map.of("player", player.getUUID().toString());']
    if scoped:
        context_lines = ['        Map<String, Object> context = new java.util.HashMap<>();',
                         '        context.put("player", player.getUUID().toString());']
        for scope in sorted(scoped & {"world", "dimension"}):
            context_lines.append('        context.put(' + json.dumps(scope) + ', player.level().dimension().identifier().toString());')
        if "team" in scoped:
            context_lines.extend(['        var team = player.getTeam();',
                                  '        if (team != null) context.put("team", team.getName());'])
        if "custom_team" in scoped:
            context_lines.extend([
                '        Object membership = AuthoredStateModel.getState("custom_team_id", context);',
                '        if (membership instanceof String teamId && !teamId.isBlank()) context.put("custom_team", teamId);',
            ])
    for name, kind in field_types.items():
        lit = json.dumps(name, ensure_ascii=True)
        condition = {
            "int": "value instanceof Number",
            "long": "value instanceof Number",
            "double": "value instanceof Number",
            "boolean": "value instanceof Boolean",
            "string": "value instanceof String",
            "list": "value instanceof java.util.List<?>",
            "map": "value instanceof java.util.Map<?, ?>",
        }.get(kind)
        if condition is None:
            raise ValueError(f"TYPED_NETWORK_STATE_TYPE_INVALID: {name!r} -> {kind!r}")
        lines = [
            f"        value = AuthoredStateModel.getState({lit}, context);",
            f"        if (value != null && accepted({lit}, value)) {{",
            f"            payload.add({lit}, GSON.toJsonTree(value));",
            "        }",
        ]
        if scopes[name] in scoped:
            # Omitting an inaccessible field clears its old client value:
            # the client replaces its complete snapshot on every packet.
            write_lines.extend(["        if (context.containsKey(" + json.dumps(scopes[name]) + ")) {",
                                *["    " + line for line in lines], "        }"])
        else:
            write_lines.extend(lines)
        guards.append(f"            case {lit} -> {condition};")

    payload = f"""package {package_name};

import net.minecraft.network.RegistryFriendlyByteBuf;
import net.minecraft.network.codec.ByteBufCodecs;
import net.minecraft.network.codec.StreamCodec;
import net.minecraft.network.protocol.common.custom.CustomPacketPayload;
import net.minecraft.resources.Identifier;

// MMM:TYPED_NETWORK_PAYLOAD_OWNER
public record AuthoredStateSyncPayload(String json) implements CustomPacketPayload {{
    public static final Type<AuthoredStateSyncPayload> TYPE =
            new Type<>(Identifier.parse({json.dumps(identifier)}));
    public static final StreamCodec<RegistryFriendlyByteBuf, AuthoredStateSyncPayload> CODEC =
            StreamCodec.composite(ByteBufCodecs.STRING_UTF8,
                    AuthoredStateSyncPayload::json, AuthoredStateSyncPayload::new);

    @Override
    public Type<? extends CustomPacketPayload> type() {{
        return TYPE;
    }}
}}
"""

    # Dynamic-only UI routes can exist without a canonical state class.
    # Do not introduce an otherwise nonexistent Java dependency.
    snapshot_body = "\n".join([*context_lines, "        Object value;", *write_lines])
    if field_types:
        snapshot_body = "        synchronized (AuthoredStateModel.class) {\n" + "\n".join(
            "    " + line for line in snapshot_body.splitlines()) + "\n        }"

    server = f"""package {package_name};

import com.google.gson.Gson;
import com.google.gson.JsonObject;
import net.fabricmc.fabric.api.event.lifecycle.v1.ServerTickEvents;
import net.fabricmc.fabric.api.networking.v1.PayloadTypeRegistry;
import net.fabricmc.fabric.api.networking.v1.ServerPlayConnectionEvents;
import net.fabricmc.fabric.api.networking.v1.ServerPlayNetworking;
import net.minecraft.server.level.ServerPlayer;
import java.nio.charset.StandardCharsets;
import java.util.Map;

// MMM:TYPED_NETWORK_SYNC_OWNER
public final class AuthoredNetworkSync {{
    private static final Gson GSON = new Gson();
    private static final int SYNC_INTERVAL_TICKS = {interval};
    private static final int MAX_PAYLOAD_BYTES = {max_bytes};
    private static boolean registered;
    private static int ticks;
{ui["server_members"]}

    private AuthoredNetworkSync() {{}}

    public static synchronized void register() {{
        if (registered) return;
        PayloadTypeRegistry.clientboundPlay().register(
                AuthoredStateSyncPayload.TYPE, AuthoredStateSyncPayload.CODEC);
        ServerPlayConnectionEvents.JOIN.register(
                (handler, sender, server) -> {{ {"sync(handler.player);" if field_types else ""} {ui["join"]} }});
        ServerTickEvents.END_SERVER_TICK.register(server -> {{
            {ui["tick"]}
            ticks++;
            if (ticks < SYNC_INTERVAL_TICKS) return;
            ticks = 0;
            for (ServerPlayer player : server.getPlayerList().getPlayers()) {{
                {"sync(player);" if field_types else ""}
            }}
        }});
        registered = true;
    }}

    private static void sync(ServerPlayer player) {{
        JsonObject payload = new JsonObject();
{snapshot_body}
        String encoded = GSON.toJson(payload);
        if (encoded.getBytes(StandardCharsets.UTF_8).length > MAX_PAYLOAD_BYTES) {{
            throw new IllegalStateException("Typed synchronization payload exceeds configured bound");
        }}
        ServerPlayNetworking.send(player, new AuthoredStateSyncPayload(encoded));
    }}

    private static boolean accepted(String field, Object value) {{
        return switch (field) {{
{chr(10).join(guards)}
            default -> false;
        }};
    }}
}}
"""
    client = f"""package {package_name};

import com.google.gson.Gson;
import com.google.gson.GsonBuilder;
import com.google.gson.ToNumberPolicy;
import com.google.gson.JsonObject;
import com.google.gson.JsonParser;
import net.fabricmc.api.ClientModInitializer;
import net.fabricmc.fabric.api.client.networking.v1.ClientPlayNetworking;
import net.fabricmc.fabric.api.client.networking.v1.ClientPlayConnectionEvents;
import java.nio.charset.StandardCharsets;

// MMM:TYPED_NETWORK_CLIENT_OWNER
public final class AuthoredNetworkClient implements ClientModInitializer {{
    private static final Gson GSON = new GsonBuilder()
            .setObjectToNumberStrategy(ToNumberPolicy.BIG_DECIMAL).create();
    private static final int MAX_PAYLOAD_BYTES = {max_bytes};
    private static JsonObject snapshot = new JsonObject();
{ui["client_members"]}

    @Override
    public void onInitializeClient() {{
        ClientPlayNetworking.registerGlobalReceiver(
                AuthoredStateSyncPayload.TYPE, (payload, context) -> {{
                    String encoded = payload.json();
                    if (encoded.getBytes(StandardCharsets.UTF_8).length > MAX_PAYLOAD_BYTES) {{
                        return;
                    }}
                    JsonObject parsed;
                    try {{
                        parsed = JsonParser.parseString(encoded).getAsJsonObject();
                    }} catch (RuntimeException invalidPayload) {{
                        return;
                    }}
                    context.client().execute(() -> {{ {ui["receive"]} }});
                }});
        ClientPlayConnectionEvents.DISCONNECT.register(
                (listener, client) -> client.execute(() -> {{ update(new JsonObject()); {ui["disconnect"]} }}));
    }}

    private static synchronized void update(JsonObject value) {{
        snapshot = value.deepCopy();
    }}

    public static synchronized JsonObject snapshot() {{
        return snapshot.deepCopy();
    }}

    public static synchronized Object value(String key) {{
        if (!snapshot.has(key)) return null;
        return GSON.fromJson(snapshot.get(key), Object.class);
    }}
}}
"""
    return {
        f"src/main/java/{package_path}/AuthoredStateSyncPayload.java": payload,
        f"src/main/java/{package_path}/AuthoredNetworkSync.java": server,
        f"src/client/java/{package_path}/AuthoredNetworkClient.java": client,
    }


__all__ = ["render_mojang_network_policy_files"]
