"""Render a client form from the exact server action ABI, without model Java."""

from __future__ import annotations

from .typed_action_contract import action_bindings
from .typed_action_java import _lit


def render_action_client_java(plan, *, package, mod_id, minecraft_version, packet_transport=False, views=None):
    if str(minecraft_version) != "26.2":
        raise ValueError(
            "ACTION_CLIENT_TARGET_UNSUPPORTED: requires checked Minecraft 26.2 GUI ABI"
        )
    actions = action_bindings(plan)
    definitions, names, labels = [], [], []
    for action in actions:
        names.append(_lit(action["id"]))
        labels.append(_lit(action["label"]))
        inputs = []
        for row in action["inputs"]:
            kind = row["type"]
            label = row["label"]
            if row.get("encoding") == "selection_tokens":
                label += " (comma-separated selections)"
            if kind in {"int", "long", "double"}:
                label += f" ({row['minimum']} .. {row['maximum']})"
                initial = str(row["minimum"])
            elif kind == "boolean":
                initial = "false"
            else:
                initial = row["choices"][0] if row["choices"] else ""
            choices = row.get("choices") or (
                ["false", "true"] if kind == "boolean" else []
            )
            encoded_choices = ", ".join(_lit(c) for c in choices)
            inputs.append(
                f"new Input({_lit(row['name'])}, {_lit(label)}, {_lit(initial)}, "
                f"{row.get('max_length', 64)}, new String[]{{{encoded_choices}}}, {_lit(row.get('encoding', ''))})"
            )
        definitions.append(
            f"            case {_lit(action['id'])} -> new Input[]{{{', '.join(inputs)}}};"
        )
    source = f"""package {package};

import net.fabricmc.api.ClientModInitializer;
import net.fabricmc.fabric.api.client.command.v2.ClientCommands;
import net.fabricmc.fabric.api.client.command.v2.ClientCommandRegistrationCallback;
import net.minecraft.client.Minecraft;
import net.minecraft.client.gui.GuiGraphicsExtractor;
import net.minecraft.client.gui.components.Button;
import net.minecraft.client.gui.components.EditBox;
import net.minecraft.client.gui.screens.Screen;
import net.minecraft.network.chat.Component;

// MMM:TYPED_ACTION_CLIENT_OWNER
public final class AuthoredActionsClient implements ClientModInitializer {{
    private static final String[] ACTIONS = {{{", ".join(names)}}};
    private static final String[] LABELS = {{{", ".join(labels)}}};
    private record Input(String name, String label, String initial, int limit, String[] choices, String encoding) {{}}

    @Override
    public void onInitializeClient() {{
        ClientCommandRegistrationCallback.EVENT.register((dispatcher, registryAccess) ->
            dispatcher.register(ClientCommands.literal({_lit(mod_id + "_actions")}).executes(context -> {{
                Minecraft.getInstance().execute(AuthoredActionsClient::openMenu);
                return 1;
            }})));
    }}

    public static void openMenu() {{
        var client = Minecraft.getInstance();
        client.gui.setScreen(new Menu(client.gui.screen()));
    }}

    public static void open(String action) {{
        int index = java.util.Arrays.asList(ACTIONS).indexOf(action);
        if (index < 0) throw new IllegalArgumentException("unknown action");
        var client = Minecraft.getInstance();
        client.gui.setScreen(new Form(action, LABELS[index], client.gui.screen()));
    }}

    private static Input[] inputs(String action) {{
        return switch (action) {{
{chr(10).join(definitions)}
            default -> throw new IllegalArgumentException("unknown action");
        }};
    }}

    private static final class Menu extends Screen {{
        private final Screen parent;
        private int page;
        private Menu(Screen parent) {{ super(Component.literal("Actions")); this.parent = parent; }}
        @Override protected void init() {{
            int count = Math.max(1, (height - 90) / 24);
            int start = page * count;
            for (int i = start; i < Math.min(ACTIONS.length, start + count); i++) {{
                final int index = i;
                addRenderableWidget(Button.builder(Component.literal(LABELS[i]), button ->
                    minecraft.gui.setScreen(new Form(ACTIONS[index], LABELS[index], this)))
                    .bounds(width / 2 - 120, 30 + (i - start) * 24, 240, 20).build());
            }}
            if (page > 0) addRenderableWidget(Button.builder(Component.literal("Previous"), b -> {{ page--; rebuildWidgets(); }})
                .bounds(width / 2 - 120, height - 48, 100, 20).build());
            if (start + count < ACTIONS.length) addRenderableWidget(Button.builder(Component.literal("Next"), b -> {{ page++; rebuildWidgets(); }})
                .bounds(width / 2 + 20, height - 48, 100, 20).build());
            addRenderableWidget(Button.builder(Component.literal("Close"), b -> onClose())
                .bounds(width / 2 - 50, height - 24, 100, 20).build());
        }}
        @Override public void extractRenderState(GuiGraphicsExtractor graphics, int mouseX, int mouseY, float delta) {{
            super.extractRenderState(graphics, mouseX, mouseY, delta);
            graphics.text(font, title, width / 2 - 120, 12, 0xFFFFFFFF, true);
        }}
        @Override public void onClose() {{ minecraft.gui.setScreen(parent); }}
        @Override public boolean isPauseScreen() {{ return false; }}
    }}

    private static final class SlotPicker extends Screen {{
        private final Form parent;
        private final Input field;
        private final java.util.Map<Integer, Integer> selected = new java.util.LinkedHashMap<>();
        private int page;
        private SlotPicker(Form parent, Input field) {{
            super(Component.literal(field.label()));
            this.parent = parent; this.field = field;
            String old = parent.raw.get(field.name());
            if (!old.isEmpty()) {{
                try {{
                    for (int slot : AuthoredActions.selectionSlots(old)) selected.merge(slot, 1, Integer::sum);
                }} catch (IllegalArgumentException invalid) {{ selected.clear(); }}
            }}
        }}
        private int pageSize() {{ return Math.max(1, (height - 100) / 24); }}
        private int total() {{ return selected.values().stream().mapToInt(Integer::intValue).sum(); }}
        @Override protected void init() {{
            if (minecraft.player == null) {{ onClose(); return; }}
            var inv = minecraft.player.getInventory();
            int count = net.minecraft.world.entity.player.Inventory.INVENTORY_SIZE;
            int start = page * pageSize();
            for (int slot = start; slot < Math.min(count, start + pageSize()); slot++) {{
                final int address = slot;
                var stack = inv.getItem(slot);
                int chosen = selected.getOrDefault(slot, 0);
                int y = 32 + (slot - start) * 24;
                String label = slot + ": " + (stack.isEmpty() ? "Empty" : stack.getHoverName().getString()
                        + " x" + stack.getCount()) + " [" + chosen + "]";
                addRenderableWidget(Button.builder(Component.literal(label), b -> {{
                    var now = minecraft.player.getInventory().getItem(address);
                    int used = selected.getOrDefault(address, 0);
                    if (!now.isEmpty() && used < now.getCount() && total() < 256) {{
                        selected.put(address, used + 1); rebuildWidgets();
                    }}
                }}).bounds(width / 2 - 145, y, 250, 20).build());
                addRenderableWidget(Button.builder(Component.literal("-"), b -> {{
                    int used = selected.getOrDefault(address, 0);
                    if (used > 1) selected.put(address, used - 1);
                    else selected.remove(address);
                    rebuildWidgets();
                }}).bounds(width / 2 + 110, y, 35, 20).build());
            }}
            if (page > 0) addRenderableWidget(Button.builder(Component.literal("Previous"), b -> {{ page--; rebuildWidgets(); }})
                .bounds(width / 2 - 145, height - 62, 90, 20).build());
            if (start + pageSize() < count) addRenderableWidget(Button.builder(Component.literal("Next"), b -> {{ page++; rebuildWidgets(); }})
                .bounds(width / 2 + 55, height - 62, 90, 20).build());
            addRenderableWidget(Button.builder(Component.literal("Use selections"), b -> {{
                // Re-read current slots. The server independently validates
                // the selected addresses, item identity and quantities.
                var values = new java.util.ArrayList<String>();
                for (var entry : selected.entrySet()) {{
                    if (entry.getKey() < 0 || entry.getKey() >= count) return;
                    var stack = inv.getItem(entry.getKey());
                    if (stack.isEmpty() || stack.getCount() < entry.getValue()) return;
                    for (int i = 0; i < entry.getValue(); i++) values.add(entry.getKey().toString());
                }}
                String value = String.join(",", values);
                if (value.length() > field.limit()) return;
                parent.raw.put(field.name(), value); onClose();
            }}).bounds(width / 2 - 145, height - 36, 145, 20).build());
            addRenderableWidget(Button.builder(Component.literal("Cancel"), b -> onClose())
                .bounds(width / 2 + 5, height - 36, 140, 20).build());
        }}
        @Override public void extractRenderState(GuiGraphicsExtractor graphics, int mouseX, int mouseY, float delta) {{
            super.extractRenderState(graphics, mouseX, mouseY, delta);
            graphics.text(font, Component.literal("Select actual inventory slots (" + total() + ")"),
                width / 2 - 145, 10, 0xFFFFFFFF, true);
        }}
        @Override public void onClose() {{ minecraft.gui.setScreen(parent); }}
        @Override public boolean isPauseScreen() {{ return false; }}
    }}

    private static final class Form extends Screen {{
        private final String action;
        private final Screen parent;
        private final Input[] fields;
        private final java.util.Map<String, String> raw = new java.util.LinkedHashMap<>();
        private final java.util.Map<String, EditBox> editors = new java.util.LinkedHashMap<>();
        private int page;
        private String error = "";
        private Form(String action, String title, Screen parent) {{
            super(Component.literal(title)); this.action = action; this.parent = parent;
            this.fields = inputs(action);
            for (Input field : fields) raw.put(field.name(), field.initial());
        }}
        @Override protected void init() {{
            editors.clear();
            int count = Math.max(1, (height - 130) / 40);
            int start = page * count;
            for (int i = start; i < Math.min(fields.length, start + count); i++) {{
                Input field = fields[i];
                int y = 46 + (i - start) * 40;
                if ("inventory_slots".equals(field.encoding())) {{
                    addRenderableWidget(Button.builder(Component.literal(
                            raw.get(field.name()).isEmpty() ? "Select inventory slots" : "Selected: " + raw.get(field.name())),
                        button -> {{ save(); minecraft.gui.setScreen(new SlotPicker(this, field)); }})
                        .bounds(width / 2 - 120, y, 240, 20).build());
                }} else if (field.choices().length > 0) {{
                    addRenderableWidget(Button.builder(Component.literal(raw.get(field.name())), button -> {{
                        int selected = java.util.Arrays.asList(field.choices()).indexOf(raw.get(field.name()));
                        String next = field.choices()[(selected + 1) % field.choices().length];
                        raw.put(field.name(), next); button.setMessage(Component.literal(next));
                    }}).bounds(width / 2 - 120, y, 240, 20).build());
                }} else {{
                    EditBox editor = new EditBox(font, width / 2 - 120, y, 240, 20, Component.literal(field.label()));
                    editor.setMaxLength(field.limit() * 2);
                    editor.setValue(raw.get(field.name()));
                    editor.setResponder(value -> raw.put(field.name(), value));
                    editors.put(field.name(), editor);
                    addRenderableWidget(editor);
                }}
            }}
            if (page > 0) addRenderableWidget(Button.builder(Component.literal("Previous"), b -> {{ save(); page--; rebuildWidgets(); }})
                .bounds(width / 2 - 120, height - 72, 100, 20).build());
            if (start + count < fields.length) addRenderableWidget(Button.builder(Component.literal("Next"), b -> {{ save(); page++; rebuildWidgets(); }})
                .bounds(width / 2 + 20, height - 72, 100, 20).build());
            addRenderableWidget(Button.builder(Component.literal("Submit"), b -> submit())
                .bounds(width / 2 - 120, height - 46, 100, 20).build());
            addRenderableWidget(Button.builder(Component.literal("Back"), b -> onClose())
                .bounds(width / 2 + 20, height - 46, 100, 20).build());
        }}
        private void save() {{ for (var entry : editors.entrySet()) raw.put(entry.getKey(), entry.getValue().getValue()); }}
        private void submit() {{
            save();
            try {{
                String command = AuthoredActions.commandFromText(action, raw);
                var connection = minecraft.getConnection();
                if (connection == null) {{ error = "Not connected to a server"; return; }}
                connection.sendCommand(command);
                error = "Request sent";
            }} catch (IllegalArgumentException invalid) {{ error = "Check the input values and allowed ranges"; }}
        }}
        @Override public void extractRenderState(GuiGraphicsExtractor graphics, int mouseX, int mouseY, float delta) {{
            super.extractRenderState(graphics, mouseX, mouseY, delta);
            graphics.text(font, title, width / 2 - 120, 12, 0xFFFFFFFF, true);
            int count = Math.max(1, (height - 130) / 40);
            int start = page * count;
            for (int i = start; i < Math.min(fields.length, start + count); i++)
                graphics.text(font, fields[i].label(), width / 2 - 120, 32 + (i - start) * 40, 0xFFFFFFFF, false);
            graphics.text(font, error, width / 2 - 120, height - 20, 0xFFFFFFFF, false);
        }}
        @Override public void onClose() {{ minecraft.gui.setScreen(parent); }}
        @Override public boolean isPauseScreen() {{ return false; }}
    }}
}}
"""

    if packet_transport:
        source = _packet_client(source)
        if views:
            source = _view_client(source, views)
    elif views:
        raise ValueError("ACTION_VIEW_REQUIRES_PACKET_TRANSPORT")
    return source


