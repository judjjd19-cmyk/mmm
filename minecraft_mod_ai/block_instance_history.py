"""Persist sampled activation history on the actual registered block instance.

Only stable scalar values and explicitly typed scalar memberships are encodable.
The host owns the storage and the transition key; model source cannot select a
process-local cache as a substitute for persistent instance history.
"""
from __future__ import annotations

import hashlib
import json
import re

HISTORY_REGISTRY_MEMBERS = '''    private static GeneratedBlockEntity instanceHistoryOwner(BlockEntity owner, String key) {
        if (!(owner instanceof GeneratedBlockEntity instance)
                || key == null || !key.matches("[a-f0-9]{64}")) {
            throw new IllegalArgumentException("Invalid sampled instance history owner");
        }
        return instance;
    }

    public static String readInstanceHistory(BlockEntity owner, String key) {
        return instanceHistoryOwner(owner, key).mmmInstanceHistory.get(key);
    }

    public static void writeInstanceHistory(BlockEntity owner, String key, String value) {
        GeneratedBlockEntity instance = instanceHistoryOwner(owner, key);
        java.util.Objects.requireNonNull(value);
        if (!java.util.Objects.equals(instance.mmmInstanceHistory.put(key, value), value)) {
            instance.setChanged();
        }
    }

    public static void clearInstanceHistory(BlockEntity owner, String key) {
        GeneratedBlockEntity instance = instanceHistoryOwner(owner, key);
        if (instance.mmmInstanceHistory.remove(key) != null) instance.setChanged();
    }

    public static String snapshotInstanceValue(Object value) {
        if (value == null) return "N";
        if (value instanceof Boolean || value instanceof Byte || value instanceof Short
                || value instanceof Character || value instanceof Integer || value instanceof Long
                || value instanceof Float || value instanceof Double || value instanceof String
                || value instanceof java.util.UUID) {
            return "V" + value.getClass().getName() + ":" + value;
        }
        throw new IllegalArgumentException("Unstable sampled instance value");
    }

    public static String snapshotInstanceMembers(java.util.Collection<?> values, boolean unordered) {
        if (values == null) return "N";
        java.util.List<String> encoded = new java.util.ArrayList<>();
        for (Object value : values) encoded.add(snapshotInstanceValue(value));
        if (unordered) java.util.Collections.sort(encoded);
        StringBuilder result = new StringBuilder(unordered ? "S" : "L");
        for (String value : encoded) result.append(value.length()).append(':').append(value);
        return result.toString();
    }

'''

HISTORY_ENTITY_MEMBERS = '''        private static final com.mojang.serialization.Codec<java.util.Map<String, String>> MMM_INSTANCE_HISTORY_CODEC =
                com.mojang.serialization.Codec.unboundedMap(com.mojang.serialization.Codec.STRING,
                                                            com.mojang.serialization.Codec.STRING);
        private final java.util.Map<String, String> mmmInstanceHistory = new java.util.HashMap<>();

'''
HISTORY_SAVE = '            output.store("mmmInstanceHistory", MMM_INSTANCE_HISTORY_CODEC, mmmInstanceHistory);\n'
HISTORY_LOAD = '''            mmmInstanceHistory.clear();
            mmmInstanceHistory.putAll(input.read("mmmInstanceHistory", MMM_INSTANCE_HISTORY_CODEC)
                .orElse(java.util.Map.of()));
'''


def with_instance_history(entity_members):
    """Extend the same deterministic save/load hooks, never duplicate them."""
    source = HISTORY_ENTITY_MEMBERS + entity_members
    for anchor, body in (("            super.saveAdditional(output);\n", HISTORY_SAVE),
                         ("            super.loadAdditional(input);\n", HISTORY_LOAD)):
        if source.count(anchor) != 1:
            raise ValueError("BLOCK_INSTANCE_HISTORY_PERSISTENCE_MOLD_DRIFT")
        source = source.replace(anchor, anchor + body, 1)
    return source


def history_contract(behavior, event, activation, runtime_inputs):
    # Version the semantic contract; unrelated generated source changes do not
    # reset history, but a change to the observation, trigger or effects does.
    identity = {"schema": "mmm/block-instance-history-v1", "behavior": behavior,
                "event": {key: event.get(key) for key in ("event_id", "block_id", "parameters")},
                "activation": activation, "runtime_inputs": runtime_inputs}
    key = hashlib.sha256(json.dumps(identity, sort_keys=True, ensure_ascii=False,
                                    allow_nan=False, separators=(",", ":")).encode()).hexdigest()
    return {"registry": event["event_owner"], "key": key}


def instance_access(storage, owner):
    """Only validated host-generated registry and history IDs enter Java."""
    registry, key = storage["registry"], storage["key"]
    if (not re.fullmatch(r"[A-Za-z_$][A-Za-z0-9_$]*(?:\.[A-Za-z_$][A-Za-z0-9_$]*)+", registry)
            or not re.fullmatch(r"[a-f0-9]{64}", key)
            or not re.fullmatch(r"[A-Za-z_$][A-Za-z0-9_$]*", owner)):
        raise ValueError("BLOCK_INSTANCE_HISTORY_IDENTITY_INVALID")
    args = owner + ', "' + key + '"'
    return (f"{registry}.readInstanceHistory({args})",
            f"{registry}.writeInstanceHistory({args}, ",
            f"{registry}.clearInstanceHistory({args})")


def _attempt_access(plan, owner):
    """Separate uncertainty from the last committed observation."""
    storage = plan.get("instance_history")
    if not storage:
        return None
    key = hashlib.sha256(("mmm/block-instance-attempt-v1:" + storage["key"]).encode()).hexdigest()
    return instance_access({**storage, "key": key}, owner)


def instance_attempt_guard(plan, owner):
    attempt = _attempt_access(plan, owner)
    return f"if ({attempt[0]} != null) return;" if attempt else ""


def render_instance_attempt(plan, *, owner, action, commit, after_success=""):
    """Persist in-flight before external effects; never replay an uncertain attempt.

    A normal false receipt retains the existing clean-rejection retry contract.
    An exception (including completion publication failure) leaves a durable
    pending marker. This is not rollback of external Minecraft mutations or a
    disk-flush guarantee. Recovery must reconcile the actual game state.
    """
    attempt = _attempt_access(plan, owner)
    if not attempt:
        raise ValueError("BLOCK_INSTANCE_ATTEMPT_STORAGE_REQUIRED")
    _, write, clear = attempt
    return [
        f'{write}"pending");',
        f"if ({action}) {{",
        *("    " + line for line in after_success.splitlines()),
        f"    {commit};",
        "}",
        f"{clear};",
    ]
