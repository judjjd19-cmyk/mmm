"""Runtime evidence is mandatory by default for generated Fabric mods."""

import inspect

from minecraft_mod_ai.complete_runtime_evidence import runtime_verification_passed
from minecraft_mod_ai.complete_spec import (
    CompleteProposal,
    complete_proposal_from_parts,
)


def test_complete_factory_and_proposal_agree_on_mandatory_runtime():
    signature = inspect.signature(complete_proposal_from_parts)
    assert signature.parameters["external_runtime_required"].default is True
    assert CompleteProposal.__dataclass_fields__["external_runtime_required"].default is True


def test_no_runtime_evidence_never_becomes_a_verified_default():
    assert not runtime_verification_passed(
        required=True, runtime_receipt=None, playtest_receipt=None,
        visual_receipt=None, expected_acceptance_tests=(),
    )


def test_runtime_opt_out_remains_explicit_and_not_misreported_as_tested():
    # The build bundle path may permit an explicitly declared source-only
    # workflow; it must not be reported as a gameplay run or visual test.
    assert runtime_verification_passed(
        required=False, runtime_receipt=None, playtest_receipt=None,
        visual_receipt=None, expected_acceptance_tests=(),
    )
