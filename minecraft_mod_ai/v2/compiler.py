"""Stage 2A: 100% deterministic Fabric 26.2 Official-mapping Java compiler."""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .fabric_events import FABRIC_26_2_EVENTS
from .resources import emit_resources_v2
from .spec import validate_mod_spec_v2

_CODEC_SPEC: dict[str, tuple[str, str, str, tuple[str, ...]]] = {
    "string": ("String", "Codec.STRING", "ByteBufCodecs.STRING_UTF8", ()),
    "int": ("Integer", "Codec.INT", "ByteBufCodecs.VAR_INT", ()),
    "long": ("Long", "Codec.LONG", "ByteBufCodecs.VAR_LONG", ()),
    "float": ("Float", "Codec.FLOAT", "ByteBufCodecs.FLOAT", ()),
    "double": ("Double", "Codec.DOUBLE", "ByteBufCodecs.DOUBLE", ()),
    "boolean": ("Boolean", "Codec.BOOL", "ByteBufCodecs.BOOL", ()),
    "compound_tag": (
        "CompoundTag",
        "CompoundTag.CODEC",
        "ByteBufCodecs.COMPOUND_TAG",
        ("net.minecraft.nbt.CompoundTag",),
    ),
}

_BOXED_TYPE: dict[str, str] = {
    "String": "String",
    "int": "Integer",
    "long": "Long",
    "double": "Double",
    "boolean": "Boolean",
}


@dataclass(frozen=True)
class CompiledModV2:
    mod_id: str
    package_name: str
    main_class: str
    gametest_class: str
    java_files: tuple[str, ...]
    resource_files: tuple[str, ...]
    hook_files: dict[str, str]
    api_summary: str


def to_pascal(snake: str) -> str:
    return "".join(part.capitalize() for part in snake.split("_") if part)


def to_upper(snake: str) -> str:
    return snake.upper()


def _write_java(root: Path, rel: str, source: str) -> str:
    target = root / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(source, encoding="utf-8", newline="\n")
    return rel


def _render_block_ids(spec: Mapping[str, Any], pkg: str) -> str:
    mod_id = spec["mod_id"]
    lines = [
        f"package {pkg}.registry;",
        "",
        "import net.minecraft.core.registries.Registries;",
        "import net.minecraft.resources.Identifier;",
        "import net.minecraft.resources.ResourceKey;",
        "import net.minecraft.world.level.block.Block;",
        "",
        "public final class ModBlockIds {",
        "    private ModBlockIds() {}",
        "",
    ]
    for block in spec["blocks"]:
        const = to_upper(block["id"]) + "_KEY"
        lines.append(
            f"    public static final ResourceKey<Block> {const} = "
            f'ResourceKey.create(Registries.BLOCK, Identifier.fromNamespaceAndPath("{mod_id}", "{block["id"]}"));'
        )
    lines.append("}")
    return "\n".join(lines) + "\n"


def _render_blocks(spec: Mapping[str, Any], pkg: str) -> str:
    lines = [
        f"package {pkg}.registry;",
        "",
        "import net.minecraft.core.Registry;",
        "import net.minecraft.core.registries.BuiltInRegistries;",
        "import net.minecraft.core.registries.Registries;",
        "import net.minecraft.resources.ResourceKey;",
        "import net.minecraft.world.item.BlockItem;",
        "import net.minecraft.world.item.Item;",
        "import net.minecraft.world.level.block.Block;",
        "import net.minecraft.world.level.block.state.BlockBehaviour;",
        "",
        "public final class ModBlocks {",
        "    private ModBlocks() {}",
        "",
    ]
    for block in spec["blocks"]:
        bid = block["id"]
        const = to_upper(bid)
        key = const + "_KEY"
        hardness = float(block.get("hardness", 0.5 if block["kind"] == "crop" else 1.5))
        props = f"BlockBehaviour.Properties.of().setId(ModBlockIds.{key}).strength({hardness}f)"
        ctor = (
            f"new ModBlockEntities.{to_pascal(bid)}Block({props})"
            if block.get("has_block_entity")
            else f"new Block({props})"
        )
        lines.extend([
            f"    public static final Block {const} = Registry.register(",
            f"            BuiltInRegistries.BLOCK, ModBlockIds.{key}, {ctor});",
            f"    public static final ResourceKey<Item> {const}_ITEM_KEY = "
            f"ResourceKey.create(Registries.ITEM, ModBlockIds.{key}.identifier());",
            f"    public static final Item {const}_ITEM = Registry.register(",
            f"            BuiltInRegistries.ITEM, {const}_ITEM_KEY,",
            f"            new BlockItem({const}, new Item.Properties().setId({const}_ITEM_KEY)));",
            "",
        ])
    lines.extend(["    public static void initialize() {}", "}"])
    return "\n".join(lines) + "\n"


