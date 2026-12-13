"""Host-owned subscription and immutable catalogue delivery for typed views.

A screen subscribes to one server action page. The server re-evaluates
that page against current authoritative inputs and pushes only changes.
A lease bounds disconnected/abandoned screens; renewals do not request
another calculation. The source data is delivered once on world join.
"""
from __future__ import annotations

import json

CATALOG_CHARS = 4096


def catalog_parts(rows):
    # ASCII makes the packet/code-unit bound independent of input language,
    # and prevents splitting a surrogate pair across two Java literals.
    value = json.dumps(rows, ensure_ascii=True, allow_nan=False,
                       separators=(",", ":"), sort_keys=True)
    return [value[i:i + CATALOG_CHARS] for i in range(0, len(value), CATALOG_CHARS)]


def server_members(views, mod_id):
    cases = []
    for action, view in sorted(views.items()):
        parts = ",\n                ".join(json.dumps(v) for v in catalog_parts(view["rows"]))
        cases.append("            case " + json.dumps(action) +
                     " -> java.util.List.of(" + parts + ");")
    actions = ", ".join(json.dumps(action) for action in sorted(views))
    return r'''
    private static final int VIEW_REFRESH_TICKS = 5;
    private static final int VIEW_LEASE_TICKS = 240;
    private static final java.util.Map<net.minecraft.server.level.ServerPlayer, Subscription> subscriptions =
        new java.util.WeakHashMap<>();
    private static long viewClock;

    private static final class Subscription {
        final Query query;
        long expires;
        long nextRefresh;
        View last;
        Subscription(Query query) {
            this.query = query;
            renew();
        }
        void renew() { expires = viewClock + VIEW_LEASE_TICKS; }
    }

    private static void refresh(net.minecraft.server.level.ServerPlayer player, Subscription sub) {
        View current = readView(sub.query, player);
        sub.nextRefresh = viewClock + VIEW_REFRESH_TICKS;
        if (current.equals(sub.last)) return;
        ServerPlayNetworking.send(player, current);
        sub.last = current;
    }

    private static void subscribe(Query query, net.minecraft.server.level.ServerPlayer player) {
        Subscription old = subscriptions.get(player);
        if (query.offset() == -1) {
            if (old != null && old.query.action().equals(query.action())
                    && old.query.requestId().equals(query.requestId()))
                subscriptions.remove(player);
            return;
        }
        Table owner = table(query.action());
        if (owner == null || query.offset() < 0 || (query.offset() != 0
                && query.offset() >= owner.rows().size())) return;
        if (old != null && old.query.equals(query)) {
            old.renew();
            return;
        }
        // The server accepts at most one active page per connected player.
        // Replacing it discards the old screen's lease and queued refresh.
        Subscription sub = new Subscription(query);
        subscriptions.put(player, sub);
        refresh(player, sub);
    }

    private static void tickSubscriptions(java.util.Collection<net.minecraft.server.level.ServerPlayer> online) {
        viewClock++;
        subscriptions.keySet().retainAll(online);
        var entries = subscriptions.entrySet().iterator();
        while (entries.hasNext()) {
            var entry = entries.next();
            var player = entry.getKey();
            var sub = entry.getValue();
            if (player == null || sub.expires <= viewClock
                    || !ServerPlayNetworking.canSend(player, View.TYPE)) {
                entries.remove();
                continue;
            }
            if (sub.nextRefresh <= viewClock) refresh(player, sub);
        }
    }

    // The immutable catalogue is separate from the live availability view.
    // Joining a world cannot establish a physical target or grant an action.
    public record Catalog(String action, int part, int parts, String text) implements CustomPacketPayload {
        public static final Type<Catalog> TYPE = new Type<>(Identifier.parse(@CATALOG@));
        public static final StreamCodec<RegistryFriendlyByteBuf, Catalog> CODEC = StreamCodec.of(
            (buffer, value) -> {
                buffer.writeUtf(value.action(), 64);
                buffer.writeInt(value.part());
                buffer.writeInt(value.parts());
                buffer.writeUtf(value.text(), 4096);
            },
            buffer -> new Catalog(buffer.readUtf(64), buffer.readInt(), buffer.readInt(), buffer.readUtf(4096)));
        @Override public Type<Catalog> type() { return TYPE; }
    }

    private static java.util.List<String> catalog(String action) {
        return switch (action) {
@CATALOG_CASES@
            default -> java.util.List.of();
        };
    }

    private static void sendCatalog(net.minecraft.server.level.ServerPlayer player) {
        if (!ServerPlayNetworking.canSend(player, Catalog.TYPE)) return;
        var source = player.createCommandSourceStack();
        for (String action : java.util.List.of(@ACTIONS@)) {
            if (!permitted(action, source)) continue;
            var parts = catalog(action);
            for (int i = 0; i < parts.size(); i++)
                ServerPlayNetworking.send(player, new Catalog(action, i, parts.size(), parts.get(i)));
        }
    }

    private static void registerSubscriptionLifecycle() {
        PayloadTypeRegistry.clientboundPlay().register(Catalog.TYPE, Catalog.CODEC);
        net.fabricmc.fabric.api.networking.v1.ServerPlayConnectionEvents.JOIN.register(
            (handler, sender, server) -> sendCatalog(handler.player));
        net.fabricmc.fabric.api.event.lifecycle.v1.ServerTickEvents.END_SERVER_TICK.register(
            server -> tickSubscriptions(server.getPlayerList().getPlayers()));
    }
'''.replace("@CATALOG@", json.dumps(mod_id + ":action_catalog")).replace(
        "@CATALOG_CASES@", "\n".join(cases)).replace("@ACTIONS@", actions)
