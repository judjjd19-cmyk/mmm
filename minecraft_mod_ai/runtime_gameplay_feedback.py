"""Real gameplay observation failure, not an infrastructure or compile failure."""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from .complete_orchestrator_support import CompleteProductionError


class RuntimeGameplayFailure(CompleteProductionError):
    """A gameplay assertion was false both before and after an actual interaction.

    Only the verified, negative Mineflayer wait_for observation is a candidate
    for source repair. This exception never grants a PASS or release receipt.
    """

    def __init__(
        self, *, acceptance_test: str | None, module_id: str | None,
        condition: Any, precondition: Any, observation: Any,
        interaction_results: Sequence[Mapping[str, Any]],
    ) -> None:
        self.acceptance_test = acceptance_test if isinstance(acceptance_test, str) else ""
        self.module_id = module_id if isinstance(module_id, str) else ""
        self.observation = {
            "schema_version": "mmm/runtime-gameplay-mismatch-v1",
            "acceptance_test": self.acceptance_test,
            "module_id": self.module_id,
            "condition": condition,
            "precondition": dict(precondition) if isinstance(precondition, Mapping) else None,
            "result": dict(observation) if isinstance(observation, Mapping) else None,
            "prior_interactions": [
                dict(row) for row in interaction_results[-12:]
                if isinstance(row, Mapping)
            ],
        }
        super().__init__(
            "PLAYTEST_GAMEPLAY_OUTCOME_NOT_OBSERVED: "
            + (self.acceptance_test or "(unbound acceptance test)")
        )