def _render_block_entities(spec: Mapping[str, Any], pkg: str) -> str | None:
    be_blocks = [b for b in spec["blocks"] if b.get("has_block_entity")]
    if not be_blocks:
        return None
    mod_id = spec["mod_id"]
    lines = [
        f"package {pkg}.registry;",
        "",
        "import com.mojang.serialization.MapCodec;",
        "import net.fabricmc.fabric.api.object.builder.v1.block.entity.FabricBlockEntityTypeBuilder;",
        "import net.minecraft.core.BlockPos;",
        "import net.minecraft.core.Registry;",
        "import net.minecraft.core.registries.BuiltInRegistries;",
        "import net.minecraft.resources.Identifier;",
        "import net.minecraft.world.level.block.BaseEntityBlock;",
        "import net.minecraft.world.level.block.RenderShape;",
        "import net.minecraft.world.level.block.entity.BlockEntity;",
        "import net.minecraft.world.level.block.entity.BlockEntityType;",
        "import net.minecraft.world.level.block.state.BlockBehaviour;",
        "import net.minecraft.world.level.block.state.BlockState;",
        "",
        "public final class ModBlockEntities {",
        "    private ModBlockEntities() {}",
        "",
    ]
    for block in be_blocks:
        bid = block["id"]
        pascal = to_pascal(bid)
        const = to_upper(bid)
        lines.extend([
            f"    public static final BlockEntityType<{pascal}BlockEntity> {const}_TYPE =",
            "            Registry.register(",
            "                    BuiltInRegistries.BLOCK_ENTITY_TYPE,",
            f'                    Identifier.fromNamespaceAndPath("{mod_id}", "{bid}"),',
            f"                    FabricBlockEntityTypeBuilder.create({pascal}BlockEntity::new, ModBlocks.{const}).build());",
            "",
            f"    public static final class {pascal}Block extends BaseEntityBlock {{",
            f"        public {pascal}Block(BlockBehaviour.Properties properties) {{ super(properties); }}",
            "        @Override",
            "        protected MapCodec<? extends BaseEntityBlock> codec() {",
            f"            return simpleCodec({pascal}Block::new);",
            "        }",
            "        @Override",
            "        public RenderShape getRenderShape(BlockState state) { return RenderShape.MODEL; }",
            "        @Override",
            "        public BlockEntity newBlockEntity(BlockPos pos, BlockState state) {",
            f"            return new {pascal}BlockEntity(pos, state);",
            "        }",
            "    }",
            "",
            f"    public static final class {pascal}BlockEntity extends BlockEntity {{",
            f"        public {pascal}BlockEntity(BlockPos pos, BlockState state) {{ super({const}_TYPE, pos, state); }}",
            "    }",
            "",
        ])
    lines.extend(["    public static void register() {}", "}"])
    return "\n".join(lines) + "\n"


