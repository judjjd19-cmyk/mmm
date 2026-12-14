"""Host-owned source identity for accumulated design records and UI effects."""
from copy import deepcopy
import hashlib
import json

SOURCE_REQUIREMENT = "source_requirement_id"


def accumulated_record_schema(schema, concerns, *, section=None):
    for concern in concerns:
        records = schema["properties"]["specification"]["properties"][concern]
        records.pop("maxItems", None)
        records["items"]["properties"][SOURCE_REQUIREMENT] = {
            "type": "string", "minLength": 1,
        }
        if section == "resources_and_ui" and concern == "interactions":
            # Host-only provenance for a causal partition of an original
            # interaction. It is not part of the model's worksheet schema.
            records["items"]["properties"]["source_interaction_partition"] = {
                "type": "object",
                "properties": {
                    "original_json": {"type": "string"},
                    "original_sha256": {"type": "string", "pattern": "^[0-9a-f]{64}$"},
                    "native": {"type": "string"}, "opening": {"type": "string"},
                    "submission": {"type": "string"}, "input": {"type": "string"},
                    "part": {"enum": ["open", "submit"]},
                    "external_witness": {"type": "string"},
                },
                "required": ["original_json", "original_sha256", "native", "opening",
                             "submission", "input", "part"],
                "additionalProperties": False,
            }
        if section == "state_model" and concern in {"transitions", "updates"}:
            # Host-only storage receipt, not part of model transport.
            item = records["items"]
            props = item["properties"]
            from .state_source_draft_repair import SOURCE_DRAFT
            props[SOURCE_DRAFT] = {
                "type": "object",
                "properties": {
                    "diagnostics": {"type": "array", "minItems": 1,
                                    "items": {"type": "string"}},
                    "rejected_guard": {"type": ["object", "null"]},
                    "rejected_mutation": {"type": "array", "items": {"type": "object"}},
                    "required_state_reads": {"type": "array", "items": {"type": "string"}},
                    "required_state_writes": {"type": "array", "items": {"type": "string"}},
                    "instruction": {"type": "string"},
                },
                "required": ["diagnostics", "rejected_guard", "rejected_mutation",
                             "required_state_reads", "required_state_writes", "instruction"],
                "additionalProperties": False,
            }
            if concern == "transitions":
                props["guard"] = {"anyOf": [props["guard"], {"type": "null"}]}
                item.setdefault("allOf", []).append({
                    "if": {"properties": {"guard": {"type": "null"}}, "required": ["guard"]},
                    "then": {"required": [SOURCE_DRAFT, SOURCE_REQUIREMENT]},
                })
        if section == "persistence" and concern == "transfers":
            # Verified by the host AFTER model authoring; not a field that
            # the model may invent inside a worksheet record. This array is
            # canonical storage, not a one-response transport page.
            records["items"]["properties"]["transfer_state_names"] = {
                "type": "array",
                "minItems": 1,
                "uniqueItems": True,
                "items": {"type": "string", "minLength": 1},
            }
            records["items"]["properties"]["transfer_binding_receipt"] = {
                "type": "string",
                "pattern": r"^sha256:[0-9a-f]{64}$",
            }
    return schema


def bind_request_records(sections, requirement_id):
    result = deepcopy(sections)
    for section, value in result.items():
        for concern, rows in value["specification"].items():
            if concern == "inapplicable_concerns" or (section, concern) == ("state_model", "variables"):
                continue
            for row in rows:
                previous = row.get(SOURCE_REQUIREMENT, requirement_id)
                if previous != requirement_id:
                    raise ValueError("REQUEST_RECORD_SOURCE_CONFLICT: " + str(previous))
                row[SOURCE_REQUIREMENT] = requirement_id
    return result


def source_trigger_identity(record):
    """Canonical host event key, bounded to the state-model trigger ABI.

    The worksheet's descriptive UI trigger can exceed the state DSL's 128
    character limit. Hashing the exact approved description and source owner
    preserves identity without asking the model to copy unrepresentable text.
    Ordinary short triggers are kept untouched for existing contracts.
    """
    source = str(record.get("trigger") or "").strip().casefold()
    if len(source) <= 128:
        return source
    payload = json.dumps(
        [str(record.get(SOURCE_REQUIREMENT) or ""), source],
        ensure_ascii=False, separators=(",", ":"),
    )
    return "ui_evt_" + hashlib.sha256(payload.encode("utf-8")).hexdigest()[:24]


def same_action_source(left, right):
    return (
        source_trigger_identity(left) == source_trigger_identity(right)
        and left.get(SOURCE_REQUIREMENT) == right.get(SOURCE_REQUIREMENT)
    )


def action_identity_payload(record, metadata):
    result = {"contract": metadata, "trigger": str(record.get("trigger") or "")}
    if SOURCE_REQUIREMENT in record:
        result[SOURCE_REQUIREMENT] = record[SOURCE_REQUIREMENT]
    return result
