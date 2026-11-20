"""Original-source quote proof without RAG, model, or planner imports."""

from __future__ import annotations

import re


def _source_quote_bounds(source: str, quote: str) -> tuple[int, int] | None:
    """Find a contiguous original-source span allowing whitespace variation."""
    if not isinstance(source, str) or not isinstance(quote, str):
        return None
    words = quote.split()
    if not words:
        return None
    pattern = r"\s+".join(re.escape(word) for word in words)
    match = re.search(pattern, source)
    return (match.start(), match.end()) if match else None


__all__ = ["_source_quote_bounds"]
