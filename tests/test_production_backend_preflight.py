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


def test_real_published_26_2_target_can_generate_candidate_without_fake_admission():
    from minecraft_mod_ai.host_version_catalog import host_target
    target = host_target("26.2")
    report = resource_content_target_readiness(
        _sections(["assets", "data_resources", "registries"]), target,
    )
    assert report["reviewed_deterministic_capabilities"] == ()
    assert report["admitted_artifact_leaves"] == ()
    assert report["artifact_status_counts"]["not_reviewed"] > 0
    # Candidate authoring is allowed; the build/JDT/runtime verification path
    # must still prove successful artifacts and must not infer admission.
    assert report["registered_candidate_leaves"]
    assert_resource_content_target_viable(
        _sections(["assets", "data_resources", "registries"]), target,
    )


def test_registered_candidate_only_is_not_misreported_as_admitted():
    target = _target()
    from minecraft_mod_ai.registered_leaf_binding import (
        is_registered_candidate_artifact,
    )
    implementation = {
        "implementation_id": "python_generator:minecraft/item/registration",
        "executor_type": "canonical_candidate",
        "implementation_sha256": "sha256:" + "a" * 64,
        "validator_profile": "json_schema",
        "validator_sha256": "sha256:" + "b" * 64,
        "input_schema_sha256": "sha256:" + "c" * 64,
        "output_schema_sha256": "sha256:" + "d" * 64,
        "authority_sha256": "sha256:" + "e" * 64,
    }
    target.version_context.facts["leaf_bindings"] = {
        "minecraft/item/registration": {
            "state": "not_reviewed",
            "implementation": implementation,
        }
    }
    assert is_registered_candidate_artifact(
        target.version_context.facts["leaf_bindings"]["minecraft/item/registration"]
    )
    report = resource_content_target_readiness(_sections(["registries"]), target)
    assert report["registered_candidate_leaves"] == ("minecraft/item/registration",)
    assert report["admitted_artifact_leaves"] == ()
    assert_resource_content_target_viable(_sections(["registries"]), target)


def test_unreviewed_leaf_with_unrecognized_executor_does_not_enable_generation():
    target = _target()
    target.version_context.facts["leaf_bindings"] = {
        "placeholder": {
            "state": "not_reviewed",
            "implementation": {
                "implementation_id": "foreign_generator:unknown",
                "executor_type": "unregistered_executor",
            },
        }
    }
    report = resource_content_target_readiness(_sections(["assets"]), target)
    assert not report["registered_candidate_leaves"]
    with pytest.raises(ValueError, match="CONTENT_BACKEND_UNAVAILABLE"):
        assert_resource_content_target_viable(_sections(["assets"]), target)



def test_explicit_target_binding_failure_is_never_discarded(monkeypatch):
    from minecraft_mod_ai import api

    def broken_provider(*_args, **_kwargs):
        raise ValueError("authoritative target receipt invalid")

    monkeypatch.setattr(
        "minecraft_mod_ai.platform_catalog.adapter_for_target",
        broken_provider,
    )
    owner = SimpleNamespace()
    with pytest.raises(ValueError, match="authoritative target receipt invalid"):
        api._attach_target_constraints(
            owner, minecraft_version="26.2", loader="fabric",
        )
    assert not hasattr(owner, "_mmm_target_adapter")
    assert not hasattr(owner, "_mmm_deterministic_module_kinds")


def test_successful_explicit_target_binding_keeps_immutable_receipt(monkeypatch):
    from minecraft_mod_ai import api

    exact = _target(reviewed=("item", "recipe"))
    monkeypatch.setattr(
        "minecraft_mod_ai.platform_catalog.adapter_for_target",
        lambda *_args, **_kwargs: exact,
    )
    owner = SimpleNamespace()
    api._attach_target_constraints(
        owner, minecraft_version="26.2", loader="fabric",
    )
    assert owner._mmm_target_adapter is exact
    assert owner._mmm_deterministic_module_kinds == frozenset({
        "item", "recipe",
    })


def test_missing_candidate_hash_can_never_enable_target_feasibility():
    from minecraft_mod_ai.registered_leaf_binding import (
        is_registered_candidate_artifact,
    )
    fixture = {
        "state": "not_reviewed",
        "implementation": {
            "implementation_id": "python_generator:minecraft/item/registration",
            "executor_type": "canonical_candidate",
            "implementation_sha256": "sha256:" + "a" * 64,
            "validator_profile": "json_schema",
            "validator_sha256": "sha256:" + "b" * 64,
            "input_schema_sha256": "sha256:" + "c" * 64,
            "output_schema_sha256": "sha256:" + "d" * 64,
            "authority_sha256": "sha256:" + "e" * 64,
        },
    }
    assert is_registered_candidate_artifact(fixture)
    for missing in ("implementation_sha256", "validator_sha256",
                    "input_schema_sha256", "output_schema_sha256",
                    "authority_sha256"):
        mutated = {**fixture, "implementation": {
            k: v for k, v in fixture["implementation"].items() if k != missing
        }}
        assert not is_registered_candidate_artifact(mutated), missing
    assert not is_registered_candidate_artifact({
        **fixture, "state": "unsupported",
    })
    assert not is_registered_candidate_artifact({
        **fixture, "state": "admitted",
    })  # candidates and admitted are disjoint evidence states
