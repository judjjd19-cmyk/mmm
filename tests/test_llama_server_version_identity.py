"""Pinned llama.cpp version output parser regression tests.

The GitLab CI manifest and archive SHA-256 remain the authoritative binary
provenance; this parser only checks the executable's reported version.
"""
from __future__ import annotations

import pytest

from minecraft_mod_ai.llama_server_version_contract import (
    mimo_server_version_compatible,
)


@pytest.mark.parametrize(
    ("stdout", "accepted"),
    [
        ("version: 0.6.0-dev (build 1, commit d812350)\nbuilt with GNU 13.3.0 for Linux x86_64", True),
        ("version: 0.6.0-dev (build 1, commit D812350)\nbuilt with GNU 13.3.0 for Linux x86_64", True),
        ("version: 0.6.0-dev (build 1, commit d81235049384534c167caea52b85a694f6103d14)", True),
        ("version: 0.6.0-dev (build 1, commit d81235)", False),
        ("version: 0.6.0-dev (build 1, commit d812351)", False),
        ("version: 0.6.0-dev (build 1, commit 1d2869c6)", False),
        ("version: 0.6.0-dev (build 1)", False),
        ("llama-server b11102", True),
        ("version: 11101 (old)", False),
    ],
)
def test_llama_server_reports_matching_pinned_sha(stdout: str, accepted: bool) -> None:
    ok, detail = mimo_server_version_compatible(stdout)
    assert ok is accepted, (stdout, detail)
    if ok and "commit " in stdout:
        assert detail.startswith("pinned-commit:")
