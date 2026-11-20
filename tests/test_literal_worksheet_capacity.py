"""Non-prose fields must not be clipped below their own canonical ABI."""
from minecraft_mod_ai.worksheet_atomic_chunker import (
    WorksheetConcernChunk, worksheet_chunk_schema, pack_section_concerns,
)
from minecraft_mod_ai.planning_detail_slots import record_field_schema


def test_literal_planning_field_has_canonical_transport_capacity():
    concern = "initialization_order"
    field = "order"
    page = WorksheetConcernChunk((concern,), {concern: (field,)})
    transport = worksheet_chunk_schema(
        "integration", page, record_counts={concern: 1},
    )
    field_schema = transport["properties"][concern]["items"]["properties"][field]
    assert field_schema["maxLength"] == record_field_schema(
        "integration", concern, field,
    )["maxLength"]


def test_literal_full_capacity_still_fits_host_owned_atomic_pages():
    from minecraft_mod_ai.model_output_atomicity_contract import (
        effective_structured_output_token_ceiling,
    )
    from minecraft_mod_ai.execution_contract_policy import (
        PLANNER_RECORD_PAGE_OUTPUT_TOKEN_CEILING,
    )
    from minecraft_mod_ai.planning_detail_slots import DETAIL_RECORDS
    counts = {name: int(name == "initialization_order")
              for name in DETAIL_RECORDS["integration"]}
    chunks = pack_section_concerns("integration", record_counts=counts)
    for chunk in chunks:
        if "initialization_order" not in chunk:
            continue
        schema = worksheet_chunk_schema(
            "integration", chunk, record_counts=counts,
        )
        assert effective_structured_output_token_ceiling(schema) <= (
            PLANNER_RECORD_PAGE_OUTPUT_TOKEN_CEILING
        )
