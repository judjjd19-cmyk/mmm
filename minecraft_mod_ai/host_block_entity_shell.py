from __future__ import annotations

"""Host-owned Fabric 26.1/26.2 baseline block-entity registration.

This template supplies a concrete BLOCK + BlockEntityType + BlockEntity
and a ModInitializer entrypoint. It does NOT implement inventory, screen
handlers, networking or the user's requested custom mechanics. Those are
separate verified capabilities and must never inherit a PASS from this shell.
The 26.x API layout is pinned to Fabric docs reference source.
"""

import re
from typing import Any


_JAVA_FQCN = re.compile(r"[A-Za-z_$][A-Za-z0-9_$]*(?:\.[A-Za-z_$][A-Za-z0-9_$]*)+")
_JAVA_CLASS = re.compile(r"[A-Za-z_$][A-Za-z0-9_$]*")
_REGISTRY_PART = re.compile(r"[a-z0-9_][a-z0-9_.-]*")


def _validate_bound_host_set(bound_block_subject, bound_block_subjects):
    if bound_block_subjects:
        if (bound_block_subject is not None or len(bound_block_subjects) < 2
                or len(set(bound_block_subjects)) != len(bound_block_subjects)
                or tuple(sorted(bound_block_subjects)) != tuple(bound_block_subjects)
                or any(not _REGISTRY_PART.fullmatch(value) for value in bound_block_subjects)):
            raise ValueError("HOST_BLOCK_ENTITY_BOUND_BLOCK_IDENTITY_INVALID")


def _validate_registry_host(bound_registry_owner, bound_block_subject, bound_block_subjects):
    if bound_registry_owner is not None and bound_block_subject is None and not bound_block_subjects:
        raise ValueError("HOST_BLOCK_ENTITY_BOUND_BLOCK_IDENTITY_INVALID")


def _render_single_host(source, mod_id, bound_block_subject, bound_registry_owner):
    if bound_block_subject is not None:
        # The pre-existing block/BlockItem registration owns its identity and
        # resource files. It must construct this actual BaseEntityBlock,
        # not a second, inaccessible registered block. The registry's type ID
        # remains independent of the block ID. No reflection or runtime lookup.
        owned = (
            "        ResourceKey<Block> blockKey = ResourceKey.create(Registries.BLOCK, identifier);\n"
            "        BLOCK = Registry.register(\n"
            "                BuiltInRegistries.BLOCK, blockKey,\n"
            "                new GeneratedBlock(BlockBehaviour.Properties.of().setId(blockKey)));"
        )
        if source.count(owned) != 1:
            raise ValueError("HOST_BLOCK_ENTITY_BINDING_MOLD_DRIFT")
        # The host's registry class exists before individual block jobs.
        # Refer to its stable initialize ABI, not a static field that has not
        # yet been generated (which would create a circular compile dependency).
        # Class initialization constructs the exact block through createBoundBlock.
        init = ('        ' + bound_registry_owner + '.initialize();\n'
                '        if (BLOCK == null) '
                if bound_registry_owner is not None else '        if (BLOCK == null) ')
        source = source.replace(owned, init +
            'throw new IllegalStateException("Bound block was not registered: '
            + mod_id + ':' + bound_block_subject + '");')
        method = """    public static Block createBoundBlock(BlockBehaviour.Properties properties) {
        if (BLOCK != null) throw new IllegalStateException("Bound block constructed twice");
        BLOCK = new GeneratedBlock(properties);
        return BLOCK;
    }

"""
        source = source.replace("    @Override\n    public void onInitialize()", 
                                method + "    @Override\n    public void onInitialize()", 1)
    return source


def _render_multi_host(source, mod_id, bound_block_subjects, bound_registry_owner):
    if bound_block_subjects:
        from .block_entity_owner_binding import bound_block_factory_method
        # Each exact registry job calls its own factory. No ordering or name
        # resemblance decides which instances are valid for the type.
        fields = ["BLOCK_" + str(i) for i in range(len(bound_block_subjects))]
        source = source.replace("    public static Block BLOCK;", "\n".join(
            "    public static Block " + field + ";" for field in fields), 1)
        start = source.index("        ResourceKey<Block> blockKey =")
        end = source.index("        TYPE = Registry.register(", start)
        checks = (["        " + bound_registry_owner + ".initialize();"] if bound_registry_owner else [])
        checks += [f'        if ({field} == null) throw new IllegalStateException("Bound block was not registered: {mod_id}:{subject_id}");'
                   for field, subject_id in zip(fields, bound_block_subjects, strict=True)]
        source = source[:start] + "\n".join(checks) + "\n" + source[end:]
        source = source.replace("GeneratedBlockEntity::new, BLOCK).build()",
                                "GeneratedBlockEntity::new, " + ", ".join(fields) + ").build()", 1)
        methods = []
        for field, subject_id in zip(fields, bound_block_subjects, strict=True):
            method = bound_block_factory_method(bound_block_subjects, subject_id)
            methods.append(f"""    public static Block {method}(BlockBehaviour.Properties properties) {{
        if ({field} != null) throw new IllegalStateException("Bound block constructed twice");
        {field} = new GeneratedBlock(properties);
        return {field};
    }}

""")
        source = source.replace("    @Override\n    public void onInitialize()",
                                "".join(methods) + "    @Override\n    public void onInitialize()", 1)
    return source


