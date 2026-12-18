"""Platform clock owners and exact member resolution shared by lifecycle and callback generation."""
from __future__ import annotations

from collections.abc import Mapping

SERVER = "net.minecraft.server.MinecraftServer"
LEVEL = "net.minecraft.server.level.ServerLevel"
CONSTANTS = "net.minecraft.SharedConstants"


def _read_member(symbols, owner, name, returns, *, static=False, field=False):
    """Require a uniquely inspected, public zero-argument member."""
    if symbols.get(owner, {}).get("kind") not in {"CLASS", "INTERFACE"}:
        return None
    pending, seen = [owner], set()
    while pending:
        next_owners = []
        matches = []
        for kind in pending:
            if kind in seen:
                continue
            seen.add(kind)
            for ref, row in symbols.items():
                if _matches(row, kind, name, returns, static, field):
                    matches.append(str(ref))
            cls = symbols.get(kind, {})
            if not field:
                next_owners.extend(x for x in (cls.get("superclass"), *(cls.get("interfaces") or ()))
                                   if isinstance(x, str) and x not in seen)
        if matches:
            # Equivalent declarations inherited from several interfaces have
            # the same callable ABI; ambiguous duplicate entries do not.
            return matches[0] if len(matches) == 1 else None
        pending = list(dict.fromkeys(next_owners))
    return None


def _matches(row, kind, name, returns, static, field):
    if not isinstance(row, Mapping) or row.get("owner") != kind or row.get("name") != name:
        return False
    access = int(row.get("access", 0))
    return (row.get("return_type") == returns
            and row.get("kind") == ("FIELD" if field else "METHOD")
            and access & 1
            and bool(access & 8 or row.get("static")) == static
            and not row.get("parameters") and not row.get("throws")
            and (not field or access & 16)
            and row.get("provenance") != "construction_plan")
