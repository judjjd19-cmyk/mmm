"""Full-build repair requires exact typed source provenance and repair context."""
from pathlib import Path
import hashlib
import json

from minecraft_mod_ai import production_compiler_repair as pc

TARGET = "src/main/java/demo/Alien.java"
SOURCE = "package demo; public class Alien { public void init(){ BAD(); } }"


def _fixture(tmp_path):
    dest = tmp_path / TARGET
    dest.parent.mkdir(parents=True)
    dest.write_text(SOURCE, encoding="utf-8")
    authored = tmp_path / ".mmm" / "construction_authorship"
    authored.mkdir(parents=True)
    from minecraft_mod_ai.construction_coverage import _authored_source_path
    _authored_source_path(tmp_path, TARGET).write_text(json.dumps({
        "schema_version": "mmm/construction-authorship-v2",
        "status": "TYPED_SOURCE_RENDERED_RUNTIME_UNVERIFIED",
        "target_path": TARGET,
        "source_sha256": hashlib.sha256(SOURCE.encode()).hexdigest(),
    }), encoding="utf-8")
    return dest


def test_real_owned_javac_diagnostic_can_invoke_one_model_repair(tmp_path, monkeypatch):
    _fixture(tmp_path)
    calls = []
    def repair(router, root, *, target_path, typed_repair_context, initial_diagnostics):
        assert len(initial_diagnostics) == 1
        assert initial_diagnostics[0]["path"] == target_path
        assert initial_diagnostics[0]["message"] == "cannot find symbol BAD"
        assert typed_repair_context["source_sha256"] == hashlib.sha256(SOURCE.encode()).hexdigest()
        calls.append(target_path)
        original_sha = hashlib.sha256(
            (Path(root)/target_path).read_bytes()).hexdigest()
        repaired_source = SOURCE.replace("BAD()", "System.out.println(1)")
        (Path(root)/target_path).write_text(repaired_source, encoding="utf-8")
        return {"status": "COMPILED", "compile_passed": True,
                "original_sha256": original_sha,
                "compiled_sha256": hashlib.sha256(
                    repaired_source.encode()).hexdigest()}
    monkeypatch.setattr(
        "minecraft_mod_ai.focused_method_compile_repair.repair_staged_java_with_model", repair)
    report = pc.repair_failed_build_with_model(object(), tmp_path, {
        "status": "FAIL", "diagnostics": [{
            "path": TARGET, "line": 1, "source": "javac", "severity": 1,
            "message": "cannot find symbol BAD",
        }],
    }, typed_repair_contexts={TARGET: {"target_path": TARGET,
        "source_sha256": hashlib.sha256(SOURCE.encode()).hexdigest()}})
    assert report["status"] == "COMPILER_REPAIRED"
    assert report["build_recheck_required"] is True
    assert calls == [TARGET]


def test_gametest_failure_does_not_invoke_model(tmp_path):
    _fixture(tmp_path)
    report = pc.repair_failed_build_with_model(object(), tmp_path, {
        "status": "FAIL",
        "diagnostics": [{"path": TARGET, "line": 1, "source": "runtime",
                         "severity": 1, "message": "assertion failed"}],
    })
    assert report["status"] == "NO_OWNED_JAVAC_ERROR"
    assert not report["build_recheck_required"]


def test_source_hash_mismatch_revokes_authority(tmp_path):
    target = _fixture(tmp_path)
    target.write_text(SOURCE + "// altered", encoding="utf-8")
    report = pc.repair_failed_build_with_model(object(), tmp_path, {
        "status": "FAIL", "diagnostics": [{"path": TARGET, "source": "javac",
                                        "line": 1, "severity": 1}],
    })
    assert report["status"] == "NO_OWNED_JAVAC_ERROR"


def test_group_repair_requires_typed_context_for_every_diagnosed_owner(tmp_path):
    _fixture(tmp_path)
    other = tmp_path / "src/main/java/demo/Other.java"
    other.write_text(SOURCE.replace("Alien", "Other"), encoding="utf-8")
    from minecraft_mod_ai.construction_coverage import _authored_source_path
    _authored_source_path(tmp_path, "src/main/java/demo/Other.java").write_text(json.dumps({
        "schema_version": "mmm/construction-authorship-v2",
        "status": "TYPED_SOURCE_RENDERED_RUNTIME_UNVERIFIED",
        "target_path": "src/main/java/demo/Other.java",
        "source_sha256": hashlib.sha256(other.read_bytes()).hexdigest(),
    }))
    report = pc.repair_failed_build_with_model(object(), tmp_path, {
        "status": "FAIL", "diagnostics": [
            {"path": path, "source": "javac", "severity": 1}
            for path in (TARGET, "src/main/java/demo/Other.java")
        ],
    })
    assert report["status"] == "TYPED_REPAIR_CONTEXT_REQUIRED"
    assert not report["build_recheck_required"]
    assert (tmp_path / TARGET).read_text() == SOURCE
    assert other.read_text() == SOURCE.replace("Alien", "Other")