def _render_item_ids(spec: Mapping[str, Any], pkg: str) -> str:
    mod_id = spec["mod_id"]
    lines = [
        f"package {pkg}.registry;",
        "",
        "import net.minecraft.core.registries.Registries;",
        "import net.minecraft.resources.Identifier;",
        "import net.minecraft.resources.ResourceKey;",
        "import net.minecraft.world.item.Item;",
        "",
        "public final class ModItemIds {",
        "    private ModItemIds() {}",
        "",
    ]
    for item in spec["items"]:
        const = to_upper(item["id"]) + "_KEY"
        lines.append(
            f"    public static final ResourceKey<Item> {const} = "
            f'ResourceKey.create(Registries.ITEM, Identifier.fromNamespaceAndPath("{mod_id}", "{item["id"]}"));'
        )
    lines.append("}")
    return "\n".join(lines) + "\n"


def _render_items(spec: Mapping[str, Any], pkg: str) -> str:
    uses_food = any(i["kind"] == "food" for i in spec["items"])
    lines = [
        f"package {pkg}.registry;",
        "",
        "import net.minecraft.core.Registry;",
        "import net.minecraft.core.registries.BuiltInRegistries;",
        "import net.minecraft.world.item.Item;",
    ]
    if uses_food:
        lines.append("import net.minecraft.world.food.FoodProperties;")
    lines.extend(["", "public final class ModItems {", "    private ModItems() {}", ""])
    for item in spec["items"]:
        const = to_upper(item["id"])
        key = const + "_KEY"
        props = f"new Item.Properties().setId(ModItemIds.{key})"
        stack = item.get("max_stack_size")
        if stack is not None:
            props += f".stacksTo({int(stack)})"
        if item["kind"] == "food":
            nutrition = int(item.get("nutrition", 4))
            sat = float(item.get("saturation", 0.4))
            props += f".food(new FoodProperties.Builder().nutrition({nutrition}).saturationModifier({sat}f).build())"
        lines.extend([
            f"    public static final Item {const} = Registry.register(",
            f"            BuiltInRegistries.ITEM, ModItemIds.{key}, new Item({props}));",
        ])
    lines.extend(["", "    public static void initialize() {}", "}"])
    return "\n".join(lines) + "\n"


def _render_data_components(spec: Mapping[str, Any], pkg: str) -> str | None:
    comps = spec["data_components"]
    if not comps:
        return None
    mod_id = spec["mod_id"]
    extra_imports = sorted({imp for row in comps for imp in _CODEC_SPEC[row["codec"]][3]})
    lines = [
        f"package {pkg}.registry;",
        "",
        "import com.mojang.serialization.Codec;",
        "import net.minecraft.core.Registry;",
        "import net.minecraft.core.component.DataComponentType;",
        "import net.minecraft.core.registries.BuiltInRegistries;",
        "import net.minecraft.network.codec.ByteBufCodecs;",
        "import net.minecraft.resources.Identifier;",
        *[f"import {imp};" for imp in extra_imports],
        "",
        "public final class ModDataComponents {",
        "    private ModDataComponents() {}",
        "",
    ]
    for row in comps:
        cid = row["id"]
        const = to_upper(cid)
        java_type, persistent, network, _ = _CODEC_SPEC[row["codec"]]
        lines.extend([
            f"    public static final DataComponentType<{java_type}> {const} = Registry.register(",
            "            BuiltInRegistries.DATA_COMPONENT_TYPE,",
            f'            Identifier.fromNamespaceAndPath("{mod_id}", "{cid}"),',
            f"            DataComponentType.<{java_type}>builder()",
            f"                    .persistent({persistent})",
            f"                    .networkSynchronized({network})",
            "                    .build());",
            "",
        ])
    lines.extend(["    public static void register() {}", "}"])
    return "\n".join(lines) + "\n"


