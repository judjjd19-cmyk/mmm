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

RESOURCE_KINDS = frozenset({
    "configuration", "registry", "mapping", "table", "schedule",
    "constant", "data", "settings", "list", "set",
})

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


_RECORD_LOCATOR = (
    r"(?P<locator>(?:[A-Za-z_][A-Za-z0-9_]*\.)?"
    r"(?P<ref>resources_and_ui\.data_resources\[(?:0|[1-9][0-9]*)\]))"
)
_RECORD_MENTION = re.compile(r"(?<![\w.])" + _RECORD_LOCATOR + r"(?![\w.])")
_DIRECT_RECORD = re.compile(
    r"^" + _RECORD_LOCATOR + r"(?::[ \t]+(?P<description>[^\r\n]+))?$"
)
_ANNOTATED_RECORD = re.compile(
    r"^(?P<label>[^()]+?)\s*\((?P<fields>[^()]+)\)"
    r"\s+(?P<usage>read(?:[ -]only|\s+read[ -]only)(?:\s+by\s+[^;\r\n]+)?)$",
    re.IGNORECASE,
)
_EMBEDDED_RECORD = re.compile(
    r"^(?P<label>[^()]+?)\s*\(" + _RECORD_LOCATOR + r"\)"
    r"\s+read[ -]only\s+lookup\s+of\s+(?P<fields>[^;\r\n]+)$",
    re.IGNORECASE,
)
# Migration boundary for legacy model-authored read names. Newly authored
# dependencies select a canonical resource ID from the worksheet catalogue.
# This syntax never authorizes a projection or a writable resource.
_LEGACY_READ_REFERENCE = re.compile(
    r"^read[ -]only\s+(?:resource\s+)?reference(?:\s+to\s+|:\s*)"
    + _RECORD_LOCATOR + r"\s*\((?P<label>[^();\r\n]+)\)$",
    re.IGNORECASE,
)
_STORAGE_QUALIFIERS = frozenset({
    "server", "side", "loaded", "cached", "data", "driven", "json",
    "backed", "read", "only", "immutable", "static", "canonical",
})


def record_reference_from_name(source_name):
    """Extract an explicit locator, even when its annotation is invalid.

    A rejected or ambiguous locator must never fall through to fuzzy resource
    ownership. direct_record_view separately checks the complete reference.
    """
    match = _RECORD_MENTION.search(str(source_name))
    return match["ref"] if match else None


def _annotated_record_matches(label, fields, record, usage=""):
    """Resolve a full registry read using its approved kind and field names.

    The original path selects the record. The annotation only describes it;
    no prose label or claimed field can create a different data owner.
    """
    from .host_rule_provenance import _canonical_words

    if not is_registry_record(record) or _MUTATION.search(usage):
        return False
    kind = set(_canonical_words(record.get("kind", "")))
    label = set(_canonical_words(label))
    if not kind - _REGISTRY_WORDS or not kind <= label:
        return False
    if label - kind - _STORAGE_QUALIFIERS:
        return False
    declaration = " ".join(str(record.get(key) or "") for key in (
        "purpose", "binding_requirement", "schema", "fields",
    ))
    declared = {_canonical_words(word) for word in re.findall(
        r"[A-Za-z_][A-Za-z0-9_]*", declaration)}
    seen = set()
    for value in re.split(r"\s*,\s*|\s+and\s+", fields.strip(), flags=re.I):
        field, _, qualifier = value.casefold().partition(" with ")
        identity = _canonical_words(field)
        if not identity or identity not in declared or identity in seen:
            return False
        if qualifier and set(_canonical_words(qualifier)) & {
                "current", "live", "selected", "filtered", "count",
                "subset", "runtime", "mutable"}:
            return False
        seen.add(identity)
    return len(seen) >= 2


def _legacy_full_record_label(label, record):
    # The leading declaration is the identity; prose after a description
    # delimiter is not part of a Java-style resource name. The optional
    # owner qualifier must be the exact declared owner, not a similar name.
    title = re.split(r"\s+[—–-]\s+|:\s+|\s*\(", str(record.get("kind") or ""), maxsplit=1)[0]
    from .host_rule_provenance import _canonical_words

    identity = _canonical_words(title)
    if not identity:
        return False
    supplied = _canonical_words(label)
    owner = _canonical_words(record.get("owner") or "")
    return supplied == identity or (bool(owner) and supplied == owner + identity)


_NAMED_READ = re.compile(r"([A-Za-z_][A-Za-z0-9_]*)[ \t]+\(read-only resource reference\)")


def declared_table(record):
    return bool(re.search(r"\btable\s+mapping\b", str(record.get("purpose", "")), re.I))


def keyed_record(record):
    return is_registry_record(record) or declared_table(record)


def _named_view(name, record, ref):
    match = _NAMED_READ.fullmatch(str(name))
    if (match and isinstance(ref, str) and re.fullmatch(_RECORD_LOCATOR, ref)
            and match[1] == record.get("kind") and str(record.get("owner") or "").strip()
            and keyed_record(record)):
        return "record:" + ref
    return None


