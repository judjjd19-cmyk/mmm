"""Server-owned projections of a conversion table into typed action inputs.

The query binds only an actual source action, an exact resource read and its
typed row-key/slot operands. It uses the same compiled condition as submit,
not a new model-authored condition or a client-side gameplay implementation.
"""
from __future__ import annotations

import json
from collections.abc import Mapping
from copy import deepcopy
from .action_view_subscription import server_members as subscription_members


def conversion_action_views(typed_plan, sections, design, scope, *, include_player_effects=True):
    from .source_ui_actions_java import _source_actions
    from .source_recipe_collection import runtime_conversion_record
    from .runtime_data_record_views import direct_record_view, conversion_table_from_record

    actions = {r["id"]: r for r in _source_actions(typed_plan)}
    behaviors = {r["behavior_id"]: r for r in scope.get("behavior_requirements", ())}
    resources = sections.get("resources_and_ui", {}).get("specification", {}).get("data_resources", ())
    tables = design.get("_runtime_item_conversions", {})
    records = {}
    for key in tables:
        index = int(key)
        if not 0 <= index < len(resources):
            raise ValueError("ACTION_VIEW_SOURCE_RECORD_DRIFT")
        record = runtime_conversion_record(resources[index], index, design)
        if record.get("runtime_conversion_table_complete", True):
            records[f"resources_and_ui.data_resources[{index}]"] = record
    result = {}
    for aid, receipt in scope.get("source_ui_behavior_plan", {}).items():
        action, event = actions.get(aid), receipt.get("event")
        if action is None or not isinstance(event, Mapping) or event.get("action_id") != aid:
            continue
        behavior = behaviors.get(receipt["behavior_id"])
        if (behavior is None or "resolved" not in receipt
                or not set(behavior.get("runtime_state_writes", ())) &
                    {"player.inventory", "player_inventory"}):
            continue
        # Only the complete, unambiguous row-key + native slot ABI. Other
        # action input shapes need their own real projection, not guessing.
        inputs = action["inputs"]
        if len(inputs) != 2:
            continue
        slots = [r for r in inputs if r.get("encoding") == "inventory_slots"]
        keys = [r for r in inputs if r["type"] == "string" and not r.get("encoding")]
        if len(keys) != 1 or len(slots) != 1:
            continue
        candidates = [
            (ref, record, name) for ref, record in records.items()
            if record.get("source_requirement_id") == behavior["requirement_id"]
            for name in dict.fromkeys(behavior.get("runtime_state_reads", ()))
            if direct_record_view(name, record, ref) is not None
        ]
        if len(candidates) != 1:
            continue
        ref, record, source_name = candidates[0]
        table = conversion_table_from_record(record)
        key, slot = keys[0], slots[0]
        if (not table or any(len(row_id) > key["max_length"] or
                             len(row_id) > 256 or
                             (key["choices"] and row_id not in key["choices"])
                             for row_id in table)):
            continue
        event_inputs = event.get("inputs", ())
        if list(event_inputs) != list(inputs):
            continue
        result[aid] = {"behavior_id": behavior["behavior_id"],
                       "requirement_id": behavior["requirement_id"],
                       "record_ref": ref, "source_name": source_name,
                       "key_field": key["name"],
                       "slot_field": slot["name"], "slot_limit": slot["max_length"],
                       "key_parameter": list(inputs).index(key) + 1,
                       "slot_parameter": list(inputs).index(slot) + 1,
                       "rows": deepcopy(table)}
        if include_player_effects:
            from .conversion_player_effects import attach_player_effects
            result[aid] = attach_player_effects(aid, result[aid], scope, behavior)
    return result


def conversion_port_receipt(action, view):
    """The source data and callback ports are host identities, not model output."""
    from .runtime_conversion_authority import digest
    return {"action_id": action, **{key: view[key] for key in (
        "record_ref", "source_name", "key_parameter", "slot_parameter",
        "key_field", "slot_field")}, "rows_sha256": digest(view["rows"])}


