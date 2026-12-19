"""Pure leaf prompt-guidance helpers for structured state authoring."""
from __future__ import annotations

from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from typing import Any


def state_row_field_guidance(
    concern: str,
    active_fields: Sequence[str],
    used_names: Collection[str],
    meta_names: Collection[str],
    owner_description: str,
) -> str:
    """Build field-specific host guidance for bounded state row projections."""
    parts: list[str] = []
    if concern == "variables" and "name" in active_fields:
        text = (
            "For variables.name, choose a concrete identifier for the distinct mutable "
            "concept described by the already-fixed fields for this row. Do not use "
            "container/meta labels such as "
            + ", ".join(sorted(meta_names))
            + "."
        )
        if used_names:
            text += (
                " Already-used variable names that must not be repeated: "
                + ", ".join(sorted(used_names))
                + "."
            )
        parts.append(text)
    if concern == "variables" and "owner" in active_fields:
        parts.append(
            "For variables.owner, choose the persistent storage ownership scope, "
            "NOT the triggering actor in entry_conditions.owner. Choose player "
            "only when the stored value is independently per-player; shared "
            "world/server state must use server, world, or dimension, and "
            "per-placed-block state must use block. " + owner_description
        )
    return " ".join(parts)


def state_mutation_instruction(
    variables: Iterable[Mapping[str, Any]],
    finite_values_fn: Callable[[Mapping[str, Any]], Sequence[str]],
) -> str:
    """Build complete mutation transaction guidance scoped to declared symbols."""
    has_finite_string = any(finite_values_fn(record) for record in variables)
    cycle_guidance = (
        " For a finite string cycle explicitly required by this action, use "
        "enum_cycle: state is the current declared state_ref and values is the "
        "complete ordered list of its declared string IDs in the required cycle "
        "order. This advances one step and wraps on every activation. Do not "
        "encode a finite enum cycle as string addition, a fabricated runtime "
        "reference, or multiple unconditional writes."
        if has_finite_string else ""
    )
    return (
        "Author the complete ordered list of state assignments for this "
        "exact action, including target, operator and value together. "
        "Include only writes explicitly required by this action's effects. "
        "An action that only reads or validates a declared state variable "
        "without modifying its stored value MUST return an empty assignments "
        "list []. Preserve dependent write order. Use context_ref only for a "
        "real runtime input and state_ref for a declared stored value."
        + cycle_guidance
        + " Use arithmetic for numeric calculations and literal for constants. "
        "Never invent writes or cycle a variable on a read-only consumer action."
    )
