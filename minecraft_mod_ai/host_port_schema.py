"""Pure closed-object and physical material-port schema primitives."""
from .token_budgeted_text import token_budgeted_text


def closed_object(fields):
    return {"type": "object", "properties": fields, "required": list(fields),
            "additionalProperties": False}


def material_item_ref(source):
    targets = [row["id"] for row in source["materialized_item_targets"]]
    identifier = {"type": "string", "pattern": r"^[a-z][a-z0-9_]{1,63}$", "maxLength": 64}
    new = closed_object({"new_item_id": identifier, "role": token_budgeted_text()})
    vanilla = token_budgeted_text(
        {"type": "string", "pattern": r"^minecraft:[a-z0-9_./-]+$"}, allow_pattern=True)
    return {"anyOf": [*([{"type": "string", "enum": targets}] if targets else []),
                      vanilla, new]}
