from __future__ import annotations

import json
from pathlib import Path
import pytest

from minecraft_mod_ai.artifact_job import ArtifactJob
from minecraft_mod_ai.artifact_materializer import (
    MaterializeError,
    materialize_binary_asset,
    materialize_java_patch,
    materialize_job_output,
    materialize_json_merge,
    materialize_whole_file,
)


def test_materialize_whole_file(tmp_path: Path):
    target = tmp_path / "hello.txt"
    r1 = materialize_whole_file(target, "hello world")
    assert r1.status == "SUCCESS"
    assert r1.before_sha256 is None
    assert r1.after_sha256 is not None
    assert target.read_text(encoding="utf-8") == "hello world"

    # Overwrite
    r2 = materialize_whole_file(target, "hello modified")
    assert r2.status == "SUCCESS"
    assert r2.before_sha256 == r1.after_sha256
    assert target.read_text(encoding="utf-8") == "hello modified"


def test_materialize_java_patch(tmp_path: Path):
    target = tmp_path / "ModItems.java"
    target.write_text(
        "public class ModItems {\n"
        "    /* MMM:item_registry */\n"
        "}\n",
        encoding="utf-8",
    )

    # Patch with keep_anchor=True
    r1 = materialize_java_patch(
        target,
        "/* MMM:item_registry */",
        "public static final Item RAW_LUNITE = ...;",
        keep_anchor=True,
    )
    assert r1.status == "SUCCESS"
    content = target.read_text(encoding="utf-8")
    assert "public static final Item RAW_LUNITE = ...;" in content
    assert "/* MMM:item_registry */" in content

    # Error on missing anchor
    with pytest.raises(MaterializeError, match="ANCHOR_NOT_FOUND"):
        materialize_java_patch(target, "/* NON_EXISTENT */", "code")


def test_materialize_json_merge(tmp_path: Path):
    target = tmp_path / "en_us.json"
    r1 = materialize_json_merge(target, {"item.space.lunite": "Lunite"})
    assert r1.status == "SUCCESS"
    data = json.loads(target.read_text(encoding="utf-8"))
    assert data == {"item.space.lunite": "Lunite"}

    # Merge another key
    r2 = materialize_json_merge(target, {"item.space.raw_lunite": "Raw Lunite"})
    assert r2.status == "SUCCESS"
    assert r2.before_sha256 == r1.after_sha256
    data2 = json.loads(target.read_text(encoding="utf-8"))
    assert data2 == {
        "item.space.lunite": "Lunite",
        "item.space.raw_lunite": "Raw Lunite",
    }


def test_materialize_binary_asset(tmp_path: Path):
    target = tmp_path / "texture.png"
    fake_png = b"\x89PNG\r\n\x1a\nfake_image_data"
    r = materialize_binary_asset(target, fake_png)
    assert r.status == "SUCCESS"
    assert target.read_bytes() == fake_png


def test_materialize_job_output_dispatch(tmp_path: Path):
    # Test java_patch dispatch
    java_file = tmp_path / "ModItems.java"
    java_file.write_text("class ModItems { /* MMM:reg */ }", encoding="utf-8")
    job = ArtifactJob(
        job_id="test.reg",
        template_id="fabric/item/register_basic",
        owner_module="raw_lunite",
        target_path=str(java_file),
        anchor="/* MMM:reg */",
    )
    receipt = materialize_job_output(job, "Item RAW_LUNITE;", base_dir=tmp_path)
    assert receipt.operation == "java_patch"
    assert "Item RAW_LUNITE;" in java_file.read_text(encoding="utf-8")


def test_materialize_whole_file_expected_sha256(tmp_path: Path):
    target = tmp_path / "guarded.txt"
    r1 = materialize_whole_file(target, "version 1")
    assert r1.status == "SUCCESS"

    # Mismatch raises
    with pytest.raises(MaterializeError, match="SHA_MISMATCH"):
        materialize_whole_file(target, "version 2", expected_sha256="bad_sha")

    # Match succeeds
    r2 = materialize_whole_file(target, "version 2", expected_sha256=r1.after_sha256)
    assert r2.status == "SUCCESS"
    assert target.read_text(encoding="utf-8") == "version 2"


def test_materialize_java_patch_ambiguous_anchor(tmp_path: Path):
    target = tmp_path / "Ambiguous.java"
    target.write_text("/* MMM:dup */\n/* MMM:dup */", encoding="utf-8")
    with pytest.raises(MaterializeError, match="ANCHOR_AMBIGUOUS"):
        materialize_java_patch(target, "/* MMM:dup */", "code")


