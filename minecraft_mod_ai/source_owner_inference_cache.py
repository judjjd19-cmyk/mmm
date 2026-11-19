"""Per-construction source-owner inference reuse.

Several event behaviors may consume the same original read-only design datum.
Their Java producers/receipts remain independent, but re-inference must not
invent a different schedule or registry for each consumer. Cache only
*completely validated* model work keyed by original source identity and source
evidence, never by the consumer behavior or its Java method name.

This is intentionally scoped to one construction router. Different source
jobs and target builds are never silently equated, and checkpoint replays
recover exactly the same first publication before reusing it.
"""
from __future__ import annotations

from copy import deepcopy
from threading import RLock

_LOCK = RLock()
_MISSING = object()


def infer_shared_source_owner(router, namespace: str, identity: str, author):
    if not namespace or not identity:
        raise ValueError("SOURCE_OWNER_CACHE_IDENTITY_REQUIRED")
    # Read the instance dictionary directly: JournaledConstructionRouter has
    # __getattr__ delegation. Looking up these private caches via getattr
    # could accidentally share data between unrelated wrapped jobs.
    properties = getattr(router, "__dict__", None)
    if not isinstance(properties, dict):
        return author()
    key = (namespace, identity)
    with _LOCK:
        cache = properties.setdefault("_mmm_source_owner_accepted", {})
        locks = properties.setdefault("_mmm_source_owner_locks", {})
        lock = locks.setdefault(key, RLock())
    with lock:
        accepted = cache.get(key, _MISSING)
        if accepted is not _MISSING:
            return deepcopy(accepted)
        # No rejected page/partial source may be reused. The author must
        # return only after validating the entire typed tree/clock policy.
        result = author()
        cache[key] = deepcopy(result)
        return deepcopy(result)
