"""Persistent, physical block-instance state transport.

The canonical state runtime supplies type/default/invariant authority. Its
position-keyed map is only a synchronous staging area for explicitly bound
fields; durable values live in the actual block entity. No reflection,
global position cache or model-authored state ownership is used.
"""
from __future__ import annotations

import json
import re

IDENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,127}")
TYPES = frozenset({"boolean", "int", "long", "double", "string"})

ENTITY_MEMBERS = """        private java.util.UUID mmmPlacementActor;
        private final java.util.Map<String, String> mmmPlacedState = new java.util.HashMap<>();
"""
SAVE = """            output.store("mmmPlacedState", MMM_INSTANCE_HISTORY_CODEC, mmmPlacedState);
            if (mmmPlacementActor != null)
                output.store("mmmPlacementActor", com.mojang.serialization.Codec.STRING, mmmPlacementActor.toString());
"""
LOAD = """            mmmPlacementActor = null;
            input.read("mmmPlacementActor", com.mojang.serialization.Codec.STRING).ifPresent(text -> {
                if (text.length() == 36) {
                    try {
                        java.util.UUID id = java.util.UUID.fromString(text);
                        if (id.toString().equals(text)) mmmPlacementActor = id;
                    } catch (IllegalArgumentException invalid) {
                        // Corrupt or legacy data never authorizes another player.
                    }
                }
            });
            mmmPlacedState.clear();
            mmmPlacedState.putAll(input.read("mmmPlacedState", MMM_INSTANCE_HISTORY_CODEC)
                .orElse(java.util.Map.of()));
"""


ACTOR_MEMBERS = """    public static java.util.UUID placementActor(BlockEntity owner) {
        if (!(owner instanceof GeneratedBlockEntity instance) || instance.isRemoved()) return null;
        return instance.mmmPlacementActor;
    }

    public static java.util.function.BiConsumer<BlockEntity, java.util.Map<String, String>>
            createdStateCommit(java.util.UUID actor) {
        java.util.Objects.requireNonNull(actor);
        return (owner, values) -> {
            if (!(owner instanceof GeneratedBlockEntity instance) || instance.isRemoved()
                    || instance.mmmPlacementActor != null)
                throw new IllegalStateException("Invalid placement actor assignment");
            commitPlacedState(instance, values);
            instance.mmmPlacementActor = actor;
            instance.setChanged();
        };
    }

"""


