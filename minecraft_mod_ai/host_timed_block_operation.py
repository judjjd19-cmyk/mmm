"""Host-owned delayed item operation for a materialized placed block entity.

A duration is not an event. This backend owns an actual persisted pending
record, a server ticker, and a typed completion event. The caller must wire
an original start effect and the matching completion effect before the source
can be accepted; compilation still is not a gameplay receipt.
"""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

from .block_instance_tick_abi import TICKER_MEMBER, extend_instance_sampling
from .block_instance_history import with_instance_history

MARKER = "// MMM:HOST_TIMED_BLOCK_OPERATION_V1"
EVENT = "TIMED_OPERATION_FINISHED"
PARAMETERS = ["net.minecraft.server.level.ServerLevel", "net.minecraft.core.BlockPos",
              "net.minecraft.server.level.ServerPlayer", "net.minecraft.world.item.ItemStack",
              "java.lang.String"]
_DURATION = re.compile(r"(?<![\w.])([1-9][0-9]*)\s*[- ]?\s*(ticks?|seconds?)\b", re.I)
_TIMER = re.compile(r"\b(?:timer|countdown|deadline|delay)\b", re.I)
_FINISH = re.compile(r"\b(?:completes?|completed|expires?|elapsed|finishes?)\b", re.I)
_START = re.compile(r"\b(?:starts?|started|begins?|initiates?|arms?|schedules?)\b", re.I)