def _packet_client(source):
    """Swap only the transport; all typed controls and fields stay identical."""
    def replace_exact(old, new):
        nonlocal source
        if source.count(old) != 1:
            raise ValueError("ACTION_PACKET_CLIENT_TEMPLATE_DRIFT")
        source = source.replace(old, new)
    replace_exact(
        "    public void onInitializeClient() {",
        """    public void onInitializeClient() {
        net.fabricmc.fabric.api.client.networking.v1.ClientPlayNetworking.registerGlobalReceiver(
            AuthoredActionTransport.Result.TYPE, (payload, context) ->
                context.client().execute(() -> {
                    var screen = context.client().gui.screen();
                    if (screen instanceof Form form) form.receive(payload);
                }));""")
    replace_exact(
        '        private String error = "";',
        """        private String error = "";
        private String pendingRequest;
        private int pendingTicks;

        private void receive(AuthoredActionTransport.Result result) {
            if (!result.requestId().equals(pendingRequest)) return;
            pendingRequest = null;
            error = result.code() > 0 ? "Action completed" : "Server rejected action";
        }
        @Override public void tick() {
            super.tick();
            if (pendingRequest != null && ++pendingTicks >= 200) {
                pendingRequest = null;
                error = "No server result received; check current inventory/state before retrying";
            }
        }""")
    replace_exact(
        """            save();
            try {
                String command = AuthoredActions.commandFromText(action, raw);
                var connection = minecraft.getConnection();
                if (connection == null) { error = "Not connected to a server"; return; }
                connection.sendCommand(command);
                error = "Request sent";
            } catch (IllegalArgumentException invalid) { error = "Check the input values and allowed ranges"; }""",
        """            if (pendingRequest != null) return;
            save();
            try {
                String encoded = AuthoredActionTransport.encodeText(action, raw);
                if (!net.fabricmc.fabric.api.client.networking.v1.ClientPlayNetworking.canSend(
                        AuthoredActionTransport.Request.TYPE)) {
                    error = "Server does not support action transport"; return;
                }
                pendingRequest = java.util.UUID.randomUUID().toString();
                pendingTicks = 0;
                net.fabricmc.fabric.api.client.networking.v1.ClientPlayNetworking.send(
                    new AuthoredActionTransport.Request(action, pendingRequest, encoded));
                error = "Waiting for server result";
            } catch (IllegalArgumentException | IllegalStateException invalid) {
                pendingRequest = null;
                error = "Check the input values and server connection";
            }""")
    return source



