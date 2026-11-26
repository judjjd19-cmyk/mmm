"""Host-rendered named UI transport on the typed-state object-payload channel."""
from __future__ import annotations

import json


def _scope_fields(fields):
    return {value["scope"] for name, field in fields.items()
            for value in field.get("dependencies", {name: field}).values()
            if value["scope"] not in {"server", "global", "system"}}


def render_ui_delivery_members(routes):
    if not routes:
        return {"server_members": "", "client_members": "", "join": "", "tick": "",
                "receive": "update(parsed);", "disconnect": ""}
    groups, accept, getters = [], [], []
    for route in routes.values():
        identity = json.dumps(route["route_id"])
        trigger = json.dumps(route["trigger_state"])
        fields = route["fields"]
        scopes = _scope_fields(fields)
        context = ['        Map<String, Object> context = new java.util.HashMap<>();']
        if "player" in scopes:
            context.append('        context.put("player", player.getUUID().toString());')
        if scopes & {"world", "dimension"}:
            context.append('        String dimension = player.level().dimension().identifier().toString();')
            for scope in sorted(scopes & {"world", "dimension"}):
                context.append(f'        context.put("{scope}", dimension);')
        if "team" in scopes:
            context.extend(['        var team = player.getTeam();',
                f'        if (team == null) {{ clearUiRoute(player, {identity}); return; }}',
                '        context.put("team", team.getName());'])
        writes, checks = [], []
        for name, field in fields.items():
            key = json.dumps(name)
            if "projection" in field:
                expression = f"AuthoredStateModel.{field['getter']}(context)"
            else:
                args = "" if field["scope"] in {"server", "global", "system"} else "context"
                expression = f"AuthoredStateModel.readState_{name}({args})"
            writes.append(f"            values.add({key}, encodeUiValue({expression}, 1, budget, new java.util.IdentityHashMap<>()));")
            checks.append(f"values.has({key}) && validUiType(values.get({key}), {json.dumps(field['type'])})")
        groups.append(f"""    private static void publish_{route["route_id"][:24]}(ServerPlayer player, boolean initial) {{
{chr(10).join(context)}
        try {{
            JsonObject values = new JsonObject();
            int[] budget = {{1}};
            synchronized (AuthoredStateModel.class) {{
{chr(10).join(writes)}
            }}
            publishUi(player, {identity}, {trigger}, context, values, initial);
        }} catch (IllegalArgumentException | ArithmeticException invalidValue) {{
            clearUiRoute(player, {identity});
        }}
    }}""")
        accept.append(f"            case {identity} -> values.size() == {len(fields)} && " + " && ".join(checks) + ";")
        for recipient in route["recipients"]:
            for name, getter in recipient["getters"].items():
                getters.append(f"""    public static synchronized Object {getter}() {{
        JsonObject values = uiSnapshots.get({identity});
        if (values == null || !values.has({json.dumps(name)})) return null;
        return freezeUiValue(GSON.fromJson(values.get({json.dumps(name)}), Object.class));
    }}""")
    known = " || ".join("route.equals(" + json.dumps(r["route_id"]) + ")" for r in routes.values())
    calls = "\n".join(f"        publish_{route['route_id'][:24]}(player, initial);" for route in routes.values())
    server = f"""    private record UiPrevious(Map<String,Object> context, JsonObject values) {{}}
    private static final java.util.Map<ServerPlayer, java.util.Map<String, UiPrevious>> uiPrevious =
            new java.util.WeakHashMap<>();

    private static void syncUi(ServerPlayer player, boolean initial) {{
{calls}
    }}

    private static void clearUiRoute(ServerPlayer player, String route) {{
        var previous = uiPrevious.get(player);
        if (previous == null || !previous.containsKey(route)) return;
        JsonObject envelope = new JsonObject();
        envelope.addProperty("__mmm_ui_route", route);
        envelope.add("__mmm_ui_values", com.google.gson.JsonNull.INSTANCE);
        // JsonElement.toString preserves an explicit JSON null. The shared
        // Gson configuration otherwise omits null members during encoding.
        ServerPlayNetworking.send(player, new AuthoredStateSyncPayload(envelope.toString()));
        previous.remove(route);
    }}

    private static void publishUi(ServerPlayer player, String route, String trigger,
                                  Map<String,Object> context, JsonObject values, boolean initial) {{
        java.util.Map<String, UiPrevious> previous = uiPrevious.computeIfAbsent(player,
                ignored -> new java.util.HashMap<>());
        UiPrevious before = previous.get(route);
        if (!initial && before != null && before.context().equals(context)
                && (trigger.isEmpty() ? sameUiValue(before.values(), values)
                    : sameUiValue(before.values().get(trigger), values.get(trigger)))) return;
        JsonObject envelope = new JsonObject();
        envelope.addProperty("__mmm_ui_route", route);
        envelope.add("__mmm_ui_values", values);
        String encoded = GSON.toJson(envelope);
        if (encoded.getBytes(StandardCharsets.UTF_8).length > MAX_PAYLOAD_BYTES) {{
            clearUiRoute(player, route);
            return;
        }}
        ServerPlayNetworking.send(player, new AuthoredStateSyncPayload(encoded));
        previous.put(route, new UiPrevious(Map.copyOf(context), values.deepCopy()));
    }}

{chr(10).join(groups)}
""" + _SERVER_CODEC
    client = f"""    private static final java.util.Map<String, JsonObject> uiSnapshots = new java.util.HashMap<>();

    private static synchronized void receiveUi(JsonObject envelope) {{
        if (envelope.size() != 2 || !envelope.has("__mmm_ui_route") || !envelope.has("__mmm_ui_values")
                || !envelope.get("__mmm_ui_route").isJsonPrimitive()
                || !envelope.getAsJsonPrimitive("__mmm_ui_route").isString()) return;
        String route = envelope.get("__mmm_ui_route").getAsString();
        if (!({known})) return;
        if (envelope.get("__mmm_ui_values").isJsonNull()) {{
            uiSnapshots.remove(route);
            return;
        }}
        if (!envelope.get("__mmm_ui_values").isJsonObject()) return;
        JsonObject values = envelope.getAsJsonObject("__mmm_ui_values");
        if (!validUiTree(values, 0, new int[]{{0}})) return;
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
""" + _CLIENT_CODEC
    return {"server_members": server, "client_members": client,
            "join": "syncUi(handler.player, true);",
            "tick": "for (ServerPlayer player : server.getPlayerList().getPlayers()) syncUi(player, false);",
            "receive": 'if (parsed.has("__mmm_ui_route") || parsed.has("__mmm_ui_values")) receiveUi(parsed); else update(parsed);',
            "disconnect": "clearUi();"}


