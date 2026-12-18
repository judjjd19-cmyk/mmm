"""Project a read-only world season tag from a declared cycle and a checked clock."""
from __future__ import annotations

from collections.abc import Mapping
import re

_CYCLE = re.compile(
    r"\bseasons?(?:\s+enum)?\s*\(\s*(spring)\s*,\s*(summer)\s*,\s*"
    r"(fall|autumn)\s*,\s*(winter)\s*\)", re.I)
_DURATION = re.compile(r"\b(\d+)\s+(?:in[- ]game\s+)?days?\s+per\s+season\b", re.I)
_DEFAULT_DAYS = 7


def _descriptions(records, owner):
    return [str(x["record"].get("purpose") or "") for x in records
                    if isinstance(x, Mapping) and isinstance(x.get("record"), Mapping)
                    and x["record"].get("source_requirement_id") == owner
                    and re.fullmatch(r"resources_and_ui\.data_resources\[\d+\]",
                                     str(x.get("record_ref") or ""))]


def _calendar_policy(behavior, records):
    owner = behavior.get("requirement_id")
    if not owner or not behavior.get("source_quote"):
        return None
    descriptions = _descriptions(records, owner)
    cycles = {tuple(s.upper() for s in m.groups())
              for text in descriptions for m in _CYCLE.finditer(text)}
    corpus = "\n".join([str(behavior["source_quote"]), *descriptions])
    lengths = {int(m[1]) for m in _DURATION.finditer(corpus)}
    if len(cycles) != 1 or len(lengths) > 1:
        return None
    days = next(iter(lengths), _DEFAULT_DAYS)
    if 0 < days <= 2147483647:
        return cycles.pop(), days
    return None


def _reads_tag(behavior, name, binding):
    return (name in {"season_calendar", "current_season", "current_world_season"}
            and binding.get("binding") == "world_state"
            and binding.get("semantic_status") == "host_classified_unbound_read"
            and binding.get("original_name") == name and not binding.get("verified_symbol_ref")
            and name in (behavior.get("runtime_state_reads") or ())
            and name not in (behavior.get("runtime_state_writes") or ())
            and re.search(r"\bcurrent (?:world |in-game )?season(?: tag)?\b",
                          str(behavior.get("effects") or ""), re.I))


def _shared_policy(rows, name, records, binding):
    if any(name in (row.get("runtime_state_writes") or ()) for row in rows):
        return None
    policies = {_calendar_policy(row, records) for row in rows if _reads_tag(row, name, binding)}
    return policies.pop() if len(policies) == 1 else None


def _needs_calendar(row, records, binding, policy):
    reads = row.get("runtime_state_reads") or []
    if (not reads or "season_calendar" in reads or row.get("source_status") != "grounded"
            or "season_calendar" in (row.get("state_reads") or ())):
        return False
    trial = {**row, "runtime_state_reads": [*reads, "season_calendar"]}
    owned = [r for r in records if r["record_ref"] in reads]
    return (_reads_tag(trial, "season_calendar", binding)
            and _calendar_policy(row, owned) == policy)


def attach_calendar_reads(plan):
    """Reuse an existing world tag for other declared consumers of the same cycle."""
    from dataclasses import replace

    scope = plan.request_scope
    binding = scope.get("behavior_state_bindings", {}).get("season_calendar")
    if not binding:
        return plan
    resources = plan.structured_sections.get("resources_and_ui", {}).get("specification", {})
    records = [{"record_ref": f"resources_and_ui.data_resources[{i}]", "record": record}
               for i, record in enumerate(resources.get("data_resources", ()))]
    rows = scope.get("behavior_requirements", ())
    policy = _shared_policy(rows, "season_calendar", records, binding)
    if policy is None:
        return plan
    updated = [{**row, "runtime_state_reads": [*row["runtime_state_reads"], "season_calendar"]}
               if _needs_calendar(row, records, binding, policy) else row for row in rows]
    if updated == rows:
        return plan
    return replace(plan, request_scope={**scope, "behavior_requirements": updated})