def registry_members(count):
    if type(count) is not int or count < 1:
        raise ValueError("PLACED_STATE_HOST_COUNT_INVALID")
    fields = ["BLOCK"] if count == 1 else ["BLOCK_" + str(i) for i in range(count)]
    guard = " && ".join("actual != " + field for field in fields)
    return """    // MMM:PLACED_INSTANCE_STATE_OWNER_V1
    public static BlockEntity placedStateOwner(net.minecraft.world.level.Level level, BlockPos pos) {
        if (!(level instanceof net.minecraft.server.level.ServerLevel serverLevel) || pos == null) return null;
        BlockEntity owner = serverLevel.getBlockEntity(pos);
        if (!(owner instanceof GeneratedBlockEntity instance) || !pos.equals(instance.getBlockPos())) return null;
        Block actual = serverLevel.getBlockState(pos).getBlock();
        if (""" + guard + """) return null;
        return instance;
    }

    // This boundary is limited to host-owned block instances. It restores
    // the exact target block and complete block-entity metadata if a later
    // checked operation rejects the transaction. It never claims to roll
    // back arbitrary external mod callbacks or unrelated world positions.
    public static boolean runPlacedWorldSnapshot(net.minecraft.server.level.ServerLevel level,
            BlockPos pos, String mode, java.util.function.BooleanSupplier operation) {
        if (level == null || pos == null || !java.util.Set.of("create", "update", "remove").contains(mode))
            return false;
        BlockState before = level.getBlockState(pos);
        BlockEntity oldEntity = level.getBlockEntity(pos);
        if (oldEntity != null && placedStateOwner(level, pos) != oldEntity) return false;
        if ("create".equals(mode) && (!before.canBeReplaced() || oldEntity != null)) return false;
        if (!"create".equals(mode) && oldEntity == null) return false;
        net.minecraft.nbt.CompoundTag saved = oldEntity == null ? null
                : oldEntity.saveWithFullMetadata(level.registryAccess());
        java.util.Map<String, String> previousValues = oldEntity == null ? java.util.Map.of()
                : snapshotPlacedState(oldEntity);
        boolean accepted = false;
        try {
            accepted = operation.getAsBoolean();
            return accepted;
        } finally {
            if (!accepted) {
                boolean replaced = level.getBlockState(pos) != before || level.getBlockEntity(pos) != oldEntity;
                if (replaced) {
                    // Suppress drops and unrelated replacement hooks during
                    // compensation. Existing non-host block entities cannot
                    // enter this reversible backend.
                    if (!level.setBlock(pos, before,
                            Block.UPDATE_CLIENTS | Block.UPDATE_SKIP_ALL_SIDEEFFECTS)
                            && level.getBlockState(pos) != before)
                        throw new IllegalStateException("PLACED_WORLD_ROLLBACK_FAILED");
                }
                if (saved != null && replaced) {
                    BlockEntity restored = placedStateOwner(level, pos);
                    if (restored == null) throw new IllegalStateException("PLACED_ENTITY_ROLLBACK_FAILED");
                    restored.loadWithComponents(net.minecraft.world.level.storage.TagValueInput.create(
                        net.minecraft.util.ProblemReporter.DISCARDING, level.registryAccess(), saved));
                    restored.setChanged();
                } else if (oldEntity != null && !snapshotPlacedState(oldEntity).equals(previousValues)) {
                    // Do not erase legitimate observation history recorded
                    // on a false predicate when the physical owner survived.
                    commitPlacedState(oldEntity, previousValues);
                }
            }
        }
    }

    // Native AFTER callbacks carry a detached owner. Minecraft already
    // removed the block. Only the explicitly bound substrate is reversible.
    public static boolean runRemovedInstance(net.minecraft.server.level.ServerLevel level,
            BlockPos pos, BlockState oldState, BlockEntity oldEntity,
            boolean restoreSubstrate, java.util.function.BooleanSupplier operation) {
        if (level == null || pos == null || oldState == null
                || !(oldEntity instanceof GeneratedBlockEntity instance)
                || !pos.equals(instance.getBlockPos()) || level.getBlockEntity(pos) == oldEntity)
            return false;
        Block actual = oldState.getBlock();
        if (""" + guard + """) return false;
        BlockPos substrate = pos.below();
        BlockState previous = restoreSubstrate ? level.getBlockState(substrate) : null;
        if (restoreSubstrate && level.getBlockEntity(substrate) != null) return false;
        boolean accepted = false;
        try {
            accepted = operation.getAsBoolean();
            return accepted;
        } finally {
            if (!accepted && restoreSubstrate && level.getBlockState(substrate) != previous) {
                if (!level.setBlock(substrate, previous, Block.UPDATE_CLIENTS | Block.UPDATE_SKIP_ALL_SIDEEFFECTS)
                        && level.getBlockState(substrate) != previous)
                    throw new IllegalStateException("PLACED_SUBSTRATE_ROLLBACK_FAILED");
            }
        }
    }

    public static BlockState requirePlacedBlockState(BlockState state) {
        if (state == null) throw new IllegalArgumentException("Missing placed block state");
        Block actual = state.getBlock();
        if (""" + guard + """) throw new IllegalArgumentException("Unapproved placed block");
        return state;
    }

""" + ACTOR_MEMBERS + """    public static java.util.Map<String, String> snapshotPlacedState(BlockEntity owner) {
        if (!(owner instanceof GeneratedBlockEntity instance))
            throw new IllegalArgumentException("Invalid placed state owner");
        return java.util.Map.copyOf(instance.mmmPlacedState);
    }

    public static void commitPlacedState(BlockEntity owner, java.util.Map<String, String> values) {
        if (!(owner instanceof GeneratedBlockEntity instance))
            throw new IllegalArgumentException("Invalid placed state owner");
        java.util.Map<String, String> snapshot = java.util.Map.copyOf(values);
        for (String name : snapshot.keySet()) {
            if (!name.matches("[A-Za-z_][A-Za-z0-9_]{0,127}"))
                throw new IllegalArgumentException("Invalid placed state field");
        }
        if (!instance.mmmPlacedState.equals(snapshot)) {
            instance.mmmPlacedState.clear();
            instance.mmmPlacedState.putAll(snapshot);
            instance.setChanged();
        }
    }

"""