def owned_record_reference(name, records, owner):
    """Resolve a legacy full-table label to exactly one local worksheet ID."""
    if not _NAMED_READ.fullmatch(str(name)):
        return record_reference_from_name(name)
    refs = [row.get("record_ref") for row in records
            if isinstance(row, Mapping) and isinstance(row.get("record"), Mapping)
            and row["record"].get("source_requirement_id") == owner
            and _named_view(name, row["record"], row.get("record_ref"))]
    return refs[0] if len(refs) == 1 else ""


def direct_record_view(source_name, record, record_ref=None):
    """Bind a bare or schema-annotated exact record path to one owner."""
    name = str(source_name)
    if record_ref is None or len(list(_RECORD_MENTION.finditer(name))) != 1:
        return _named_view(name, record, record_ref)
    match = _DIRECT_RECORD.fullmatch(name)
    embedded = None if match else _EMBEDDED_RECORD.fullmatch(name)
    legacy = None if (match or embedded) else _LEGACY_READ_REFERENCE.fullmatch(name)
    match = match or embedded or legacy
    if match is None or match["ref"] != record_ref:
        return None
    owner = record.get("owner")
    if match["locator"] != record_ref and (
            not isinstance(owner, str) or match["locator"] != owner + "." + record_ref):
        return None
    if legacy is not None:
        if not _legacy_full_record_label(match["label"], record):
            return None
    elif embedded is not None:
        if not _annotated_record_matches(match["label"], match["fields"], record):
            return None
    elif match["description"] is not None:
        annotation = _ANNOTATED_RECORD.fullmatch(match["description"].strip())
        if annotation is None or not _annotated_record_matches(
                annotation["label"], annotation["fields"], record, annotation["usage"]):
            return None
    return "record:" + record_ref

def data_record_view(source_name, record, record_ref=None):
    direct = direct_record_view(source_name, record, record_ref)
    if direct is not None or record_reference_from_name(source_name) is not None:
        return direct
    registry = qualified_registry_view(source_name, record)
    if registry is not None:
        return registry
    table = declared_literal_table(source_name, record)
    if table is not None:
        return "integer-table:" + json.dumps(table, sort_keys=True, ensure_ascii=False)
    return None