def _render_effects(spec: Mapping[str, Any], pkg: str) -> str | None:
    effects = spec["status_effects"]
    if not effects:
        return None
    mod_id = spec["mod_id"]
    lines = [
        f"package {pkg}.registry;",
        "",
        "import net.minecraft.core.Holder;",
        "import net.minecraft.core.Registry;",
        "import net.minecraft.core.registries.BuiltInRegistries;",
        "import net.minecraft.resources.Identifier;",
        "import net.minecraft.world.effect.MobEffect;",
        "import net.minecraft.world.effect.MobEffectCategory;",
        "",
        "public final class ModEffects {",
        "    private ModEffects() {}",
        "",
        "    private static final class SimpleMobEffect extends MobEffect {",
        "        private SimpleMobEffect(MobEffectCategory category, int color) { super(category, color); }",
        "    }",
        "",
    ]
    for eff in effects:
        eid = eff["id"]
        const = to_upper(eid)
        cat = eff["category"]
        color = int(eff["color"])
        lines.extend([
            f"    public static final Holder<MobEffect> {const} = Registry.registerForHolder(",
            "            BuiltInRegistries.MOB_EFFECT,",
            f'            Identifier.fromNamespaceAndPath("{mod_id}", "{eid}"),',
            f"            new SimpleMobEffect(MobEffectCategory.{cat}, 0x{color:06X}));",
        ])
    lines.extend(["", "    public static void register() {}", "}"])
    return "\n".join(lines) + "\n"


def _render_state(spec: Mapping[str, Any], pkg: str) -> str:
    lines = [
        f"package {pkg}.state;",
        "",
        "import java.util.Map;",
        "import java.util.concurrent.ConcurrentHashMap;",
        "",
        "public final class ModState {",
        "    private static final Map<String, Object> VALUES = new ConcurrentHashMap<>();",
        "",
        "    private ModState() {}",
        "",
        "    public static void reset() {",
        "        VALUES.clear();",
        "    }",
        "",
    ]
    for entry in spec["world_state"]:
        name = entry["name"]
        jtype = entry["java_type"]
        boxed = _BOXED_TYPE[jtype]
        default_lit = entry["default_literal"]
        pascal = to_pascal(name)
        null_guard = [f'        if (value == null) {{ VALUES.remove("{name}"); return; }}'] if jtype == "String" else []
        lines.extend([
            f"    public static {jtype} get{pascal}() {{",
            f'        Object raw = VALUES.get("{name}");',
            f"        return raw instanceof {boxed} value ? value : {default_lit};",
            "    }",
            "",
            f"    public static void set{pascal}({jtype} value) {{",
            *null_guard,
            f'        VALUES.put("{name}", value);',
            "    }",
            "",
        ])
    lines.append("}")
    return "\n".join(lines) + "\n"


def render_hook_java(
    pkg: str,
    hook: Mapping[str, Any],
    *,
    body: str | None = None,
    extra_imports: tuple[str, ...] = (),
    has_components: bool = False,
    has_effects: bool = False,
    has_block_entities: bool = False,
) -> str:
    """Render a complete, host-owned Java hook handler class."""
    contract = FABRIC_26_2_EVENTS[hook["event"]]
    cls_name = to_pascal(hook["id"]) + "Handler"
    imports = set(contract.handler_imports) | set(extra_imports) | {
        f"{pkg}.registry.ModBlocks",
        f"{pkg}.registry.ModItems",
        f"{pkg}.state.ModState",
    }
    if has_components:
        imports.add(f"{pkg}.registry.ModDataComponents")
    if has_effects:
        imports.add(f"{pkg}.registry.ModEffects")
    if has_block_entities:
        imports.add(f"{pkg}.registry.ModBlockEntities")

    resolved_body = (body if body is not None else contract.default_return).strip()
    indented = "\n".join("        " + line if line.strip() else "" for line in resolved_body.splitlines())
    lines = [
        f"package {pkg}.hooks;",
        "",
        *[f"import {imp};" for imp in sorted(imports)],
        "",
        f"public final class {cls_name} {{",
        f"    private {cls_name}() {{}}",
        "",
        f"    public static {contract.return_type} handle({contract.param_list}) {{",
        "        // MMM:V2_HOOK_BODY_START",
        *(["        // " + hook["spec"].replace("\n", " ")] if body is None else []),
        *([indented] if indented else []),
        "        // MMM:V2_HOOK_BODY_END",
        "    }",
        "}",
    ]
    return "\n".join(lines) + "\n"


