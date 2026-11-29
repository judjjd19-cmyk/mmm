"""Finite-domain constraint propagation for incrementally authored membership.

One bit per phase, one mask per registered object. A completed policy must
cover every phase and vary, with pairwise distinct phases when required.
The host never chooses the creative assignment: it exposes precisely the
choices that still admit a complete policy, then validates the whole result.
This works with overlapping memberships and any number of eligible objects.
"""
from __future__ import annotations

from collections import Counter


def _prefix_state(phase_count, field_count, prefix):
    if (type(phase_count) is not int or not 2 <= phase_count <= 8
            or type(field_count) is not int or not 2 <= field_count <= 128
            or not isinstance(prefix, (list, tuple)) or len(prefix) > field_count):
        raise ValueError("MEMBERSHIP_CONSTRAINT_DIMENSIONS_INVALID")
    full = (1 << phase_count) - 1
    coverage = 0
    varies = False
    for mask in prefix:
        if type(mask) is not int or not 0 <= mask <= full:
            raise ValueError("MEMBERSHIP_CONSTRAINT_MASK_INVALID")
        coverage |= mask
        varies |= 0 < mask < full
    return full, coverage, varies, field_count - len(prefix)


def _can_complete(full, coverage, varies, remaining):
    # Two remaining objects suffice: one can cover all phases, another
    # can vary across phases. With one remaining, an all-zero prefix cannot
    # cover all phases AND vary; any nonzero prefix admits both conditions.
    if remaining >= 2:
        return True
    if remaining == 1:
        return coverage != 0
    return coverage == full and varies


def _phase_signatures(phase_count, masks):
    return [sum(1 << i for i, mask in enumerate(masks) if mask & (1 << phase))
            for phase in range(phase_count)]


def feasible_membership_masks(phase_count, field_count, prefix, *, distinct_phases=False):
    """Exact domain for the next choice, not a heuristic or fallback."""
    full, coverage, varies, remaining = _prefix_state(
        phase_count, field_count, prefix)
    if remaining == 0:
        raise ValueError("MEMBERSHIP_CONSTRAINT_ALREADY_COMPLETE")
    if distinct_phases:
        signatures = _phase_signatures(phase_count, prefix)
        capacity = 1 << (remaining - 1)

        def extendable(mask):
            groups = Counter((signature << 1) | ((mask >> phase) & 1)
                             for phase, signature in enumerate(signatures))
            # Equal prefixes need different remaining bit patterns. Empty
            # prefixes also need at least one selected member to be nonempty.
            return all(size <= capacity - (signature == 0)
                       for signature, size in groups.items())

        return tuple(mask for mask in range(full + 1) if extendable(mask))
    return tuple(mask for mask in range(full + 1)
                 if _can_complete(full, coverage | mask,
                                  varies or 0 < mask < full, remaining - 1))


def validate_complete_membership(phase_count, field_count, masks, *, distinct_phases=False):
    """Independent final check; never silently fix an invalid saved policy."""
    full, coverage, varies, remaining = _prefix_state(
        phase_count, field_count, masks)
    if remaining:
        raise ValueError("MEMBERSHIP_CONSTRAINT_INCOMPLETE")
    if coverage != full:
        raise ValueError("CLOCK_REGISTRY_EMPTY_PHASE")
    if not varies:
        raise ValueError("CLOCK_REGISTRY_NOT_A_CHANGING_VALUE")
    if distinct_phases and len(set(_phase_signatures(phase_count, masks))) != phase_count:
        raise ValueError("CLOCK_REGISTRY_PHASE_MEMBERSHIP_DUPLICATE")
