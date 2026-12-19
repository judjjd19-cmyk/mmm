"""End-to-end tests for the 4-stage MMM v2 Direct-Spec Compiler."""
from __future__ import annotations

from copy import deepcopy
import json
from pathlib import Path

import pytest

from minecraft_mod_ai.v2 import (
    CompileResult,
    ModSpecV2Error,
    author_all_hooks,
    author_mod_spec_v2,
    compile_and_repair_v2,
    compile_mod_spec_v2,
    parse_javac_errors,
    V2RunConfig,
    run_v2_pipeline,
    validate_mod_spec_v2,
)


def _sample_spec() -> dict:
    return {
        "schema_version": "mmm/mod-spec-v2",
        "mod_id": "seasonal_farming",
        "display_name": "Seasonal Farming & Cooking",
        "description": "Grow seasonal crops and cook seasonal dishes.",
        "items": [
            {"id": "strawberry_seeds", "display_name": "Strawberry Seeds", "kind": "seed", "plants_block": "strawberry_crop"},
            {"id": "strawberry", "display_name": "Strawberry", "kind": "food", "nutrition": 4, "saturation": 0.4},
            {
                "id": "spring_salad",
                "display_name": "Spring Salad",
                "kind": "food",
                "nutrition": 8,
                "saturation": 0.8,
                "effect": "foraging_boost",
                "effect_duration_ticks": 600,
                "effect_amplifier": 0,
            },
        ],
        "blocks": [
            {"id": "strawberry_crop", "display_name": "Strawberry Crop", "kind": "crop", "hardness": 0.2, "drop_item": "strawberry"},
            {"id": "cooking_station", "display_name": "Cooking Station", "kind": "station", "hardness": 2.0, "has_block_entity": True},
        ],
        "data_components": [
            {"id": "seasonal_crop_growth", "codec": "compound_tag"},
            {"id": "season_tag", "codec": "string"},
        ],
        "status_effects": [
            {"id": "foraging_boost", "display_name": "Foraging Boost", "category": "BENEFICIAL", "color": 8308816},
        ],
        "recipes": [
            {
                "id": "spring_salad_recipe",
                "type": "shapeless",
                "ingredients": ["strawberry", "minecraft:bowl"],
                "result": "spring_salad",
                "count": 1,
            },
            {
                "id": "cooking_station_recipe",
                "type": "shaped",
                "pattern": ["III", "I I", "SSS"],
                "key": {"I": "minecraft:iron_ingot", "S": "minecraft:stone"},
                "result": "cooking_station",
                "count": 1,
            },
        ],
        "world_state": [
            {"name": "current_season", "java_type": "String", "default_literal": '"SPRING"'},
            {"name": "season_day", "java_type": "int", "default_literal": "0"},
        ],
        "hooks": [
            {
                "id": "advance_season_daily",
                "event": "END_LEVEL_TICK",
                "reads_state": ["current_season", "season_day"],
                "writes_state": ["current_season", "season_day"],
                "spec": "Cycle current_season every 24000 ticks.",
            },
            {
                "id": "cook_seasonal_dish",
                "event": "USE_BLOCK",
                "target_block": "cooking_station",
                "target_item": "strawberry",
                "reads_state": ["current_season"],
                "writes_state": [],
                "spec": "When using strawberry on cooking_station, craft spring_salad.",
            },
        ],
    }


def test_validate_mod_spec_v2_accepts_valid_and_rejects_broken_refs():
    spec = _sample_spec()
    assert validate_mod_spec_v2(spec)["mod_id"] == "seasonal_farming"

    overlap = deepcopy(spec)
    overlap["items"].append({"id": "cooking_station", "display_name": "Dup", "kind": "generic"})
    with pytest.raises(ModSpecV2Error, match="both items and blocks"):
        validate_mod_spec_v2(overlap)

    bad_state = deepcopy(spec)
    bad_state["world_state"][1]["default_literal"] = '"not_an_int"'
    with pytest.raises(ModSpecV2Error, match="does not match java_type"):
        validate_mod_spec_v2(bad_state)

    bad_hook = deepcopy(spec)
    bad_hook["hooks"][0]["reads_state"].append("missing_var")
    with pytest.raises(ModSpecV2Error, match="undeclared world_state"):
        validate_mod_spec_v2(bad_hook)


def test_author_mod_spec_v2_repairs_once_on_validation_error():
    broken = deepcopy(_sample_spec())
    broken["items"][0]["plants_block"] = "nonexistent_crop"
    fixed = _sample_spec()

    class Router:
        def __init__(self):
            self.replies = iter([broken, fixed])
            self.calls = []

        def generate_structured_data(self, role, messages, *, data_name, parameters):
            self.calls.append((role, data_name, json.loads(messages[-1]["content"])))
            return next(self.replies)

    router = Router()
    result = author_mod_spec_v2(router, "계절마다 다른 작물을 재배하고 요리하는 모드를 만들어줘.", mod_id="custom_farm")
    assert result["mod_id"] == "custom_farm"
    assert len(router.calls) == 2
    assert router.calls[1][1] == "v2_mod_spec_repair"
    assert any("nonexistent_crop" in err for err in router.calls[1][2]["validation_errors"])


