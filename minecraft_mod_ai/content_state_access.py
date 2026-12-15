"""Keep exact canonical map-read steps out of material discovery.

A worksheet data lookup is not a request for another registered object.
The original gameplay record remains executable source authority; these
receipts establish only content-discovery ownership, not runtime completion.
"""
from __future__ import annotations

import re
from collections import Counter
from collections.abc import Mapping
from copy import deepcopy

KEY = "_canonical_state_lookup_owners"
CONSTRAINT = "canonical_state_lookup_owners"
_IDENTIFIER = r"[A-Za-z_][A-Za-z0-9_]*"
_INDEX = re.compile(rf"(?P<state>{_IDENTIFIER})\s*\[\s*(?P<key>{_IDENTIFIER})\s*\]")
_OUTPUT = re.compile(_IDENTIFIER)
_GLOBAL_OWNERS = frozenset({"server", "global", "system"})
_STEP_FIELDS = frozenset({"operation", "input", "output", "next_step", "source_requirement_id"})


def lookup_owners(sections, scope, gameplay_requirements):
    """Admit a closed, typed read from the original worksheet, never role prose.

    A block-local state declaration, compound operation, ambiguous declaration
    or unknown key expression is left to the ordinary source compiler. This
    pass does not invent a physical host or infer an accessor from a name.
    """
    variables = sections.get("state_model", {}).get("specification", {}).get("variables", ())
    counts = Counter(row.get("name") for row in variables if isinstance(row, Mapping))
    declarations = {
        row["name"]: row for row in variables if isinstance(row, Mapping)
        and isinstance(row.get("name"), str) and counts[row["name"]] == 1
        and row.get("type") == "map" and row.get("owner") in _GLOBAL_OWNERS
        and row.get("default") in ("{}", "empty_map")
    }
    parents = {row["requirement_id"] for row in scope.get("requirements", ())
               if row.get("implementation_role", "gameplay") == "gameplay"}
    result = {}
    for req in gameplay_requirements:
        context = req.get("design_context", {})
        row = context.get("gameplay_record")
        if (context.get("source_section") != "algorithm"
                or context.get("source_concern") != "steps"
                or not isinstance(row, Mapping)
                or not set(row) <= _STEP_FIELDS
                or row.get("source_requirement_id") not in parents
                or row.get("operation") != "lookup"):
            continue
        operand = row.get("input")
        output = row.get("output")
        if not isinstance(operand, str) or not isinstance(output, str):
            continue
        match = _INDEX.fullmatch(operand.strip())
        if match is None or not _OUTPUT.fullmatch(output.strip()):
            continue
        state = match["state"]
        if state not in declarations or output.strip() == state:
            continue
        rid = req["requirement_id"]
        result[rid] = {
            "schema": "mmm/canonical-map-lookup-owner-v1",
            "source_requirement_id": row["source_requirement_id"],
            "source_record_ref": f"algorithm.steps[{context['source_index']}]",
            "source_record": deepcopy(dict(row)),
            "state_declaration": deepcopy(dict(declarations[state])),
            "access": {"mode": "read", "state": state, "key_ref": match["key"],
                       "result_ref": output.strip()},
            "runtime_verified": False,
        }
    return result


def expected_lookup_owners(sections, scope, prompt):
    # A recovery admission check must not reinterpret every unrelated
    # worksheet or fail merely because a legacy snapshot contains a partial
    # section. The canonical schema is independently checked by production.
    from .authored_content_contract import gameplay_record_requirement
    steps = sections.get("algorithm", {}).get("specification", {}).get("steps", ())
    records = [dict(row) for row in steps if isinstance(row, Mapping)]
    return lookup_owners(sections, scope, (
        gameplay_record_requirement(row, "algorithm", "steps", index, prompt)
        for index, row in enumerate(records) if row.get("operation") == "lookup"))


def lookup_projection_current(design, expected):
    if not isinstance(design, Mapping):
        return not expected
    if design.get(KEY, {}) != expected:
        return False
    # An old material receipt must not silently survive under a renamed
    # entity ID. Check source ownership, not the proposed registry label.
    for row in design.get("_content_entities", ()):
        if isinstance(row, Mapping) and set(row.get("requirement_refs", ())) & expected.keys():
            return False
    return True


def needs_lookup_recompile(sections, scope, prompt, design):
    return not lookup_projection_current(design, expected_lookup_owners(sections, scope, prompt))


def assert_lookup_projection_current(plan):
    if needs_lookup_recompile(plan.structured_sections, plan.request_scope,
                              plan.requested_prompt, plan.content_design):
        raise ValueError("CONTENT_STATE_LOOKUP_REAUTHOR_REQUIRED: preserve the canonical worksheet")
