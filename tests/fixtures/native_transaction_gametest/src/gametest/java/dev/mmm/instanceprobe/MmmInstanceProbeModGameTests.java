package dev.mmm.instanceprobe;

import java.util.*;
import java.util.function.BooleanSupplier;
import net.fabricmc.fabric.api.gametest.v1.GameTest;
import net.minecraft.gametest.framework.GameTestHelper;
import net.minecraft.core.BlockPos;
import net.minecraft.server.level.ServerLevel;
import net.minecraft.server.level.ServerPlayer;
import net.minecraft.world.InteractionHand;
import net.minecraft.world.entity.player.Inventory;
import net.minecraft.world.item.ItemStack;
import net.minecraft.world.item.Items;
import net.minecraft.world.level.block.Blocks;

public final class MmmInstanceProbeModGameTests {
    private static final Set<String> FIELDS=Set.of("progress","enabled");
    private static int checks;
    private static void check(boolean ok,String name) {
        if (!ok) throw new AssertionError(name);
        checks++;
        System.out.println("MMM_REAL_CHECK PASS "+name);
    }
    private static String key(ServerLevel level,BlockPos pos) {
        return level.dimension().identifier().toString()+":"+pos.asLong();
    }
    private static Map<String,Object> context(ServerLevel level,BlockPos pos,ServerPlayer player) {
        return Map.of("block",key(level,pos),"player",player.getUUID());
    }
    private static boolean placed(ServerLevel level,BlockPos pos,String mode,ServerPlayer player,BooleanSupplier body) {
        return ProbeRegistry.runPlacedWorldSnapshot(level,pos,mode,()->AuthoredStateModel.runInventoryCallback(player,
            ()->AuthoredStateModel.runPlacedState(key(level,pos),mode,FIELDS,
                ()->ProbeRegistry.placedStateOwner(level,pos),
                ProbeRegistry::snapshotPlacedState,ProbeRegistry::commitPlacedState,body)));
    }
    private static boolean stage(ItemStack in,ItemStack out) {
        return AuthoredStateModel.stageInventoryConsume(List.of(in)) &&
            AuthoredStateModel.stageInventoryGrant(List.of(out));
    }
    private static boolean rejected(BooleanSupplier operation) {
        try { return !operation.getAsBoolean(); }
        catch (IllegalStateException failure) {
            if (!"PLACED_STATE_NATIVE_EFFECT_WITHOUT_RECEIPT".equals(failure.getMessage())) throw failure;
            return true;
        }
    }
    private static boolean inventoryOnly(ServerPlayer p,BooleanSupplier body) {
        return AuthoredStateModel.runInventoryCallback(p,body);
    }
    @GameTest
    public void nativePhysicalInventoryTransactions(GameTestHelper t) {
        checks=0;
        ServerLevel level=t.getLevel();
        BlockPos pos=t.absolutePos(new BlockPos(1,1,1)),other=t.absolutePos(new BlockPos(2,1,1));
        level.setBlockAndUpdate(pos,Blocks.AIR.defaultBlockState());
        level.setBlockAndUpdate(other,Blocks.AIR.defaultBlockState());
        ServerPlayer p=t.makeMockServerPlayerInLevel();
        Inventory inv=p.getInventory();
        inv.clearContent(); inv.setSelectedSlot(0);
        inv.setItem(0,new ItemStack(Items.IRON_INGOT,4));
        Map<String,Object> ctx=context(level,pos,p);
        check(!placed(level,pos,"create",p,()->stage(new ItemStack(Items.IRON_INGOT,5),new ItemStack(Items.GOLD_INGOT,1))),"insufficient source rejects");
        check(inv.getItem(0).getCount()==4 && ProbeRegistry.placedStateOwner(level,pos)==null,"no partial input or block");
        check(!placed(level,pos,"create",p,()->{
            if(!AuthoredStateModel.stageHeldConsume(InteractionHand.MAIN_HAND,1)) return false;
            AuthoredStateModel.writeState_credit(99,ctx);
            if(!AuthoredStateModel.commitInventoryStage()) return false;
            return false;
        }),"explicit failure after inventory commit");
        check(inv.getItem(0).getCount()==4 && AuthoredStateModel.readState_credit(ctx)==0,"inventory and canonical rollback");
        check(rejected(()->placed(level,pos,"create",p,()->{
            if(!AuthoredStateModel.stageHeldConsume(InteractionHand.MAIN_HAND,1)) return false;
            AuthoredStateModel.writeState_progress(2,ctx);
            if(!AuthoredStateModel.commitInventoryStage()) return false;
            level.setBlockAndUpdate(pos,ProbeRegistry.BLOCK.defaultBlockState());
            return false;
        })),"native block creation then failure");
        check(level.getBlockState(pos).isAir() && ProbeRegistry.placedStateOwner(level,pos)==null && inv.getItem(0).getCount()==4,"actual world compensation");
        check(placed(level,pos,"create",p,()->{
            if(!AuthoredStateModel.stageHeldConsume(InteractionHand.MAIN_HAND,1)) return false;
            AuthoredStateModel.writeState_progress(7,ctx);
            AuthoredStateModel.writeState_enabled(true,ctx);
            AuthoredStateModel.writeState_credit(11,ctx);
            return AuthoredStateModel.commitInventoryStage() && level.setBlockAndUpdate(pos,ProbeRegistry.BLOCK.defaultBlockState());
        }),"physical create and held input");
        var entity=ProbeRegistry.placedStateOwner(level,pos);
        check(entity!=null && inv.getItem(0).getCount()==3 && AuthoredStateModel.readState_credit(ctx)==11,"commit all three participants");
        check(ProbeRegistry.snapshotPlacedState(entity).get("progress").equals("7"),"physical typed state persisted");
        check(!placed(level,pos,"create",p,()->{throw new AssertionError("occupied callback entered");}),"duplicate placement rejects before body");
        check(rejected(()->placed(level,pos,"remove",p,()->{
            if(!AuthoredStateModel.stageInventoryGrant(List.of(new ItemStack(Items.GOLD_INGOT,2)))) return false;
            if(!AuthoredStateModel.commitInventoryStage()) return false;
            level.removeBlock(pos,false);
            return false;
        })),"remove then failure");
        var restored=ProbeRegistry.placedStateOwner(level,pos);
        check(restored!=null && ProbeRegistry.snapshotPlacedState(restored).get("progress").equals("7"),"restored full native entity metadata");
        check(inv.getItem(0).getCount()==3 && inv.getItem(1).isEmpty(),"removed output rollback");
        check(placed(level,pos,"remove",p,()->{
            check(AuthoredStateModel.readState_progress(ctx)==7,"remove sees same instance value");
            if(!AuthoredStateModel.stageInventoryGrant(List.of(new ItemStack(Items.GOLD_INGOT,2)))) return false;
            return AuthoredStateModel.commitInventoryStage() && level.removeBlock(pos,false);
        }),"remove and grant transaction");
        check(ProbeRegistry.placedStateOwner(level,pos)==null && inv.getItem(1).is(Items.GOLD_INGOT.builtInRegistryHolder()::equals) && inv.getItem(1).getCount()==2,"actual removal and single delivery");
        check(placed(level,pos,"create",p,()->{
            check(AuthoredStateModel.readState_progress(ctx)==0,"replacement starts at default");
            return AuthoredStateModel.stageHeldConsume(InteractionHand.MAIN_HAND,1)
                && AuthoredStateModel.commitInventoryStage() && level.setBlockAndUpdate(pos,ProbeRegistry.BLOCK.defaultBlockState());
        }),"reinstall independent lifecycle");
        var replacement=ProbeRegistry.placedStateOwner(level,pos);
        check(ProbeRegistry.snapshotPlacedState(replacement).get("progress").equals("0"),"no stale position state");
        check(ProbeRegistry.placedStateOwner(level,other)==null,"other coordinate isolated");
        inv.clearContent();
        for(int i=0;i<Inventory.INVENTORY_SIZE;i++) inv.setItem(i,new ItemStack(Items.COBBLESTONE,64));
        check(!inventoryOnly(p,()->AuthoredStateModel.stageInventoryGrant(List.of(new ItemStack(Items.DIAMOND,1)))&&AuthoredStateModel.commitInventoryStage()),"full capacity rejects");
        check(inv.getItem(0).getCount()==64,"full capacity no input mutation");
        check(!inventoryOnly(p,()->{
            AuthoredStateModel.stageInventoryConsume(List.of(new ItemStack(Items.COBBLESTONE,65),new ItemStack(Items.DIAMOND,1)));
            return AuthoredStateModel.commitInventoryStage();
        }),"poisoned partial stage cannot commit");
        check(inv.getItem(0).getCount()==64 && inv.getItem(1).getCount()==64,"poisoned stage restores original slots");
        inv.setItem(0,new ItemStack(Items.IRON_INGOT,2));
        check(inventoryOnly(p,()->stage(new ItemStack(Items.IRON_INGOT,2),new ItemStack(Items.GOLD_INGOT,1))&&AuthoredStateModel.commitInventoryStage()),"atomic multi-operation uses released slot");
        check(inv.getItem(0).getItem()==Items.GOLD_INGOT && inv.getItem(0).getCount()==1,"exact output and consumption");
        System.out.println("MMM_REAL_CHECK_TOTAL="+checks);
        t.succeed();
    }
}
