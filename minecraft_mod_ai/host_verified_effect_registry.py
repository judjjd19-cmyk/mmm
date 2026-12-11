"""Public router-based entry point for the verified effect registry renderer."""
from functools import partial

from .fixed_template_generation import generate_accepted_planner_value
from .host_verified_effect_value import render_effect_registry


def verified_effect_registry_source(router, spec, contract, symbols, *,
                                    package, name, behaviors=()):
    return render_effect_registry(
        partial(generate_accepted_planner_value, router), spec, contract, symbols,
        package=package, name=name, behaviors=behaviors,
    )