def test_materialize_json_merge_corrupted_fails_closed(tmp_path: Path):
    target = tmp_path / "corrupted.json"
    target.write_text("{ not valid json !!!", encoding="utf-8")
    with pytest.raises(MaterializeError, match="JSON_CORRUPTED"):
        materialize_json_merge(target, {"key": "val"})


def test_materialize_json_merge_conflict_fails_closed(tmp_path: Path):
    target = tmp_path / "lang.json"
    target.write_text(json.dumps({"item.test": "Existing"}), encoding="utf-8")
    with pytest.raises(MaterializeError, match="JSON_KEY_CONFLICT"):
        materialize_json_merge(target, {"item.test": "Conflicting"})


def test_ensure_artifact_scaffolding_includes_blocks(tmp_path: Path):
    from minecraft_mod_ai.artifact_materializer import ensure_artifact_scaffolding

    ensure_artifact_scaffolding(
        tmp_path,
        mod_id="space",
        package_name="net.space",
        main_class="SpaceMod",
    )
    block_ids = tmp_path / "src" / "main" / "java" / "net" / "space" / "registry" / "ModBlockIds.java"
    assert block_ids.is_file()
    assert "/* MMM:block_keys */" in block_ids.read_text(encoding="utf-8")

    blocks = tmp_path / "src" / "main" / "java" / "net" / "space" / "registry" / "ModBlocks.java"
    assert blocks.is_file()
    assert "/* MMM:block_registry */" in blocks.read_text(encoding="utf-8")

    main_class = tmp_path / "src" / "main" / "java" / "net" / "space" / "SpaceMod.java"
    assert main_class.is_file()
    main_content = main_class.read_text(encoding="utf-8")
    assert "ModBlocks.initialize();" in main_content
    assert "ModItems.initialize();" in main_content



def test_explicit_replace_requires_matching_existing_hash(tmp_path):
    from hashlib import sha256

    target = tmp_path / "owned.txt"
    target.write_bytes(b"original")
    job = ArtifactJob("replace", "test", "owner", "owned.txt", operation="REPLACE_FILE")
    with pytest.raises(MaterializeError, match="REPLACE_REQUIRES_BEFORE_HASH"):
        materialize_job_output(job, "changed", base_dir=tmp_path)
    job.expected_sha256 = "stale"
    with pytest.raises(MaterializeError, match="SHA_MISMATCH"):
        materialize_job_output(job, "changed", base_dir=tmp_path)
    assert target.read_bytes() == b"original"
    job.expected_sha256 = sha256(b"original").hexdigest()
    receipt = materialize_job_output(job, "changed", base_dir=tmp_path)
    assert receipt.before_sha256 == job.expected_sha256
    assert target.read_bytes() == b"changed"


def test_explicit_array_merge_preserves_siblings_and_rejects_objects(tmp_path):
    target = tmp_path / "values.json"
    target.write_text('[{"id":"old"}]', encoding="utf-8")
    job = ArtifactJob("merge", "test", "owner", "values.json", operation="JSON_ARRAY_MERGE")
    materialize_job_output(job, [{"id":"old"}, {"id":"new"}], base_dir=tmp_path)
    assert json.loads(target.read_text()) == [{"id":"old"}, {"id":"new"}]
    before = target.read_bytes()
    with pytest.raises(MaterializeError, match="JSON_ARRAY_REQUIRED"):
        materialize_job_output(job, {}, base_dir=tmp_path)
    assert target.read_bytes() == before


def test_explicit_binary_ownership_and_target_confinement(tmp_path):
    job = ArtifactJob("image", "test", "owner", "texture.bin", operation="BINARY_WRITE")
    with pytest.raises(MaterializeError, match="BINARY_BYTES_REQUIRED"):
        materialize_job_output(job, "text", base_dir=tmp_path)
    materialize_job_output(job, b"image bytes", base_dir=tmp_path)
    materialize_job_output(job, b"image bytes", base_dir=tmp_path)
    with pytest.raises(MaterializeError, match="EXCLUSIVE_FILE_CONFLICT"):
        materialize_job_output(job, b"different", base_dir=tmp_path)
    assert (tmp_path / "texture.bin").read_bytes() == b"image bytes"
    job.target_path = "../escaped.bin"
    with pytest.raises(MaterializeError, match="TARGET_ESCAPE"):
        materialize_job_output(job, b"escape", base_dir=tmp_path)