def validate_fields(fields, variables):
    if not isinstance(fields, (list, tuple)) or any(
            not isinstance(name, str) or not IDENT.fullmatch(name) for name in fields):
        raise ValueError("PLACED_STATE_FIELDS_INVALID")
    if len(fields) != len(set(fields)):
        raise ValueError("PLACED_STATE_FIELDS_DUPLICATE")
    declared = {row["name"]: row for row in variables}
    if any(name not in declared or declared[name].get("owner") != "block"
           or declared[name].get("type") not in TYPES for name in fields):
        raise ValueError("PLACED_STATE_DECLARATION_REQUIRED")
    return tuple(sorted(fields))


_RUNTIME = r'''// MMM:PLACED_INSTANCE_STATE_RUNTIME_V1
private static final java.util.Set<String> $mmmPlacedFields = java.util.Set.of(@FIELDS@);
private record $mmmPlacedBinding(String identity, java.util.Set<String> fields) {}
private static final ThreadLocal<$mmmPlacedBinding> $mmmPlacedActive = new ThreadLocal<>();

public static String activePlacedStateIdentity() {
    var binding = $mmmPlacedActive.get();
    return binding == null ? null : binding.identity();
}

private static void $mmmRequirePlacedBinding(String name, String identity) {
    if (!$mmmPlacedFields.contains(name)) return;
    var binding = $mmmPlacedActive.get();
    if (binding == null || !binding.fields().contains(name)
            || !binding.identity().equals(identity)) {
        throw new IllegalStateException("PLACED_STATE_LIVE_OWNER_REQUIRED: " + name);
    }
}

private static Object $mmmDecodePlaced(String name, String encoded) {
    String type = $mmmDeclaredTypes.get(name);
    if ("boolean".equals(type)) {
        if (!"true".equals(encoded) && !"false".equals(encoded))
            throw new IllegalArgumentException("Invalid placed boolean: " + name);
        return $mmmTypedValue(name, Boolean.valueOf(encoded));
    }
    return $mmmTypedValue(name, encoded);
}

public static synchronized <T> boolean runPlacedState(
        String identity, String mode, java.util.Set<String> fields,
        java.util.function.Supplier<T> locate,
        java.util.function.Function<T, java.util.Map<String, String>> snapshot,
        java.util.function.BiConsumer<T, java.util.Map<String, String>> commit,
        java.util.function.BooleanSupplier operation
) {
    if (identity == null || identity.isBlank() || fields == null || fields.isEmpty()
            || !$mmmPlacedFields.containsAll(fields)
            || !java.util.Set.of("create", "update", "remove", "after_remove").contains(mode)
            || $mmmPlacedActive.get() != null
            || Boolean.TRUE.equals($mmmInsideTransaction.get())) {
        throw new IllegalStateException("PLACED_STATE_TRANSACTION_INVALID");
    }
    fields = java.util.Set.copyOf(fields);
    T before = locate.get();
    if ("create".equals(mode) ? before != null : before == null) return false;
    var persisted = before == null ? java.util.Map.<String, String>of()
            : java.util.Map.copyOf(snapshot.apply(before));
    if (!fields.containsAll(persisted.keySet()))
        throw new IllegalStateException("PLACED_STATE_OWNER_FIELD_DRIFT");
    // Decode and validate the complete input before publishing any staging entry.
    var decoded = new java.util.HashMap<String, Object>();
    for (var entry : persisted.entrySet())
        decoded.put(entry.getKey(), $mmmDecodePlaced(entry.getKey(), entry.getValue()));
    for (String name : fields) {
        var values = $mmmScopedState.get(name);
        if (values != null && !values.isEmpty())
            throw new IllegalStateException("PLACED_STATE_DUPLICATE_STORAGE: " + name);
    }
    var previousGlobal = new java.util.HashMap<String, Object>($mmmState);
    var previousScoped = new java.util.HashMap<String, java.util.Map<String, Object>>();
    for (var entry : $mmmScopedState.entrySet())
        previousScoped.put(entry.getKey(), new java.util.HashMap<>(entry.getValue()));
    boolean committed = false;
    $mmmPlacedActive.set(new $mmmPlacedBinding(identity, fields));
    try {
        for (var entry : decoded.entrySet()) {
            $mmmScopedState.computeIfAbsent(entry.getKey(), key -> new java.util.HashMap<>())
                    .put(identity, entry.getValue());
        }
        // Defaults are already approved canonical declarations. A create
        // operation need not redundantly write every default-valued field.
        if ("create".equals(mode)) {
            for (String name : fields) {
                Object initial = $mmmState.get(name);
                if (initial != null) $mmmScopedState.computeIfAbsent(name, key -> new java.util.HashMap<>())
                        .put(identity, initial);
            }
        }
        boolean applied = operation.getAsBoolean();
        T after = locate.get();
        if (!applied) {
            if (after != before)
                throw new IllegalStateException("PLACED_STATE_NATIVE_EFFECT_WITHOUT_RECEIPT");
            return false;
        }
        boolean physical = switch (mode) {
            case "create" -> after != null && after != before;
            case "update" -> after == before;
            case "remove" -> after == null;
            case "after_remove" -> after == before;
            default -> false;
        };
        if (!physical) {
            // A state-only success cannot certify placement or removal. A
            // replacement during update is a real ownership violation.
            if (after != before)
                throw new IllegalStateException("PLACED_STATE_PHYSICAL_TRANSITION_DRIFT");
            return false;
        }
        if ("remove".equals(mode) || "after_remove".equals(mode)) {
            committed = true;
            return true;
        }
        var encoded = new java.util.HashMap<String, String>();
        for (String name : fields) {
            Object value = $mmmScopedState.getOrDefault(name, java.util.Map.of()).get(identity);
            if (value != null) encoded.put(name, String.valueOf(value));
        }
        if ("create".equals(mode) && !encoded.keySet().equals(fields))
            throw new IllegalStateException("PLACED_STATE_CREATE_FIELDS_MISSING");
        // Only the exact surviving/new owner gets the accepted typed values.
        commit.accept(after, java.util.Map.copyOf(encoded));
        committed = true;
        return true;
    } finally {
        if (!committed) {
            // Canonical state rollback only; external native effects must
            // have their own checked outcome/transaction contract.
            $mmmState.clear();
            $mmmState.putAll(previousGlobal);
            $mmmScopedState.clear();
            $mmmScopedState.putAll(previousScoped);
        }
        for (String name : fields) $mmmScopedState.remove(name);
        $mmmPlacedActive.remove();
    }
}
'''


