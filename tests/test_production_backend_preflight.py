"""Preflight real target execution receipts instead of scaffold readiness."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from minecraft_mod_ai.production_backend_preflight import (
    assert_resource_content_target_viable,
    resource_content_target_readiness,
)
from minecraft_mod_ai.planning_detail_slots import DETAIL_RECORDS


def _sections(active):
    spec = {concern: [] for concern in DETAIL_RECORDS["resources_and_ui"]}
    for concern in active:
        spec[concern] = [{field: "source-owned record" for field in
                         DETAIL_RECORDS["resources_and_ui"][concern].split()}]
    spec["inapplicable_concerns"] = []
    return {"resources_and_ui": {
        "specification": spec,
        "constraint_evidence_refs": [],
    }}


def _target(*, reviewed=(), admitted=(), pending=(), version="fixture"):
    leaves = {
        leaf: {"state": "admitted", "implementation": {"evidence_id": leaf}}
        for leaf in admitted
    }
    leaves.update({
        leaf: {"state": "not_reviewed", "reason": "REAL_EXECUTION_EVIDENCE_REQUIRED"}
        for leaf in pending
    })
    return SimpleNamespace(
        minecraft_version=version, loader="fabric",
        deterministic_module_kinds=frozenset(reviewed),
        version_context=SimpleNamespace(facts={"leaf_bindings": leaves}),
    )


@pytest.mark.parametrize("concern", (
    "assets", "interactions", "displayed_state",
    "registries", "data_resources",
))
def test_any_source_owned_content_concern_requires_a_real_backend(concern):
    sections = _sections([concern])
    target = _target(pending=[f"minecraft/{concern}/candidate"])
    with pytest.raises(ValueError, match="PRODUCTION_TARGET_CONTENT_BACKEND_UNAVAILABLE"):
        assert_resource_content_target_viable(sections, target)


def test_several_unrelated_concerns_are_reported_without_truncation():
    active = ("assets", "registries", "interactions", "data_resources")
    target = _target(pending=["candidate1", "candidate2"])
    report = resource_content_target_readiness(_sections(active), target)
    assert set(report["resource_obligations"]) == {
        f"resources_and_ui.{concern}" for concern in active
    }
    assert report["artifact_status_counts"] == {"not_reviewed": 2}
    with pytest.raises(ValueError) as caught:
        assert_resource_content_target_viable(_sections(active), target)
    assert all(concern in str(caught.value) for concern in active)


@pytest.mark.parametrize("concern", ("paths", "missing_resources", "accessibility"))
def test_host_owned_path_or_policy_does_not_require_content_backend(concern):
    assert_resource_content_target_viable(
        _sections([concern]), _target(),
    )


def test_one_admitted_artifact_route_passes_the_global_feasibility_gate():
    # The exact concern-to-leaf match is still verified during content
    # lowering; this gate deliberately asks only whether ANY admitted route
    # makes content production possible in principle.
    assert_resource_content_target_viable(
        _sections(["assets"]), _target(admitted=["minecraft/item/registration"]),
    )


def test_reviewed_native_backend_is_not_rejected():
    assert_resource_content_target_viable(
        _sections(["displayed_state"]), _target(reviewed=["gui", "item"]),
    )


def test_no_active_content_is_not_rejected():
    assert_resource_content_target_viable(_sections([]), _target())


def test_missing_immutable_host_receipt_fails_closed():
    bad = SimpleNamespace(
        minecraft_version="version", loader="fabric",
        deterministic_module_kinds=frozenset(),
        version_context=SimpleNamespace(facts=None),
    )
    with pytest.raises(ValueError, match="EXECUTION_RECEIPT_REQUIRED"):
        resource_content_target_readiness(_sections(["assets"]), bad)


def test_real_published_26_2_target_needs_backend_not_another_model_prompt():
    from minecraft_mod_ai.host_version_catalog import host_target
    target = host_target("26.2")
    report = resource_content_target_readiness(
        _sections(["assets", "data_resources", "registries"]), target,
    )
    assert report["reviewed_deterministic_capabilities"] == ()
    assert report["admitted_artifact_leaves"] == ()
    assert report["artifact_status_counts"]["not_reviewed"] > 0
    with pytest.raises(ValueError, match="PRODUCTION_TARGET_CONTENT_BACKEND_UNAVAILABLE"):
        assert_resource_content_target_viable(
            _sections(["assets", "data_resources", "registries"]), target,
        )
