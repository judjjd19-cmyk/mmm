"""Shared fail-closed source/JAR validation finding integrity contract.

The source checker and final release checker must agree about what counts as
an error-free validation report. Never silently drop malformed findings.
"""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any


_NON_BLOCKING_SEVERITIES = frozenset({"info", "notice", "warning", "warn"})


def validation_findings_pass(findings: Any) -> bool:
    if (not isinstance(findings, Sequence)
            or isinstance(findings, (str, bytes, bytearray))):
        return False
    for entry in findings:
        if not isinstance(entry, Mapping):
            return False
        severity = entry.get("severity")
        if (not isinstance(severity, str)
                or severity.strip().casefold() not in _NON_BLOCKING_SEVERITIES):
            # Unknown/blank severities are not proof of absence of errors.
            # In particular "critical" cannot silently be treated as warning.
            return False
    return True