# All values are supplied by the admitted behavior, not a default recipe.
REGISTRY_MEMBERS = '''    // MMM:HOST_TIMED_BLOCK_OPERATION_V1
    @FunctionalInterface
    public interface TimedOperationListener {
        boolean finished(net.minecraft.server.level.ServerLevel level,
                         BlockPos pos, net.minecraft.server.level.ServerPlayer player,
                         net.minecraft.world.item.ItemStack payload, String operation);
    }

    public static final net.fabricmc.fabric.api.event.Event<TimedOperationListener> TIMED_OPERATION_FINISHED =
        net.fabricmc.fabric.api.event.EventFactory.createArrayBacked(
            TimedOperationListener.class, listeners -> (level, pos, player, payload, operation) -> {
                for (TimedOperationListener listener : listeners) {
                    if (listener.finished(level, pos, player, payload, operation)) return true;
                }
                return false;
            });

    private static final class TimedStart {
        GeneratedBlockEntity entity;
        net.minecraft.server.level.ServerLevel level;
        net.minecraft.server.level.ServerPlayer player;
        net.minecraft.world.item.ItemStack payload;
        String operation;
        long dueTick;
    }
    private static final ThreadLocal<TimedStart> mmmTimedStart = new ThreadLocal<>();

    public static boolean runTimedOperationStart(java.util.function.BooleanSupplier effect) {
        if (mmmTimedStart.get() != null) throw new IllegalStateException("Nested timed operation start");
        TimedStart reservation = new TimedStart();
        mmmTimedStart.set(reservation);
        try {
            if (!effect.getAsBoolean() || reservation.entity == null) return false;
            if (reservation.level.getBlockEntity(reservation.entity.getBlockPos()) != reservation.entity) return false;
            return reservation.entity.commitTimedOperation(reservation.level, reservation.player,
                reservation.payload, reservation.operation, reservation.dueTick);
        } finally {
            mmmTimedStart.remove();
        }
    }

    public static boolean beginTimedOperation(net.minecraft.world.level.Level level, BlockPos pos,
            net.minecraft.world.entity.player.Player actor, net.minecraft.world.item.ItemStack payload,
            String operation, int ticks) {
        if (!(level instanceof net.minecraft.server.level.ServerLevel serverLevel)
                || !(actor instanceof net.minecraft.server.level.ServerPlayer player)
                || pos == null || payload == null || payload.isEmpty()
                || operation == null || operation.isBlank() || ticks <= 0) return false;
        TimedStart reservation = mmmTimedStart.get();
        if (reservation == null || reservation.entity != null) return false;
        if (!(serverLevel.getBlockEntity(pos) instanceof GeneratedBlockEntity entity)
                || entity.mmmDueTick >= 0 || entity.mmmCompleting) return false;
        // Use absolute world game time: unloaded chunks do not pause this
        // timer, and time while the server is stopped does not count.
        long now = serverLevel.getGameTime();
        if (now < 0 || now > Long.MAX_VALUE - (long) ticks) return false;
        var captured = payload.copy();
        reservation.entity = entity;
        reservation.level = serverLevel;
        reservation.player = player;
        reservation.payload = captured;
        reservation.operation = operation;
        reservation.dueTick = now + (long) ticks;
        return true;
    }

    public static boolean isTimedOperationPending(net.minecraft.world.level.Level level, BlockPos pos) {
        return level instanceof net.minecraft.server.level.ServerLevel serverLevel
            && serverLevel.getBlockEntity(pos) instanceof GeneratedBlockEntity entity
            && entity.mmmDueTick >= 0;
    }

'''
ENTITY_MEMBERS = '''        private long mmmDueTick = -1L;
        private String mmmOperation = "";
        private java.util.UUID mmmActor;
        private net.minecraft.world.item.ItemStack mmmPayload = net.minecraft.world.item.ItemStack.EMPTY;
        private boolean mmmCompleting;

        private boolean commitTimedOperation(net.minecraft.server.level.ServerLevel level,
                net.minecraft.server.level.ServerPlayer player, net.minecraft.world.item.ItemStack payload,
                String operation, long dueTick) {
            if (mmmDueTick >= 0 || mmmCompleting || dueTick < 0) return false;
            // Precompute potentially failing values before publishing fields.
            var actor = player.getUUID();
            var captured = payload.copy();
            mmmDueTick = dueTick;
            mmmOperation = operation;
            mmmActor = actor;
            mmmPayload = captured;
            setChanged();
            return true;
        }

        private static void tickTimedOperation(net.minecraft.world.level.Level level, BlockPos pos,
                BlockState state, GeneratedBlockEntity entity) {
            if (!(level instanceof net.minecraft.server.level.ServerLevel serverLevel)
                    || entity.mmmDueTick < 0 || entity.mmmCompleting
                    || serverLevel.getGameTime() < entity.mmmDueTick || entity.mmmActor == null) return;
            var player = serverLevel.getServer().getPlayerList().getPlayer(entity.mmmActor);
            if (player == null) return;
            // Do not retry a partially executed effect on an exception. Preserve
            // the in-flight state for explicit recovery rather than duplicate it.
            entity.mmmCompleting = true;
            entity.setChanged();
            if (TIMED_OPERATION_FINISHED.invoker().finished(serverLevel, pos, player,
                    entity.mmmPayload.copy(), entity.mmmOperation)) {
                entity.mmmDueTick = -1L;
                entity.mmmOperation = "";
                entity.mmmActor = null;
                entity.mmmPayload = net.minecraft.world.item.ItemStack.EMPTY;
                entity.mmmCompleting = false;
                entity.setChanged();
            }
            // A false receipt may follow a partial mutation. Keep it frozen
            // for explicit recovery instead of risking duplicate delivery.
        }

        @Override
        protected void saveAdditional(net.minecraft.world.level.storage.ValueOutput output) {
            super.saveAdditional(output);
            output.putLong("mmmDueTick", mmmDueTick);
            output.putString("mmmOperation", mmmOperation);
            output.putBoolean("mmmCompleting", mmmCompleting);
            if (mmmActor != null) output.putString("mmmActor", mmmActor.toString());
            if (!mmmPayload.isEmpty()) output.store("mmmPayload", net.minecraft.world.item.ItemStack.CODEC, mmmPayload);
        }

        @Override
        protected void loadAdditional(net.minecraft.world.level.storage.ValueInput input) {
            super.loadAdditional(input);
            mmmDueTick = input.getLongOr("mmmDueTick", -1L);
            mmmOperation = input.getStringOr("mmmOperation", "");
            mmmCompleting = input.getBooleanOr("mmmCompleting", false);
            String actor = input.getStringOr("mmmActor", "");
            mmmActor = actor.isEmpty() ? null : java.util.UUID.fromString(actor);
            mmmPayload = input.read("mmmPayload", net.minecraft.world.item.ItemStack.CODEC)
                .orElse(net.minecraft.world.item.ItemStack.EMPTY);
            if (mmmDueTick >= 0 && (mmmActor == null || mmmOperation.isBlank() || mmmPayload.isEmpty())) {
                throw new IllegalStateException("Invalid persisted timed operation");
            }
        }

'''


ENTITY_MEMBERS = with_instance_history(ENTITY_MEMBERS)


def extend_timed_block_entity(source):
    """Add a dormant capability only to the actual bound block's factory."""
    anchors = (("    @Override\n    public void onInitialize()", REGISTRY_MEMBERS),
               ("        public GeneratedBlockEntity(BlockPos pos, BlockState state)", ENTITY_MEMBERS))
    for anchor, content in anchors:
        if source.count(anchor) != 1:
            raise ValueError("TIMED_BLOCK_ENTITY_MOLD_DRIFT")
        source = source.replace(anchor, content + anchor, 1)
    return source


