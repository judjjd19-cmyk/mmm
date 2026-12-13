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
    """Render live row choices; never invent a candidate on the client."""
    def replace_exact(old, new):
        nonlocal source
        if source.count(old) != 1:
            raise ValueError("ACTION_VIEW_CLIENT_MOLD_DRIFT: " + old[:80])
        source = source.replace(old, new, 1)

    keys = "\n".join("            case " + _lit(action) + " -> " + _lit(row["key_field"]) + ";"
                     for action, row in sorted(views.items()))
    slots = "\n".join("            case " + _lit(action) + " -> " + _lit(row["slot_field"]) + ";"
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
""".replace("@KEYS@", keys).replace("@SLOTS@", slots)
    replace_exact("    private static Input[] inputs(String action) {",
                  helpers + "    private static Input[] inputs(String action) {")
    replace_exact("    public void onInitializeClient() {", """    public void onInitializeClient() {
        net.fabricmc.fabric.api.client.networking.v1.ClientPlayNetworking.registerGlobalReceiver(
            AuthoredActionTransport.View.TYPE, (payload, context) ->
                context.client().execute(() -> {
                    if (context.client().gui.screen() instanceof Form form) form.receiveView(payload);
                }));""")
    replace_exact("        private int pendingTicks;", """        private int pendingTicks;
        private java.util.List<AuthoredActionTransport.Option> viewOptions = java.util.List.of();
        private String viewRequest;
        private int viewOffset, viewNext, viewTicks, viewWaitingTicks;
        private boolean viewInitialized;

        private void requestView(int offset) {
            if (viewKey(action) == null || viewRequest != null) return;
            if (!net.fabricmc.fabric.api.client.networking.v1.ClientPlayNetworking.canSend(
                    AuthoredActionTransport.Query.TYPE)) return;
            String request = java.util.UUID.randomUUID().toString();
            viewRequest = request;
            viewOffset = offset;
            viewTicks = 0;
            viewWaitingTicks = 0;
            try {
                net.fabricmc.fabric.api.client.networking.v1.ClientPlayNetworking.send(
                    new AuthoredActionTransport.Query(action, request, offset));
            } catch (IllegalStateException disconnected) {
                viewRequest = null;
                viewInitialized = false;
            }
        }

        private void chooseView(AuthoredActionTransport.Option option) {
            raw.put(viewKey(action), option == null ? "" : option.id());
            raw.put(viewSlots(action), option == null ? "" : option.slots());
        }

        private void receiveView(AuthoredActionTransport.View payload) {
            if (!action.equals(payload.action()) || !payload.requestId().equals(viewRequest)) return;
            viewRequest = null;
            viewInitialized = true;
            viewTicks = 0;
            boolean changed = viewNext != payload.next() || !viewOptions.equals(payload.options());
            viewNext = payload.next();
            viewOptions = payload.options();
            String selected = raw.get(viewKey(action));
            if (viewOptions.stream().noneMatch(row -> row.id().equals(selected))) {
                chooseView(viewOptions.isEmpty() ? null : viewOptions.get(0));
                changed = true;
            }
            if (changed) rebuildWidgets();
        }""")
    replace_exact("            editors.clear();", """            editors.clear();
            if (viewKey(action) != null && !viewInitialized && viewRequest == null)
                requestView(viewOffset);""")
    replace_exact("                } else if (field.choices().length > 0) {", """                } else if (field.name().equals(viewKey(action))) {
                    String selected = raw.get(field.name());
                    String label = viewOptions.stream().filter(row -> row.id().equals(selected))
                            .map(AuthoredActionTransport.Option::result).findFirst().orElse(
                                viewRequest != null ? "Loading server choices..." : "No available choices");
                    addRenderableWidget(Button.builder(Component.literal(label), button -> {
                        if (viewOptions.isEmpty()) return;
                        int index = -1;
                        for (int j = 0; j < viewOptions.size(); j++)
                            if (viewOptions.get(j).id().equals(raw.get(field.name()))) index = j;
                        save();
                        chooseView(viewOptions.get((index + 1) % viewOptions.size()));
                        rebuildWidgets();
                    }).bounds(width / 2 - 120, y, 170, 20).build());
                    addRenderableWidget(Button.builder(Component.literal("More"), button -> {
                        save(); requestView(viewNext);
                    }).bounds(width / 2 + 55, y, 65, 20).build());
                } else if (field.choices().length > 0) {""")
    replace_exact("            super.tick();", """            super.tick();
            if (viewKey(action) != null) {
                if (viewRequest != null && ++viewWaitingTicks >= 100) {
                    viewRequest = null;
                    viewInitialized = false;
                    viewOptions = java.util.List.of();
                    chooseView(null);
                    rebuildWidgets();
                }
                if (viewRequest == null && ++viewTicks >= 20) requestView(viewOffset);
            }""")
    replace_exact("            if (pendingRequest != null) return;\n            save();", """            if (pendingRequest != null) return;
            save();
            if (viewKey(action) != null && (!viewInitialized || viewRequest != null
                    || viewOptions.stream().noneMatch(row -> row.id().equals(raw.get(viewKey(action)))))) {
                error = "Select an available server choice";
                requestView(viewOffset);
                return;
            }""")
    return source