def _view_client(source, views):
    """Use server-pushed live pages and the server's immutable catalogue."""
    from .action_view_subscription import catalog_parts

    def replace_exact(old, new):
        nonlocal source
        if source.count(old) != 1:
            raise ValueError("ACTION_VIEW_CLIENT_MOLD_DRIFT: " + old[:80])
        source = source.replace(old, new, 1)

    keys = "\n".join("            case " + _lit(action) + " -> " + _lit(row["key_field"]) + ";"
                     for action, row in sorted(views.items()))
    slots = "\n".join("            case " + _lit(action) + " -> " + _lit(row["slot_field"]) + ";"
                      for action, row in sorted(views.items()))
    limits = "\n".join("            case " + _lit(action) + " -> " + str(len(catalog_parts(row["rows"]))) + ";"
                       for action, row in sorted(views.items()))
    helpers = """
    private static String viewKey(String action) {
        return switch (action) {
@KEYS@
            default -> null;
        };
    }
    private static String viewSlots(String action) {
        return switch (action) {
@SLOTS@
            default -> null;
        };
    }
    private static int catalogParts(String action) {
        return switch (action) {
@LIMITS@
            default -> 0;
        };
    }

    private static final java.util.Map<String, String[]> catalogParts = new java.util.HashMap<>();
    private static final java.util.Map<String, com.google.gson.JsonObject> catalog = new java.util.HashMap<>();

    private static void acceptCatalog(AuthoredActionTransport.Catalog packet) {
        int count = catalogParts(packet.action());
        if (count == 0 || packet.parts() != count || packet.part() < 0 || packet.part() >= count) return;
        if (catalog.containsKey(packet.action())) return;
        var parts = catalogParts.computeIfAbsent(packet.action(), ignored -> new String[count]);
        if (parts[packet.part()] != null && !parts[packet.part()].equals(packet.text())) {
            catalogParts.remove(packet.action());
            return;
        }
        parts[packet.part()] = packet.text();
        for (String part : parts) if (part == null) return;
        try {
            var value = com.google.gson.JsonParser.parseString(String.join("", parts));
            if (value.isJsonObject()) catalog.put(packet.action(), value.getAsJsonObject());
        } catch (com.google.gson.JsonParseException invalid) {
            // Never publish a partial or malformed catalogue.
        } finally { catalogParts.remove(packet.action()); }
    }

    private static Form currentForm(Screen screen) {
        if (screen instanceof Form form) return form;
        if (screen instanceof SlotPicker picker) return picker.parent;
        if (screen instanceof Details details) return details.parent;
        return null;
    }

    private static final class Details extends Screen {
        private final Form parent;
        private final String selected;
        private int page;
        private java.util.List<String> lines = java.util.List.of();
        Details(Form parent, String selected) {
            super(Component.literal("Server data"));
            this.parent = parent;
            this.selected = selected;
        }
        private int pageSize() { return Math.max(1, (height - 70) / 12); }
        @Override protected void init() {
            var table = catalog.get(parent.action);
            var text = new java.util.ArrayList<String>();
            if (table != null && table.has(selected) && table.get(selected).isJsonObject()) {
                text.add(selected);
                for (var entry : table.getAsJsonObject(selected).entrySet()) {
                    var value = entry.getValue();
                    text.add(entry.getKey() + ": " + (value.isJsonPrimitive() ? value.getAsString() : value.toString()));
                }
            } else text.add("Server catalogue has not been received.");
            var wrapped = new java.util.ArrayList<String>();
            int maxWidth = Math.max(32, width - 40);
            for (String line : text) {
                var buffer = new StringBuilder();
                for (int cp : line.codePoints().toArray()) {
                    String next = new String(Character.toChars(cp));
                    if (buffer.length() > 0 && font.width(buffer.toString() + next) > maxWidth) {
                        wrapped.add(buffer.toString()); buffer.setLength(0);
                    }
                    buffer.append(next);
                }
                wrapped.add(buffer.toString());
            }
            lines = java.util.List.copyOf(wrapped);
            page = Math.min(page, Math.max(0, (lines.size() - 1) / pageSize()));
            if (page > 0) addRenderableWidget(Button.builder(Component.literal("Previous"), b -> {
                page--; rebuildWidgets();
            }).bounds(width / 2 - 145, height - 28, 90, 20).build());
            if ((page + 1) * pageSize() < lines.size())
                addRenderableWidget(Button.builder(Component.literal("Next"), b -> {
                    page++; rebuildWidgets();
                }).bounds(width / 2 + 55, height - 28, 90, 20).build());
            addRenderableWidget(Button.builder(Component.literal("Back"), b -> onClose())
                .bounds(width / 2 - 45, height - 28, 90, 20).build());
        }
        @Override public void extractRenderState(GuiGraphicsExtractor graphics, int mouseX, int mouseY, float delta) {
            super.extractRenderState(graphics, mouseX, mouseY, delta);
            int start = page * pageSize();
            for (int i = start; i < Math.min(lines.size(), start + pageSize()); i++)
                graphics.text(font, Component.literal(lines.get(i)), 20, 20 + (i - start) * 12, 0xFFFFFFFF, false);
        }
        @Override public void tick() { super.tick(); parent.tickView(); }
        @Override public void onClose() { minecraft.gui.setScreen(parent); }
        @Override public boolean isPauseScreen() { return false; }
    }
""".replace("@KEYS@", keys).replace("@SLOTS@", slots).replace("@LIMITS@", limits)
    replace_exact("    private static Input[] inputs(String action) {",
                  helpers + "    private static Input[] inputs(String action) {")
    replace_exact("    public void onInitializeClient() {", """    public void onInitializeClient() {
        net.fabricmc.fabric.api.client.networking.v1.ClientPlayConnectionEvents.DISCONNECT.register(
            (handler, client) -> client.execute(() -> { catalog.clear(); catalogParts.clear(); }));
        net.fabricmc.fabric.api.client.networking.v1.ClientPlayNetworking.registerGlobalReceiver(
            AuthoredActionTransport.Catalog.TYPE, (payload, context) ->
                context.client().execute(() -> acceptCatalog(payload)));
        net.fabricmc.fabric.api.client.networking.v1.ClientPlayNetworking.registerGlobalReceiver(
            AuthoredActionTransport.View.TYPE, (payload, context) ->
                context.client().execute(() -> {
                    Form form = currentForm(context.client().gui.screen());
                    if (form != null) form.receiveView(payload);
                }));""")
    replace_exact("                    if (screen instanceof Form form) form.receive(payload);",
                  "                    Form form = currentForm(screen);\n                    if (form != null) form.receive(payload);")
    replace_exact("        private int pendingTicks;", """        private int pendingTicks;
        private java.util.List<AuthoredActionTransport.Option> viewOptions = java.util.List.of();
        private String viewRequest;
        private int viewOffset, viewNext, viewHeartbeat, viewWaitingTicks;
        private boolean viewInitialized, viewPending;

        private boolean sendView(int offset) {
            if (viewRequest == null || !net.fabricmc.fabric.api.client.networking.v1.ClientPlayNetworking.canSend(
                    AuthoredActionTransport.Query.TYPE)) return false;
            try {
                net.fabricmc.fabric.api.client.networking.v1.ClientPlayNetworking.send(
                    new AuthoredActionTransport.Query(action, viewRequest, offset));
                return true;
            } catch (IllegalStateException disconnected) { return false; }
        }

        private void requestView(int offset) {
            if (viewKey(action) == null) return;
            viewRequest = java.util.UUID.randomUUID().toString();
            viewOffset = offset;
            viewPending = true;
            viewInitialized = false;
            viewWaitingTicks = viewHeartbeat = 0;
            viewOptions = java.util.List.of();
            chooseView(null);
            if (!sendView(offset)) {
                viewRequest = null;
                viewPending = false;
            }
        }

        private void stopView() {
            if (viewRequest != null) sendView(-1);
            viewRequest = null;
            viewInitialized = viewPending = false;
        }

        private void refreshControls() {
            if (minecraft != null && minecraft.gui.screen() == this) rebuildWidgets();
        }

        private void tickView() {
            if (viewKey(action) == null) return;
            if (viewPending && ++viewWaitingTicks >= 100) {
                stopView();
                requestView(viewOffset);
                refreshControls();
            } else if (++viewHeartbeat >= 100) {
                viewHeartbeat = 0;
                // Renew the same lease, not a new data query. The server
                // decides when current state warrants another page.
                if (viewRequest == null) requestView(viewOffset);
                else if (!sendView(viewOffset)) {
                    stopView();
                    viewOptions = java.util.List.of();
                    chooseView(null);
                    refreshControls();
                }
            }
        }

        private void chooseView(AuthoredActionTransport.Option option) {
            raw.put(viewKey(action), option == null ? "" : option.id());
            raw.put(viewSlots(action), option == null ? "" : option.slots());
        }

        private void receiveView(AuthoredActionTransport.View payload) {
            if (!action.equals(payload.action()) || !payload.requestId().equals(viewRequest)) return;
            boolean initial = viewPending;
            viewPending = false;
            viewInitialized = true;
            String selected = raw.get(viewKey(action));
            var previous = viewOptions.stream().filter(row -> row.id().equals(selected)).findFirst().orElse(null);
            boolean changed = initial || viewNext != payload.next() || !viewOptions.equals(payload.options());
            viewNext = payload.next();
            viewOptions = payload.options();
            var next = viewOptions.stream().filter(row -> row.id().equals(selected)).findFirst().orElse(null);
            if (next == null) {
                // A changed world must not silently switch an existing
                // player's selection to a different operation.
                if (initial && !viewOptions.isEmpty()) chooseView(viewOptions.get(0));
                else chooseView(null);
                if (!selected.isEmpty()) error = "Previous choice is no longer available";
            } else if (previous != null && previous.slots().equals(raw.get(viewSlots(action)))) {
                raw.put(viewSlots(action), next.slots());
            }
            if (changed) refreshControls();
        }""")
    replace_exact("            editors.clear();", """            editors.clear();
            if (viewKey(action) != null && viewRequest == null) requestView(viewOffset);""")
    replace_exact("                } else if (field.choices().length > 0) {", """                } else if (field.name().equals(viewKey(action))) {
                    String selected = raw.get(field.name());
                    String label = viewOptions.stream().filter(row -> row.id().equals(selected))
                            .map(AuthoredActionTransport.Option::result).findFirst().orElse(
                                viewPending ? "Loading server choices..." : "No available choices");
                    addRenderableWidget(Button.builder(Component.literal(label), button -> {
                        if (viewOptions.isEmpty() || viewPending) return;
                        int index = -1;
                        for (int j = 0; j < viewOptions.size(); j++)
                            if (viewOptions.get(j).id().equals(raw.get(field.name()))) index = j;
                        save();
                        chooseView(viewOptions.get((index + 1) % viewOptions.size()));
                        rebuildWidgets();
                    }).bounds(width / 2 - 120, y, 130, 20).build());
                    addRenderableWidget(Button.builder(Component.literal("Details"), button -> {
                        if (!raw.get(field.name()).isEmpty())
                            minecraft.gui.setScreen(new Details(this, raw.get(field.name())));
                    }).bounds(width / 2 + 15, y, 50, 20).build());
                    addRenderableWidget(Button.builder(Component.literal("More"), button -> {
                        if (viewPending) return;
                        save(); requestView(viewNext); rebuildWidgets();
                    }).bounds(width / 2 + 70, y, 50, 20).build());
                } else if (field.choices().length > 0) {""")
    replace_exact("            super.tick();", "            super.tick();\n            tickView();")
    replace_exact("            if (pendingRequest != null) return;\n            save();", """            if (pendingRequest != null) return;
            save();
            if (viewKey(action) != null && (!viewInitialized || viewPending
                    || viewOptions.stream().noneMatch(row -> row.id().equals(raw.get(viewKey(action)))))) {
                error = "Select an available server choice";
                return;
            }""")
    # Keep the same subscription alive while selecting native slot addresses.
    marker = "        private int total() { return selected.values().stream().mapToInt(Integer::intValue).sum(); }"
    replace_exact(marker, marker + "\n        @Override public void tick() { super.tick(); parent.tickView(); }")
    # Only the final Form owns the subscription. Closing its child screen
    # restores the same Form and must not cancel the lease.
    marker = "        @Override public void onClose() { minecraft.gui.setScreen(parent); }"
    head, sep, tail = source.rpartition(marker)
    if not sep:
        raise ValueError("ACTION_VIEW_CLOSE_MOLD_DRIFT")
    source = head + "        @Override public void onClose() { stopView(); minecraft.gui.setScreen(parent); }" + tail
    return source