def extend_bound_instance_lifecycle(source, count):
    return extend_instance_sampling(extend_timed_block_entity(source), count, timed=True)


def duration_ticks(text):
    matches = {int(n) * (20 if unit.lower().startswith("second") else 1)
               for n, unit in _DURATION.findall(str(text or ""))}
    return next(iter(matches)) if len(matches) == 1 and max(matches) <= 2147483647 else None


def completion_duration(behavior):
    """Admit explicit completion triggers, never a timer guard on player use."""
    trigger = str(behavior.get("trigger") or "")
    if behavior.get("event_binding") or behavior.get("source_site_ref"):
        return None
    primary = re.split(r"[;\n]", trigger, maxsplit=1)[0]
    timer, finish = _TIMER.search(primary), _FINISH.search(primary)
    # This implementation owns persisted item payloads on placed block entities.
    # Other timer types remain independent source work, not silently rerouted.
    owner_text = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", primary)
    if (not timer or not finish or not re.search(r"\bblock\s+entity\b", owner_text, re.I)
            or not re.search(r"\b(?:items?|stacks?)\b", str(behavior.get("effects") or ""), re.I)):
        return None
    if re.search(r"\b(?:player|user)\s+(?:right|left|click|use|appl|interact|press|select|break|place|harvest)\w*", primary[:timer.start()], re.I):
        return None
    from .source_occurrence_integrity import occurrence_family
    if occurrence_family(behavior) is not None:
        return None
    return duration_ticks(primary)


def start_candidates(behavior, behaviors, ticks):
    if not behavior.get("requirement_id"):
        return []
    return [row for row in behaviors if row["behavior_id"] != behavior["behavior_id"]
            and row.get("requirement_id") == behavior.get("requirement_id")
            and any(_TIMER.search(clause) and _START.search(clause)
                    and duration_ticks(clause) == ticks
                    for clause in re.split(r"[.;\n]", str(row.get("effects") or "")))]


def _timer_owner_contract(context, page, path, source):
    # Validate the COMPLETE deterministic mold, not an isolated marker.
    package, _, cls = path.removeprefix("src/main/java/").removesuffix(".java").replace("/", ".").rpartition(".")
    match = re.search(r'Identifier\.fromNamespaceAndPath\("([a-z0-9_.-]+)", "([a-z0-9_.-]+)"\)', source)
    bound = re.findall(r'Bound block was not registered: ([a-z0-9_.-]+):([a-z0-9_.-]+)"', source)
    registry = re.search(r'\n        ([\w.]+)\.initialize\(\);\n        if \(BLOCK(?:_[0-9]+)? == null\)', source)
    if not match or not bound or any(match[1] != namespace for namespace, _ in bound):
        return None
    from .host_block_entity_shell import basic_block_entity_candidate_contract
    version = str(context.get("target", {}).get("minecraft_version") or "26.2")
    expected = basic_block_entity_candidate_contract(package_name=package, class_name=cls,
        mod_id=match[1], subject=match[2], minecraft_version=version,
        bound_block_subject=bound[0][1] if len(bound) == 1 else None,
        bound_block_subjects=tuple(subject for _, subject in bound) if len(bound) > 1 else (),
        bound_registry_owner=registry[1] if registry else None)
    if expected["render_mold"] != source:
        return None
    owner = package + "." + cls
    return {"owner": owner, "path": path, "sha256": page["source_sha256"],
                     **({"block_id": bound[0][0] + ":" + bound[0][1]} if len(bound) == 1 else
                        {"block_ids": [namespace + ":" + subject for namespace, subject in bound]}),
                     "entity_id": match[2]}


def materialized_timer_owners(context):
    """Read only hash-bound actual prerequisite files and the exact host mold."""
    if not context.get("project_root"):
        return {}
    root = Path(context["project_root"]).resolve()
    result = {}
    for page in context.get("host_verified_prerequisite_api", ()):
        path = page.get("path", "")
        if page.get("authority") != "materialized_prerequisite_declarations" or not path.startswith("src/main/java/"):
            continue
        file = (root / path).resolve()
        if root not in file.parents or not file.is_file() or file.suffix != ".java":
            continue
        raw = file.read_bytes()
        if hashlib.sha256(raw).hexdigest() != page.get("source_sha256"):
            continue
        source = raw.decode("utf-8")
        if not all(source.count(part) == 1 for part in (REGISTRY_MEMBERS, ENTITY_MEMBERS, TICKER_MEMBER)):
            continue
        contract = _timer_owner_contract(context, page, path, source)
        if contract is not None:
            result[contract["owner"]] = contract
    return result