def bind_state_runtime(body, fields, variables):
    """Instrument the canonical host mold, not a model-authored Java class."""
    fields = validate_fields(fields, variables)
    if not fields:
        return body
    anchors = (
        ('    return value.toString();\n}\n\npublic static synchronized Object exportState',
         '    $mmmRequirePlacedBinding(name, value.toString());\n'
         '    return value.toString();\n}\n\npublic static synchronized Object exportState'),
        ('public static synchronized Object exportState(String name) {\n',
         'public static synchronized Object exportState(String name) {\n'
         '    if ($mmmPlacedFields.contains(name)) throw new IllegalStateException("PLACED_STATE_EXPORT_FORBIDDEN");\n'),
        ('public static synchronized void importState(String name, Object value) {\n',
         'public static synchronized void importState(String name, Object value) {\n'
         '    if ($mmmPlacedFields.contains(name)) throw new IllegalStateException("PLACED_STATE_IMPORT_FORBIDDEN");\n'),
    )
    for old, new in anchors:
        if body.count(old) != 1:
            raise ValueError("PLACED_STATE_CANONICAL_MOLD_DRIFT")
        body = body.replace(old, new, 1)
    return body + "\n\n" + _RUNTIME.replace("@FIELDS@", ", ".join(json.dumps(name) for name in fields))
