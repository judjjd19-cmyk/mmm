"""Host-rendered named UI transport on the typed-state object-payload channel."""
from __future__ import annotations

import json


def _scope_fields(fields):
    return {value["scope"] for name, field in fields.items()
            for value in field.get("dependencies", {name: field}).values()
            if value["scope"] not in {"server", "global", "system"}}


def ui_provider_abi(route, *, network_owner):
    method = "registerUiProvider_" + route["route_id"][:24]
    return {"event_id": network_owner + "#" + method,
            "event_owner": network_owner, "event_field": method,
            "event_interface": "java.util.function.Function",
            "method": "apply", "parameters": ["net.minecraft.server.level.ServerPlayer"],
            "return_type": "java.util.Map<String,Object>",
            "type_parameters": [], "throws": [], "provenance": "host_ui_snapshot_provider"}


def render_ui_delivery_members(routes, *, minecraft_objects=False):
    if not routes:
        return {"server_members": "", "client_members": "", "join": "", "tick": "",
                "receive": "update(parsed);", "disconnect": ""}
    groups, accept, getters, providers = [], [], [], []
    for route in routes.values():
        identity = json.dumps(route["route_id"])
        trigger = json.dumps(route["trigger_state"])
        fields = route["fields"]
        scopes = _scope_fields(fields)
        context = ['        Map<String, Object> context = new java.util.HashMap<>();']
        if "player" in scopes or "custom_team" in scopes:
            context.append('        context.put("player", player.getUUID().toString());')
        if scopes & {"world", "dimension"}:
            context.append('        String dimension = player.level().dimension().identifier().toString();')
            for scope in sorted(scopes & {"world", "dimension"}):
                context.append(f'        context.put("{scope}", dimension);')
        if "team" in scopes:
            context.extend(['        var team = player.getTeam();',
                f'        if (team == null) {{ clearUiRoute(player, {identity}); return; }}',
                '        context.put("team", team.getName());'])
        dynamic = [name for name, field in fields.items() if field.get("runtime_provider")]
        if dynamic:
            method = ui_provider_abi(route, network_owner="AuthoredNetworkSync")["event_field"]
            variable = "uiProvider_" + route["route_id"][:24]
            providers.append(f"""    private static java.util.function.Function<ServerPlayer, Map<String,Object>> {variable};
    public static synchronized void {method}(java.util.function.Function<ServerPlayer, Map<String,Object>> provider) {{
        if ({variable} != null) throw new IllegalStateException("UI producer already registered");
        {variable} = java.util.Objects.requireNonNull(provider);
    }}""")
            context.extend([f'        if ({variable} == null) {{ clearUiRoute(player, {identity}); return; }}'])
        writes, checks = [], []
        if "custom_team" in scopes:
            writes.extend(['            String customTeam = AuthoredStateModel.readState_custom_team_id(context);',
                f'            if (customTeam == null || customTeam.isBlank()) {{ clearUiRoute(player, {identity}); return; }}',
                '            context.put("custom_team", customTeam);'])
        if dynamic:
            keys = ", ".join(json.dumps(name) for name in dynamic)
            writes.extend([f"            var liveValues = {variable}.apply(player);",
                f"            if (liveValues == null || !liveValues.keySet().equals(java.util.Set.of({keys}))) {{ clearUiRoute(player, {identity}); return; }}"])
        for name, field in fields.items():
            key = json.dumps(name)
            if field.get("runtime_provider"):
                expression = f"liveValues.get({key})"
            elif "projection" in field:
                expression = f"AuthoredStateModel.{field['getter']}(context)"
            else:
                args = "" if field["scope"] in {"server", "global", "system"} else "context"
                expression = f"AuthoredStateModel.readState_{name}({args})"
            writes.append(f"            values.add({key}, encodeUiValue({expression}, 1, budget, new java.util.IdentityHashMap<>()));")
            checks.append(f"values.has({key}) && validUiType(values.get({key}), {json.dumps(field['type'])})")
        lock = "AuthoredStateModel.class" if any(not field.get("runtime_provider") for field in fields.values()) else "uiPrevious"
        groups.append(f"""    private static void publish_{route["route_id"][:24]}(ServerPlayer player, boolean initial) {{
{chr(10).join(context)}
        try {{
            JsonObject values = new JsonObject();
            int[] budget = {{1}};
            synchronized ({lock}) {{
{chr(10).join(writes)}
            }}
            publishUi(player, {identity}, {trigger}, context, values, initial);
            var failures = uiReadFailures.get(player);
            if (failures != null) failures.remove({identity});
        }} catch (IllegalArgumentException | ArithmeticException | NullPointerException invalidValue) {{
            if (uiReadFailures.computeIfAbsent(player, ignored -> new java.util.HashSet<>()).add({identity}))
                java.util.logging.Logger.getLogger("MMM.UI").warning(
                    "UI source failed for route " + {identity} + ": " + invalidValue.getClass().getSimpleName());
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
    private static final java.util.Map<ServerPlayer, java.util.Set<String>> uiReadFailures =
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

{chr(10).join(providers)}
{chr(10).join(groups)}
""" + _SERVER_CODEC
    if minecraft_objects:
        server = server.replace("/* MMM_UI_NATIVE_VALUE */", _NATIVE_VALUE_CODEC)
        server = server.replace("/* MMM_UI_NATIVE_KEY */", _NATIVE_KEY_CODEC)
    else:
        server = server.replace("/* MMM_UI_NATIVE_VALUE */", "")
        server = server.replace("/* MMM_UI_NATIVE_KEY */", "")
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
        /* MMM_UI_NATIVE_VALUE */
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
            if (value instanceof java.util.Set<?> set) {
                var result = new com.google.gson.JsonArray();
                var sorted = new java.util.ArrayList<com.google.gson.JsonElement>();
                for (Object item : set) sorted.add(encodeUiValue(item, depth + 1, count, ancestors));
                sorted.sort(java.util.Comparator.comparing(com.google.gson.JsonElement::toString));
                for (var item : sorted) result.add(item);
                return result;
            }
            if (value instanceof java.util.Map<?, ?> map) {
                var result = new JsonObject();
                for (var entry : map.entrySet()) {
                    Object rawKey = entry.getKey();
                    /* MMM_UI_NATIVE_KEY */
                    if (!(rawKey instanceof String key)) throw new IllegalArgumentException("UI map key");
                    if (result.has(key)) throw new IllegalArgumentException("Duplicate UI map key");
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
        if (type.equals("dynamic")) return !value.isJsonNull();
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


# Native registered objects are represented by stable registry identities,
# not Java object strings, reflection or unrestricted game/NBT serialization.
_NATIVE_VALUE_CODEC = r"""
        if (value instanceof net.minecraft.resources.Identifier id)
            return new com.google.gson.JsonPrimitive(id.toString());
        if (value instanceof net.minecraft.world.item.Item item) {
            var id = net.minecraft.core.registries.BuiltInRegistries.ITEM.getKey(item);
            if (id == null) throw new IllegalArgumentException("Unregistered UI item");
            return new com.google.gson.JsonPrimitive(id.toString());
        }
        if (value instanceof net.minecraft.world.level.block.Block block) {
            var id = net.minecraft.core.registries.BuiltInRegistries.BLOCK.getKey(block);
            if (id == null) throw new IllegalArgumentException("Unregistered UI block");
            return new com.google.gson.JsonPrimitive(id.toString());
        }
        if (value instanceof net.minecraft.world.item.ItemStack stack) {
            var result = new JsonObject();
            result.add("id", encodeUiValue(stack.getItem(), depth + 1, count, ancestors));
            result.add("count", encodeUiValue(stack.getCount(), depth + 1, count, ancestors));
            return result;
        }
"""
_NATIVE_KEY_CODEC = r"""
                    if (rawKey instanceof net.minecraft.resources.Identifier id) rawKey = id.toString();
                    else if (rawKey instanceof net.minecraft.world.item.Item || rawKey instanceof net.minecraft.world.level.block.Block)
                        rawKey = encodeUiValue(rawKey, depth + 1, count, ancestors).getAsString();
"""