def plan_timed_operations(router, behaviors, context, *, side):
    if side != "COMMON":
        return {}
    timed = [(row, completion_duration(row)) for row in behaviors]
    if not any(ticks for _, ticks in timed):
        return {}
    owners = materialized_timer_owners(context)
    result = {}
    for row, ticks in timed:
        if ticks is None:
            continue
        starts = start_candidates(row, behaviors, ticks)
        if not owners or not starts:
            raise ValueError("TIMED_OPERATION_START_OR_MATERIALIZED_OWNER_REQUIRED: " + row["behavior_id"])
        choices = [{"owner": owner, "start": start["behavior_id"]}
                   for owner in sorted(owners) for start in starts]
        schema = {"type": "object", "properties": {"choice": {"type": "integer", "enum": [-1, *range(len(choices))]}},
                  "required": ["choice"], "additionalProperties": False}
        from .fixed_template_generation import _validate_native_arguments
        answer = router.generate_structured_data("planner", [
            {"role": "system", "content": "Bind the original timed completion to the actual placed block entity and same-feature start effect. Choose a pair only if the start resolves an item payload for the real player and arms this exact timer. Do not substitute an unrelated block or a periodic global event. Choose -1 if no exact pair exists."},
            {"role": "user", "content": json.dumps({"completion": row, "ticks": ticks,
                "starts": starts, "owners": owners, "choices": choices}, ensure_ascii=False)}],
            data_name="bind_timed_block_operation_" + row["behavior_id"], parameters=schema)
        index = _validate_native_arguments(answer, schema)["choice"]
        if index == -1:
            raise ValueError("TIMED_OPERATION_OWNER_UNRESOLVED: " + row["behavior_id"])
        choice = choices[index]
        result[row["behavior_id"]] = {**owners[choice["owner"]], "start": choice["start"],
                                     "completion": row["behavior_id"], "ticks": ticks}
    starts = [plan["start"] for plan in result.values()]
    if len(starts) != len(set(starts)):
        raise ValueError("TIMED_OPERATION_START_AMBIGUOUS")
    # Registration proof is keyed by the event field inside one feature.
    # A second completion on the same owner needs a separate routing contract.
    if len({plan["owner"] for plan in result.values()}) != len(result):
        raise ValueError("TIMED_OPERATION_OWNER_AMBIGUOUS")
    return result


def timed_callback(plan):
    owner = plan["owner"]
    return {"event_id": owner + "#" + EVENT, "event_owner": owner, "event_field": EVENT,
            "event_interface": owner + ".TimedOperationListener", "method": "finished",
            "parameters": PARAMETERS, "return_type": "boolean", "throws": [], "type_parameters": [],
            "behavior_id": plan["completion"], "provenance": "host_timed_block_operation",
            "producer_source_paths": [plan["path"]], "operation": plan["completion"]}


def operation_instruction(plan, *, start, predicate=False):
    if predicate:
        if start:
            return ("Test the original input validation and exact placed block, including that "
                    + plan["owner"] + ".isTimedOperationPending(level, pos) is false. Never arm or consume here.")
        return "The host has already checked the exact timer identity and deadline; do not recheck start-only conditions."
    if start:
        return ("The delayed output is owned by the separate timer completion. Validate all inputs, "
                "resolve the actual item payload, and use " + plan["owner"] + ".beginTimedOperation(level, pos, actor, payload, "
                + json.dumps(plan["completion"]) + ", " + str(plan["ticks"]) + "). "
                "Use its boolean result to guard every consumption/mutation. The host commits the reservation "
                "only after the effect succeeds; if it returns false, do not consume ingredients. Never award the delayed output here. "
                "Do not create a second timer or use a global clock as the station state.")
    return ("The verified callback fires only after the saved per-block deadline. Use its actual ServerPlayer, "
            "BlockPos and captured ItemStack payload. Deliver the exact payload once; do not re-resolve "
            "the recipe, consume inputs a second time, or start another timer. Do not recheck a start-only guard.")


