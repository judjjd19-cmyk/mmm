"""Bound model work across a complete source data tree, not just one answer."""
from __future__ import annotations

from contextvars import ContextVar
from threading import Event
from time import monotonic


class SourceDataStopped(RuntimeError):
    """Terminal for this transaction. Never retry as a malformed model page."""


_stopped = ContextVar("source_data_generation_stopped", default=None)


class GenerationPageScope:
    """Share a stop signal across workers of one scheduler invocation only."""

    def __init__(self):
        self.stop = Event()

    def note_failure(self, recovery_record):
        # Decoder retries have already been scheduled separately. The source
        # recovery pass still needs to run approved dependency producers.
        if recovery_record is None:
            self.stop.set()

    def run(self, function, *args):
        token = _stopped.set(self.stop)
        try:
            return function(*args)
        finally:
            _stopped.reset(token)


class SourceDataProgress:
    """Limit admissions, including repairs. Never truncate or synthesize a close."""

    max_calls = 32
    max_seconds = 300
    max_depth = 12
    max_identical_open_pages = 4

    def __init__(self, name):
        self.name = name
        self.start = monotonic()
        self.calls = 0
        self.recent = []
        self.container = None

    def _stop(self, reason):
        raise SourceDataStopped(
            f"SOURCE_DATA_GENERATION_STOPPED: {reason} data={self.name} "
            f"calls={self.calls} elapsed={monotonic() - self.start:.1f}s "
            f"depth={self.depth} pending={self.pending} accepted_nodes={self.accepted}")

    def before_call(self, parent, pending, accepted):
        self.depth, self.pending, self.accepted = len(parent), pending, accepted
        stop = _stopped.get()
        if stop is not None and stop.is_set():
            self._stop("terminal_generation_failure")
        if self.depth > self.max_depth:
            self._stop("container_depth")
        if monotonic() - self.start >= self.max_seconds:
            self._stop("elapsed_budget")
        # Each queued container needs at least one further model call.
        if self.calls + pending + 1 > self.max_calls:
            self._stop("request_budget")
        self.calls += 1
        return self.max_calls - self.calls - pending

    def observe(self, parent, page):
        if self.container != parent or not page["has_more"]:
            self.recent.clear()
            self.container = parent
        if not page["has_more"]:
            return
        # List indices are host-generated, so fresh paths alone prove nothing.
        # Compare only open pages within one container. Equal values in closed
        # siblings, or a finite list ending in a repeated page, remain legal.
        if self.recent and self.recent[-1] != page["nodes"]:
            self.recent.clear()
        self.recent.append(page["nodes"])
        if len(self.recent) >= self.max_identical_open_pages:
            self._stop("repeated_open_page")
