from __future__ import annotations

"""Recognize llama.cpp versions for the supported chat-template and tool parsers.

llama.cpp release version 0.6.0-dev reports build 1 despite containing
the newer MiMo tool-parser fix. The historical b11102 sequence is separate.
"""

import re

PINNED_MIMO_LLAMA_CPP_COMMIT = "d81235049384534c167caea52b85a694f6103d14"
QWEN4_LLAMA_SOURCE_REF = "1579b02545274244eb159d204218d8dfab37baf0"
MIN_LEGACY_MIMO_PARSER_BUILD = 11102


def pinned_server_commit(reported: str, expected: str) -> str:
    """Return the reported SHA prefix if it matches the expected source commit."""
    commit = re.search(r"\bcommit\s+([0-9a-f]{7,40})\b", reported, re.I) or re.search(r"\bversion:\s*\d+\s*\(([0-9a-f]{7,40})\)", reported, re.I)
    if commit and expected.lower().startswith(commit.group(1).lower()):
        return commit.group(1).lower()
    return ""


def mimo_server_version_compatible(
    reported: str,
    *,
    pinned_commit: str = PINNED_MIMO_LLAMA_CPP_COMMIT,
) -> tuple[bool, str]:
    """Allow the pinned source commit or an explicit legacy b11102+ build."""
    raw = reported.strip()
    # llama.cpp --version abbreviates the pinned d812350... commit to seven
    # hex digits on current builds. This version string is not provenance:
    # the CI bundle must still pass full 40-char source manifest and SHA-256
    # checks before any binary is trusted.
    for expected in (pinned_commit, QWEN4_LLAMA_SOURCE_REF):
        short_sha = pinned_server_commit(raw, expected)
        if short_sha:
            return True, "pinned-commit:" + short_sha
    match = re.search(r"\bb(\d{4,6})\b", raw, re.I)
    if not match:
        match = re.search(r"\bversion:\s*(\d{4,6})\b", raw, re.I)
    if match:
        build = int(match.group(1))
        if build >= MIN_LEGACY_MIMO_PARSER_BUILD:
            return True, "legacy-build:" + str(build)
        return False, "legacy build predates b11102: " + str(build)
    commit = re.search(r"\bcommit\s+([0-9a-f]{7,40})\b", raw, re.I)
    if commit:
        return False, "unrecognized or unpinned source commit: " + commit.group(1)
    return False, "no recognized compatible llama.cpp build or source commit"