def test_compile_mod_spec_v2_emits_complete_fabric_26_2_registries_and_resources(tmp_path):
    spec = _sample_spec()
    compiled = compile_mod_spec_v2(spec, tmp_path, package_name="ai.minecraft.generated.seasonal_farming")

    comp_src = (tmp_path / "src/main/java/ai/minecraft/generated/seasonal_farming/registry/ModDataComponents.java").read_text("utf-8")
    assert "CompoundTag.CODEC" in comp_src
    assert "ByteBufCodecs.COMPOUND_TAG" in comp_src
    assert "public static void register()" in comp_src

    be_src = (tmp_path / "src/main/java/ai/minecraft/generated/seasonal_farming/registry/ModBlockEntities.java").read_text("utf-8")
    assert "FabricBlockEntityTypeBuilder.create(CookingStationBlockEntity::new, ModBlocks.COOKING_STATION)" in be_src

    eff_src = (tmp_path / "src/main/java/ai/minecraft/generated/seasonal_farming/registry/ModEffects.java").read_text("utf-8")
    assert "Registry.registerForHolder" in eff_src and "MobEffectCategory.BENEFICIAL" in eff_src

    main_src = (tmp_path / "src/main/java/ai/minecraft/generated/seasonal_farming/SeasonalFarmingMod.java").read_text("utf-8")
    assert "ModDataComponents.register();" in main_src
    assert "ModBlockEntities.register();" in main_src
    assert "ModEffects.register();" in main_src
    assert "ServerTickEvents.END_LEVEL_TICK.register(AdvanceSeasonDailyHandler::handle);" in main_src
    assert "UseBlockCallback.EVENT.register(CookSeasonalDishHandler::handle);" in main_src

    mod_json = json.loads((tmp_path / "src/main/resources/fabric.mod.json").read_text("utf-8"))
    assert mod_json["entrypoints"]["main"] == ["ai.minecraft.generated.seasonal_farming.SeasonalFarmingMod"]
    assert (tmp_path / "src/main/resources/data/seasonal_farming/recipe/spring_salad_recipe.json").is_file()
    assert (tmp_path / "src/gametest/java/ai/minecraft/generated/seasonal_farming/SeasonalFarmingModGameTests.java").is_file()
    assert set(compiled.hook_files) == {"advance_season_daily", "cook_seasonal_dish"}


def test_behavior_author_and_targeted_repair_loop_fixes_only_failing_hook(tmp_path):
    spec = _sample_spec()
    compiled = compile_mod_spec_v2(spec, tmp_path, package_name="ai.minecraft.generated.seasonal_farming")
    hook_rel = compiled.hook_files["cook_seasonal_dish"]

    class HookRouter:
        def __init__(self):
            self.calls = []

        def generate_structured_data(self, role, messages, *, data_name, parameters):
            self.calls.append(data_name)
            if data_name.endswith("_repair_1"):
                return {
                    "extra_imports": ["net.minecraft.world.item.ItemStack", "evil.foreign.Hack"],
                    "body": "if (level.isClientSide()) return InteractionResult.PASS;\nreturn InteractionResult.SUCCESS;",
                }
            if "advance_season_daily" in data_name:
                return {"extra_imports": [], "body": "if (level.getDayTime() % 24000L == 0L) { ModState.setSeasonDay(ModState.getSeasonDay() + 1); }"}
            return {"extra_imports": [], "body": "return BrokenSymbol.NOPE;"}

    router = HookRouter()
    author_all_hooks(router, spec, compiled, tmp_path, max_workers=2)
    assert "BrokenSymbol.NOPE" in (tmp_path / hook_rel).read_text("utf-8")

    attempts = {"n": 0}

    def fake_compile(root: Path) -> CompileResult:
        attempts["n"] += 1
        if attempts["n"] == 1:
            return CompileResult(
                passed=False,
                log_text=f"{root / hook_rel}:18: error: cannot find symbol\n        return BrokenSymbol.NOPE;\n               ^",
            )
        return CompileResult(passed=True, log_text="BUILD SUCCESSFUL")

    parsed = parse_javac_errors(f"{tmp_path / hook_rel}:18: error: cannot find symbol", tmp_path)
    assert hook_rel in parsed

    outcome = compile_and_repair_v2(router, spec, compiled, tmp_path, compile_fn=fake_compile, max_rounds=3)
    assert outcome.passed is True
    assert outcome.rounds_used == 1
    assert outcome.repaired_hooks == ("cook_seasonal_dish",)
    repaired_src = (tmp_path / hook_rel).read_text("utf-8")
    assert "InteractionResult.SUCCESS" in repaired_src
    assert "evil.foreign.Hack" not in repaired_src


