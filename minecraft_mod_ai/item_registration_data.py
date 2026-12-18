"""Join a declared item catalogue to its same-requirement registration list."""
from __future__ import annotations

from collections.abc import Mapping
import re


def item_kind(record):
    # A held item, its current stack count and its registry are distinct.
    kind = str(record.get("kind") or "")
    purpose = str(record.get("purpose") or "")
    if not re.match(r"^item registration for (?:each|all)\b", purpose.strip(), re.I):
        return None
    match = re.fullmatch(r"(?:[a-z0-9]+_)*([a-z][a-z0-9]*)_item", kind)
    return match[1] if match else None


def _declared_ids(rule, kind):
    # Only an enumerated declaration, never examples in the resource prose.
    pattern = (r"\bregister\s+" + re.escape(kind) + r"\s+items\b[^.:;—\n]*[—:]\s*"
               r"([a-z][a-z0-9_]*(?:\s*,\s*[a-z][a-z0-9_]*)+)\s*(?=[—.;\n]|$)")
    lists = re.findall(pattern, rule, re.I)
    if len(lists) != 1:
        return ()
    ids = [word.strip() for word in lists[0].split(",")]
    if len(ids) != len(set(ids)) or not all(key.endswith("_" + kind) for key in ids):
        return ()
    return ids


def registration_evidence(record, records):
    kind = item_kind(record)
    owner = record.get("source_requirement_id")
    if not kind or not owner:
        return None
    matches = []
    for row in records:
        if not isinstance(row, Mapping) or not re.fullmatch(
                r"resources_and_ui\.registries\[\d+\]", str(row.get("record_ref"))):
            continue
        declaration = row.get("record")
        if not isinstance(declaration, Mapping) or declaration.get("source_requirement_id") != owner:
            continue
        rule = str(declaration.get("binding_requirement") or "")
        ids = _declared_ids(rule, kind)
        if ids:
            matches.append({"record_ref": row["record_ref"], "record": dict(declaration),
                            "item_ids": ids})
    return matches[0] if len(matches) == 1 else None


def with_registration(row, records):
    evidence = registration_evidence(row["record"], records)
    return {**row, "registration": evidence} if evidence else row


def check_catalog(rows, value, direct_ref):
    if not direct_ref or len(rows) != 1 or "registration" not in rows[0]:
        return
    ids = rows[0]["registration"]["item_ids"]
    if not isinstance(value, dict) or set(value) != set(ids) or not all(
            isinstance(item, dict) and item for item in value.values()):
        raise ValueError("DESIGN_DATA_REGISTERED_KEYS_DRIFT")
