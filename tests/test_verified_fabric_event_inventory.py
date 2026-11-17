"""Event discovery must be grounded in resolved classfiles, not prompt labels."""
from __future__ import annotations

import pytest

from minecraft_mod_ai.host_fabric_callback_abi import callback_interfaces
from minecraft_mod_ai.verified_fabric_event_inventory import (
    _inspected_fabric_symbols, reconcile_fabric_event_symbols,
)

EVENT = "net.fabricmc.fabric.api.event.Event"
OWNER = "net.fabricmc.fabric.api.event.lifecycle.v1.ServerTickEvents"
LISTENER = OWNER + ".EndLevelTick"


def _indexed_event():
    return {
        OWNER: {"owner": OWNER, "kind": "CLASS", "access": 17, "source_hash": "one"},
        LISTENER: {"owner": LISTENER, "kind": "CLASS", "access": 1545, "source_hash": "two"},
        OWNER + "#END_LEVEL_TICK": {
            "owner": OWNER, "kind": "FIELD", "name": "END_LEVEL_TICK",
            "access": 25, "return_type": EVENT,
            "generic_return_type": EVENT + "<" + LISTENER + ">",
            "source_hash": "one",
        },
        LISTENER + "#onEndTick": {
            "owner": LISTENER, "kind": "METHOD", "name": "onEndTick",
            "access": 1025, "parameters": ["net.minecraft.server.level.ServerLevel"],
            "return_type": "void", "source_hash": "two",
        },
    }


def test_missing_event_is_recovered_from_compiled_api_jar(monkeypatch, tmp_path):
    jar = tmp_path / "fabric-lifecycle-events.jar"
    jar.write_bytes(b"first archive")
    original = {
        "register": {"owner": EVENT, "kind": "METHOD",
                     "name": "register", "access": 1,
                     "parameters": ["java.lang.Object"]},
    }
    calls = []
    from minecraft_mod_ai import construction_context

    def bytecode(paths, **kwargs):
        calls.append((paths, kwargs))
        return _indexed_event()

    monkeypatch.setattr(construction_context, "build_target_symbols", bytecode)
    _inspected_fabric_symbols.cache_clear()
    try:
        recovered = reconcile_fabric_event_symbols(
            original, [str(jar)], java_version=25, namespace="OFFICIAL")
        assert set(original) == {"register"}
        assert recovered is not original
        assert [event["event_field"] for event in callback_interfaces(recovered)] == [
            "END_LEVEL_TICK"]
        assert len(calls) == 1
        assert calls[0][0] == [str(jar.resolve())]
        assert calls[0][1]["namespace"] == "OFFICIAL"
    finally:
        _inspected_fabric_symbols.cache_clear()


def test_conflicting_bytecode_cannot_be_overridden(monkeypatch, tmp_path):
    jar = tmp_path / "fabric-events.jar"
    jar.write_bytes(b"classfile")
    from minecraft_mod_ai import construction_context
    monkeypatch.setattr(
        construction_context, "build_target_symbols", lambda *a, **k: _indexed_event())
    _inspected_fabric_symbols.cache_clear()
    try:
        with pytest.raises(ValueError, match="FABRIC_EVENT_CLASSPATH_SYMBOL_CONFLICT"):
            reconcile_fabric_event_symbols(
                {OWNER: {**_indexed_event()[OWNER], "source_hash": "other"}},
                [str(jar)], java_version=25, namespace="OFFICIAL")
    finally:
        _inspected_fabric_symbols.cache_clear()


def test_non_fabric_dependency_cannot_inject_an_event(tmp_path):
    other = tmp_path / "fake-library.jar"
    other.write_bytes(b"not inspected")
    original = {"proof": {"kind": "METHOD", "owner": "example.Proof"}}
    assert reconcile_fabric_event_symbols(
        original, [str(other)], java_version=25, namespace="OFFICIAL") == original