"""26.2 host-owned atomic inventory staging and canonical-state rollback.

Only actual main/offhand inventory slots participate. Every item and
component comparison uses the target's ItemStack API. The caller must
stage ALL transfers, validate canonical writes, then commit before any
checked physical block transition. Overflow is a separate explicit delivery
port; ordinary grants remain inventory-only.
"""
from __future__ import annotations

MEMBERS = r'''
// MMM:HOST_NATIVE_INVENTORY_TRANSACTION_V1
private static final ThreadLocal<$mmmInventoryTransaction> $mmmInventoryActive = new ThreadLocal<>();

private static final class $mmmInventoryTransaction {
    final net.minecraft.server.level.ServerPlayer player;
    final net.minecraft.world.entity.player.Inventory inventory;
    final java.util.List<net.minecraft.world.item.ItemStack> overflow = new java.util.ArrayList<>();
    final java.util.List<net.minecraft.world.entity.item.ItemEntity> spawned = new java.util.ArrayList<>();
    final int selected;
    final int[] slots;
    final net.minecraft.world.item.ItemStack[] original, staged;
    boolean committed, failed;
    InventoryParticipant playerEffects;

    boolean reject() {
        failed = true;
        return false;
    }

    $mmmInventoryTransaction(net.minecraft.server.level.ServerPlayer player) {
        this.player = player;
        inventory = player.getInventory();
        selected = inventory.getSelectedSlot();
        int size = net.minecraft.world.entity.player.Inventory.INVENTORY_SIZE;
        if (selected < 0 || selected >= net.minecraft.world.entity.player.Inventory.SELECTION_SIZE)
            throw new IllegalStateException("INVENTORY_SELECTED_SLOT_INVALID");
        slots = new int[size + 1];
        original = new net.minecraft.world.item.ItemStack[size + 1];
        staged = new net.minecraft.world.item.ItemStack[size + 1];
        for (int i = 0; i <= size; i++) {
            slots[i] = i < size ? i : net.minecraft.world.entity.player.Inventory.SLOT_OFFHAND;
            original[i] = inventory.getItem(slots[i]).copy();
            staged[i] = original[i].copy();
        }
    }

    boolean matches(net.minecraft.world.item.ItemStack[] expected) {
        if (inventory.getSelectedSlot() != selected) return false;
        for (int i = 0; i < slots.length; i++)
            if (!net.minecraft.world.item.ItemStack.matches(inventory.getItem(slots[i]), expected[i]))
                return false;
        return true;
    }

    void restore(net.minecraft.world.item.ItemStack[] values) {
        for (int i = 0; i < slots.length; i++)
            if (!net.minecraft.world.item.ItemStack.matches(inventory.getItem(slots[i]), values[i]))
                inventory.setItem(slots[i], values[i].copy());
        if (inventory.getSelectedSlot() != selected) inventory.setSelectedSlot(selected);
        inventory.setChanged();
    }

    void publishFinalSlots() {
        // Notify only after the final decision. Never expose staged inputs or
        // replay an accepted item transfer because a client disconnected.
        try {
            player.inventoryMenu.broadcastChanges();
            if (player.containerMenu != player.inventoryMenu) player.containerMenu.broadcastChanges();
        } catch (RuntimeException disconnected) {
            System.getLogger("mmm.inventory").log(System.Logger.Level.WARNING,
                    "Inventory sync deferred to the next server tick", disconnected);
        }
    }

    boolean consume(net.minecraft.world.item.ItemStack wanted, int first, int end) {
        if (wanted == null || wanted.isEmpty() || wanted.getCount() <= 0) return false;
        int remaining = wanted.getCount();
        for (int i = first; i < end && remaining > 0; i++) {
            var have = staged[i];
            if (have.isEmpty() || !net.minecraft.world.item.ItemStack.isSameItemSameComponents(have, wanted))
                continue;
            int take = Math.min(have.getCount(), remaining);
            staged[i] = have.getCount() == take ? net.minecraft.world.item.ItemStack.EMPTY
                    : have.copyWithCount(have.getCount() - take);
            remaining -= take;
        }
        return remaining == 0;
    }

    boolean grant(net.minecraft.world.item.ItemStack wanted, boolean allowOverflow) {
        if (wanted == null || wanted.isEmpty() || wanted.getCount() <= 0) return false;
        int remaining = wanted.getCount();
        // Merge compatible stacks first, then fill empty non-equipment slots.
        // The offhand is never used as implicit output capacity.
        for (int pass = 0; pass < 2; pass++) {
            for (int i = 0; i < slots.length - 1 && remaining > 0; i++) {
                var have = staged[i];
                if (pass == 0 && (have.isEmpty()
                        || !net.minecraft.world.item.ItemStack.isSameItemSameComponents(have, wanted))) continue;
                if (pass == 1 && !have.isEmpty()) continue;
                int current = have.isEmpty() ? 0 : have.getCount();
                int limit = have.isEmpty() ? wanted.getMaxStackSize()
                        : Math.min(have.getMaxStackSize(), wanted.getMaxStackSize());
                int amount = Math.min(remaining, Math.max(0, limit - current));
                if (amount <= 0) continue;
                staged[i] = wanted.copyWithCount(current + amount);
                remaining -= amount;
            }
        }
        if (remaining == 0) return true;
        if (!allowOverflow || wanted.getMaxStackSize() <= 0) return false;
        int limit = wanted.getMaxStackSize();
        // Bound one synchronous transaction's world allocations without
        // modifying the requested count or silently discarding any unit.
        if ((remaining + (long) limit - 1L) / limit > 256 - overflow.size()) return false;
        while (remaining > 0) {
            int count = Math.min(remaining, limit);
            overflow.add(wanted.copyWithCount(count));
            remaining -= count;
        }
        return true;
    }

    boolean publishOverflow() {
        for (var stack : overflow) {
            var item = new net.minecraft.world.entity.item.ItemEntity(
                    player.level(), player.getX(), player.getY(), player.getZ(), stack.copy());
            item.setDefaultPickUpDelay();
            // Remember every attempted entity before publication so a later
            // failed spawn or exception cannot leave an earlier partial drop.
            spawned.add(item);
            if (!player.level().addFreshEntity(item)) return false;
        }
        return true;
    }

    void discardOverflow() {
        for (var item : spawned) item.discard();
    }
}

private static $mmmInventoryTransaction $mmmOpenInventory() {
    var transaction = $mmmInventoryActive.get();
    if (transaction == null || transaction.committed)
        throw new IllegalStateException("INVENTORY_STAGING_OWNER_REQUIRED");
    return transaction;
}

public static boolean stageInventoryConsume(java.util.List<net.minecraft.world.item.ItemStack> requested) {
    var t = $mmmOpenInventory();
    if (t.failed || requested == null || requested.isEmpty()) return t.reject();
    for (var stack : requested) if (!t.consume(stack, 0, t.slots.length - 1)) return t.reject();
    return true;
}

// The client sends selected slot addresses, never authoritative ItemStacks.
// Match every selected unit against the independently computed server
// requirement, then stage only those exact native inventory addresses.
public static boolean stageSelectedInventoryConsume(
        java.util.List<net.minecraft.world.item.ItemStack> requested,
        java.util.List<Integer> selectedSlots) {
    var t = $mmmOpenInventory();
    if (t.failed || requested == null || requested.isEmpty()
            || selectedSlots == null || selectedSlots.isEmpty() || selectedSlots.size() > 256)
        return t.reject();
    var remaining = new java.util.ArrayList<net.minecraft.world.item.ItemStack>();
    long total = 0;
    for (var wanted : requested) {
        if (wanted == null || wanted.isEmpty() || wanted.getCount() <= 0) return t.reject();
        total += wanted.getCount();
        if (total > selectedSlots.size()) return t.reject();
        remaining.add(wanted.copy());
    }
    if (total != selectedSlots.size()) return t.reject();
    for (Integer slot : selectedSlots) {
        if (slot == null || slot < 0 || slot >= t.slots.length - 1) return t.reject();
        var actual = t.staged[slot];
        if (actual.isEmpty()) return t.reject();
        int matched = -1;
        for (int i = 0; i < remaining.size(); i++) {
            var need = remaining.get(i);
            if (!need.isEmpty()
                    && net.minecraft.world.item.ItemStack.isSameItemSameComponents(actual, need)) {
                matched = i;
                break;
            }
        }
        if (matched < 0) return t.reject();
        var need = remaining.get(matched);
        remaining.set(matched, need.getCount() == 1
                ? net.minecraft.world.item.ItemStack.EMPTY : need.copyWithCount(need.getCount() - 1));
        if (!t.consume(actual.copyWithCount(1), slot, slot + 1)) return t.reject();
    }
    return remaining.stream().allMatch(net.minecraft.world.item.ItemStack::isEmpty) || t.reject();
}

public static boolean stageHeldConsume(net.minecraft.world.InteractionHand hand, int count) {
    var t = $mmmOpenInventory();
    if (t.failed || hand == null || count <= 0) return t.reject();
    int index = hand == net.minecraft.world.InteractionHand.MAIN_HAND ? t.selected : t.slots.length - 1;
    var original = t.original[index];
    if (original.isEmpty() || original.getCount() < count) return t.reject();
    return t.consume(original.copyWithCount(count), index, index + 1) || t.reject();
}

public static boolean stageInventoryGrant(java.util.List<net.minecraft.world.item.ItemStack> requested) {
    var t = $mmmOpenInventory();
    if (t.failed || requested == null || requested.isEmpty()) return t.reject();
    for (var stack : requested) if (!t.grant(stack, false)) return t.reject();
    return true;
}

public static boolean stageInventoryGrantOrDrop(java.util.List<net.minecraft.world.item.ItemStack> requested) {
    var t = $mmmOpenInventory();
    if (t.failed || requested == null || requested.isEmpty()) return t.reject();
    for (var stack : requested) if (!t.grant(stack, true)) return t.reject();
    return true;
}

public interface InventoryParticipant {
    boolean apply(net.minecraft.server.level.ServerPlayer actor);
    void rollback();
}

public static boolean stagePlayerEffects(InventoryParticipant participant) {
    var t = $mmmOpenInventory();
    if (t.failed || t.playerEffects != null || participant == null) return t.reject();
    t.playerEffects = participant;
    return true;
}

public static boolean commitInventoryStage() {
    var t = $mmmOpenInventory();
    if (t.failed || !t.matches(t.original)) return t.reject();
    t.restore(t.staged);
    t.committed = true;
    // Publish all reversible overflow before the terminal world operation.
    // A failed spawn must never occur after an irreversible block write.
    if (!t.publishOverflow() || !t.matches(t.staged)) return t.reject();
    return true;
}

// A complete exchange owns its transaction and the final slot notification.
// Callers only select the input and output stacks. Never grant the output twice.
public static boolean exchangeInventory(
        net.minecraft.world.entity.player.Player actor,
        java.util.List<net.minecraft.world.item.ItemStack> inputs,
        java.util.List<net.minecraft.world.item.ItemStack> outputs) {
    return runInventoryCallback(actor, () ->
            stageInventoryConsume(inputs) && stageInventoryGrant(outputs) && commitInventoryStage());
}

public static synchronized boolean runInventoryCallback(
        net.minecraft.world.entity.player.Player actor, java.util.function.BooleanSupplier operation) {
    if (!(actor instanceof net.minecraft.server.level.ServerPlayer player)) return false;
    if ($mmmInventoryActive.get() != null || Boolean.TRUE.equals($mmmInsideTransaction.get()))
        throw new IllegalStateException("INVENTORY_TRANSACTION_NESTED");
    var transaction = new $mmmInventoryTransaction(player);
    var previousGlobal = new java.util.HashMap<String, Object>($mmmState);
    var previousScoped = new java.util.HashMap<String, java.util.Map<String, Object>>();
    for (var entry : $mmmScopedState.entrySet())
        previousScoped.put(entry.getKey(), new java.util.HashMap<>(entry.getValue()));
    boolean accepted = false;
    $mmmInventoryActive.set(transaction);
    try {
        if (!operation.getAsBoolean() || !transaction.committed || !transaction.matches(transaction.staged))
            return false;
        // Native player effects are an independent reversible participant.
        // World-mutating conversions cannot use this late participant until
        // their world write has its own rollback contract.
        if (transaction.playerEffects != null && !transaction.playerEffects.apply(player)) return false;
        accepted = true;
        return true;
    } finally {
        try {
            if (!accepted) {
                try {
                    if (transaction.playerEffects != null) transaction.playerEffects.rollback();
                } finally {
                    try { transaction.discardOverflow(); }
                    finally {
                        transaction.restore(transaction.original);
                        $mmmState.clear();
                        $mmmState.putAll(previousGlobal);
                        $mmmScopedState.clear();
                        $mmmScopedState.putAll(previousScoped);
                    }
                }
            }
        } finally {
            $mmmInventoryActive.remove();
            transaction.publishFinalSlots();
        }
    }
}
'''

HOST_METHODS = frozenset({"runInventoryCallback", "stageInventoryConsume",
    "stageHeldConsume", "stageSelectedInventoryConsume", "stageInventoryGrant",
    "stageInventoryGrantOrDrop", "stagePlayerEffects", "commitInventoryStage"})


def bind_inventory_runtime(body, enabled):
    if type(enabled) is not bool:
        raise ValueError("NATIVE_INVENTORY_RUNTIME_FLAG_INVALID")
    return body + ("\n\n" + MEMBERS if enabled else "")
