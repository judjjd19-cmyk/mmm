"""Exact authoring omissions are not platform coverage."""
from dataclasses import replace
from types import SimpleNamespace

import pytest

from minecraft_mod_ai.authored_plan import AuthoredPlan
from minecraft_mod_ai.host_version_catalog import host_target
from minecraft_mod_ai.planning_detail_slots import DETAIL_RECORDS
from minecraft_mod_ai import authoring_omissions
from minecraft_mod_ai.recipe_source_contract import TransferContractRejected
from minecraft_mod_ai.source_platform_work import (
    source_platform_work, fully_routed_source_platform_refs,
    unresolved_authoring_concern_refs,
)
from minecraft_mod_ai.typed_plan_authoring import author_typed_plan_ir
from minecraft_mod_ai.typed_plan_support import typed_plan_support_issues

CONCERN = "resources_and_ui.data_resources"


def fixture():
    prompt = "Produce two independent data records."
    records = {key: [] for key in DETAIL_RECORDS["resources_and_ui"]}
    records["data_resources"] = [
        {"kind": "registry", "purpose": "First data record", "owner": "world", "source_requirement_id": "r"},
        {"kind": "registry", "purpose": "Second data record", "owner": "world", "source_requirement_id": "r"},
    ]
    records["inapplicable_concerns"] = []
    return AuthoredPlan(prompt, "Saved", structured_sections={"resources_and_ui": {
        "specification": records, "constraint_evidence_refs": [],
    }}, request_scope={
        "requirements": [{"requirement_id": "r", "statement": prompt,
                          "source_span": {"start": 0, "end": len(prompt), "text": prompt}}],
    })


def with_omission(plan, index=0):
    row = plan.structured_sections["resources_and_ui"]["specification"]["data_resources"][0]
    receipt = authoring_omissions.make_authoring_omission(
        f"{CONCERN}[{index}]", "r", row, TransferContractRejected("SOURCE_TRANSFER_WITNESS_OVERLAP"))
    return replace(plan, content_design={authoring_omissions.KEY: [receipt]})


def test_one_verified_omission_preserves_sibling_real_route():
    plan = with_omission(fixture())
    work = source_platform_work(plan, host_target("26.2"))
    assert [r.record_ref for r in work] == [CONCERN + "[1]"]
    assert CONCERN not in fully_routed_source_platform_refs(plan, work)
    assert unresolved_authoring_concern_refs(plan, work) == frozenset({CONCERN})
    assert unresolved_authoring_concern_refs(plan, ()) == frozenset()
    ir = author_typed_plan_ir(SimpleNamespace(), plan.text, plan.structured_sections, {},
                              deterministic_module_kinds=(), unresolved_authoring_refs=(CONCERN,))
    assert ir["platform_modules"] == []
    assert CONCERN in typed_plan_support_issues(plan.structured_sections, ir)
    assert not typed_plan_support_issues(plan.structured_sections, ir, unresolved_authoring_refs=(CONCERN,))


def test_unknown_omission_cannot_disable_coverage_gate():
    plan = with_omission(fixture(), 9)
    with pytest.raises(ValueError, match="OMISSION"):
        source_platform_work(plan, host_target("26.2"))
    with pytest.raises(ValueError, match="OMISSION"):
        unresolved_authoring_concern_refs(plan, ())


@pytest.mark.parametrize("ref", ["resources_and_ui.assets", CONCERN + "[0]", "unknown"])
def test_only_active_data_concern_is_permitted(ref):
    plan = fixture()
    assert any("unresolved" in issue for issue in typed_plan_support_issues(
        plan.structured_sections, {}, unresolved_authoring_refs=(ref,)))
    with pytest.raises(ValueError, match="UNRESOLVED_AUTHORING"):
        author_typed_plan_ir(SimpleNamespace(), plan.text, plan.structured_sections, {},
                             deterministic_module_kinds=(), unresolved_authoring_refs=(ref,))


def test_cannot_claim_both_omission_and_coverage():
    plan = fixture()
    assert any("unresolved" in issue for issue in typed_plan_support_issues(
        plan.structured_sections, {}, unresolved_authoring_refs=(CONCERN,),
        externally_covered_refs=(CONCERN,)))
    with pytest.raises(ValueError, match="UNRESOLVED_AUTHORING"):
        author_typed_plan_ir(SimpleNamespace(), plan.text, plan.structured_sections, {},
                             deterministic_module_kinds=(), unresolved_authoring_refs=(CONCERN,),
                             externally_covered_refs=(CONCERN,))



def test_omission_cannot_coexist_with_a_routed_record():
    baseline = fixture()
    work = source_platform_work(baseline, host_target("26.2"))
    plan = with_omission(baseline)
    with pytest.raises(ValueError, match="OMISSION_ROUTED_CONFLICT"):
        fully_routed_source_platform_refs(plan, work)
    with pytest.raises(ValueError, match="OMISSION_ROUTED_CONFLICT"):
        unresolved_authoring_concern_refs(plan, work)


def test_actual_typed_production_lowering_only_waives_platform_gate():
    from minecraft_mod_ai.authored_production import _compile_new_authored_modules

    plan = with_omission(fixture())
    work = source_platform_work(plan, host_target("26.2"))
    refs = unresolved_authoring_concern_refs(plan, work)
    ir = author_typed_plan_ir(None, plan.text, plan.structured_sections, {},
                              deterministic_module_kinds=(), unresolved_authoring_refs=refs)
    plan = replace(plan, typed_plan_ir=ir)
    kwargs = {
        "mod_id": "partialtest", "package_name": "test.partial",
        "target": {}, "production_state_section": {},
        "deterministic_module_kinds": (),
        "source_platform_refs": fully_routed_source_platform_refs(plan, work),
    }
    with pytest.raises(ValueError, match="TYPED_PLAN_UNSUPPORTED_HOST_OPERATION"):
        _compile_new_authored_modules(plan, **kwargs)
    modules, manifest = _compile_new_authored_modules(plan, unresolved_authoring_refs=refs, **kwargs)
    assert [module.module_id for module in modules] == ["authored_typed_plan"]
    assert manifest["platform_modules"] == []
    assert manifest["typed_program"]["dry_compile"]["paths"]
