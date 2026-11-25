"""Generic, source-lossless independent work partition and receipt tests."""
from __future__ import annotations

import json

import pytest

from minecraft_mod_ai.source_platform_member_units import (
    _atomic_source_spans,
    source_platform_units,
    verify_source_platform_source,
)


def _record(purpose, **extras):
    return [{"record_ref": "resources_and_ui.assets[4]",
             "record": {"kind": "data", "purpose": purpose,
                        "source_requirement_id": "req-generic", **extras}}]


def _spec(rows):
    return {"side": "COMMON", "bindings": {
        "request_feature_entrypoint": "test.SourceOwner",
        "class_name": "SourceOwner",
        "source_platform_records_json": json.dumps(rows),
    }}


def _source_for(units, *, duplicate=False):
    calls = "".join("this." + unit["name"] + "(); " for unit in units)
    members = "\n".join(
        "private void " + unit["name"] + '() { Registry.register("'
        + ("same" if duplicate else str(index))
        + '", new Object()); }'
        for index, unit in enumerate(units)
    )
    return ("package test; public final class SourceOwner {"
            + "public void onInitialize() { " + calls + " }"
            + members + "}")


def test_compound_record_has_all_source_spans_independent():
    source = "Produce A, bind B, and expose C; connect D to E"
    units = source_platform_units(_record(source), side="COMMON")
    assert len(units) == 2
    assert len({entry["name"] for entry in units}) == 2
    assert len({entry["source_platform_atomic"]["atomic_ref"] for entry in units}) == 2
    assert "".join(entry["source_platform_atomic"]["source_text"]
                   for entry in units) == source
    assert [entry["source_platform_atomic"]["responsibility"] for entry in units] == [
        "Produce A, bind B, and expose C", "connect D to E",
    ]
    assert all(entry["source_platform_record"]["purpose"] == source for entry in units)


def test_quoted_and_argument_commas_not_split_into_unrelated_outputs():
    for source in (
        "Register a single dependent output",
        'Apply f("x,y", p); commit the result',
        "Map a coordinate (x, y) and install it",
        "Register metadata a, b",
    ):
        units = source_platform_units(_record(source), side="COMMON")
        assert len(units) == (2 if source.startswith("Apply f") else 1)
        assert "".join(u["source_platform_atomic"]["source_text"] for u in units) == source


def test_immutable_materialized_data_retains_one_source_producer():
    units = source_platform_units(_record(
        "A; B; C", source_value={"a": 1},
        source_value_origin="accepted_design_value",
        source_value_sha256="0" * 64,
    ), side="COMMON")
    assert len(units) == 1


def test_atomic_names_follow_source_and_not_dictionary_key_order():
    source = "Produce A; provide B"
    entries = _record(source)
    units = source_platform_units(entries, side="COMMON")
    permuted = [{"record_ref": entries[0]["record_ref"],
                 "record": dict(reversed(list(entries[0]["record"].items())))}]
    assert [x["name"] for x in source_platform_units(permuted, side="COMMON")] == [
        x["name"] for x in units
    ]
    changed = _record(source + "; complete C")
    assert set(x["name"] for x in units).isdisjoint(
        x["name"] for x in source_platform_units(changed, side="COMMON"))


def test_parent_receipt_requires_every_atomic_child_and_unique_effect():
    rows = _record("Produce A; produce B; produce C; connect D")
    units = source_platform_units(rows, side="COMMON")
    assert len(units) == 4
    source = _source_for(units)
    proof = verify_source_platform_source(source, _spec(rows))
    assert len(proof["records"]) == 4
    assert len({x["atomic_ref"] for x in proof["records"]}) == 4
    assert all(x["source_start"] < x["source_end"] for x in proof["records"])
    incomplete = source.replace("this." + units[2]["name"] + "();", "")
    with pytest.raises(ValueError, match="SOURCE_PLATFORM_REQUIRED_MEMBER_NOT_CALLED"):
        verify_source_platform_source(incomplete, _spec(rows))
    with pytest.raises(ValueError, match="SOURCE_PLATFORM_ATOMIC_EFFECT_DUPLICATED"):
        verify_source_platform_source(_source_for(units, duplicate=True), _spec(rows))


def test_source_work_budget_is_fail_closed_not_truncated():
    record = {"purpose": ";".join(f"do item-{index}" for index in range(34))}
    with pytest.raises(ValueError, match="SOURCE_PLATFORM_ATOMIC_WORK_BUDGET_EXCEEDED"):
        _atomic_source_spans(record)


def test_source_job_assignment_does_not_hide_unmaterialized_content_discovery():
    """A source bridge is not an asset/data/UI production receipt."""
    from minecraft_mod_ai.authored_content_contract import content_request_catalog

    from minecraft_mod_ai.planning_detail_slots import DETAIL_RECORDS

    row = {"kind": "registry", "purpose": "Produce source-owned data and a view",
           "production_owner": "gameplay", "source_requirement_id": "req-generic"}
    records = {key: [] for key in DETAIL_RECORDS["resources_and_ui"]}
    records["assets"] = [row]
    records["inapplicable_concerns"] = []
    sections = {"resources_and_ui": {
        "specification": records, "constraint_evidence_refs": [],
    }}
    baseline = content_request_catalog(
        sections, requested_prompt="Produce a source-owned feature",
    )
    routed = content_request_catalog(
        sections, requested_prompt="Produce a source-owned feature",
        source_platform_refs=frozenset({"resources_and_ui.assets"}),
    )
    normal = [item for item in baseline["requirements"]
              if item.get("coverage_ref") == "resources_and_ui.assets"]
    assigned_only = [item for item in routed["requirements"]
                     if item.get("coverage_ref") == "resources_and_ui.assets"]
    assert len(normal) == len(assigned_only) == 1
    assert normal == assigned_only
    assert assigned_only[0]["source_records"] == [row]


@pytest.mark.parametrize("purpose", [
    "Authoritative names, typed values, and lookup keys",
    "Register coordinates x, y, and z; publish the resulting object",
    "Use the player's items, properties, and permissions; expose the result",
    'Map "a,b;c" to an object; connect it',
])
def test_list_arguments_are_not_independent_producers(purpose):
    units = source_platform_units(_record(purpose), side="COMMON")
    assert len(units) == (1 if ";" not in purpose else 2)
    assert "".join(unit["source_platform_atomic"]["source_text"]
                   for unit in units) == purpose
    assert units[0]["source_platform_atomic"]["responsibility"].startswith(
        purpose.split(";")[0])
