"""Checked views of approved data records, independent of model read labels.

A prose read is not a resource identity. A qualified registry read names an
existing record owner and the registry's data domain. A literal table names
a complete mapping already present in that record. Other labels remain
subject to the ordinary exact-name ownership gate.
"""
from __future__ import annotations

import json
import re
from collections.abc import Mapping

from .host_rule_provenance import observation_words

_OWNER_ROLES = {"service", "system"}
_REGISTRY_WORDS = {"registry", "registries"}
_TABLE_RE = re.compile(r"^([^()]+)\(([^()]+)\)\s*$")
_ENTRY_RE = re.compile(r"^([A-Za-z0-9_ -]+?)\s*:\s*(-?\d+)$")
_MUTATION = re.compile(
    r"(?<![\w-])(?:set|sets|setting|update|updates|updating|modify|modifies|"
    r"change|changes|changing|replace|replaces|clear|clears|delete|"
    r"deletes|remove|removes|add|adds|mutate|mutates|write|writes)(?![\w-])",
    re.IGNORECASE,
)


def _words(value):
    return observation_words(value) - {"internal", "to", "from"}


def _contains_words(expected, declared):
    def equivalent(a, b):
        return (a == b or a + "s" == b or b + "s" == a
                or a + "al" == b or b + "al" == a
                or (a.endswith("y") and a[:-1] + "ies" == b)
                or (b.endswith("y") and b[:-1] + "ies" == a))
    return all(any(equivalent(a, b) for b in declared) for a in expected)


def is_registry_record(record):
    return (bool(_words(record.get("kind", "")) & _REGISTRY_WORDS)
            or isinstance(record.get("runtime_conversion_table"), Mapping))


def qualified_registry_view(source_name, record):
    """Resolve an owner-qualified registry, never just a same-owner resource.

    Treat a colon-separated field description as the shape of the requested
    view, not the registry's name. Preserve the named domain of the view:
    two different projections must not be accidentally collapsed.
    """
    if not is_registry_record(record):
        return None
    head = source_name.split(":", 1)[0].strip()
    prefix, separator, tail = head.partition(" ")
    if not separator:
        return None
    source_owner = _words(prefix)
    declared_owner = _words(record.get("owner", ""))
    if not source_owner or not declared_owner:
        return None
    if source_owner != declared_owner and not (
            source_owner & _OWNER_ROLES and declared_owner & _OWNER_ROLES
            and source_owner - _OWNER_ROLES
            and source_owner - _OWNER_ROLES == declared_owner - _OWNER_ROLES):
        return None
    view = _words(tail)
    domain = view - _REGISTRY_WORDS
    if not domain or not view & _REGISTRY_WORDS:
        return None
    declared = _words(str(record.get("kind", "")) + " " + str(record.get("purpose", "")))
    if not _contains_words(domain, declared):
        return None
    # Full registry reads with distinct declared domains remain separate.
    return "registry:" + " ".join(sorted(domain))


def _parse_table(name):
    matched = _TABLE_RE.fullmatch(name.strip())
    if not matched or "table" not in _words(matched[1]):
        return None
    pairs = {}
    for entry in matched[2].split(","):
        item = _ENTRY_RE.fullmatch(entry.strip())
        if item is None:
            return None
        key = " ".join(item[1].split())
        if key.casefold() in {x.casefold() for x in pairs}:
            return None
        pairs[key] = int(item[2])
    return pairs if len(pairs) >= 2 else None


def declared_literal_table(source_name, record):
    """Only project an entire explicitly declared integer mapping.

    The exact key/value group must occur in the approved record itself.
    A coincidental numeric value or arbitrary inferred mapping is insufficient.
    """
    table = _parse_table(source_name)
    if table is None:
        return None
    head = _TABLE_RE.fullmatch(source_name.strip())[1]
    domain = _words(head) - {"table", "quantity", "value", "base", "per", "type"}
    declared = _words(str(record.get("kind", "")) + " " + str(record.get("purpose", "")))
    if not domain.intersection(declared):
        return None
    expected = {k.casefold(): v for k, v in table.items()}
    for body in re.findall(r"\(([^()]+)\)", str(record.get("purpose", ""))):
        candidate = _parse_table("table (" + body + ")")
        if candidate is not None and {k.casefold(): v for k, v in candidate.items()} == expected:
            return table
    return None


_DIRECT_RECORD = re.compile(
    r"^(?:[A-Za-z_][A-Za-z0-9_]*\.)?(resources_and_ui\.data_resources\[(?:0|[1-9][0-9]*)\])$")


def record_reference_from_name(source_name):
    match = _DIRECT_RECORD.fullmatch(str(source_name))
    return match[1] if match else None