def preview_registration(event, behavior_id, condition, compiled, produced):
    """Render the same read-only input producers and predicate as dispatch."""
    from .first_pass_java_declarations import callback_parameter_metadata
    from .host_source_callback_values import render_callback_values
    from .source_runtime_values import render_runtime_value_dispatch

    action = event["action_id"]
    ports = callback_parameter_metadata(event)
    if (len(ports) != len(event["inputs"]) + 1 or
            ports[0]["type"] != "net.minecraft.commands.CommandSourceStack"):
        raise ValueError("ACTION_VIEW_CALLBACK_ABI_DRIFT")
    suffix = event["event_field"].removeprefix("EVENT_")
    if event["event_field"] != "EVENT_" + suffix:
        raise ValueError("ACTION_VIEW_CALLBACK_ABI_DRIFT")
    boxed = {"boolean": "Boolean", "int": "Integer", "long": "Long",
             "double": "Double", "string": "String"}
    lines = [f"{event['event_owner']}.registerPreview({json.dumps(action)}, "
             f"({ports[0]['name']}, __mmmViewInputs) -> {{"]
    args = [row["name"] for row in ports]
    for port, field in zip(ports[1:], event["inputs"], strict=True):
        lines.append(f"    final {port['type']} {port['name']} = "
                     f"({boxed[field['type']]}) __mmmViewInputs.get({json.dumps(field['name'])});")
    callback_args = ", ".join(args)
    if compiled:
        lines.append(render_callback_values(compiled, unhandled=" false"))
        args.extend(row["name"] for row in compiled[2])
    statements, names = render_runtime_value_dispatch(produced, callback_args, unhandled="false")
    lines.extend(statements)
    args.extend(names)
    lines.append("return this." + condition + "(" + ", ".join(args) + ");")
    lines.append("});")
    return "\n".join(lines)


def _player_effect_members(views):
    cases = []
    for action, view in sorted(views.items()):
        policy = view.get("player_effects")
        if not policy:
            continue
        rows = []
        for key, row in sorted(policy["rows"].items()):
            values = (str(row["food"]), json.dumps(row["status"]), str(row["duration"]),
                      str(row["amplifier"]), str(row["cooldown"]))
            rows.append("                case " + json.dumps(key) + " -> new PlayerEffectPlan("
                        + ", ".join(values) + ");")
        cases.append("            case " + json.dumps(action) + " -> switch (key) {\n"
                     + "\n".join(rows) + "\n                default -> null;\n            };")
    if not cases:
        return "", ""
    from .player_effect_runtime import player_effect_members
    return (player_effect_members() + r'''
    private static PlayerEffectPlan playerEffectPlan(String action, String key) {
        return switch (action) {
@EFFECT_CASES@
            default -> null;
        };
    }

    public static AuthoredStateModel.InventoryParticipant conversionEffects(String action, CommandSourceStack source,
            String key, java.util.Map<?,?> data) {
        if (source == null || exactConversion(action, key, data) == null) return null;
        var plan = playerEffectPlan(action, key);
        var player = source.getPlayer();
        if (!playerEffectsReady(player, action, plan)) return null;
        return new $mmmPlayerEffectStage(player, action, plan);
    }
'''.replace("@EFFECT_CASES@", "\n".join(cases)),
        "var effects = playerEffectPlan(action, key);\n"
        "        if (effects != null && !playerEffectsReady(player, action, effects)) return false;")


