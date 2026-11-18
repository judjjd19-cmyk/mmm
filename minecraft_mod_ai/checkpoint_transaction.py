"""Cross-process optimistic transactions for expensive planner checkpoints.

Every writer merges its *own* changes against the last observed disk snapshot
while holding an OS file lock. Distinct feature/page keys may advance in parallel;
conflicting modifications or invalidation of concurrent work fail closed rather
than silently discarding hours of accepted model inference.
"""
from __future__ import annotations

from collections.abc import Mapping
from contextlib import contextmanager
from copy import deepcopy
import os
from pathlib import Path

if os.name == "nt":
    import msvcrt
else:
    import fcntl


class CheckpointConcurrentConflict(RuntimeError):
    pass


@contextmanager
def checkpoint_file_lock(path: Path):
    """Serialize disk read, three-way merge and atomic publication."""
    path.parent.mkdir(parents=True, exist_ok=True)
    lock_path = path.with_name(path.name + ".lock")
    if path.is_symlink() or lock_path.is_symlink():
        raise CheckpointConcurrentConflict("PLANNER_CHECKPOINT_SYMLINK_FORBIDDEN")
    with lock_path.open("a+b") as guard:
        if os.name == "nt":
            guard.seek(0, os.SEEK_END)
            if guard.tell() == 0:
                guard.write(b"\0")
                guard.flush()
            guard.seek(0)
            msvcrt.locking(guard.fileno(), msvcrt.LK_LOCK, 1)
        else:
            fcntl.flock(guard.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            if os.name == "nt":
                guard.seek(0)
                msvcrt.locking(guard.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(guard.fileno(), fcntl.LOCK_UN)


_MISSING = object()
_CHILD_MAPS = frozenset({
    "request_designs",
    "request_design_sections",
    "request_design_stages",
    "content_progress",
})
_DESIGN_INVALIDATED = frozenset({
    "request_designs",
    "request_design_sections",
    "request_design_stages",
    "content_progress",
    "content_design",
})
_CONTENT_INVALIDATED = frozenset({"content_progress", "content_design"})


def _equal(first, second) -> bool:
    if first is _MISSING or second is _MISSING:
        return first is second
    return first == second


def merge_checkpoint(
    baseline: Mapping,
    modified: Mapping,
    on_disk: Mapping,
) -> dict:
    """Three-way merge all durable fields and their independent leaf records.

    Global design/catalog invalidation cannot coexist with a concurrent
    downstream feature write. Exact same-key conflicts also fail closed;
    no last-writer-wins semantics are allowed for approved source facts.
    """
    if (not all(isinstance(obj, Mapping) for obj in
                (baseline, modified, on_disk))
            or any(obj.get("schema") != baseline.get("schema")
                   or obj.get("identity_sha256") != baseline.get("identity_sha256")
                   for obj in (modified, on_disk))):
        raise CheckpointConcurrentConflict("PLANNER_CHECKPOINT_IDENTITY_CONFLICT")

    if not _equal(
        baseline.get("structured_sections"), modified.get("structured_sections")
    ):
        changed = [name for name in _DESIGN_INVALIDATED
                   if not _equal(baseline.get(name), on_disk.get(name))]
        if changed:
            raise CheckpointConcurrentConflict(
                "PLANNER_CHECKPOINT_DESIGN_INVALIDATION_CONFLICT: "
                + ", ".join(sorted(changed)))
    if not _equal(
        baseline.get("catalog_sha256"), modified.get("catalog_sha256")
    ):
        changed = [name for name in _CONTENT_INVALIDATED
                   if not _equal(baseline.get(name), on_disk.get(name))]
        if changed:
            raise CheckpointConcurrentConflict(
                "PLANNER_CHECKPOINT_CONTENT_INVALIDATION_CONFLICT: "
                + ", ".join(sorted(changed)))

    # Invalidation works in BOTH directions. If another kernel already
    # accepted a complete authored design, an older kernel cannot append new
    # partial pages into that now-finalized plan. Likewise a new content
    # catalog invalidates every producer bound to the previous catalog.
    if not _equal(
        baseline.get("structured_sections"), on_disk.get("structured_sections")
    ):
        stale_changes = [name for name in _DESIGN_INVALIDATED
                         if not _equal(baseline.get(name), modified.get(name))]
        if stale_changes:
            raise CheckpointConcurrentConflict(
                "PLANNER_CHECKPOINT_STALE_DESIGN_PRODUCER: "
                + ", ".join(sorted(stale_changes)))
    if not _equal(
        baseline.get("catalog_sha256"), on_disk.get("catalog_sha256")
    ):
        stale_changes = [name for name in _CONTENT_INVALIDATED
                         if not _equal(baseline.get(name), modified.get(name))]
        if stale_changes:
            raise CheckpointConcurrentConflict(
                "PLANNER_CHECKPOINT_STALE_CONTENT_PRODUCER: "
                + ", ".join(sorted(stale_changes)))

    # A completed feature/section explicitly replaces all of its transient
    # batch pages. Do not preserve concurrently published NEW pages in that
    # retired namespace simply because the old writer never saw their keys.
    for owner_map, retired_maps in (
        ("request_designs",
         ("request_design_sections", "request_design_stages")),
        ("request_design_sections", ("request_design_stages",)),
    ):
        old_owners = baseline.get(owner_map, {})
        new_owners = modified.get(owner_map, {})
        if not (isinstance(old_owners, Mapping)
                and isinstance(new_owners, Mapping)):
            continue
        for owner_key, value in new_owners.items():
            if _equal(old_owners.get(owner_key, _MISSING), value):
                continue
            prefix = (str(owner_key) + "::") if owner_map == "request_designs" else str(owner_key) + "::"
            for retired in retired_maps:
                before = baseline.get(retired, {})
                current = on_disk.get(retired, {})
                candidate = modified.get(retired, {})
                if not all(isinstance(x, Mapping) for x in
                           (before, current, candidate)):
                    continue
                new_foreign = [
                    key for key in current
                    if key.startswith(prefix)
                    and not _equal(current.get(key, _MISSING),
                                   before.get(key, _MISSING))
                    and key not in candidate
                ]
                if new_foreign:
                    raise CheckpointConcurrentConflict(
                        "PLANNER_CHECKPOINT_RETIRED_PARTIAL_CONFLICT: "
                        + retired + "/" + ", ".join(sorted(new_foreign)[:5]))

    result = deepcopy(dict(on_disk))
    for name in sorted(set(baseline) | set(modified)):
        old = baseline.get(name, _MISSING)
        desired = modified.get(name, _MISSING)
        observed = on_disk.get(name, _MISSING)
        if _equal(old, desired):
            continue
        if name in {"schema", "identity_sha256"}:
            raise CheckpointConcurrentConflict(
                "PLANNER_CHECKPOINT_IMMUTABLE_IDENTITY_CHANGED")
        if (name in _CHILD_MAPS
                and all(isinstance(x, Mapping)
                        for x in (old, desired, observed))):
            # A whole-map reset is an invalidation, not a partial merge:
            # preserving another process's newly published page here would
            # resurrect rejected work.
            if not desired and old and not _equal(observed, old):
                raise CheckpointConcurrentConflict(
                    "PLANNER_CHECKPOINT_RESET_CONFLICT: " + name)
            merged = deepcopy(dict(observed))
            for entry in set(old) | set(desired):
                earlier = old.get(entry, _MISSING)
                next_value = desired.get(entry, _MISSING)
                if _equal(earlier, next_value):
                    continue
                active = observed.get(entry, _MISSING)
                if not _equal(active, earlier) and not _equal(active, next_value):
                    raise CheckpointConcurrentConflict(
                        "PLANNER_CHECKPOINT_CONCURRENT_RECORD_CONFLICT: "
                        + name + "/" + str(entry))
                if next_value is _MISSING:
                    merged.pop(entry, None)
                else:
                    merged[entry] = deepcopy(next_value)
            result[name] = merged
        else:
            if not _equal(observed, old) and not _equal(observed, desired):
                raise CheckpointConcurrentConflict(
                    "PLANNER_CHECKPOINT_CONCURRENT_FIELD_CONFLICT: " + name)
            if desired is _MISSING:
                result.pop(name, None)
            else:
                result[name] = deepcopy(desired)
    return result
