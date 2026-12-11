"""Exercise the actual host paths used by the Fabric compiler proof."""
import pytest

from minecraft_mod_ai.host_callback_dispatch import select_callback_results
from tools.verify_fabric_event_catalog import _CompilerProbeBodies


@pytest.mark.parametrize(("kind", "unhandled", "handled"), [
    ("boolean", "false", "true"),
    ("int", "0", "0"),
    ("char", "'a'", "'a'"),
    ("example.Ref", "null", "null"),
])
def test_compiler_probe_returns_checked_callback_result(kind, unhandled, handled):
    event = {"return_type": kind, "parameters": [], "parameter_types": []}
    assert select_callback_results(_CompilerProbeBodies(), event, {}) == {
        "unhandled": unhandled, "handled": handled,
    }