def render_view_members(views, *, mod_id, physical_actions=()):
    """Compile immutable row ports and paged, live server queries."""
    if not views:
        return ""
    effect_members, effect_ready = _player_effect_members(views)
    cases = []
    for aid, view in sorted(views.items()):
        rows = []
        for identity, row in view["rows"].items():
            if (len(row["ingredients"]) > 256 or not row["ingredients"]):
                # Existing selected-slot wire ABI cannot carry this row.
                # Keep the conversion intact; do not advertise a false option.
                continue
            ingredients = ", ".join(json.dumps(v, ensure_ascii=True) for v in row["ingredients"])
            rows.append("new Candidate(" + json.dumps(identity, ensure_ascii=True)
                        + ", " + json.dumps(row["result"], ensure_ascii=True)
                        + ", java.util.List.of(" + ingredients + "))")
        cases.append("            case " + json.dumps(aid) + " -> new Table("
                     + json.dumps(view["key_field"]) + ", " + json.dumps(view["slot_field"])
                     + ", " + str(view["slot_limit"]) + ", java.util.List.of("
                     + ",\n                ".join(rows) + "));")
    check = ("if (java.util.Set.of(" + ", ".join(json.dumps(x) for x in sorted(set(physical_actions)))
             + ").contains(query.action()) && !AuthoredActionOpen.authorized(query.action(), source)) "
               "return new View(query.action(), query.requestId(), 0, java.util.List.of());"
             if physical_actions else "")
    return r'''
    private record Candidate(String id, String result, java.util.List<String> ingredients) {}
    private record Table(String keyField, String slotField, int slotLimit, java.util.List<Candidate> rows) {}
    public record Option(String id, String result, String slots) {}
    private static final int VIEW_PAGE = 8;

    private static Table table(String action) {
        return switch (action) {
@CASES@
            default -> null;
        };
    }

    public record Query(String action, String requestId, int offset) implements CustomPacketPayload {
        public static final Type<Query> TYPE = new Type<>(Identifier.parse(@QUERY@));
        public static final StreamCodec<RegistryFriendlyByteBuf, Query> CODEC = StreamCodec.of(
            (buffer, value) -> {
                buffer.writeUtf(value.action(), 64);
                buffer.writeUtf(value.requestId(), 36);
                buffer.writeInt(value.offset());
            },
            buffer -> new Query(buffer.readUtf(64), buffer.readUtf(36), buffer.readInt()));
        @Override public Type<Query> type() { return TYPE; }
    }

    public record View(String action, String requestId, int next, java.util.List<Option> options) implements CustomPacketPayload {
        public static final Type<View> TYPE = new Type<>(Identifier.parse(@VIEW@));
        public static final StreamCodec<RegistryFriendlyByteBuf, View> CODEC = StreamCodec.of(
            (buffer, value) -> {
                buffer.writeUtf(value.action(), 64);
                buffer.writeUtf(value.requestId(), 36);
                buffer.writeInt(value.next());
                buffer.writeVarInt(value.options().size());
                for (Option row : value.options()) {
                    buffer.writeUtf(row.id(), 256);
                    buffer.writeUtf(row.result(), 512);
                    buffer.writeUtf(row.slots(), 4096);
                }
            },
            buffer -> {
                String action = buffer.readUtf(64), id = buffer.readUtf(36);
                int next = buffer.readInt(), count = buffer.readVarInt();
                if (count < 0 || count > VIEW_PAGE) throw new IllegalArgumentException("invalid action view count");
                var rows = new java.util.ArrayList<Option>();
                for (int i = 0; i < count; i++)
                    rows.add(new Option(buffer.readUtf(256), buffer.readUtf(512), buffer.readUtf(4096)));
                return new View(action, id, next, java.util.List.copyOf(rows));
            });
        @Override public Type<View> type() { return TYPE; }
    }

    // Consume no inventory. Resolve multiplicities against actual main
    // slot addresses. The transaction still checks exact ItemStack data
    // and all current server conditions at submission.
    private static String slots(net.minecraft.server.level.ServerPlayer player, Candidate row, int limit) {
        var inv = player.getInventory();
        int size = net.minecraft.world.entity.player.Inventory.INVENTORY_SIZE;
        int[] used = new int[size];
        var result = new java.util.ArrayList<String>();
        for (String wanted : row.ingredients()) {
            boolean found = false;
            for (int i = 0; i < size; i++) {
                var stack = inv.getItem(i);
                if (stack.isEmpty() || used[i] >= stack.getCount()) continue;
                if (!wanted.equals(net.minecraft.core.registries.BuiltInRegistries.ITEM.getKey(stack.getItem()).toString())) continue;
                used[i]++;
                result.add(Integer.toString(i));
                found = true;
                break;
            }
            if (!found) return null;
        }
        String value = String.join(",", result);
        return value.length() <= limit ? value : null;
    }

    // The write path must consume the exact selected native ports of the
    // current canonical row. The display is not proof of authorization.
    private static boolean validateViewInputs(String action, net.minecraft.server.level.ServerPlayer player,
            java.util.Map<String,Object> inputs) {
        Table owner = table(action);
        if (owner == null) return true;
        if (!(inputs.get(owner.keyField()) instanceof String key)
                || !(inputs.get(owner.slotField()) instanceof String encoded)) return false;
        Candidate candidate = null;
        for (Candidate row : owner.rows()) if (row.id().equals(key)) {
            candidate = row; break;
        }
        if (candidate == null || encoded.length() > owner.slotLimit()) return false;
        var selected = AuthoredActions.selectionSlots(encoded);
        if (selected.size() != candidate.ingredients().size()) return false;
        var remaining = new java.util.HashMap<String,Integer>();
        for (String ingredient : candidate.ingredients()) remaining.merge(ingredient, 1, Integer::sum);
        var inv = player.getInventory();
        int size = net.minecraft.world.entity.player.Inventory.INVENTORY_SIZE;
        int[] used = new int[size];
        for (int slot : selected) {
            if (slot < 0 || slot >= size) return false;
            var stack = inv.getItem(slot);
            if (stack.isEmpty() || ++used[slot] > stack.getCount()) return false;
            String item = net.minecraft.core.registries.BuiltInRegistries.ITEM.getKey(stack.getItem()).toString();
            int quantity = remaining.getOrDefault(item, 0);
            if (quantity <= 0) return false;
            if (quantity == 1) remaining.remove(item);
            else remaining.put(item, quantity - 1);
        }
        @EFFECT_READY@
        return remaining.isEmpty();
    }

    // The concrete transfer uses the same row as the preview and the live
    // callback's exact materialized source value. The model cannot select
    // another ingredient/output, change quantities, or recreate components.
    private static Candidate exactConversion(String action, String key, java.util.Map<?,?> data) {
        Table owner = table(action);
        if (owner == null || data == null) return null;
        for (Candidate row : owner.rows()) {
            if (!row.id().equals(key)) continue;
            if (!(data.get(key) instanceof java.util.Map<?,?> actual)
                    || !row.ingredients().equals(actual.get("ingredients"))
                    || !row.result().equals(actual.get("result"))) return null;
            return row;
        }
        return null;
    }

    public static java.util.List<net.minecraft.world.item.ItemStack> conversionInputs(
            String action, CommandSourceStack source, String key, String selected,
            java.util.Map<?,?> data) {
        Table owner = table(action);
        Candidate row = exactConversion(action, key, data);
        if (row == null || source == null || selected == null
                || !authorizedInputs(action, source, java.util.Map.of(
                    owner.keyField(), key, owner.slotField(), selected))) return java.util.List.of();
        var inv = source.getPlayer().getInventory();
        var result = new java.util.ArrayList<net.minecraft.world.item.ItemStack>();
        for (int slot : AuthoredActions.selectionSlots(selected))
            result.add(inv.getItem(slot).copyWithCount(1));
        return java.util.List.copyOf(result);
    }

    public static java.util.List<net.minecraft.world.item.ItemStack> conversionOutput(
            String action, String key, java.util.Map<?,?> data) {
        Candidate row = exactConversion(action, key, data);
        if (row == null) return java.util.List.of();
        var id = Identifier.parse(row.result());
        var registry = net.minecraft.core.registries.BuiltInRegistries.ITEM;
        if (!registry.containsKey(id)) return java.util.List.of();
        var stack = new net.minecraft.world.item.ItemStack(registry.getValue(id), 1);
        return stack.isEmpty() ? java.util.List.of() : java.util.List.of(stack);
    }

    private static View readView(Query query, net.minecraft.server.level.ServerPlayer player) {
        var source = player.createCommandSourceStack();
        if (!permitted(query.action(), source))
            return new View(query.action(), query.requestId(), 0, java.util.List.of());
        @PHYSICAL@
        Table table = table(query.action());
        int start = query.offset();
        if (table == null || start < 0 || start >= table.rows().size())
            return new View(query.action(), query.requestId(), 0, java.util.List.of());
        int end = Math.min(table.rows().size(), start + VIEW_PAGE);
        var result = new java.util.ArrayList<Option>();
        for (int i = start; i < end; i++) {
            Candidate row = table.rows().get(i);
            String selected = slots(player, row, table.slotLimit());
            if (selected == null) continue;
            var input = java.util.Map.<String,Object>of(table.keyField(), row.id(), table.slotField(), selected);
            if (authorizedInputs(query.action(), source, input)
                    && AuthoredSourceActions.previewSourceAction(query.action(), source, input))
                result.add(new Option(row.id(), row.result(), selected));
        }
        return new View(query.action(), query.requestId(), end < table.rows().size() ? end : 0,
            java.util.List.copyOf(result));
    }

    private static void registerViews() {
        PayloadTypeRegistry.serverboundPlay().register(Query.TYPE, Query.CODEC);
        PayloadTypeRegistry.clientboundPlay().register(View.TYPE, View.CODEC);
        registerSubscriptionLifecycle();
        ServerPlayNetworking.registerGlobalReceiver(Query.TYPE, (query, context) -> {
            var player = context.player();
            if (!ServerPlayNetworking.canSend(player, View.TYPE)) return;
            if (!query.requestId().matches("[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")) return;
            subscribe(query, player);
        });
    }
'''.replace("@CASES@", "\n".join(cases)).replace("@QUERY@", json.dumps(mod_id + ":action_view_query")).replace("@VIEW@", json.dumps(mod_id + ":action_view")).replace("@PHYSICAL@", check) .replace("@EFFECT_READY@", effect_ready) + effect_members + subscription_members(views, mod_id)


def augment_transport(source, views, *, mod_id, physical_actions=()):
    if not views:
        return source
    anchor = "        registered = true;"
    if source.count(anchor) != 1 or not source.rstrip().endswith("}"):
        raise ValueError("ACTION_VIEW_TRANSPORT_MOLD_DRIFT")
    source = source.replace(anchor, "        registerViews();\n" + anchor)
    at = source.rfind("}")
    return source[:at] + render_view_members(views, mod_id=mod_id,
                                             physical_actions=physical_actions) + source[at:]
