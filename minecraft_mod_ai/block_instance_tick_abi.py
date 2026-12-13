"""Typed, placed-instance sampling ABI; no gameplay vocabulary or prompt routing."""
from __future__ import annotations

import re

from .block_instance_history import HISTORY_REGISTRY_MEMBERS

PROVENANCE = "host_block_instance_tick"
PARAMETERS = ["net.minecraft.world.level.block.entity.BlockEntity",
              "net.minecraft.server.level.ServerLevel", "net.minecraft.core.BlockPos",
              "net.minecraft.world.level.block.state.BlockState"]

TICKER_MEMBER = '''        @Override
        public <T extends BlockEntity> net.minecraft.world.level.block.entity.BlockEntityTicker<T> getTicker(
                net.minecraft.world.level.Level level, BlockState state, BlockEntityType<T> type) {
            if (!(level instanceof net.minecraft.server.level.ServerLevel)) return null;
            return createTickerHelper(type, TYPE, GeneratedBlockEntity::tickInstance);
        }

'''


def event_field(index, count):
    if not 0 <= index < count:
        raise ValueError("BLOCK_INSTANCE_TICK_HOST_INDEX_INVALID")
    return "INSTANCE_TICK" if count == 1 else "INSTANCE_TICK_" + str(index)


def is_block_instance_tick(event):
    owner = event.get("event_owner", "")
    field = event.get("event_field", "")
    return (event.get("provenance") == PROVENANCE
            and bool(re.fullmatch(r"INSTANCE_TICK(?:_[0-9]+|_ALL)?", field))
            and (field != "INSTANCE_TICK_ALL" or (
                isinstance(event.get("block_ids"), list) and len(event["block_ids"]) > 1
                and all(isinstance(value, str) and value for value in event["block_ids"])
                and event["block_ids"] == sorted(set(event["block_ids"]))))
            and event.get("event_id") == owner + "#" + field
            and event.get("event_interface") == owner + ".InstanceTickListener"
            and event.get("method") == "tick" and event.get("return_type") == "void"
            and list(event.get("parameters") or ()) == PARAMETERS)


def _registry_members(count):
    declarations = ", ".join(kind + " v" + str(i) for i, kind in enumerate(PARAMETERS))
    names = ", ".join("v" + str(i) for i in range(len(PARAMETERS)))
    source = f"    @FunctionalInterface\n    public interface InstanceTickListener {{\n        void tick({declarations});\n    }}\n\n"
    fields = [event_field(i, count) for i in range(count)]
    if count > 1:
        fields.append("INSTANCE_TICK_ALL")
    for field in fields:
        source += f'''    public static final net.fabricmc.fabric.api.event.Event<InstanceTickListener> {field} =
        net.fabricmc.fabric.api.event.EventFactory.createArrayBacked(
            InstanceTickListener.class, listeners -> ({names}) -> {{
                for (InstanceTickListener listener : listeners) listener.tick({names});
            }});

'''
    from .placed_instance_state_runtime import registry_members
    return source + HISTORY_REGISTRY_MEMBERS + registry_members(count)


def _instance_method(count, timed):
    invoke = "        private static void tickInstance(net.minecraft.world.level.Level level, BlockPos pos,\n                BlockState state, GeneratedBlockEntity entity) {\n"
    invoke += "            if (!(level instanceof net.minecraft.server.level.ServerLevel serverLevel)) return;\n"
    if timed:
        invoke += "            tickTimedOperation(level, pos, state, entity);\n"
    invoke += "            if (serverLevel.getBlockEntity(pos) != entity) return;\n            BlockState actual = serverLevel.getBlockState(pos);\n"
    for i in range(count):
        block = "BLOCK" if count == 1 else "BLOCK_" + str(i)
        invoke += (f"            if (actual.getBlock() == {block}) {{\n"
                   f"                {event_field(i, count)}.invoker().tick(entity, serverLevel, pos, actual);\n"
                   + ("                if (serverLevel.getBlockEntity(pos) != entity) return;\n"
                      "                actual = serverLevel.getBlockState(pos);\n"
                      f"                if (actual.getBlock() != {block}) return;\n"
                      "                INSTANCE_TICK_ALL.invoker().tick(entity, serverLevel, pos, actual);\n"
                      if count > 1 else "")
                   + "                return;\n            }\n")
    return invoke + "        }\n\n"


def extend_instance_sampling(source, count, *, timed):
    """Every registered host gets its own actual server callback, not a world scan."""
    anchors = (("    @Override\n    public void onInitialize()", _registry_members(count)),
               ("        @Override\n        public BlockEntity newBlockEntity", TICKER_MEMBER),
               ("        public GeneratedBlockEntity(BlockPos pos, BlockState state)",
                _instance_method(count, timed)))
    for anchor, content in anchors:
        if source.count(anchor) != 1:
            raise ValueError("BLOCK_INSTANCE_TICK_MOLD_DRIFT")
        source = source.replace(anchor, content + anchor, 1)
    return source
