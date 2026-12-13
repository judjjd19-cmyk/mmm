package dev.mmm.instanceprobe;
public final class MmmInstanceProbeMod implements net.fabricmc.api.ModInitializer {
    public void onInitialize() { new ProbeRegistry().onInitialize(); }
}
