"""Native reversible participants of a server-owned item conversion."""
from __future__ import annotations

import json


def player_effect_members():
    from .conversion_player_effects import STATUS_IDS
    return MEMBERS.replace("@STATUS_IDS@", ", ".join(json.dumps(i) for i in STATUS_IDS if i))


MEMBERS = r'''
// MMM:HOST_PLAYER_EFFECT_TRANSACTION_V1
public record PlayerEffectPlan(int food, String status, int duration, int amplifier, int cooldown) {}
private record $mmmCooldownKey(java.util.UUID actor, String action) {}
private static final java.util.Map<net.minecraft.server.MinecraftServer,
        java.util.Map<$mmmCooldownKey, Long>> $mmmCooldowns = new java.util.WeakHashMap<>();

private static long $mmmPlayerClock(net.minecraft.server.level.ServerPlayer player) {
    return player.level().getServer().overworld().getGameTime();
}

private static net.minecraft.core.Holder<net.minecraft.world.effect.MobEffect> $mmmEffectHolder(String id) {
    if (!java.util.Set.of(@STATUS_IDS@).contains(id)) return null;
    return net.minecraft.core.registries.BuiltInRegistries.MOB_EFFECT.get(
        net.minecraft.resources.ResourceKey.create(net.minecraft.core.registries.Registries.MOB_EFFECT,
            net.minecraft.resources.Identifier.parse(id))).orElse(null);
}

private static boolean $mmmSufficientEffect(net.minecraft.world.effect.MobEffectInstance existing,
        PlayerEffectPlan plan) {
    return existing != null && existing.getAmplifier() >= plan.amplifier()
        && (existing.isInfiniteDuration() || existing.getDuration() >= plan.duration());
}

public static synchronized boolean playerEffectsReady(net.minecraft.server.level.ServerPlayer player,
        String action, PlayerEffectPlan plan) {
    if (player == null || !player.isAlive() || player.isSpectator() || action == null || plan == null
            || plan.status() == null || plan.food() < -20 || plan.food() > 20
            || plan.duration() < 0 || plan.amplifier() < 0 || plan.amplifier() > 255
            || plan.cooldown() < 0) return false;
    var map = $mmmCooldowns.get(player.level().getServer());
    if (map != null && map.getOrDefault(new $mmmCooldownKey(player.getUUID(), action), Long.MIN_VALUE)
            > $mmmPlayerClock(player)) return false;
    if (plan.status().isEmpty()) return plan.duration() == 0 && plan.amplifier() == 0;
    if (plan.duration() == 0) return false;
    var holder = $mmmEffectHolder(plan.status());
    if (holder == null) return false;
    var existing = player.getEffect(holder);
    if ($mmmSufficientEffect(existing, plan)) return true;
    // Never replace a stronger short-duration effect with a weaker one.
    // A future capability may support exact native hidden-chain merging.
    if (existing != null && existing.getAmplifier() > plan.amplifier()) return false;
    return player.canBeAffected(new net.minecraft.world.effect.MobEffectInstance(
        holder, plan.duration(), plan.amplifier()));
}

private static final class $mmmPlayerEffectStage {
    final net.minecraft.server.level.ServerPlayer player;
    final String action;
    final PlayerEffectPlan plan;
    final $mmmCooldownKey key;
    final net.minecraft.server.MinecraftServer server;
    int oldFood;
    float oldSaturation;
    net.minecraft.core.Holder<net.minecraft.world.effect.MobEffect> holder;
    net.minecraft.world.effect.MobEffectInstance oldEffect;
    Long oldDeadline;
    boolean foodChanged, statusChanged, cooldownChanged;

    $mmmPlayerEffectStage(net.minecraft.server.level.ServerPlayer player, String action, PlayerEffectPlan plan) {
        this.player = player;
        this.action = action;
        this.plan = plan;
        this.server = player.level().getServer();
        this.key = new $mmmCooldownKey(player.getUUID(), action);
    }

    boolean apply() {
        // Same server tick as inventory commit; no deferred work can escape
        // the participant. Check all prerequisites before changing anything.
        if (player.level().getServer() != server || !playerEffectsReady(player, action, plan)) return false;
        long now = $mmmPlayerClock(player);
        long deadline = Math.addExact(now, (long) plan.cooldown());
        var food = player.getFoodData();
        oldFood = food.getFoodLevel();
        oldSaturation = food.getSaturationLevel();
        if (!plan.status().isEmpty()) {
            holder = $mmmEffectHolder(plan.status());
            oldEffect = player.getEffect(holder);
        }
        if (plan.food() != 0) {
            foodChanged = true;
            int value = Math.max(0, Math.min(20, oldFood + plan.food()));
            food.setFoodLevel(value);
            food.setSaturation(Math.min(oldSaturation, value));
        }
        if (holder != null && !$mmmSufficientEffect(oldEffect, plan)) {
            // Do not mutate the previous native instance. Preserve its
            // complete hidden chain as the fallback of the replacement.
            var next = new net.minecraft.world.effect.MobEffectInstance(holder,
                plan.duration(), plan.amplifier(), false, true, true, oldEffect);
            statusChanged = true;
            player.forceAddEffect(next, null);
            if (!$mmmSufficientEffect(player.getEffect(holder), plan)) return false;
        }
        if (plan.cooldown() > 0) {
            var map = $mmmCooldowns.computeIfAbsent(server, ignored -> new java.util.HashMap<>());
            map.entrySet().removeIf(entry -> entry.getValue() <= now && !entry.getKey().equals(key));
            oldDeadline = map.get(key);
            cooldownChanged = true;
            map.put(key, deadline);
        }
        return true;
    }

    void rollback() {
        try {
            if (cooldownChanged) {
                var map = $mmmCooldowns.get(server);
                if (oldDeadline == null) map.remove(key);
                else map.put(key, oldDeadline);
            }
        } finally {
            try {
                if (statusChanged) {
                    player.removeEffect(holder);
                    if (oldEffect != null) player.forceAddEffect(oldEffect, null);
                }
            } finally {
                if (foodChanged) {
                    var food = player.getFoodData();
                    food.setFoodLevel(oldFood);
                    food.setSaturation(oldSaturation);
                }
            }
        }
    }
}

public static boolean stagePlayerEffects(String action, PlayerEffectPlan plan) {
    var t = $mmmOpenInventory();
    if (t.failed || t.playerEffects != null || !playerEffectsReady(t.player, action, plan))
        return t.reject();
    t.playerEffects = new $mmmPlayerEffectStage(t.player, action, plan);
    return true;
}
'''