def _resource_name_words(record):
    # A category describes the container, not the identity of its contents.
    # A write to another named state may use the same container type.
    kind_words = _words(record.get("kind", ""))
    if kind_words <= RESOURCE_KINDS:
        kind_words = set()
    return kind_words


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
    kind_words = _resource_name_words(record)
    for write in behavior.get("runtime_state_writes") or ():
        write_view = data_record_view(write, record, record_ref)
        if (write == name or write_view == view
                or (direct and any(m["ref"] == record_ref
                                   for m in _RECORD_MENTION.finditer(str(write))))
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


_IDENTITY_FIELDS = frozenset({"id", "ids", "identifier", "identifiers", "tag", "tags"})
_INPUT_FIELDS = frozenset({"ingredient", "ingredients", "input", "inputs"})
_OUTPUT_FIELDS = frozenset({"output", "outputs", "result", "results"})
_MATERIAL_FIELDS = frozenset({"item", "items", "material", "materials"})
_ROW_FIELDS = frozenset({"recipe", "conversion", "row"})


def _field_tokens(value):
    text = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", str(value))
    return tuple(re.findall(r"[a-z0-9]+", text.casefold()))


def _contains_field(text, field):
    tokens, name = _field_tokens(text), _field_tokens(field)
    return bool(name and any(tokens[i:i+len(name)] == name
                             for i in range(len(tokens) - len(name) + 1)))


def _identity_values(value):
    if isinstance(value, str) and value:
        return [value]
    if isinstance(value, list) and value and all(
            isinstance(item, str) and item for item in value):
        return value
    return None


def _resolve_port(value, ports):
    # A short resource path is accepted only when it refers to exactly one
    # of this row's existing namespace-qualified material identities.
    if value in ports:
        return value
    if ":" in value:
        return None
    matches = {port for port in ports if port.split(":", 1)[-1] == value}
    return next(iter(matches)) if len(matches) == 1 else None


def _row_literal(field, value, detail):
    # Logical record identifiers are a separate data domain. Only an exact,
    # row-local assignment can authorize a different identifier; a mention
    # of another row or an unrelated value anywhere in prose cannot.
    if not isinstance(value, str):
        return False
    names = _field_tokens(field)
    if not names:
        return False
    label = r"[ _-]+".join(re.escape(part) for part in names)
    pattern = (r"(?<![\w])" + label
               + r"\s*=\s*(?:\"([^\"\r\n]+)\"|'([^'\r\n]+)'|([A-Za-z0-9_:.+/-]+))(?![\w])")
    matches = {next(group for group in match.groups() if group is not None)
               for match in re.finditer(pattern, detail, re.IGNORECASE)}
    return matches == {value}



_TAG_REFERENCE = re.compile(r"#?(?:[a-z0-9_.-]+:)?[a-z0-9_./-]+\Z")


def _declared_predicate_tag(field, value, detail, declaration):
    """Tags constrain selection; they do not identify concrete item ports.

    For port-adjacent fields, retain only an exact source-authorized tag
    reference. An arbitrary tag or an identifier masquerading as a tag is
    not proof of the original guard. Row-local detail is the strongest
    witness; a declared field can also use its exact source value.
    """
    values = _identity_values(value)
    if not values or not all(_TAG_REFERENCE.fullmatch(item) for item in values):
        return False
    for item in values:
        literal = re.escape(item)
        quoted = (r"(?<![\w])(?:tagged(?:\s+as)?|tag|tags)\s*"
                  r"(?:[:=]\s*)?['\"]" + literal + r"['\"]")
        if re.search(quoted, detail, re.IGNORECASE):
            # The keyword may be case-insensitive; registry paths are not.
            if item not in detail:
                return False
            continue
        if _row_literal(field, item, detail):
            continue
        if (_contains_field(declaration, field)
                and re.search(r"(?<![A-Za-z0-9_./:#-])" + literal +
                              r"(?![A-Za-z0-9_./:#-])", declaration)):
            continue
        return False
    return True


def _checked_identity_metadata(key, field, value, fixed, record):
    """Check a source data identifier without granting a second port owner.

    Canonical material ports remain ingredients/result. A separately named
    source field can refer to those ports or to its own explicitly declared
    logical record ID; its name alone is never an execution authority.
    """
    words = set(_field_tokens(field))
    if not words & _IDENTITY_FIELDS:
        return True
    inputs = fixed["ingredients"]
    output = fixed["result"]
    values = _identity_values(value)
    detail = str((record or {}).get("runtime_conversion_details", {}).get(key, ""))
    declaration = " ".join(str((record or {}).get(name) or "") for name in
                           ("purpose", "schema", "fields", "binding_requirement"))
    declared = _contains_field(declaration, field) or _contains_field(detail, field)

    # Tags are a separate typed registry domain, not item identifiers.
    # Check the source witness before applying concrete input/output alias
    # constraints to fields such as a required input tag.
    if (words & {"tag", "tags"} and not words & {"id", "ids", "identifier", "identifiers"}
            and words & (_INPUT_FIELDS | _OUTPUT_FIELDS | _MATERIAL_FIELDS)):
        return _declared_predicate_tag(field, value, detail, declaration)

    if words & _OUTPUT_FIELDS:
        return bool(values and len(values) == 1 and
                    _resolve_port(values[0], [output]) == output)
    if words & _INPUT_FIELDS:
        if not values:
            return False
        resolved = [_resolve_port(item, inputs) for item in values]
        if any(item is None for item in resolved):
            return False
        if isinstance(value, list):
            from collections import Counter
            return Counter(resolved) == Counter(inputs)
        return len(inputs) == 1 and resolved == inputs
    if words & _MATERIAL_FIELDS:
        # An ambiguous material identifier must still denote an actual
        # immutable port, never a separate item introduced as metadata.
        return bool(declared and values and all(
            _resolve_port(item, [*inputs, output]) is not None for item in values))
    if words & _ROW_FIELDS:
        return bool(values and len(values) == 1 and
                    (values[0] == key or (declared and _row_literal(field, value, detail))))
    if declared:
        # Ordinary domain identifiers/tags are data, not port names. A
        # source-declared identifier may denote an existing material, a
        # logical record key, or a row-local declared value.
        if words & {"id", "ids", "identifier", "identifiers"}:
            return bool(values and (all(_resolve_port(item, [*inputs, output])
                    is not None for item in values) or values == [key]
                    or _row_literal(field, value, detail)))
        return True
    # Preserve existing non-port descriptive tags, but never accept an
    # undeclared alternate identifier from the model.
    return bool(words & {"tag", "tags"} and not words &
                {"id", "ids", "identifier", "identifiers"})


def extend_conversion_table(table, authored, *, record=None):
    """Merge source-owned typed metadata without changing executable ports."""
    if not isinstance(authored, Mapping) or set(authored) != set(table):
        raise ValueError("DESIGN_CONVERSION_ROW_IDENTITY_DRIFT")
    result = {}
    for key, fixed in table.items():
        extra = authored[key]
        if not isinstance(extra, Mapping) or not extra:
            raise ValueError("DESIGN_CONVERSION_ROW_METADATA_REQUIRED")
        if any(k in extra and extra[k] != v for k, v in fixed.items()):
            raise ValueError("DESIGN_CONVERSION_FIXED_FIELD_DRIFT")
        for field, value in extra.items():
            if field in fixed:
                continue
            if not isinstance(field, str) or not _checked_identity_metadata(
                    key, field, value, fixed, record):
                raise ValueError("DESIGN_CONVERSION_ALTERNATE_IDENTITY_FIELD: " + str(field))
        result[key] = {**extra, **fixed}
    return result
