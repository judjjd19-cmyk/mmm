"""Host-rendered named UI transport on the typed-state object-payload channel."""
from __future__ import annotations

import json


def render_ui_delivery_members(routes):
    if not routes:
        return {"server_members": "", "client_members": "", "join": "", "tick": "",
                "receive": "update(parsed);", "disconnect": ""}
    groups, accept, getters = [], [], []
    for route in routes.values():
        identity = json.dumps(route["route_id"])
        trigger = json.dumps(route["trigger_state"])
        fields = route["fields"]
        writes = []
        checks = []
        for name, field in fields.items():
            key = json.dumps(name)
            args = "context" if field["scope"] == "player" else ""
            writes.append(f"        values.add({key}, GSON.toJsonTree(AuthoredStateModel.readState_{name}({args})));")
            type_check = {"boolean": "isBoolean()", "string": "isString()",
                          "int": "isNumber()", "long": "isNumber()", "double": "isNumber()"}[field["type"]]
            checks.append(f"values.has({key}) && values.get({key}).isJsonPrimitive() && values.getAsJsonPrimitive({key}).{type_check}")
        groups.append(f"""    private static void publish_{route["route_id"][:24]}(ServerPlayer player, boolean initial) {{
        Map<String, Object> context = Map.of("player", player.getUUID().toString());
        JsonObject values = new JsonObject();
{chr(10).join(writes)}
        publishUi(player, {identity}, {trigger}, values, initial);
    }}""")
        accept.append(f"            case {identity} -> values.size() == {len(fields)} && " + " && ".join(checks) + ";")
        for recipient in route["recipients"]:
            for name, getter in recipient["getters"].items():
                getters.append(f"""    public static synchronized Object {getter}() {{
        JsonObject values = uiSnapshots.get({identity});
        if (values == null || !values.has({json.dumps(name)})) return null;
        return GSON.fromJson(values.get({json.dumps(name)}), Object.class);
    }}""")
    calls = "\n".join(f"        publish_{route['route_id'][:24]}(player, initial);" for route in routes.values())
    server = f"""    private static final java.util.Map<ServerPlayer, java.util.Map<String, JsonObject>> uiPrevious =
            new java.util.WeakHashMap<>();

    private static void syncUi(ServerPlayer player, boolean initial) {{
{calls}
    }}

    private static void publishUi(ServerPlayer player, String route, String trigger,
                                  JsonObject values, boolean initial) {{
        java.util.Map<String, JsonObject> previous = uiPrevious.computeIfAbsent(player,
                ignored -> new java.util.HashMap<>());
        JsonObject before = previous.get(route);
        if (!initial && before != null && java.util.Objects.equals(before.get(trigger), values.get(trigger))) return;
        JsonObject envelope = new JsonObject();
        envelope.addProperty("__mmm_ui_route", route);
        envelope.add("__mmm_ui_values", values);
        String encoded = GSON.toJson(envelope);
        if (encoded.getBytes(StandardCharsets.UTF_8).length > MAX_PAYLOAD_BYTES) {{
            throw new IllegalStateException("Named UI synchronization payload exceeds configured bound");
        }}
        ServerPlayNetworking.send(player, new AuthoredStateSyncPayload(encoded));
        previous.put(route, values.deepCopy());
    }}

{chr(10).join(groups)}
"""
    client = f"""    private static final java.util.Map<String, JsonObject> uiSnapshots = new java.util.HashMap<>();

    private static synchronized void receiveUi(JsonObject envelope) {{
        if (envelope.size() != 2 || !envelope.has("__mmm_ui_route") || !envelope.has("__mmm_ui_values")
                || !envelope.get("__mmm_ui_route").isJsonPrimitive()
                || !envelope.getAsJsonPrimitive("__mmm_ui_route").isString()
                || !envelope.get("__mmm_ui_values").isJsonObject()) return;
        String route = envelope.get("__mmm_ui_route").getAsString();
        JsonObject values = envelope.getAsJsonObject("__mmm_ui_values");
        boolean accepted = switch (route) {{
{chr(10).join(accept)}
            default -> false;
        }};
        if (accepted) uiSnapshots.put(route, values.deepCopy());
    }}

    private static synchronized void clearUi() {{
        uiSnapshots.clear();
    }}

{chr(10).join(getters)}
"""
    return {"server_members": server, "client_members": client,
            "join": "syncUi(handler.player, true);",
            "tick": "for (ServerPlayer player : server.getPlayerList().getPlayers()) syncUi(player, false);",
            "receive": 'if (parsed.has("__mmm_ui_route") || parsed.has("__mmm_ui_values")) receiveUi(parsed); else update(parsed);',
            "disconnect": "clearUi();"}
