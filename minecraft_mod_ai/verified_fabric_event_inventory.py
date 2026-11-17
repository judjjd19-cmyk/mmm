"""Reconcile the Fabric event ABI against the *compiled project classpath*.

A projected symbol index is not evidence that an event is absent.  A missing
listener can otherwise send source authoring into an unrelated Mixin search.
Only bytecode from the already-resolved Gradle classpath may augment the
index; model output and version-name catalogues are never event authorities.
"""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path

_FABRIC_PREFIX = "net.fabricmc.fabric.api."


def _fabric_archives(classpath):
    paths = []
    for raw in classpath:
        path = Path(raw).resolve()
        # Both the Fabric API aggregate and its constituent modules ship as
        # Gradle jars. Do not index other libraries or guessed download paths.
        if path.is_file() and path.suffix.lower() == ".jar" and (
            path.name.startswith("fabric-") or path.name.startswith("fabric_api")
        ):
            stat = path.stat()
            paths.append((str(path), stat.st_size, stat.st_mtime_ns))
    return tuple(sorted(set(paths)))


@lru_cache(maxsize=4)
def _inspected_fabric_symbols(archives, java_version, namespace):
    from .construction_context import build_target_symbols

    return build_target_symbols(
        [path for path, _size, _mtime in archives],
        java_version=java_version, namespace=namespace, classpath_sides={},
    )


def reconcile_fabric_event_symbols(symbols, classpath, *, java_version, namespace):
    """Return a nonmutating, classfile-grounded union of Fabric API symbols.

    The normal compiler index remains authoritative. When a *real* Gradle
    archive supplies a missing Fabric event, restore its exact class/field/SAM
    records. Conflicting bytecode identities are an error, not an excuse to
    prefer a newer or similarly named API. Every public caller continues to
    use its selected source-side and semantic checks.
    """
    archives = _fabric_archives(classpath)
    if not archives:
        return dict(symbols)
    inspected = _inspected_fabric_symbols(archives, int(java_version), str(namespace))
    result = dict(symbols)
    added = 0
    for key, row in inspected.items():
        if not isinstance(row, dict):
            continue
        owner = str(row.get("owner") or "")
        if not owner.startswith(_FABRIC_PREFIX):
            continue
        previous = result.get(key)
        if previous is None:
            result[key] = row.copy()
            added += 1
            continue
        # A secondary inventory cannot rewrite source files, project APIs or
        # trusted declarations already present under the same symbol identity.
        old_hash = previous.get("source_hash")
        new_hash = row.get("source_hash")
        if old_hash and new_hash and old_hash != new_hash:
            raise ValueError("FABRIC_EVENT_CLASSPATH_SYMBOL_CONFLICT: " + key)
        if (previous.get("owner"), previous.get("kind")) != (
            row.get("owner"), row.get("kind")
        ):
            raise ValueError("FABRIC_EVENT_SYMBOL_IDENTITY_CONFLICT: " + key)
    # build_target_symbols already inspected every recovered classfile and
    # its direct SAM. Do not rerun a global annotator on shared symbol values:
    # that would mutate the caller's original index during reconciliation.
    return result


__all__ = ["reconcile_fabric_event_symbols"]