def test_block_scaffold_includes_real_block_item_types_for_recipe_results(tmp_path: Path):
    from minecraft_mod_ai.artifact_materializer import ensure_artifact_scaffolding

    package = "ai.minecraft.generated.mmm_debug_crystal"
    ensure_artifact_scaffolding(
        tmp_path,
        mod_id="mmm_debug_crystal",
        package_name=package,
    )
    blocks = (
        tmp_path / "src/main/java"
        / Path(package.replace(".", "/"))
        / "registry/ModBlocks.java"
    )
    original = blocks.read_text(encoding="utf-8")
    for symbol in (
        "net.minecraft.world.item.BlockItem",
        "net.minecraft.world.item.Item",
        "net.minecraft.resources.ResourceKey",
        "net.minecraft.core.registries.Registries",
        "net.minecraft.world.level.block.state.BlockBehaviour",
    ):
        assert f"import {symbol};" in original

    # Simulate a previously prepared run with an old scaffold. Updating the
    # prepared scaffold must not delete the existing registry body or its anchor.
    outdated = original.replace(
        "import net.minecraft.world.item.BlockItem;\\n", ""
    ).replace(
        "import net.minecraft.resources.ResourceKey;\\n", ""
    )
    blocks.write_text(outdated, encoding="utf-8")
    ensure_artifact_scaffolding(
        tmp_path,
        mod_id="mmm_debug_crystal",
        package_name=package,
    )
    updated = blocks.read_text(encoding="utf-8")
    assert updated == original
    ensure_artifact_scaffolding(
        tmp_path,
        mod_id="mmm_debug_crystal",
        package_name=package,
    )
    assert blocks.read_text(encoding="utf-8") == updated


@pytest.mark.parametrize("link_parent", [False, True])
def test_materializer_rejects_symlink_targets_without_modifying_owner(tmp_path, link_parent):
    owned = tmp_path / "owned"
    owned.mkdir()
    target = owned / "existing.txt"
    target.write_bytes(b"unchanged")

    if link_parent:
        alias_dir = tmp_path / "linked-dir"
        alias_dir.symlink_to(owned, target_is_directory=True)
        alias = alias_dir / "existing.txt"
    else:
        alias = tmp_path / "linked-file.txt"
        alias.symlink_to(target)

    with pytest.raises(MaterializeError, match="TARGET_SYMLINK"):
        materialize_whole_file(alias, "invalid", base_dir=tmp_path)
    assert target.read_bytes() == b"unchanged"
    assert alias.is_symlink() if not link_parent else alias_dir.is_symlink()


def test_rendered_template_cannot_redirect_output_when_job_operation_unspecified(
        tmp_path, monkeypatch):
    from minecraft_mod_ai import artifact_template_runner, task_template_catalog

    job = ArtifactJob(
        job_id="target-identity", template_id="test/mutable-path",
        owner_module="test", target_path="original.txt", operation="",
    )
    receipt = {
        "status": "PASS", "target_file": "unapproved.txt",
        "anchor": "", "rendered_output": "candidate",
        "validations": [], "ports_published": {},
    }
    monkeypatch.setattr(
        artifact_template_runner, "prepare_artifact_template",
        lambda *_a, **_k: dict(receipt),
    )
    monkeypatch.setattr(
        task_template_catalog, "load_template",
        lambda *_a, **_k: {"target": {"operation": "CREATE_FILE"}},
    )
    with pytest.raises(ValueError, match="TEMPLATE_JOB_TARGET_DRIFT"):
        artifact_template_runner.execute_artifact_template(
            job, context={}, base_dir=tmp_path,
        )
    assert not (tmp_path / "unapproved.txt").exists()
    assert not (tmp_path / "original.txt").exists()


def test_repeated_item_integration_initializer_is_exactly_once(tmp_path: Path):
    source = tmp_path / "src/main/java/example/Mod.java"
    source.parent.mkdir(parents=True)
    source.write_text(
        "class Mod {\n    void onInitialize() {\n"
        "        /* MMM:init */\n    }\n}\n",
        encoding="utf-8",
    )
    receipts = [
        materialize_java_patch(
            source, "/* MMM:init */", "ModItems.initialize();",
            base_dir=tmp_path,
        )
        for _ in range(20)
    ]
    result = source.read_text(encoding="utf-8")
    assert result.count("ModItems.initialize();") == 1
    assert receipts[0].details["already_present"] is False
    assert all(row.details["already_present"] is True for row in receipts[1:])
    assert all(row.status == "SUCCESS" for row in receipts)


def test_parallel_shared_initializer_patches_are_serialized(tmp_path: Path):
    from concurrent.futures import ThreadPoolExecutor

    target = tmp_path / "src/main/java/example/Mod.java"
    target.parent.mkdir(parents=True)
    target.write_text("class Mod {\n    /* MMM:init */\n}\n", encoding="utf-8")
    steps = [
        "ModItems.initialize();",
        "ModBlocks.initialize();",
        "ModItems.initialize();",
        "ModBlocks.initialize();",
    ]
    with ThreadPoolExecutor(max_workers=4) as workers:
        receipts = list(workers.map(
            lambda step: materialize_java_patch(
                target, "/* MMM:init */", step, base_dir=tmp_path,
            ),
            steps,
        ))
    source = target.read_text(encoding="utf-8")
    assert source.count("ModItems.initialize();") == 1
    assert source.count("ModBlocks.initialize();") == 1
    assert all(receipt.status == "SUCCESS" for receipt in receipts)


