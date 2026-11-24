"""Finite-domain constraint propagation for incrementally authored membership.

One bit per phase, one mask per registered object. A completed policy must
cover every phase and have at least one object whose membership varies.
The host never chooses the creative assignment: it exposes precisely the
choices that still admit a complete policy, then validates the whole result.
This works with overlapping memberships and any number of eligible objects.
"""
from __future__ import annotations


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


def feasible_membership_masks(phase_count, field_count, prefix):
    """Exact domain for the next choice, not a heuristic or fallback."""
    full, coverage, varies, remaining = _prefix_state(
        phase_count, field_count, prefix)
    if remaining == 0:
        raise ValueError("MEMBERSHIP_CONSTRAINT_ALREADY_COMPLETE")
    return tuple(mask for mask in range(full + 1)
                 if _can_complete(full, coverage | mask,
                                  varies or 0 < mask < full, remaining - 1))


def validate_complete_membership(phase_count, field_count, masks):
    """Independent final check; never silently fix an invalid saved policy."""
    full, coverage, varies, remaining = _prefix_state(
        phase_count, field_count, masks)
    if remaining:
        raise ValueError("MEMBERSHIP_CONSTRAINT_INCOMPLETE")
    if coverage != full:
        raise ValueError("CLOCK_REGISTRY_EMPTY_PHASE")
    if not varies:
        raise ValueError("CLOCK_REGISTRY_NOT_A_CHANGING_VALUE")
