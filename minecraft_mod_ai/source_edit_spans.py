"""Convert newline/indentation-tolerant anchors to exact on-disk spans."""
from __future__ import annotations

import re


def _with_actual_newlines(new: str, old: str) -> str:
    if "\r\n" in old and "\n" not in old.replace("\r\n", ""):
        return new.replace("\r\n", "\n").replace("\n", "\r\n")
    return new.replace("\r\n", "\n") if "\n" in old and "\r\n" not in old else new


def _indentation_candidates(text: str, old: str) -> list[str]:
    expected = [line.strip() for line in old.splitlines()]
    if not expected:
        return []
    actual = text.splitlines(keepends=True)
    candidates = []
    for index in range(len(actual) - len(expected) + 1):
        lines = actual[index:index + len(expected)]
        if [line.strip() for line in lines] == expected:
            candidate = "".join(lines)
            if not old.endswith("\n"):
                candidate = candidate.removesuffix("\n").removesuffix("\r")
            elif not candidate.endswith("\n"):
                continue
            candidates.append(candidate)
    return candidates


def resolve_source_edit_span(text: str, replacement: dict) -> tuple[dict, int]:
    """Return only a real byte-preserving span; never count normalized text as raw."""
    old = replacement["old"]
    found = text.count(old)
    if found:
        return replacement, found
    normalized = old.replace("\r\n", "\n")
    pattern = r"\r?\n".join(re.escape(line) for line in normalized.split("\n"))
    matches = [match.group(0) for match in re.finditer(pattern, text)]
    if not matches:
        matches = _indentation_candidates(text, normalized)
    if not matches or len(set(matches)) != 1:
        # Differently formatted occurrences cannot be represented by one exact edit.
        return replacement, 0
    actual = matches[0]
    if len(matches) != text.count(actual):
        return replacement, 0
    return {**replacement, "old": actual,
            "new": _with_actual_newlines(replacement["new"], actual)}, len(matches)
