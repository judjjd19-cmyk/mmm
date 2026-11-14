from __future__ import annotations

import pytest

from minecraft_mod_ai import complete_orchestrator_services as services
from minecraft_mod_ai.complete_orchestrator_support import CompleteProductionError


class _Bridge:
    WAIT_FOR_CONDITIONS = frozenset({
        "inventory_contains", "held_item", "health", "food",
        "position_near", "block_at", "entity_present",
        "window_open", "window_closed", "spawned", "healthy",
    })
    ACTIONS = frozenset(
        {
            "connect",
            "disconnect",
            "walk_to",
            "wait_for",
            "inventory",
            "status",
        }
    )

    def call(self, action, **params):
        if action == "wait_for":
            return {"matched": params.get("timeout_ms") != 1,
                    "type": params["condition"]["type"], "observed": params}
        if action == "connect":
            return {"connected": True, "version": "26.2"}
        if action == "walk_to":
            return {"connected": True, "position": {
                "x": params["x"], "y": params["y"], "z": params["z"]}}
        if action == "inventory":
            return {"items": []}
        return {"ok": True, "action": action, "params": params}

    def close(self):
        return None


def test_playtest_wait_for_must_cover_every_approved_acceptance_test(monkeypatch) -> None:
    monkeypatch.setattr(services, "MineflayerBridge", _Bridge)
    tests = (
        "Player receives the debug token",
        "Token remains usable after interaction",
    )
    actions = (
        {"action": "walk_to", "params": {"x": 1, "y": 64, "z": 1}},
        {
            "action": "wait_for",
            "acceptance_test": tests[0],
            "params": {"condition": {"type": "inventory_contains", "item": "minecraft:stone"}},
        },
        {
            "action": "wait_for",
            "acceptance_test": tests[1],
            "params": {"condition": {"type": "held_item", "item": "minecraft:stone"}},
        },
    )

    receipt = services.run_playtest(actions, tests)

    assert receipt["status"] == "PASS"
    assert receipt["acceptance_tests"] == list(tests)
    assert receipt["covered_acceptance_tests"] == list(tests)
    assert {item["test"] for item in receipt["acceptance_test_results"]} == set(tests)


def test_playtest_rejects_missing_acceptance_test_coverage(monkeypatch) -> None:
    monkeypatch.setattr(services, "MineflayerBridge", _Bridge)
    tests = ("first", "second")
    actions = (
        {"action": "walk_to", "params": {"x": 1, "y": 64, "z": 1}},
        {
            "action": "wait_for",
            "acceptance_test": "first",
            "params": {"condition": {"type": "inventory_contains", "item": "minecraft:stone"}},
        },
    )

    with pytest.raises(CompleteProductionError, match="does not cover every approved"):
        services.run_playtest(actions, tests)


def test_playtest_rejects_unapproved_acceptance_test_reference(monkeypatch) -> None:
    monkeypatch.setattr(services, "MineflayerBridge", _Bridge)
    actions = (
        {"action": "walk_to", "params": {"x": 1, "y": 64, "z": 1}},
        {
            "action": "wait_for",
            "acceptance_test": "not-approved",
            "params": {"condition": {"type": "inventory_contains", "item": "minecraft:stone"}},
        },
    )

    with pytest.raises(CompleteProductionError, match="bind to one approved"):
        services.run_playtest(actions, ("approved",))



def test_wait_for_before_any_interaction_cannot_certify_existing_world_state(
    monkeypatch,
) -> None:
    monkeypatch.setattr(services, "MineflayerBridge", _Bridge)
    with pytest.raises(CompleteProductionError, match="assertion must follow"):
        services.run_playtest((
            {"action": "wait_for", "params": {"condition": {"type": "inventory_contains", "item": "minecraft:stone"}}},
            {"action": "walk_to", "params": {"x": 1, "y": 64, "z": 1}},
        ))



def test_real_playtest_receipt_is_consumable_by_release_runtime_verifier(monkeypatch):
    """Exercise producer and consumer together: connect is an action-shaped row."""
    from minecraft_mod_ai.complete_runtime_evidence import playtest_evidence_passed

    monkeypatch.setattr(services, "MineflayerBridge", _Bridge)
    approved = ("player receives item",)
    receipt = services.run_playtest((
        {"action": "walk_to", "params": {"x": 1, "y": 64, "z": 1}},
        {"action": "wait_for", "acceptance_test": approved[0],
         "params": {"condition": {"type": "inventory_contains", "item": "minecraft:stone"}}},
    ), approved)

    assert receipt["results"][0]["action"] == "connect"
    assert receipt["results"][0]["result"]["connected"] is True
    assert playtest_evidence_passed(receipt, approved)
    assert receipt["interaction_count"] == 1
    assert receipt["assertion_count"] == 1

    malformed = dict(receipt)
    malformed["results"] = [dict(receipt["results"][0]["result"]), *receipt["results"][1:]]
    assert not playtest_evidence_passed(malformed, approved)

    fraudulent = dict(receipt)
    fraudulent["results"] = [
        *receipt["results"][:2],
        {**receipt["results"][2], "result": {"matched": False}},
        *receipt["results"][3:],
    ]
    assert not playtest_evidence_passed(fraudulent, approved)