def basic_block_entity_candidate_contract(
    *,
    package_name: str,
    class_name: str,
    mod_id: str,
    subject: str,
    minecraft_version: str,
    bound_block_subject: str | None = None,
    bound_registry_owner: str | None = None,
    bound_block_subjects: tuple[str, ...] = (),
) -> dict[str, Any]:
    """Generate an actual baseline registered block entity, with no AI calls."""
    if not _JAVA_FQCN.fullmatch(package_name) or not _JAVA_CLASS.fullmatch(class_name):
        raise ValueError("HOST_BLOCK_ENTITY_JAVA_IDENTITY_INVALID")
    if not _REGISTRY_PART.fullmatch(mod_id) or not _REGISTRY_PART.fullmatch(subject):
        raise ValueError("HOST_BLOCK_ENTITY_REGISTRY_IDENTITY_INVALID")
    if not re.fullmatch(r"26\.(?:1|2)(?:\.[0-9]+)?", minecraft_version):
        raise ValueError("HOST_BLOCK_ENTITY_UNREVIEWED_API_EPOCH")
    _validate_bound_host_set(bound_block_subject, bound_block_subjects)
    if bound_block_subject is not None and not _REGISTRY_PART.fullmatch(bound_block_subject):
        raise ValueError("HOST_BLOCK_ENTITY_BOUND_BLOCK_IDENTITY_INVALID")
    if bound_registry_owner is not None and not _JAVA_FQCN.fullmatch(bound_registry_owner):
        raise ValueError("HOST_BLOCK_ENTITY_BOUND_REGISTRY_OWNER_INVALID")
    _validate_registry_host(bound_registry_owner, bound_block_subject, bound_block_subjects)
    # Do not derive behavior from prose. Only the exact approved registry
    # namespace/path is injected, and the host owns all source code.
    source = f"""package {package_name};

import com.mojang.serialization.MapCodec;
import net.fabricmc.api.ModInitializer;
import net.fabricmc.fabric.api.object.builder.v1.block.entity.FabricBlockEntityTypeBuilder;
import net.minecraft.core.BlockPos;
import net.minecraft.core.Registry;
import net.minecraft.core.registries.BuiltInRegistries;
import net.minecraft.core.registries.Registries;
import net.minecraft.resources.Identifier;
import net.minecraft.resources.ResourceKey;
import net.minecraft.world.level.block.BaseEntityBlock;
import net.minecraft.world.level.block.Block;
import net.minecraft.world.level.block.RenderShape;
import net.minecraft.world.level.block.entity.BlockEntity;
import net.minecraft.world.level.block.entity.BlockEntityType;
import net.minecraft.world.level.block.state.BlockBehaviour;
import net.minecraft.world.level.block.state.BlockState;

// MMM:HOST_26_BLOCK_ENTITY_SHELL
// Baseline registered block and block entity only. No menu, networking,
// inventory synchronization or game-specific interactions are implied.
public final class {class_name} implements ModInitializer {{
    public static Block BLOCK;
    public static BlockEntityType<GeneratedBlockEntity> TYPE;

    @Override
    public void onInitialize() {{
        Identifier identifier = Identifier.fromNamespaceAndPath("{mod_id}", "{subject}");
        ResourceKey<Block> blockKey = ResourceKey.create(Registries.BLOCK, identifier);
        BLOCK = Registry.register(
                BuiltInRegistries.BLOCK, blockKey,
                new GeneratedBlock(BlockBehaviour.Properties.of().setId(blockKey)));
        TYPE = Registry.register(
                BuiltInRegistries.BLOCK_ENTITY_TYPE, identifier,
                FabricBlockEntityTypeBuilder.create(GeneratedBlockEntity::new, BLOCK).build());
    }}

    public static final class GeneratedBlock extends BaseEntityBlock {{
        public GeneratedBlock(BlockBehaviour.Properties properties) {{
            super(properties);
        }}

        @Override
        protected MapCodec<? extends BaseEntityBlock> codec() {{
            return simpleCodec(GeneratedBlock::new);
        }}

        @Override
        public RenderShape getRenderShape(BlockState state) {{
            return RenderShape.MODEL;
        }}

        @Override
        public BlockEntity newBlockEntity(BlockPos pos, BlockState state) {{
            return new GeneratedBlockEntity(pos, state);
        }}
    }}

    public static final class GeneratedBlockEntity extends BlockEntity {{
        public GeneratedBlockEntity(BlockPos pos, BlockState state) {{
            super(TYPE, pos, state);
        }}
    }}
}}
"""
    source = _render_single_host(source, mod_id, bound_block_subject, bound_registry_owner)
    source = _render_multi_host(source, mod_id, bound_block_subjects, bound_registry_owner)
    bound = bound_block_subject is not None or bool(bound_block_subjects)
    if bound:
        from .host_timed_block_operation import extend_bound_instance_lifecycle
        source = extend_bound_instance_lifecycle(source, max(1, len(bound_block_subjects)))
    return {
        "render_mold": source,
        "slots": [],
        "capability": ("basic_block_entity_with_bound_block" if bound
                       else "basic_block_entity_with_owned_block"),
        "entrypoint": package_name + "." + class_name,
    }


__all__ = ["basic_block_entity_candidate_contract"]
