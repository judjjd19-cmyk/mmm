"""Identity-based ownership for native host registry renderers."""
from __future__ import annotations


HOST_STRUCTURAL_REGISTRY_LEAVES = frozenset({
    "minecraft/particle/registry",
    "minecraft/effect/registry",
    "minecraft/network_payload/registration",
})


def host_registry_source_owned(leaf, spec):
    return (leaf in HOST_STRUCTURAL_REGISTRY_LEAVES
            and str((spec.get("bindings") or {}).get("minecraft_version") or "").startswith("26."))