def test_preexisting_assertion_is_not_evidence_of_new_game_effect(monkeypatch):
    class AlwaysAlreadyMatched(_Bridge):
        def call(self, action, **params):
            if action == "wait_for":
                return {"matched": True, "type": "inventory_contains"}
            return super().call(action, **params)

    monkeypatch.setattr(services, "MineflayerBridge", AlwaysAlreadyMatched)
    with pytest.raises(CompleteProductionError, match="PLAYTEST_PREEXISTING_OUTCOME"):
        services.run_playtest((
            {"action": "walk_to", "params": {"x": 1, "y": 64, "z": 1}},
            {"action": "wait_for", "params": {"condition": {
                "type": "inventory_contains", "item": "minecraft:stone",
            }}},
        ))



@pytest.mark.parametrize("invalid_params,expected", [
    ({"condition": "inventory_has_token"}, "PLAYTEST_CONDITION_UNSUPPORTED"),
    ({"condition": {"type": []}}, "PLAYTEST_CONDITION_UNSUPPORTED"),
    ({"condition": {"type": {"forged": "inventory_contains"}}},
     "PLAYTEST_CONDITION_UNSUPPORTED"),
    ({"condition": {"type": "inventory_contains"}}, "PLAYTEST_CONDITION_INCOMPLETE"),
    ({"condition": {"type": "block_at", "x": 1, "y": 64, "z": 1}},
     "PLAYTEST_CONDITION_INCOMPLETE"),
    ({"condition": {"type": "position_near", "x": 1, "z": 1}},
     "PLAYTEST_CONDITION_INCOMPLETE"),
])
def test_invalid_wait_for_contract_fails_before_bot_connect(
    monkeypatch, invalid_params, expected,
):
    class MustNotConnect(_Bridge):
        def __init__(self):
            raise AssertionError("validation must precede bot connection")

    monkeypatch.setattr(services, "MineflayerBridge", MustNotConnect)
    # The host verifier's condition catalog is immutable, even when its
    # client is substituted for an isolated test.
    MustNotConnect.WAIT_FOR_CONDITIONS = frozenset({
        "inventory_contains", "held_item", "health", "food",
        "position_near", "block_at", "entity_present",
        "window_open", "window_closed", "spawned", "healthy",
    })
    with pytest.raises(CompleteProductionError, match=expected):
        services.run_playtest((
            {"action": "walk_to", "params": {"x": 1, "y": 64, "z": 1}},
            {"action": "wait_for", "params": invalid_params},
        ))



def test_each_gameplay_phase_uses_its_own_preaction_baseline(monkeypatch):
    """Window closed initially, then opened, then closed: both checks are valid."""
    from minecraft_mod_ai.complete_runtime_evidence import playtest_evidence_passed

    class StatefulWindowBridge(_Bridge):
        ACTIONS = _Bridge.ACTIONS | frozenset({"open_container", "use_item"})

        def __init__(self):
            self.opened = False

        def call(self, action, **params):
            if action == "wait_for":
                name = params["condition"]["type"]
                actual = self.opened if name == "window_open" else not self.opened
                return {"matched": actual, "type": name}
            if action == "open_container":
                self.opened = True
                return {"opened": "chest", "window": {"slots": 27}}
            if action == "use_item":
                self.opened = False
                return {"used": None}
            return super().call(action, **params)

    monkeypatch.setattr(services, "MineflayerBridge", StatefulWindowBridge)
    approved = ("window opens", "window closes")
    receipt = services.run_playtest((
        {"action": "open_container", "params": {"x": 1, "y": 64, "z": 1}},
        {"action": "wait_for", "acceptance_test": approved[0],
         "params": {"condition": {"type": "window_open"}}},
        {"action": "use_item", "params": {}},
        {"action": "wait_for", "acceptance_test": approved[1],
         "params": {"condition": {"type": "window_closed"}}},
    ), approved)
    assert [row["result"]["matched"] for row in receipt["results"]
            if row["action"] == "wait_for"] == [True, True]
    assert all(
        row["precondition"]["matched"] is False for row in receipt["results"]
        if row["action"] == "wait_for"
    )
    assert playtest_evidence_passed(receipt, approved)


def test_replay_receipt_rejects_success_flags_without_native_action_observations():
    from minecraft_mod_ai.complete_runtime_evidence import playtest_evidence_passed

    receipt = {
        "schema_version": "mmm/playtest-result-v3", "status": "PASS",
        "interaction_count": 1, "assertion_count": 1,
        "results": [
            {"action": "connect", "result": {"connected": True}},
            {"action": "craft", "result": {"ok": True}},
            {"action": "wait_for",
             "params": {"condition": {"type": "inventory_contains",
                                      "item": "minecraft:stone"}},
             "precondition": {"matched": False, "type": "inventory_contains"},
             "result": {"matched": True, "type": "inventory_contains"}},
        ],
    }
    assert not playtest_evidence_passed(receipt)


def test_replay_receipt_rejects_changed_assertion_predicate_type():
    from minecraft_mod_ai.complete_runtime_evidence import playtest_evidence_passed

    receipt = {
        "schema_version": "mmm/playtest-result-v3", "status": "PASS",
        "interaction_count": 1, "assertion_count": 1,
        "results": [
            {"action": "connect", "result": {"connected": True}},
            {"action": "walk_to", "result": {
                "connected": True, "position": {"x": 1, "y": 64, "z": 1}}},
            {"action": "wait_for",
             "params": {"condition": {"type": "held_item", "item": "stone"}},
             "precondition": {"matched": False, "type": "held_item"},
             "result": {"matched": True, "type": "inventory_contains"}},
        ],
    }
    assert not playtest_evidence_passed(receipt)
