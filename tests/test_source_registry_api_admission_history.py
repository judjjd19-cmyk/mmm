"""Historical production regression: source registry must receive native APIs.

The 2026-11-21 Colab log supplied java.awt.Component.isShowing as the
only inspected Java target APIs for a Minecraft crop/recipe registry and
the small coder then called typed-plan UI actions instead of registering
a source record. Test the host's source-kind contract, not crop names.
"""
from __future__ import annotations

from collections import defaultdict
import pytest

from minecraft_mod_ai.construction_direct_writer import (
    _evidence, _inspected_registry_registration_apis,
)
from minecraft_mod_ai.host_java_statement_author import (
    _reject_unverified_source_self_dispatch, author_java_callback_statements,
)
from test_host_java_statement_author import FakeStatementRouter, _messages


class _InspectedIndex:
    target_path = "src/main/java/example/FeatureCallback.java"
    owner = "example.FeatureCallback"
    contract = {}
    member_result_keys = {}

    def __init__(self, native=True):
        self.symbols = {
            "swing": {
                "kind": "METHOD", "owner": "java.awt.Component",
                "name": "isShowing", "parameters": [],
                "return_type": "boolean", "access": 1, "static": False,
            },
        }
        if native:
            self.symbols["native"] = {
                "kind": "METHOD", "owner": "net.minecraft.core.Registry",
                "name": "register", "parameters": [],
                "return_type": "java.lang.Object", "access": 9, "static": True,
            }
        self.by_owner = defaultdict(list)
        for key, row in self.symbols.items():
            self.by_owner[row["owner"]].append(key)

    def accessible(self, key, *, constructor=False):
        return key == "native"

    def prepare(self, intent, *, kinds):
        return intent

    def page(self, goal, index):
        return {"matches": [{"symbol_id": "swing"}],
                "source_candidates": []}


def test_registry_concern_prioritizes_target_verified_registration_over_jdk_gui():
    index = _InspectedIndex()
    result = _evidence(index, "Seasonal crop registry and cooking recipe registry", {})
    assert result["native_registry_api_missing"] is False
    assert [x["symbol_id"] for x in result["target_api"]] == ["native"]
    assert result["target_api"][0]["owner"] == "net.minecraft.core.Registry"
    assert _inspected_registry_registration_apis(index, "UI menu") == []


def test_registry_with_no_inspected_native_api_reports_missing_and_excludes_jdk():
    index = _InspectedIndex(native=False)
    result = _evidence(index, "Game registry of stateful resources", {})
    assert result["target_api"] == []
    assert result["native_registry_api_missing"] is True


def test_independent_registry_source_cannot_use_valid_but_unowned_ui_dispatch():
    frame = {
        "kind": "method",
        "prefix": "private void linkSourceRecord0() {\n",
        "suffix": "\n}",
        "host_single_source_record": "resources_and_ui.assets[2]",
        "host_source_platform_record": {
            "kind": "registry", "purpose": "Live gameplay registries",
            "production_owner": "gameplay", "source_requirement_id": "r1",
        },
        "host_verified_prerequisite_api": [{
            "types": [{
                "owner": "sample.AuthoredProgram",
                "members": [
                    "public static Object invoke(String fn, java.util.Map<String,Object> args);",
                    "public static void initialize();",
                ],
                "verified_dispatch_ids": ["ui_action_one", "ui_action_two"],
            }],
        }],
    }
    for bogus in (
        "AuthoredProgram.initialize();",
        'AuthoredProgram.invoke("ui_action_one", new java.util.HashMap<>());',
        'sample.AuthoredProgram.invoke("ui_action_two", java.util.Map.of());',
    ):
        with pytest.raises(ValueError, match="SOURCE_PLATFORM_REGISTRY_ACTION_OWNER_MISMATCH"):
            _reject_unverified_source_self_dispatch(bogus, frame)

    # A genuinely inspected native registration is still admissible. It
    # remains subject to method ABI checks and final compiler/gameplay gates.
    _reject_unverified_source_self_dispatch(
        'Registry.register("sample:entry", new Object());', frame,
    )


def test_wrong_owner_action_correction_is_not_persisted_as_source_progress():
    frame = {
        "kind": "method",
        "prefix": "private void linkSourceRecord0() {\n",
        "suffix": "\n}",
        "host_single_source_record": "resources_and_ui.assets[2]",
        "host_source_platform_record": {
            "kind": "registry", "source_requirement_id": "r1",
        },
        "host_verified_prerequisite_api": [{
            "types": [{
                "owner": "sample.AuthoredProgram",
                "members": ["public static void initialize();"],
                "verified_dispatch_ids": ["ui_action_one"],
            }],
        }],
    }
    model = FakeStatementRouter([
        "AuthoredProgram.initialize();",
        'Registry.register("sample:entry", new Object());',
        "",
    ])
    source = author_java_callback_statements(
        model, _messages(), data_name="historical_registry_retry",
        frame=frame, require_effect=True,
    )
    assert "AuthoredProgram.initialize" not in source
    assert "Registry.register" in source
    assert "SOURCE_PLATFORM_REGISTRY_ACTION_OWNER_MISMATCH" in (
        model.calls[1][1][-1]["content"]
    )