def _render_main(
    spec: Mapping[str, Any],
    pkg: str,
    main_class: str,
    *,
    has_components: bool,
    has_effects: bool,
    has_block_entities: bool,
) -> str:
    imports = {
        "net.fabricmc.api.ModInitializer",
        f"{pkg}.registry.ModBlocks",
        f"{pkg}.registry.ModItems",
    }
    init_calls = [
        "        ModBlocks.initialize();",
        "        ModItems.initialize();",
    ]
    for enabled, mod_cls, call in (
        (has_block_entities, f"{pkg}.registry.ModBlockEntities", "        ModBlockEntities.register();"),
        (has_components, f"{pkg}.registry.ModDataComponents", "        ModDataComponents.register();"),
        (has_effects, f"{pkg}.registry.ModEffects", "        ModEffects.register();"),
    ):
        if enabled:
            imports.add(mod_cls)
            init_calls.append(call)
    for hook in spec["hooks"]:
        contract = FABRIC_26_2_EVENTS[hook["event"]]
        imports.update(contract.register_imports)
        handler = to_pascal(hook["id"]) + "Handler"
        imports.add(f"{pkg}.hooks.{handler}")
        init_calls.append(f"        {contract.register_expr}({handler}::handle);")

    lines = [
        f"package {pkg};",
        "",
        *[f"import {imp};" for imp in sorted(imports)],
        "",
        f"public final class {main_class} implements ModInitializer {{",
        "    @Override",
        "    public void onInitialize() {",
        *init_calls,
        "    }",
        "}",
    ]
    return "\n".join(lines) + "\n"


def _render_gametest(
    spec: Mapping[str, Any],
    pkg: str,
    gametest_class: str,
    *,
    has_components: bool,
    has_effects: bool,
) -> str:
    mod_id = spec["mod_id"]
    checks = [
        f'        if (!FabricLoader.getInstance().isModLoaded("{mod_id}")) {{',
        '            throw new AssertionError("Mod was not loaded by Fabric");',
        "        }",
        *[f"        java.util.Objects.requireNonNull({pkg}.registry.ModBlocks.{to_upper(b['id'])});" for b in spec["blocks"]],
        *[f"        java.util.Objects.requireNonNull({pkg}.registry.ModItems.{to_upper(i['id'])});" for i in spec["items"]],
    ]
    if has_components:
        checks.extend(
            f"        java.util.Objects.requireNonNull({pkg}.registry.ModDataComponents.{to_upper(c['id'])});"
            for c in spec["data_components"]
        )
    if has_effects:
        checks.extend(
            f"        java.util.Objects.requireNonNull({pkg}.registry.ModEffects.{to_upper(e['id'])});"
            for e in spec["status_effects"]
        )
    checks.append("        context.succeed();")
    lines = [
        f"package {pkg};",
        "",
        "import net.fabricmc.fabric.api.gametest.v1.GameTest;",
        "import net.fabricmc.loader.api.FabricLoader;",
        "import net.minecraft.gametest.framework.GameTestHelper;",
        "",
        f"public final class {gametest_class} {{",
        "    @GameTest",
        "    public void generatedRegistriesAreLive(GameTestHelper context) {",
        *checks,
        "    }",
        "}",
    ]
    return "\n".join(lines) + "\n"


def _build_api_summary(spec: Mapping[str, Any], pkg: str) -> str:
    parts = [f"Generated Mod API (package {pkg}):"]
    for label, rows, prefix_cls in (
        ("Blocks (Block)", spec["blocks"], "ModBlocks"),
        ("Items (Item)", spec["items"], "ModItems"),
        ("DataComponentTypes", spec["data_components"], "ModDataComponents"),
        ("StatusEffects (Holder<MobEffect>)", spec["status_effects"], "ModEffects"),
    ):
        if rows:
            parts.append(f"- {label}: " + ", ".join(f"{prefix_cls}.{to_upper(r['id'])}" for r in rows))
    if spec["world_state"]:
        methods = ", ".join(
            f"ModState.get{to_pascal(s['name'])}():{s['java_type']} / ModState.set{to_pascal(s['name'])}({s['java_type']})"
            for s in spec["world_state"]
        )
        parts.append(f"- World State: {methods}")
    return "\n".join(parts)


