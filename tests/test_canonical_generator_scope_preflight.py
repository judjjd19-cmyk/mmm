"""Regression for production-logs (33): nested slot closure and before-inference guard.

This invokes the *real* canonical generator with fake model/renderer boundaries.
No fake result is used as a Minecraft runtime verification receipt.
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest


def _fixture(monkeypatch, *, adapter="llama_cpp"):
    from minecraft_mod_ai import canonical_generators as canonical
    from minecraft_mod_ai import fixed_template_generation as fixed
    from minecraft_mod_ai import model_output_atomicity_contract as atomicity
    from minecraft_mod_ai import implementation_template_renderer as renderer
    from minecraft_mod_ai import integrity_validators as validation
    from minecraft_mod_ai import canonical_java_target_contract as target
    from minecraft_mod_ai import first_pass_java_source as first_pass
    from minecraft_mod_ai import construction_contract as construction_contract
    from minecraft_mod_ai import construction_generation as construction

    manifest = {
        "task": "Generate complete Java source.",
        "rules": [],
        "inputs": [
            {"name": "identity", "type": "identity"},
            {"name": "spec", "type": "specification"},
        ],
        "outputs": [{"type": "code_fragment", "name": "source"}],
    }
    spec = {
        "context_id": "ctx-26.2", "language": "java",
        "requirement": "Register a feature.",
        "bindings": {"minecraft_version": "26.2"},
        "slots": [{
            "name": "source_unit",
            "description": "Full Java compilation unit",
            "schema": {"type": "string", "x-mmm-string-class": "source"},
        }],
        "render_mold": {},
    }
    expected = "package example; public final class Feature {}"
    calls = []

    monkeypatch.setattr(canonical, "load_template", lambda leaf_id: manifest)
    monkeypatch.setattr(canonical, "deterministic_model_map",
        lambda _router, slots, worker, **_options: [worker(slot) for slot in slots])
    monkeypatch.setattr(atomicity, "assert_atomic_model_schema",
        lambda *_args, **_kwargs: None)
    monkeypatch.setattr(validation, "validate_json_schema",
        lambda *_args, **_kwargs: None)
    monkeypatch.setattr(validation, "validate_semantic_contract",
        lambda *_args, **_kwargs: {"status": "PASS"})
    monkeypatch.setattr(target, "assert_canonical_java_target",
        lambda *_args, **_kwargs: None)
    monkeypatch.setattr(renderer, "render_template",
        lambda _mold, values: values["source_unit"])
    monkeypatch.setattr(fixed, "_adapter_name", lambda *_args: adapter)
    monkeypatch.setattr(first_pass, "can_compose_first_pass_java",
        lambda _spec: True)
    monkeypatch.setattr(construction_contract, "construction_contract",
        lambda *_args: ({}, {}))

    def compose(_router, _spec, **kwargs):
        calls.append(kwargs["construction_context"])
        return expected

    monkeypatch.setattr(construction, "compose", compose)
    captured_messages = []

    def fixed_generate(_router, _role, messages, **_kwargs):
        captured_messages.extend(messages)
        return expected

    monkeypatch.setattr(fixed, "generate_fixed_template_value",
                        fixed_generate)
    authority = SimpleNamespace(types=SimpleNamespace(
        validate_input=lambda *_args: None,
        validate_output=lambda *_args: None,
    ))
    return (canonical.generate_canonical_leaf, spec, authority,
            expected, calls, captured_messages)


def test_normal_java_generator_does_not_shadow_outer_construction_context(monkeypatch):
    generate, spec, authority, expected, calls, _messages = _fixture(monkeypatch)
    context = {"symbols": {}, "project_root": "/tmp/fixture", "target": {"minecraft": "26.2"}}
    result = generate(
        {"identity": "feature", "spec": spec}, leaf_id="minecraft/event/callback",
        router=object(), authority=authority, construction_context=context,
    )
    assert result == {"source": expected}
    assert calls == [context]
    assert "runtime_repair_feedback" not in context


def test_runtime_repair_passes_copy_without_mutating_normal_context(monkeypatch):
    generate, spec, authority, expected, calls, _messages = _fixture(monkeypatch)
    original = {"symbols": {}, "project_root": "/tmp/fixture", "target": {"minecraft": "26.2"}}
    observation = {
        "acceptance_test": "registered feature works",
        "runtime_observation": {"precondition": {"matched": False},
                                "result": {"matched": False}},
    }
    result = generate(
        {"identity": "feature", "spec": spec}, leaf_id="minecraft/event/callback",
        router=object(), authority=authority, construction_context=original,
        runtime_repair_feedback=observation,
    )
    assert result == {"source": expected}
    assert len(calls) == 1
    assert calls[0] is not original
    assert calls[0]["runtime_repair_feedback"] == observation
    assert "runtime_repair_feedback" not in original


def test_non_llama_model_still_receives_observed_failure(monkeypatch):
    generate, spec, authority, expected, calls, messages = _fixture(
        monkeypatch, adapter="remote")
    observation = {"acceptance_test": "feature toggles"}
    result = generate(
        {"identity": "feature", "spec": spec}, leaf_id="minecraft/event/callback",
        router=object(), authority=authority,
        construction_context={"symbols": {}}, runtime_repair_feedback=observation,
    )
    assert result == {"source": expected}
    assert calls == [{"symbols": {}, "runtime_repair_feedback": observation}]
    assert not messages


def test_missing_construction_context_fails_with_owned_contract_error(monkeypatch):
    generate, spec, authority, _expected, _calls, _messages = _fixture(monkeypatch)
    with pytest.raises(ValueError, match="CONSTRUCTION_TARGET_CONTEXT_REQUIRED"):
        generate(
            {"identity": "feature", "spec": spec}, leaf_id="minecraft/event/callback",
            router=object(), authority=authority, construction_context=None,
        )


def test_invalid_gameplay_feedback_is_rejected_before_any_model_work(monkeypatch):
    generate, spec, authority, _expected, calls, _messages = _fixture(monkeypatch)
    with pytest.raises(ValueError, match="CANONICAL_RUNTIME_REPAIR_CONTEXT_INVALID"):
        generate(
            {"identity": "feature", "spec": spec}, leaf_id="minecraft/event/callback",
            router=object(), authority=authority, construction_context={"symbols": {}},
            runtime_repair_feedback=["forged"],
        )
    assert not calls


def test_global_source_guard_detects_original_shadow_and_allows_immutable_context(tmp_path):
    from minecraft_mod_ai.production_source_scope_guard import (
        assert_critical_production_sources_safe, find_nested_shadow_reads,
        _CRITICAL_MODULES,
    )

    original = (
        "def generate_canonical_leaf(construction_context):\n"
        "    def generate_slot(slot):\n"
        "        if construction_context is None:\n"
        "            raise ValueError()\n"
        "        construction_context = {**construction_context, 'repair': slot}\n"
    )
    fixed = original.replace(
        "construction_context = {**construction_context, 'repair': slot}",
        "updated_context = {**construction_context, 'repair': slot}",
    )
    bad = find_nested_shadow_reads(original, filename="canonical_generators.py")
    assert len(bad) == 1
    assert "NESTED_LOCAL_SHADOW_READ generate_slot.construction_context" in bad[0]
    assert find_nested_shadow_reads(fixed) == []
    assert find_nested_shadow_reads(
        "def outer(value):\n    def inner():\n        nonlocal value\n"
        "        value += 1\n"
    ) == []
    for name in _CRITICAL_MODULES:
        (tmp_path / name).write_text("def valid():\n    return True\n", encoding="utf-8")
    (tmp_path / "canonical_generators.py").write_text(original, encoding="utf-8")
    with pytest.raises(RuntimeError, match="PRODUCTION_SOURCE_PREFLIGHT_FAILED"):
        assert_critical_production_sources_safe(tmp_path)
    (tmp_path / "canonical_generators.py").write_text(fixed, encoding="utf-8")
    assert_critical_production_sources_safe(tmp_path) is None


def test_installed_production_modules_are_scope_safe():
    from minecraft_mod_ai.production_source_scope_guard import (
        assert_critical_production_sources_safe,
    )
    assert_critical_production_sources_safe()