def direct_record_view(source_name, record, record_ref=None):
    """Bind only the exact approved worksheet path, optionally owner-qualified.

    An ordinal in prose or the only record in a requirement is not authority.
    """
    if record_ref is None or record_reference_from_name(source_name) != record_ref:
        return None
    owner = record.get("owner")
    if source_name != record_ref and (
            not isinstance(owner, str) or source_name != owner + "." + record_ref):
        return None
    return "record:" + record_ref


def data_record_view(source_name, record, record_ref=None):
    direct = direct_record_view(source_name, record, record_ref)
    if direct is not None:
        return direct
    registry = qualified_registry_view(source_name, record)
    if registry is not None:
        return registry
    table = declared_literal_table(source_name, record)
    if table is not None:
        return "integer-table:" + json.dumps(table, sort_keys=True, ensure_ascii=False)
    return None


def view_mutation_is_possible(behavior, name, record, record_ref=None):
    """A mention of a read-only registry is not itself a write.

    Keep the check conservative around explicit source writes or clauses that
    address this same named table. Read references in other effect clauses
    cannot transform an independently declared table into mutable world state.
    """
    view = data_record_view(name, record, record_ref)
    if view is None:
        return True
    direct = view.startswith("record:")
    kind_words = _words(record.get("kind", ""))
    for write in behavior.get("runtime_state_writes") or ():
        write_view = data_record_view(write, record, record_ref)
        if (write == name or write_view == view
                or (direct and (write_view is not None
                                or write == record.get("source_value_name")
                                or (kind_words and _contains_words(kind_words, _words(write)))))
                or (view.startswith("registry:") and
                    "registry" in _words(write) and _MUTATION.search(write)
                    and _contains_words(set(view[9:].split()), _words(write)))):
            return True
    # A clause mentioning the data domain and a mutation is suspicious even
    # if a broken planner omitted its write edge. Split at clause boundaries.
    # A dot inside a canonical record path or qualified Java identifier
    # does not end a clause; splitting it would hide explicit mutations.
    for clause in re.split(r"[;!?\n,]|\.(?=\s|$)", str(behavior.get("effects") or "")):
        if not _MUTATION.search(clause):
            continue
        words = _words(clause)
        if direct:
            if (record_ref in clause or (kind_words and _contains_words(kind_words, words))):
                return True
        elif view.startswith("registry:"):
            if words & _REGISTRY_WORDS and _contains_words(set(view[9:].split()), words):
                return True
        elif "table" in words and _contains_words(
                _words(_TABLE_RE.fullmatch(name.strip())[1]), words):
            return True
    return False


def conversion_table_from_record(record):
    table = record.get("runtime_conversion_table")
    if not isinstance(table, Mapping) or not table:
        return None
    if any(not isinstance(key, str) or not key or not isinstance(row, Mapping)
           or not isinstance(row.get("ingredients"), list)
           or not row["ingredients"] or not all(isinstance(v, str) and v for v in row["ingredients"])
           or not isinstance(row.get("result"), str) or not row["result"]
           for key, row in table.items()):
        raise ValueError("DESIGN_CONVERSION_CANONICAL_TABLE_INVALID")
    return {key: dict(row) for key, row in table.items()}


def extend_conversion_table(table, authored):
    """Merge row metadata, preserving the exact existing keys and identities.

    A model may add typed attributes, but never change the conversion graph.
    Accept older full-row responses only when their fixed fields are exact.
    """
    if not isinstance(authored, Mapping) or set(authored) != set(table):
        raise ValueError("DESIGN_CONVERSION_ROW_IDENTITY_DRIFT")
    result = {}
    for key, fixed in table.items():
        extra = authored[key]
        if not isinstance(extra, Mapping) or not extra:
            raise ValueError("DESIGN_CONVERSION_ROW_METADATA_REQUIRED")
        if any(k in extra and extra[k] != v for k, v in fixed.items()):
            raise ValueError("DESIGN_CONVERSION_FIXED_FIELD_DRIFT")
        # Alternative identity fields cannot override the host-owned
        # ingredients/result representation through a second spelling.
        for field in extra:
            if field in fixed:
                continue
            words = _words(field)
            if (words & {"id", "ids", "identifier", "identifiers", "tag", "tags"}
                    and words & {"ingredient", "ingredients", "input", "inputs",
                                 "output", "result", "item", "items", "crop", "crops",
                                 "recipe", "conversion"}):
                raise ValueError("DESIGN_CONVERSION_ALTERNATE_IDENTITY_FIELD")
        result[key] = {**extra, **fixed}
    return result
