"""Typed repair evidence must be exact and a failed proof must roll back."""
import pytest

from minecraft_mod_ai.typed_repair_context import (
    save_typed_repair_context, has_typed_repair_context,
)
from minecraft_mod_ai.feature_compile_repair import compile_and_repair_feature


def test_typed_context_is_bound_to_exact_source(tmp_path):
    spec = {"target_path": "src/main/java/example/Test.java", "bindings": {}}
    source = "package example; class Test {}"
    save_typed_repair_context(tmp_path, spec, source,
        context={"target": {"java_version": 25}, "incremental_state": {}},
        prompt={}, behavior_rows=[], state_access=[], receipts=[], source_context=[],
        runtime_value_behaviors=[], data_proof={"required_manifest": None},
        required_native=False, host_template=False, effective_spec=spec)
    assert has_typed_repair_context(tmp_path, spec["target_path"], source)
    assert not has_typed_repair_context(tmp_path, spec["target_path"], source + "\n")


def test_successful_compile_cannot_publish_failed_typed_proof(tmp_path):
    path = "src/main/java/example/Test.java"
    file = tmp_path / path
    file.parent.mkdir(parents=True)
    original = "package example; class Test { int f() { return missing; } }"
    candidate = "package example; class Test { int f() { return 7; } }"
    file.write_text(original, encoding="utf-8")

    def compile_target(root, *, target_path):
        if file.read_text(encoding="utf-8") == candidate:
            return {"status": "PASS"}
        return {"status": "FAIL", "diagnostics": [
            {"path": path, "line": 1, "message": "cannot find symbol"}]}

    def reject(source):
        assert source == candidate
        raise ValueError("SOURCE_OBLIGATION_MISSING")

    result = compile_and_repair_feature(tmp_path, target_path=path,
        edit=lambda *args: candidate, compile_target=compile_target, validate_compiled=reject)
    assert result["status"] == "TYPED_REPAIR_VALIDATION_FAILED"
    assert result["compile_passed"] is False
    assert file.read_text(encoding="utf-8") == original
