"""Canonical registry methods should be implemented as whole Java units."""
from __future__ import annotations

from minecraft_mod_ai.construction_task import ConstructionTask
from minecraft_mod_ai.construction_member_direct_author import (
    compose_method, eligible_method,
)


def _fixture(tmp_path):
    symbol = "demo.AlienRegistry#registerAliens()"
    task = ConstructionTask(
        "reg_alien", ("req:alien",), "logic",
        "Register alien entity in target registry",
        target_path="src/main/java/demo/AlienRegistry.java",
        owner_symbol=symbol,
        effects="Add the alien entity type to the game's entity registry",
    )
    row = {
        "kind": "METHOD", "owner": "demo.AlienRegistry", "name": "registerAliens",
        "return_type": "void", "parameters": [],
        "visibility": "private", "static": False, "final": False, "side": "COMMON",
    }
    context = {
        "project_root": str(tmp_path),
        "target": {"minecraft_version": "26.2", "loader": "fabric", "java_version": 25},
        "symbols": {symbol: row}, "prerequisite_hashes": {},
        "authoring_contract": {}, "source_pages": {},
        "evidence_index": object(),
    }
    return task, context


def test_direct_raw_mode_is_never_eligible(tmp_path):
    task, ctx = _fixture(tmp_path)
    assert not eligible_method(task, ctx["symbols"], ctx)


def test_historical_member_author_uses_typed_compiler_and_checks_source(tmp_path, monkeypatch):
    from minecraft_mod_ai.host_typed_member_author import HostTypedMemberCompiler
    from minecraft_mod_ai import javac_bridge
    task, ctx = _fixture(tmp_path)
    ctx["java_classpath"] = ["/pinned/fabric.jar"]
    calls = []
    def typed(self, router, messages, **kwargs):
        assert kwargs["require_effect"]
        frame = kwargs["frame"]
        source = frame["prefix"] + "System.out.println(1);" + frame["suffix"]
        kwargs["source_validator"](source)
        calls.append(kwargs)
        return source
    monkeypatch.setattr(HostTypedMemberCompiler, "author", typed)
    monkeypatch.setattr(javac_bridge, "analyze_java", lambda *a, **k: [])
    class Router:
        def generate_java_source(self, *a, **k):
            raise AssertionError("raw generation retired")
    source = compose_method(Router(), task, ctx, owner_name="AlienRegistry")
    assert "registerAliens" in source and len(calls) == 1


def test_historical_member_requires_target_classpath(tmp_path):
    import pytest
    task, ctx = _fixture(tmp_path)
    with pytest.raises(ValueError, match="CONSTRUCTION_DIRECT_TARGET_CLASSPATH_REQUIRED"):
        compose_method(object(), task, ctx, owner_name="AlienRegistry")


def test_direct_feature_parser_failure_can_switch_to_typed_author(capsys):
    from minecraft_mod_ai.construction_source_repair import report_recoverable_direct_failure
    from minecraft_mod_ai.java_region_parser import JavaRegionParseError

    assert report_recoverable_direct_failure(
        "demo.AlienRegistry", JavaRegionParseError("syntax error at 6:1: '}'"))
    assert report_recoverable_direct_failure(
        "demo.AlienRegistry", ValueError("CONSTRUCTION_DIRECT_FEATURE_TARGET_SYMBOL_INVALID"))
    assert report_recoverable_direct_failure(
        "demo.AlienRegistry", ValueError("CONSTRUCTION_SOURCE_SIGNATURE_INVALID"))
    assert report_recoverable_direct_failure(
        "demo.AlienRegistry", ValueError("CONSTRUCTION_SOURCE_IMPLEMENTATION_INVALID"))
    assert report_recoverable_direct_failure(
        "demo.AlienRegistry", ValueError("CONSTRUCTION_DIRECT_BODY_INCOMPLETE"))
    assert report_recoverable_direct_failure(
        "demo.AlienRegistry", ValueError("CONSTRUCTION_DIRECT_SIGNATURE_INVALID"))
    assert not report_recoverable_direct_failure(
        "demo.AlienRegistry", ValueError("CONSTRUCTION_DIRECT_TARGET_CLASSPATH_REQUIRED"))
    assert "CONSTRUCTION_AUTHOR_ROUTE_SWITCH" in capsys.readouterr().out