def test_run_v2_pipeline_end_to_end_with_stub_gradle(tmp_path):
    spec = _sample_spec()

    class FullRouter:
        def __init__(self):
            self.calls = []

        def generate_structured_data(self, role, messages, *, data_name, parameters):
            self.calls.append(data_name)
            if data_name == "v2_mod_spec":
                return spec
            if "advance_season_daily" in data_name:
                return {"extra_imports": [], "body": "ModState.setSeasonDay(ModState.getSeasonDay() + 1);"}
            return {"extra_imports": [], "body": "return InteractionResult.PASS;"}

    class FakeReport:
        def __init__(self, ok: bool, jar_path: str | None = None):
            self.ok = ok
            self.jar_path = jar_path
            self.status = "PASS" if ok else "FAIL"
            self.error = None
            self.commands = ()

        def passed(self) -> bool:
            return self.ok

        def to_dict(self) -> dict:
            return {"status": self.status, "jar_path": self.jar_path}

    class FakeGradle:
        def compile_java(self, project_root: Path):
            return FakeReport(True)

        def build(self, project_root: Path, *, run_gametest: bool = True):
            jar = project_root / "build/libs/seasonal_farming-1.0.0.jar"
            jar.parent.mkdir(parents=True, exist_ok=True)
            jar.write_bytes(b"PK\x05\x06" + b"\x00" * 18)
            return FakeReport(True, str(jar))

    router = FullRouter()
    res = run_v2_pipeline(
        "계절마다 다른 작물을 재배하고 요리하는 모드를 만들어줘.",
        router=router,
        workspace_root=tmp_path,
        run_name="e2e",
        config=V2RunConfig(
            run_build=True,
            run_gametest=True,
            prepare_scaffold_fn=lambda root, **kw: root.mkdir(parents=True, exist_ok=True) or root,
            gradle_runner=FakeGradle(),
        ),
    )
    assert res.status == "VERIFIED_BUILD"
    assert res.jar_path is not None and Path(res.jar_path).is_file()
    assert len(router.calls) == 3
    assert res.repair_rounds == 0
    assert (Path(res.project_root) / ".minecraft_ai/mod-spec-v2.json").is_file()

@pytest.mark.parametrize(
    "source_path",
    [
        r"C:\Work Area\generated\src\main\java\example\TestHook.java",
        "/work area/generated/src/main/java/example/TestHook.java",
    ],
)
def test_javac_errors_accept_absolute_windows_and_posix_paths(source_path, tmp_path):
    diagnostics = parse_javac_errors(f"{source_path}:18: error: cannot find symbol", tmp_path)
    assert diagnostics == {"src/main/java/example/TestHook.java": ["line 18: cannot find symbol"]}


def test_v2_authors_every_hook_with_one_worker(tmp_path):
    spec = _sample_spec()
    compiled = compile_mod_spec_v2(spec, tmp_path, package_name="com.example.farm")

    class Router:
        def __init__(self):
            self.calls = []

        def generate_structured_data(self, role, messages, *, data_name, parameters):
            self.calls.append(data_name)
            body = (
                "ModState.setSeasonDay(7);"
                if data_name.endswith("advance_season_daily")
                else "return InteractionResult.SUCCESS;"
            )
            return {"extra_imports": [], "body": body}

    router = Router()
    authored = author_all_hooks(router, spec, compiled, tmp_path, max_workers=1)
    assert authored == compiled.hook_files
    assert router.calls == ["v2_hook_" + hook["id"] for hook in spec["hooks"]]
    assert "InteractionResult.SUCCESS" in (
        tmp_path / authored["cook_seasonal_dish"]
    ).read_text(encoding="utf-8")


def test_v2_repairs_both_failing_hooks_with_their_own_diagnostics(tmp_path):
    spec = _sample_spec()
    compiled = compile_mod_spec_v2(spec, tmp_path, package_name="com.example.farm")
    calls = {}

    class Router:
        def generate_structured_data(self, role, messages, *, data_name, parameters):
            request = json.loads(messages[1]["content"])
            hook = request["hook"]["id"]
            calls[hook] = request["javac_errors"]
            return {
                "extra_imports": [],
                "body": "return;" if hook == "advance_season_daily" else "return InteractionResult.PASS;",
            }

    diagnostics = "\n".join(
        f"{tmp_path / path}:12: error: missing {hid}" for hid, path in compiled.hook_files.items()
    )
    runs = iter([CompileResult(False, diagnostics), CompileResult(True, "BUILD SUCCESSFUL")])
    outcome = compile_and_repair_v2(
        Router(), spec, compiled, tmp_path, compile_fn=lambda _: next(runs)
    )
    assert outcome.passed
    assert outcome.repaired_hooks == tuple(sorted(compiled.hook_files))
    assert all(f"missing {hid}" in calls[hid][0] for hid in compiled.hook_files)
