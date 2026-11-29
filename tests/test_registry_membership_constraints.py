"""Exact prefix feasibility, including overlapping memberships."""
from itertools import product

import pytest

from minecraft_mod_ai.registry_membership_constraints import (
    feasible_membership_masks, validate_complete_membership,
)


def oracle(phases, masks, *, distinct_phases):
    groups = [tuple(i for i, mask in enumerate(masks) if mask & (1 << phase))
              for phase in range(phases)]
    return all(groups) and len(set(groups)) >= (phases if distinct_phases else 2)


@pytest.mark.parametrize("phases,count", [(2, 2), (2, 3), (3, 2), (3, 3), (4, 3)])
@pytest.mark.parametrize("distinct_phases", [False, True])
def test_each_enum_is_exactly_the_set_of_extendable_choices(phases, count, distinct_phases):
    universe = tuple(range(1 << phases))
    for depth in range(count):
        for prefix in product(universe, repeat=depth):
            expected = tuple(choice for choice in universe if any(
                oracle(phases, (*prefix, choice, *suffix), distinct_phases=distinct_phases)
                for suffix in product(universe, repeat=count-depth-1)))
            assert feasible_membership_masks(
                phases, count, prefix, distinct_phases=distinct_phases) == expected


def test_last_choice_cannot_leave_uncovered_phase():
    # A generic four-phase, ten-object policy. The first nine choices
    # only cover three phases; the remaining enum contains no invalid choice.
    prefix = [1, 2, 4] * 3
    options = feasible_membership_masks(4, 10, prefix)
    assert options == tuple(range(8, 16))
    assert 1 not in options
    for option in options:
        validate_complete_membership(4, 10, [*prefix, option])


def test_zero_prefix_cannot_become_invariant_full_membership():
    assert feasible_membership_masks(3, 3, [0]) == tuple(range(1, 8))
    assert feasible_membership_masks(3, 3, [0, 0]) == ()


def test_overlapping_memberships_remain_allowed():
    validate_complete_membership(4, 2, [7, 14])
    assert 14 in feasible_membership_masks(4, 2, [7])


def test_no_silent_repair_of_invalid_final_policy():
    with pytest.raises(ValueError, match="CLOCK_REGISTRY_EMPTY_PHASE"):
        validate_complete_membership(4, 3, [1, 2, 4])
    with pytest.raises(ValueError, match="CLOCK_REGISTRY_NOT_A_CHANGING_VALUE"):
        validate_complete_membership(4, 3, [15, 15, 15])