_SERVER_CODEC = r"""
    private static boolean sameUiValue(com.google.gson.JsonElement left, com.google.gson.JsonElement right) {
        if (left == null || right == null) return left == right;
        if (left.isJsonPrimitive() && right.isJsonPrimitive()
                && left.getAsJsonPrimitive().isNumber() && right.getAsJsonPrimitive().isNumber())
            return left.getAsBigDecimal().compareTo(right.getAsBigDecimal()) == 0;
        if (left.isJsonArray() && right.isJsonArray()) {
            var a = left.getAsJsonArray(); var b = right.getAsJsonArray();
            if (a.size() != b.size()) return false;
            for (int i = 0; i < a.size(); i++) if (!sameUiValue(a.get(i), b.get(i))) return false;
            return true;
        }
        if (left.isJsonObject() && right.isJsonObject()) {
            var a = left.getAsJsonObject(); var b = right.getAsJsonObject();
            if (!a.keySet().equals(b.keySet())) return false;
            for (var item : a.entrySet()) if (!sameUiValue(item.getValue(), b.get(item.getKey()))) return false;
            return true;
        }
        return left.equals(right);
    }

    private static com.google.gson.JsonElement encodeUiValue(Object value, int depth, int[] count,
            java.util.IdentityHashMap<Object, Boolean> ancestors) {
        if (depth > 48 || ++count[0] > 8192 || value == null)
            throw new IllegalArgumentException("UI value budget or null");
        if (value instanceof String text) return new com.google.gson.JsonPrimitive(text);
        if (value instanceof Boolean flag) return new com.google.gson.JsonPrimitive(flag);
        if (value instanceof Number number) {
            if (!(number instanceof Byte || number instanceof Short || number instanceof Integer
                    || number instanceof Long || number instanceof Float || number instanceof Double
                    || number instanceof java.math.BigDecimal || number instanceof java.math.BigInteger))
                throw new IllegalArgumentException("Unsupported UI number");
            if ((number instanceof Float || number instanceof Double) && !Double.isFinite(number.doubleValue()))
                throw new IllegalArgumentException("Nonfinite UI number");
            return new com.google.gson.JsonPrimitive(number);
        }
        if (ancestors.put(value, Boolean.TRUE) != null) throw new IllegalArgumentException("UI value cycle");
        try {
            if (value instanceof java.util.List<?> list) {
                var result = new com.google.gson.JsonArray();
                for (Object item : list) result.add(encodeUiValue(item, depth + 1, count, ancestors));
                return result;
            }
            if (value instanceof java.util.Map<?, ?> map) {
                var result = new JsonObject();
                for (var entry : map.entrySet()) {
                    if (!(entry.getKey() instanceof String key)) throw new IllegalArgumentException("UI map key");
                    result.add(key, encodeUiValue(entry.getValue(), depth + 1, count, ancestors));
                }
                return result;
            }
            throw new IllegalArgumentException("Unsupported UI value");
        } finally { ancestors.remove(value); }
    }
"""

