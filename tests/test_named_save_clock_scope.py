"""Named save-wide scope is distinct from player-scoped storage."""
from minecraft_mod_ai.clock_owned_state import _evidence, _finite_values

def test_named_scalar_in_mixed_persistence_record():
    variable = {"name":"active_phase", "owner":"player", "type":"string",
                "default":"Alpha", "domain":"Alpha, Beta, Gamma", "unit":"phase"}
    stored = {"state":"device_records, active_phase", "scope":
        "Per-save-file, per-world. active_phase is a single world-level value. "
        "No cross-dimensional or cross-player scoping applies.", "source_requirement_id":"r"}
    load = {"action":"When missing, active_phase is derived from the world clock at load time.",
            "source_requirement_id":"r"}
    occurrence = {"trigger":"phase transition fires automatically.",
                  "server_action":"On phase transition: update the devices.",
                  "source_requirement_id":"r"}
    # A generic calendar boundary, not a feature-specific name.
    occurrence["trigger"] = "month transition fires automatically."
    sections = {"persistence":{"specification":{"stored_state":[stored],"load_behavior":[load]}},
                "resources_and_ui":{"specification":{"interactions":[occurrence]}}}
    assert _finite_values(variable) == ("Alpha","Beta","Gamma")
    assert _evidence(sections, variable)["clock_occurrences"] == [occurrence]
    stored["scope"] = "Per-player device state"
    assert _evidence(sections, variable) is None
