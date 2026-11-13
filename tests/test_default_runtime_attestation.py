"""Runtime evidence is mandatory unless the caller explicitly opts out."""

import inspect

from minecraft_mod_ai.complete_runtime_evidence import runtime_verification_passed
from minecraft_mod_ai.complete_spec import (
    CompleteProposal,
    complete_proposal_from_parts,
)


def test_factory_requires_runtime_by_default():
    signature = inspect.signature(complete_proposal_from_parts)
    assert signature.parameters["external_runtime_required"].default is True
    assert CompleteProposal.__dataclass_fields__["external_runtime_required"].default is True


def test_missing_runtime_receipts_cannot_pass_mandatory_gate():
    assert not runtime_verification_passed(
        required=True, runtime_receipt=None, playtest_receipt=None,
        visual_receipt=None, expected_acceptance_tests=(),
    )


def test_only_explicit_opt_out_can_skip_runtime_gate():
    assert runtime_verification_passed(
        required=False, runtime_receipt=None, playtest_receipt=None,
        visual_receipt=None, expected_acceptance_tests=(),
    )