_CLIENT_CODEC = r"""
    private static boolean validUiTree(com.google.gson.JsonElement value, int depth, int[] count) {
        if (depth > 48 || ++count[0] > 8192 || value == null || value.isJsonNull()) return false;
        if (value.isJsonPrimitive()) {
            if (!value.getAsJsonPrimitive().isNumber()) return true;
            try { value.getAsBigDecimal(); return true; }
            catch (NumberFormatException invalid) { return false; }
        }
        if (value.isJsonArray()) {
            for (var item : value.getAsJsonArray()) if (!validUiTree(item, depth + 1, count)) return false;
            return true;
        }
        if (value.isJsonObject()) {
            for (var item : value.getAsJsonObject().entrySet())
                if (!validUiTree(item.getValue(), depth + 1, count)) return false;
            return true;
        }
        return false;
    }

    private static boolean validUiType(com.google.gson.JsonElement value, String type) {
        if (type.equals("list")) return value.isJsonArray();
        if (type.equals("map")) return value.isJsonObject();
        if (!value.isJsonPrimitive()) return false;
        var primitive = value.getAsJsonPrimitive();
        if (type.equals("boolean")) return primitive.isBoolean();
        if (type.equals("string")) return primitive.isString();
        if (!primitive.isNumber()) return false;
        try {
            var number = primitive.getAsBigDecimal();
            return switch (type) {
                case "int" -> { number.intValueExact(); yield true; }
                case "long" -> { number.longValueExact(); yield true; }
                case "double" -> Double.isFinite(number.doubleValue());
                case "number" -> true;
                default -> false;
            };
        } catch (ArithmeticException | NumberFormatException invalid) { return false; }
    }

    private static Object freezeUiValue(Object value) {
        if (value instanceof java.util.List<?> list) {
            var copy = new java.util.ArrayList<Object>();
            for (Object item : list) copy.add(freezeUiValue(item));
            return java.util.Collections.unmodifiableList(copy);
        }
        if (value instanceof java.util.Map<?, ?> map) {
            var copy = new java.util.LinkedHashMap<String,Object>();
            for (var item : map.entrySet()) copy.put((String)item.getKey(), freezeUiValue(item.getValue()));
            return java.util.Collections.unmodifiableMap(copy);
        }
        return value;
    }
"""