def test_parallel_language_resource_merges_cannot_lose_entries(tmp_path: Path):
    from concurrent.futures import ThreadPoolExecutor

    target = tmp_path / "src/main/resources/assets/example/lang/en_us.json"
    updates = [
        {f"item.example.item_{index}": f"Item {index}"}
        for index in range(40)
    ]
    with ThreadPoolExecutor(max_workers=8) as workers:
        results = list(workers.map(
            lambda row: materialize_json_merge(
                target, row, base_dir=tmp_path,
            ),
            updates,
        ))
    actual = json.loads(target.read_text(encoding="utf-8"))
    assert len(actual) == len(updates)
    assert all(actual.get(key) == value
               for row in updates for key, value in row.items())
    assert all(receipt.status == "SUCCESS" for receipt in results)


def test_parallel_json_array_merges_do_not_drop_independent_records(tmp_path: Path):
    from concurrent.futures import ThreadPoolExecutor

    relative = "src/main/resources/data/example/tags/items/all.json"
    def publish(number: int):
        job = ArtifactJob(
            job_id=f"record-{number}",
            template_id="test/array",
            owner_module=f"owner-{number}",
            target_path=relative,
            operation="JSON_ARRAY_MERGE",
        )
        return materialize_job_output(
            job, [{"id": f"example:item_{number}"}], base_dir=tmp_path,
        )
    with ThreadPoolExecutor(max_workers=10) as workers:
        results = list(workers.map(publish, range(40)))
    content = json.loads((tmp_path / relative).read_text(encoding="utf-8"))
    assert len(content) == 40
    assert {row["id"] for row in content} == {
        f"example:item_{index}" for index in range(40)
    }
    assert all(row.status == "SUCCESS" for row in results)


def test_missing_replace_target_does_not_recreate_with_stale_hash(tmp_path):
    target = tmp_path / "missing.txt"
    with pytest.raises(MaterializeError, match="SHA_MISMATCH"):
        materialize_whole_file(target, "replacement", expected_sha256="0" * 64)
    assert not target.exists()


def test_parallel_replacements_cannot_both_claim_the_same_before_hash(tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    target = tmp_path / "owned.txt"
    initial = materialize_whole_file(target, "original", base_dir=tmp_path)
    def write(value):
        job = ArtifactJob(value, "test", "owner", "owned.txt",
                          operation="REPLACE_FILE", expected_sha256=initial.after_sha256)
        try:
            return materialize_job_output(job, value, base_dir=tmp_path).status
        except MaterializeError as exc:
            assert "SHA_MISMATCH" in str(exc)
            return "CONFLICT"
    with ThreadPoolExecutor(max_workers=2) as workers:
        outcomes = list(workers.map(write, ("first", "second")))
    assert sorted(outcomes) == ["CONFLICT", "SUCCESS"]
    assert target.read_text() in {"first", "second"}


def test_parallel_alternate_resource_roots_have_one_owner(tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    paths = ["src/main/resources/data/demo/recipe/a.json",
             "src/main/generated/data/demo/recipe/a.json"]
    def write(path):
        job = ArtifactJob(path, "test", "owner", path, operation="CREATE_FILE")
        try:
            return materialize_job_output(job, "{}", base_dir=tmp_path).status
        except MaterializeError as exc:
            assert "RESOURCE_OWNERSHIP_CONFLICT" in str(exc)
            return "CONFLICT"
    with ThreadPoolExecutor(max_workers=2) as workers:
        outcomes = list(workers.map(write, paths))
    assert sorted(outcomes) == ["CONFLICT", "SUCCESS"]
    assert sum((tmp_path / path).is_file() for path in paths) == 1


def test_scaffold_anchor_migration_preserves_existing_initializer_calls(tmp_path):
    from minecraft_mod_ai.artifact_materializer import ensure_artifact_scaffolding
    ensure_artifact_scaffolding(tmp_path, mod_id="demo", package_name="test.demo")
    main = tmp_path / "src/main/java/test/demo/DemoMod.java"
    main.write_text(main.read_text().replace("/* MMM:init */", ""))
    ensure_artifact_scaffolding(tmp_path, mod_id="demo", package_name="test.demo")
    result = main.read_text()
    assert result.count("ModBlocks.initialize();") == 1
    assert result.count("ModItems.initialize();") == 1
    assert result.count("/* MMM:init */") == 1
