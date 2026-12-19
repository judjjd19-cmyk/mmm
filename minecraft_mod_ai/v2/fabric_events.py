"""Verified Fabric 26.2 + Minecraft 26.2 Official-mapping event contracts."""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class FabricEventContract:
    key: str
    register_expr: str
    register_imports: tuple[str, ...]
    handler_imports: tuple[str, ...]
    params: tuple[tuple[str, str], ...]
    return_type: str
    default_return: str

    @property
    def param_list(self) -> str:
        return ", ".join(f"{java_type} {name}" for java_type, name in self.params)


FABRIC_26_2_EVENTS: dict[str, FabricEventContract] = {
    "END_LEVEL_TICK": FabricEventContract(
        key="END_LEVEL_TICK",
        register_expr="ServerTickEvents.END_LEVEL_TICK.register",
        register_imports=("net.fabricmc.fabric.api.event.lifecycle.v1.ServerTickEvents",),
        handler_imports=("net.minecraft.server.level.ServerLevel",),
        params=(("ServerLevel", "level"),),
        return_type="void",
        default_return="",
    ),
    "END_SERVER_TICK": FabricEventContract(
        key="END_SERVER_TICK",
        register_expr="ServerTickEvents.END_SERVER_TICK.register",
        register_imports=("net.fabricmc.fabric.api.event.lifecycle.v1.ServerTickEvents",),
        handler_imports=("net.minecraft.server.MinecraftServer",),
        params=(("MinecraftServer", "server"),),
        return_type="void",
        default_return="",
    ),
    "USE_BLOCK": FabricEventContract(
        key="USE_BLOCK",
        register_expr="UseBlockCallback.EVENT.register",
        register_imports=("net.fabricmc.fabric.api.event.player.UseBlockCallback",),
        handler_imports=(
            "net.minecraft.world.InteractionHand",
            "net.minecraft.world.InteractionResult",
            "net.minecraft.world.entity.player.Player",
            "net.minecraft.world.level.Level",
            "net.minecraft.world.phys.BlockHitResult",
        ),
        params=(
            ("Player", "player"),
            ("Level", "level"),
            ("InteractionHand", "hand"),
            ("BlockHitResult", "hitResult"),
        ),
        return_type="InteractionResult",
        default_return="return InteractionResult.PASS;",
    ),
    "USE_ITEM_ON": FabricEventContract(
        key="USE_ITEM_ON",
        register_expr="BlockEvents.USE_ITEM_ON.register",
        register_imports=("net.fabricmc.fabric.api.event.player.BlockEvents",),
        handler_imports=(
            "net.minecraft.core.BlockPos",
            "net.minecraft.world.InteractionHand",
            "net.minecraft.world.InteractionResult",
            "net.minecraft.world.entity.player.Player",
            "net.minecraft.world.item.ItemStack",
            "net.minecraft.world.level.Level",
            "net.minecraft.world.level.block.state.BlockState",
            "net.minecraft.world.phys.BlockHitResult",
        ),
        params=(
            ("ItemStack", "stack"),
            ("BlockState", "state"),
            ("Level", "level"),
            ("BlockPos", "pos"),
            ("Player", "player"),
            ("InteractionHand", "hand"),
            ("BlockHitResult", "hitResult"),
        ),
        return_type="InteractionResult",
        default_return="return InteractionResult.TRY_WITH_EMPTY_HAND;",
    ),
    "ATTACK_BLOCK": FabricEventContract(
        key="ATTACK_BLOCK",
        register_expr="AttackBlockCallback.EVENT.register",
        register_imports=("net.fabricmc.fabric.api.event.player.AttackBlockCallback",),
        handler_imports=(
            "net.minecraft.core.BlockPos",
            "net.minecraft.core.Direction",
            "net.minecraft.world.InteractionHand",
            "net.minecraft.world.InteractionResult",
            "net.minecraft.world.entity.player.Player",
            "net.minecraft.world.level.Level",
        ),
        params=(
            ("Player", "player"),
            ("Level", "level"),
            ("InteractionHand", "hand"),
            ("BlockPos", "pos"),
            ("Direction", "direction"),
        ),
        return_type="InteractionResult",
        default_return="return InteractionResult.PASS;",
    ),
    "BREAK_BLOCK": FabricEventContract(
        key="BREAK_BLOCK",
        register_expr="PlayerBlockBreakEvents.AFTER.register",
        register_imports=("net.fabricmc.fabric.api.event.player.PlayerBlockBreakEvents",),
        handler_imports=(
            "net.minecraft.core.BlockPos",
            "net.minecraft.world.entity.player.Player",
            "net.minecraft.world.level.Level",
            "net.minecraft.world.level.block.entity.BlockEntity",
            "net.minecraft.world.level.block.state.BlockState",
        ),
        params=(
            ("Level", "level"),
            ("Player", "player"),
            ("BlockPos", "pos"),
            ("BlockState", "state"),
            ("BlockEntity", "blockEntity"),
        ),
        return_type="void",
        default_return="",
    ),
    "SERVER_STARTED": FabricEventContract(
        key="SERVER_STARTED",
        register_expr="ServerLifecycleEvents.SERVER_STARTED.register",
        register_imports=("net.fabricmc.fabric.api.event.lifecycle.v1.ServerLifecycleEvents",),
        handler_imports=("net.minecraft.server.MinecraftServer",),
        params=(("MinecraftServer", "server"),),
        return_type="void",
        default_return="",
    ),
    "PLAYER_JOIN": FabricEventContract(
        key="PLAYER_JOIN",
        register_expr="ServerPlayConnectionEvents.JOIN.register",
        register_imports=("net.fabricmc.fabric.api.networking.v1.ServerPlayConnectionEvents",),
        handler_imports=(
            "net.fabricmc.fabric.api.networking.v1.PacketSender",
            "net.minecraft.server.MinecraftServer",
            "net.minecraft.server.network.ServerGamePacketListenerImpl",
        ),
        params=(
            ("ServerGamePacketListenerImpl", "handler"),
            ("PacketSender", "sender"),
            ("MinecraftServer", "server"),
        ),
        return_type="void",
        default_return="",
    ),
}

OFFICIAL_26_2_API_CHEATSHEET = (
    "Minecraft 26.2 + Fabric API Official Mappings Reference (NEVER use Yarn names or ResourceLocation):\n"
    "- Identifiers: net.minecraft.resources.Identifier (Identifier.fromNamespaceAndPath(ns, path))\n"
    "- Side check: if (level.isClientSide()) return ...;\n"
    "- Block access: level.getBlockState(pos), state.is(ModBlocks.FOO), level.setBlock(pos, ModBlocks.FOO.defaultBlockState(), 3)\n"
    "- Held item: ItemStack held = player.getItemInHand(hand); held.is(ModItems.BAR); held.shrink(1);\n"
    "- Give item: player.getInventory().add(new ItemStack(ModItems.BAZ, 1));\n"
    "- Player message: player.displayClientMessage(net.minecraft.network.chat.Component.literal(\"...\"), true);\n"
    "- Status effect: player.addEffect(new net.minecraft.world.effect.MobEffectInstance(ModEffects.FOO, 200, 0));\n"
    "- World time: long dayTime = level.getDayTime(); long gameTime = level.getGameTime();\n"
    "- Block pos from hitResult: BlockPos pos = hitResult.getBlockPos();\n"
    "- InteractionResult values: InteractionResult.PASS, InteractionResult.SUCCESS, InteractionResult.FAIL, InteractionResult.TRY_WITH_EMPTY_HAND\n"
)