def test_legacy_direct_receipt_cannot_authorize_final_repair(tmp_path):
    _fixture(tmp_path)
    from minecraft_mod_ai.construction_coverage import _authored_source_path
    receipt = _authored_source_path(tmp_path, TARGET)
    row = json.loads(receipt.read_text())
    row.update(schema_version="mmm/construction-authorship-v1",
               status="DIRECT_SOURCE_RENDERED_RUNTIME_UNVERIFIED")
    receipt.write_text(json.dumps(row))
    result = pc.repair_failed_build_with_model(object(), tmp_path, {
        "status": "FAIL", "diagnostics": [{"path": TARGET, "line": 1,
        "source": "javac", "severity": 1}]})
    assert result["status"] == "NO_OWNED_JAVAC_ERROR"


def test_typed_final_repair_requires_original_scope(tmp_path):
    target = _fixture(tmp_path)
    result = pc.repair_failed_build_with_model(object(), tmp_path, {
        "status": "FAIL", "diagnostics": [{"path": TARGET, "line": 1,
        "source": "javac", "severity": 1}]})
    assert result["status"] == "TYPED_REPAIR_CONTEXT_REQUIRED"
    assert target.read_text() == SOURCE


def test_final_repair_rolls_back_source_and_partial_evidence_on_publication_failure(tmp_path, monkeypatch):
    from minecraft_mod_ai.construction_coverage import _authored_source_path
    from minecraft_mod_ai.compiled_feature_patch import _path as patch_path
    target = _fixture(tmp_path)
    evidence = tmp_path / ".mmm" / "old-proof.json"
    evidence.write_bytes(b"original proof")
    created = tmp_path / ".mmm" / "new-proof.json"
    authored = _authored_source_path(tmp_path, TARGET)
    original_sha = hashlib.sha256(SOURCE.encode()).hexdigest()
    def repair(router, root, *, target_path, typed_repair_context, initial_diagnostics):
        assert initial_diagnostics[0]["path"] == target_path
        source = SOURCE.replace("BAD()", "System.out.println(1)")
        target.write_text(source, encoding="utf-8")
        return {"status": "COMPILED", "compile_passed": True,
                "original_sha256": original_sha,
                "compiled_sha256": hashlib.sha256(source.encode()).hexdigest()}
    def publish(source):
        evidence.write_bytes(b"new proof")
        created.write_bytes(b"uncommitted")
        raise OSError("publication interrupted")
    monkeypatch.setattr(
        "minecraft_mod_ai.focused_method_compile_repair.repair_staged_java_with_model", repair)
    result = pc.repair_failed_build_with_model(object(), tmp_path, {
        "status": "FAIL", "diagnostics": [{
            "path": TARGET, "line": 1, "source": "javac", "severity": 1}]},
        typed_repair_contexts={TARGET: {"target_path": TARGET,
            "source_sha256": original_sha, "_typed_publish_candidate": publish,
            "_typed_publication_paths": (evidence, created)}})
    assert result["status"] == "REPAIR_FAILED"
    assert not result["build_recheck_required"]
    assert target.read_text() == SOURCE
    assert evidence.read_bytes() == b"original proof"
    assert not created.exists()
    assert json.loads(authored.read_text())["source_sha256"] == original_sha
    assert not patch_path(tmp_path, TARGET).exists()


def test_compiler_ownership_lookup_is_not_limited_by_unrelated_receipts(tmp_path):
    target = _fixture(tmp_path)
    receipts = tmp_path / ".mmm" / "construction_authorship"
    for index in range(300):
        (receipts / ("0" + str(index).zfill(63) + ".json")).write_text("{}")
    assert pc._owned_typed_sources(tmp_path, [TARGET]) == {
        TARGET: hashlib.sha256(target.read_bytes()).hexdigest()}
    assert pc._owned_typed_sources(tmp_path, ["src/main/java/demo/Missing.java"]) == {}


def test_compiler_ownership_cannot_follow_symlinked_source(tmp_path):
    target = _fixture(tmp_path)
    real = tmp_path / "actual.java"
    target.rename(real)
    target.symlink_to(real)
    assert pc._owned_typed_sources(tmp_path, [TARGET]) == {}
