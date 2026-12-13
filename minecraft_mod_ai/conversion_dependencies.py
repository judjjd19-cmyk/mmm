"""Compile a constructive material dependency graph before publishing recipes.

A result produced only by conversions must have a path from non-result
materials. A component requiring its own unavailable output is not a
producer, even if every registry identifier is valid. Repair the inputs of
one blocked conversion at a time, preserving the result and source metadata.
"""
from __future__ import annotations


def material_frontier(rows, roots=()):
    """Least fixed point of material reachability, independent of row order.

    rows are (owner, kind, ingredients, result, details). Multiplicity is
    preserved in the rows; this graph proves only bootstrap availability,
    not quantities, world acquisition, or full recipe semantics.
    """
    outputs = {row[3] for row in rows}
    available = set(roots) | {item for row in rows for item in row[2] if item not in outputs}
    pending = set(range(len(rows)))
    while True:
        ready = {i for i in pending if set(rows[i][2]) <= available}
        if not ready:
            return available, sorted(pending)
        available.update(rows[i][3] for i in ready)
        pending -= ready


def repair_material_frontier(rows, roots, choose_inputs):
    """Resolve bootstrap cycles using actual admitted material ports.

    The selector is called only for an unreachable output, and cannot change
    owner, result identity or details. Its chosen inputs must be in the
    current constructive frontier. A successful step reaches a new result,
    so the number of decisions cannot exceed the original number of results.
    """
    rows = [(owner, kind, list(inputs), result, details)
            for owner, kind, inputs, result, details in rows]
    outputs = {row[3] for row in rows}
    roots = (set(roots) | {item for row in rows for item in row[2]}) - outputs
    repaired = []
    while True:
        available, pending = material_frontier(rows, roots)
        blocked = [i for i in pending if rows[i][3] not in available]
        if not blocked:
            return rows, repaired
        index = blocked[0]
        owner, kind, before, result, details = rows[index]
        choices = sorted(available - {result})
        after = choose_inputs(index, rows[index], choices)
        if (not isinstance(after, list) or not after
                or any(not isinstance(item, str) or item not in choices for item in after)):
            raise ValueError("MATERIAL_CONVERSION_REPLACEMENT_UNAVAILABLE: " + result)
        rows[index] = (owner, kind, after, result, details)
        new_available, _ = material_frontier(rows, roots)
        if result not in new_available or not available < new_available:
            raise ValueError("MATERIAL_CONVERSION_REPAIR_NOT_CONSTRUCTIVE: " + result)
        repaired.append({"index": index, "result": result, "old_inputs": before,
                         "new_inputs": list(after)})
