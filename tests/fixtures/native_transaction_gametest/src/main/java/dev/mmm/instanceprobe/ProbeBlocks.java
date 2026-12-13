package dev.mmm.instanceprobe;
import net.minecraft.core.Registry;
import net.minecraft.core.registries.BuiltInRegistries;
import net.minecraft.core.registries.Registries;
import net.minecraft.resources.Identifier;
import net.minecraft.resources.ResourceKey;
import net.minecraft.world.level.block.Block;
import net.minecraft.world.level.block.state.BlockBehaviour;
public final class ProbeBlocks {
    static boolean registered;
    public static void initialize() {
        if (registered) return;
        var key=ResourceKey.create(Registries.BLOCK, Identifier.fromNamespaceAndPath("mmm_instance_probe","device"));
        Registry.register(BuiltInRegistries.BLOCK,key,ProbeRegistry.createBoundBlock(BlockBehaviour.Properties.of().setId(key)));
        registered=true;
    }
}