def verify_timed_operation_wiring(source, behaviors, context):
    """Reconstruct timer receipts from actual source, including checkpoint replay.

    A listener without a matching reachable start call, or a completion that
    ignores the captured item/player, is incomplete source work.
    """
    timed = [(row, completion_duration(row)) for row in behaviors]
    if not any(ticks for _, ticks in timed):
        return []
    from .java_region_parser import _parse, _name, _text
    from .source_runtime_values import _reachable_handler_nodes
    from .host_source_callback_values import verify_callback_value_uses
    from .first_pass_java_declarations import callback_parameter_metadata
    from .feature_registration_proof import _reachable_registration_calls
    raw, tree = _parse(source)
    outer = next(node for node in tree.named_children if node.type == "class_declaration")
    methods = {_name(node, raw): node for node in outer.child_by_field_name("body").named_children
               if node.type == "method_declaration"}
    owners = materialized_timer_owners(context)
    result = []
    for row, ticks in timed:
        if ticks is None:
            continue
        identity = row["behavior_id"]
        suffix = hashlib.sha256(identity.encode()).hexdigest()[:20]
        handler, registrar, effect = (methods.get(prefix + suffix) for prefix in (
            "handleBehavior", "registerBehavior", "applyBehavior"))
        if handler is None or registrar is None or effect is None:
            raise ValueError("TIMED_OPERATION_HANDLER_REQUIRED: " + identity)
        calls = _reachable_registration_calls(_text(raw, registrar.child_by_field_name("body"))[1:-1])
        matches = [owner for owner in owners if owner + "." + EVENT + ".register(this::handleBehavior" + suffix + ")" in calls]
        if len(matches) != 1:
            raise ValueError("TIMED_OPERATION_VERIFIED_OWNER_REQUIRED: " + identity)
        owner = matches[0]
        plan = {**owners[owner], "completion": identity, "ticks": ticks}
        event = timed_callback(plan)
        names = callback_parameter_metadata(event)
        body = handler.child_by_field_name("body")
        first = body.named_children[0] if body.named_children else None
        guard = f'if(!{json.dumps(identity)}.equals({names[4]["name"]}))returnfalse;'
        if first is None or re.sub(r"\s+", "", _text(raw, first)) != guard:
            raise ValueError("TIMED_OPERATION_DISPATCH_IDENTITY_REQUIRED: " + identity)
        starts = start_candidates(row, behaviors, ticks)
        admitted = []
        for start in starts:
            start_suffix = hashlib.sha256(start["behavior_id"].encode()).hexdigest()[:20]
            method = methods.get("applyBehavior" + start_suffix)
            if method is None:
                continue
            body = method.child_by_field_name("body")
            for node in _reachable_handler_nodes(raw, body):
                if node.type != "method_invocation":
                    continue
                receiver, member = node.child_by_field_name("object"), node.child_by_field_name("name")
                if receiver is None or member is None or _text(raw, member) != "beginTimedOperation":
                    continue
                if _text(raw, receiver) != owner:
                    # A short class name is valid only under an exact import.
                    if (_text(raw, receiver) != owner.rsplit(".", 1)[-1]
                            or "import " + owner + ";" not in source):
                        continue
                args = node.child_by_field_name("arguments").named_children
                if len(args) == 6 and _text(raw, args[4]) == json.dumps(identity) and _text(raw, args[5]) == str(ticks):
                    admitted.append(start["behavior_id"])
        if len(admitted) != 1:
            raise ValueError("TIMED_OPERATION_START_NOT_WIRED: " + identity)
        start_suffix = hashlib.sha256(admitted[0].encode()).hexdigest()[:20]
        start_handler = methods.get("handleBehavior" + start_suffix)
        if start_handler is None:
            raise ValueError("TIMED_OPERATION_START_HANDLER_REQUIRED: " + identity)
        wrapped = [node for node in _reachable_handler_nodes(raw, start_handler.child_by_field_name("body"))
                   if node.type == "method_invocation" and re.sub(r"\s+", "", _text(raw, node)).startswith(
                       owner + ".runTimedOperationStart(()->this.applyBehavior" + start_suffix + "(")]
        if len(wrapped) != 1:
            raise ValueError("TIMED_OPERATION_START_TRANSACTION_REQUIRED: " + identity)
        verify_callback_value_uses(row, [{"name": names[index]["name"], "observation": label}
            for index, label in ((2, "actual initiating player"), (3, "captured timer payload"))], [_text(raw, effect)])
        result.append(event)
    return result


def registered_block_runtime_events(source, behaviors, context, spec, source_context):
    from .block_instance_sampling_plan import BINDING
    from .block_instance_sampling_runtime import materialized_sampling_events
    bindings = spec.get("bindings", {})
    if not (bindings.get(BINDING) or any(completion_duration(row) is not None for row in behaviors)):
        return []
    from .host_prerequisite_api import read_prerequisite_apis
    verified = {**context, "host_verified_prerequisite_api": read_prerequisite_apis(
        context, target_path=spec["target_path"], source_context=source_context)}
    return [*verify_timed_operation_wiring(source, behaviors, verified),
            *materialized_sampling_events(bindings, behaviors, materialized_timer_owners(verified)).values()]
