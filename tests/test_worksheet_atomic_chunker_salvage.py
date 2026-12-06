from __future__ import annotations

from jsonschema import Draft202012Validator

from minecraft_mod_ai.worksheet_atomic_chunker import (
    merge_worksheet_section_chunks,
    pack_section_concerns,
    worksheet_chunk_schema,
)


def _behavior_chunks(*, actors=None, inputs_marker=None):
    chunks = []
    for concerns in pack_section_concerns("behavior_contract"):
        chunk = {}
        if actors is not None and "actors" in concerns:
            chunk["actors"] = actors
        if inputs_marker is not None and "inputs" in concerns:
            chunk["inputs"] = inputs_marker
        if not any(
            isinstance(value, (list, dict)) and bool(value)
            for value in chunk.values()
        ):
            chunk["inapplicable_concerns"] = [
                {
                    "concern": concerns[0],
                    "reason": "Not required by this focused test fixture.",
                }
            ]
        chunks.append(chunk)
    return chunks


def test_model_facing_chunk_requires_complete_bounded_field_page() -> None:
    page = pack_section_concerns("behavior_contract")[0]
    schema = worksheet_chunk_schema(
        "behavior_contract",
        page,
        record_counts={"actors": 1},
    )
    validator = Draft202012Validator(schema)
    complete_record = {"name": "player", "role": "actor", "authority": "server"}
    # pack_section_concerns is allowed to split a concern into atomic field
    # pages. Validate exactly the projection of THIS page, not all fields of
    # the complete merged worksheet record.
    projected = tuple(page.field_projection["actors"])
    complete = {field: complete_record[field] for field in projected}
    assert validator.is_valid({"actors": [complete]})
    assert not validator.is_valid({"actors": [{}]})
    missing = {key: value for key, value in complete.items() if key != projected[0]}
    assert not validator.is_valid({"actors": [missing]})
    long_value = {**complete, projected[0]: "registered source-owned actor " * 40}
    assert validator.is_valid({"actors": [long_value]})
    assert not validator.is_valid({"actors": [{**complete, "unexpected": "not declared"}]})


def test_missing_required_gameplay_field_is_never_invented() -> None:
    import pytest

    with pytest.raises(ValueError, match=r"FIELD_UNAUTHORED: behavior_contract.actors"):
        merge_worksheet_section_chunks(
            "behavior_contract",
            _behavior_chunks(actors=[{"name": "player"}], inputs_marker="wrong scalar shape"),
            set(),
        )


def test_merge_rejects_multiple_partial_records_without_inventing_roles():
    import pytest
    with pytest.raises(ValueError, match=r"FIELD_UNAUTHORED: behavior_contract.actors.role"):
        merge_worksheet_section_chunks(
            "behavior_contract",
            _behavior_chunks(actors=[{"name": "player"}, {"name": "server"}]),
            set(),
        )


def test_missing_array_field_is_not_silently_set_to_empty():
    # The model, not the merge layer, must decide whether an array is empty.
    import pytest
    chunks = pack_section_concerns("authority_and_network")
    payloads = []
    for chunk in chunks:
        concern = chunk[0]
        fields = chunk.field_projection[concern]
        if concern == "synchronization":
            row = {field: "server-authoritative" for field in fields if field != "recipients"}
            payloads.append({concern: [row]})
        else:
            payloads.append({concern: []})
    with pytest.raises(ValueError, match="FIELD_UNAUTHORED"):
        merge_worksheet_section_chunks("authority_and_network", payloads, set(), page_specs=chunks)


def test_explicit_no_input_default_survives_final_worksheet_merge():
    from minecraft_mod_ai.planning_detail_slots import record_field_schema
    from minecraft_mod_ai.planning_detail_template import validate_worksheet_section
    from minecraft_mod_ai.worksheet_atomic_chunker import WorksheetConcernChunk
    from jsonschema import Draft202012Validator

    assert "null" in record_field_schema("behavior_contract", "inputs", "default")["type"]
    pages = pack_section_concerns("behavior_contract")
    data = []
    for chunk in pages:
        concern = chunk[0]
        selected_fields = chunk.field_projection[concern]
        if concern != "inputs":
            data.append({concern: []})
            continue
        values = {"name": "ship_section", "type": "string", "unit": "section_id",
                  "range": "valid section identifiers", "default": None, "source": "player"}
        data.append({"inputs": [{field: values[field] for field in selected_fields}]})
    result = merge_worksheet_section_chunks("behavior_contract", data, set(), page_specs=pages)
    assert result["specification"]["inputs"][0]["default"] is None
    assert validate_worksheet_section(result, set(), "behavior_contract")


def test_missing_nullable_input_default_is_not_synthesized():
    from minecraft_mod_ai.worksheet_atomic_chunker import WorksheetConcernChunk
    import pytest
    pages = pack_section_concerns("behavior_contract")
    data = []
    for chunk in pages:
        concern = chunk[0]
        fields = chunk.field_projection[concern]
        if concern != "inputs":
            data.append({concern: []})
            continue
        values = {"name": "ship_section", "type": "string", "unit": "section_id",
                  "range": "valid section identifiers", "source": "player"}
        data.append({"inputs": [{field: values[field] for field in fields if field in values}]})
    with pytest.raises(ValueError, match="FIELD_UNAUTHORED"):
        merge_worksheet_section_chunks("behavior_contract", data, set(), page_specs=pages)