def compile_mod_spec_v2(
    raw_spec: Mapping[str, Any],
    project_root: str | Path,
    *,
    package_name: str,
) -> CompiledModV2:
    """Compile a validated ModSpecV2 into complete Fabric 26.2 Java + JSON files."""
    spec = validate_mod_spec_v2(raw_spec)
    root = Path(project_root).expanduser().resolve()
    pkg_dir = Path(*package_name.split("."))
    src_main = Path("src/main/java") / pkg_dir
    src_test = Path("src/gametest/java") / pkg_dir

    main_class = to_pascal(spec["mod_id"]) + "Mod"
    gametest_class = main_class + "GameTests"
    has_be = any(b.get("has_block_entity") for b in spec["blocks"])
    has_comp = bool(spec["data_components"])
    has_eff = bool(spec["status_effects"])

    java_files: list[str] = [
        _write_java(root, (src_main / "registry/ModBlockIds.java").as_posix(), _render_block_ids(spec, package_name)),
        _write_java(root, (src_main / "registry/ModBlocks.java").as_posix(), _render_blocks(spec, package_name)),
        _write_java(root, (src_main / "registry/ModItemIds.java").as_posix(), _render_item_ids(spec, package_name)),
        _write_java(root, (src_main / "registry/ModItems.java").as_posix(), _render_items(spec, package_name)),
        _write_java(root, (src_main / "state/ModState.java").as_posix(), _render_state(spec, package_name)),
    ]

    for rel_sub, rendered in (
        ("registry/ModBlockEntities.java", _render_block_entities(spec, package_name)),
        ("registry/ModDataComponents.java", _render_data_components(spec, package_name)),
        ("registry/ModEffects.java", _render_effects(spec, package_name)),
    ):
        if rendered is not None:
            java_files.append(_write_java(root, (src_main / rel_sub).as_posix(), rendered))

    hook_files: dict[str, str] = {}
    for hook in spec["hooks"]:
        cls_name = to_pascal(hook["id"]) + "Handler"
        rel = (src_main / "hooks" / f"{cls_name}.java").as_posix()
        java_files.append(
            _write_java(
                root,
                rel,
                render_hook_java(
                    package_name,
                    hook,
                    has_components=has_comp,
                    has_effects=has_eff,
                    has_block_entities=has_be,
                ),
            )
        )
        hook_files[hook["id"]] = rel

    java_files.append(
        _write_java(
            root,
            (src_main / f"{main_class}.java").as_posix(),
            _render_main(
                spec,
                package_name,
                main_class,
                has_components=has_comp,
                has_effects=has_eff,
                has_block_entities=has_be,
            ),
        )
    )
    java_files.append(
        _write_java(
            root,
            (src_test / f"{gametest_class}.java").as_posix(),
            _render_gametest(
                spec,
                package_name,
                gametest_class,
                has_components=has_comp,
                has_effects=has_eff,
            ),
        )
    )

    resource_files = emit_resources_v2(
        spec,
        root,
        main_entrypoint=f"{package_name}.{main_class}",
        gametest_entrypoint=f"{package_name}.{gametest_class}",
    )

    return CompiledModV2(
        mod_id=spec["mod_id"],
        package_name=package_name,
        main_class=f"{package_name}.{main_class}",
        gametest_class=f"{package_name}.{gametest_class}",
        java_files=tuple(java_files),
        resource_files=tuple(resource_files),
        hook_files=hook_files,
        api_summary=_build_api_summary(spec, package_name),
    )
