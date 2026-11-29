"""Real gameplay observation failure, not an infrastructure or compile failure."""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any
from pathlib import Path
from uuid import uuid4
import hashlib
import json

from .complete_orchestrator_support import CompleteProductionError


class RuntimeGameplayFailure(CompleteProductionError):
    """A gameplay assertion was false both before and after an actual interaction.

    Only the verified, negative Mineflayer wait_for observation is a candidate
    for source repair. This exception never grants a PASS or release receipt.
    """

    def __init__(
        self, *, acceptance_test: str | None, module_id: str | None,
        condition: Any, precondition: Any, observation: Any,
        interaction_results: Sequence[Mapping[str, Any]],
        phase_id: int | None = None, action_index: int | None = None,
        passed_assertions: Sequence[Mapping[str, Any]] = (),
    ) -> None:
        self.acceptance_test = acceptance_test if isinstance(acceptance_test, str) else ""
        self.module_id = module_id if isinstance(module_id, str) else ""
        self.observation = {
            "schema_version": "mmm/runtime-gameplay-mismatch-v1",
            "acceptance_test": self.acceptance_test,
            "module_id": self.module_id,
            "condition": condition,
            "precondition": dict(precondition) if isinstance(precondition, Mapping) else None,
            "result": dict(observation) if isinstance(observation, Mapping) else None,
            "prior_interactions": [
                dict(row) for row in interaction_results
                if isinstance(row, Mapping)
            ],
            **({"phase_id": phase_id, "action_index": action_index,
                "passed_assertions": [dict(row) for row in passed_assertions
                                      if isinstance(row, Mapping)]}
               if phase_id is not None else {}),
        }
        super().__init__(
            "PLAYTEST_GAMEPLAY_OUTCOME_NOT_OBSERVED: "
            + (self.acceptance_test or "(unbound acceptance test)")
        )


def persist_runtime_gameplay_observation(ledger: Any, evidence: Mapping[str, Any]) -> None:
    """Keep the actual observed failure with this run's receipts."""
    target = Path(ledger.path).resolve().parent / "runtime-gameplay-observations.jsonl"
    target.parent.mkdir(parents=True, exist_ok=True)
    record = {"observation": dict(evidence), "observation_sha256": _digest(evidence)}
    with target.open("a", encoding="utf-8", newline="\n") as stream:
        stream.write(json.dumps(record, ensure_ascii=False, sort_keys=True,
                                separators=(",", ":"), default=str) + "\n")


_RUNTIME_REPAIR_SCHEMA = "mmm/runtime-repair-intents-v1"


def _repair_path(ledger: Any) -> Path:
    return Path(ledger.path).resolve().parent / "runtime-repair-intents.json"


def _digest(data: Any) -> str:
    return "sha256:" + hashlib.sha256(json.dumps(
        data, ensure_ascii=False, sort_keys=True,
        separators=(",", ":"), allow_nan=False,
    ).encode("utf-8")).hexdigest()


def load_runtime_repair_intents(ledger: Any) -> dict[str, dict[str, Any]]:
    """Read project-bound owner corrections; reject modified or aliased evidence."""
    path = _repair_path(ledger)
    if not path.exists():
        return {}
    if path.is_symlink() or not path.is_file() or path.stat().st_size > 512 * 1024:
        raise ValueError("RUNTIME_REPAIR_INTENT_FILE_INVALID")
    try:
        envelope = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, ValueError) as exc:
        raise ValueError("RUNTIME_REPAIR_INTENT_CORRUPT") from exc
    if not isinstance(envelope, dict) or envelope.get("schema_version") != _RUNTIME_REPAIR_SCHEMA:
        raise ValueError("RUNTIME_REPAIR_INTENT_SCHEMA_INVALID")
    owners = envelope.get("owners")
    if (not isinstance(owners, dict)
            or any(not isinstance(k, str) or not k
                   or not isinstance(v, dict) for k, v in owners.items())
            or envelope.get("digest") != _digest(owners)):
        raise ValueError("RUNTIME_REPAIR_INTENT_HASH_INVALID")
    return owners


def save_runtime_repair_intent(ledger: Any, feedback: Mapping[str, Any]) -> None:
    """Durably bind the next source candidate to exactly the failed owner."""
    owner_ids = feedback.get("module_ids")
    evidence = feedback.get("runtime_observation")
    if (not isinstance(owner_ids, list) or len(owner_ids) != 1
            or not isinstance(owner_ids[0], str) or not owner_ids[0]
            or not isinstance(evidence, Mapping)
            or feedback.get("failure_scope") != "runtime_gameplay_observation"):
        raise ValueError("RUNTIME_REPAIR_INTENT_UNOWNED")
    owner = owner_ids[0]
    owners = load_runtime_repair_intents(ledger)
    previous = owners.get(owner, {})
    history = list(previous.get("previous_failures", ()))
    if previous:
        prior = {key: previous[key] for key in ("acceptance_test", "runtime_observation")}
        if prior["runtime_observation"] != evidence:
            history.append(prior)
    owners[owner] = {
        "acceptance_test": feedback.get("acceptance_test"),
        "runtime_observation": dict(evidence),
        **({"previous_failures": history[-12:]} if history else {}),
    }
    envelope = {
        "schema_version": _RUNTIME_REPAIR_SCHEMA,
        "owners": owners,
        "digest": _digest(owners),
    }
    path = _repair_path(ledger)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name("." + path.name + "." + uuid4().hex + ".tmp")
    try:
        temporary.write_text(json.dumps(envelope, ensure_ascii=False,
            sort_keys=True, separators=(",", ":"), allow_nan=False) + "\n",
            encoding="utf-8")
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)
