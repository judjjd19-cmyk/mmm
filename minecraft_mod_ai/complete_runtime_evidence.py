from __future__ import annotations

"""Runtime evidence collection and release-gate predicates."""

import re
import shutil
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from .complete_orchestrator_support import CompleteProductionError, file_sha256
from .runtime_manager import MinecraftRuntimeManager
from .mineflayer_bridge import MineflayerBridge


def runtime_visual_download_artifacts(
    visual_receipt: dict[str, Any] | None,
) -> dict[str, dict[str, Any]]:
    if not isinstance(visual_receipt, dict):
        return {}
    screenshots = visual_receipt.get("runtime_screenshots")
    if not isinstance(screenshots, list):
        return {}
    result: dict[str, dict[str, Any]] = {}
    for index, item in enumerate(screenshots, start=1):
        if not isinstance(item, dict):
            continue
        raw = item.get("evidence_path")
        digest = item.get("sha256")
        if not isinstance(raw, str) or not isinstance(digest, str):
            continue
        path = Path(raw).expanduser().resolve()
        suffix = path.suffix.lower()
        result[f"runtime-screenshot-{index:03d}{suffix}"] = {
            "path": str(path),
            "sha256": digest,
        }
    return result


def collect_runtime_screenshot_receipts(
    runtime_manager: MinecraftRuntimeManager,
    explicit_paths: Iterable[str],
    *,
    evidence_root: Path | None = None,
) -> list[dict[str, Any]]:
    status = runtime_manager.status()
    instance_raw = status.get("instance_root")
    if (
        not isinstance(instance_raw, str)
        or status.get("server_running") is not True
        or status.get("client_running") is not True
    ):
        raise CompleteProductionError(
            "Runtime visual evidence requires a live server and client."
        )

    client_root = (Path(instance_raw).expanduser().resolve() / "client").resolve()
    explicit = tuple(str(value) for value in explicit_paths if str(value).strip())
    if explicit:
        candidates = []
        for raw in explicit:
            path = Path(raw).expanduser()
            if not path.is_absolute():
                path = Path(runtime_manager.workspace_root) / path
            candidates.append(path.absolute())
    else:
        screenshots_root = client_root / "screenshots"
        if screenshots_root.is_symlink():
            raise CompleteProductionError(
                "Runtime screenshot directory cannot be a symlink."
            )
        candidates = (
            [
                path
                for path in sorted(screenshots_root.rglob("*"))
                if path.is_file()
                and not path.is_symlink()
                and path.suffix.lower() in {".png", ".jpg", ".jpeg", ".webp"}
            ]
            if screenshots_root.is_dir()
            else []
        )
    if not candidates:
        raise CompleteProductionError(
            "No screenshots were produced by the current disposable runtime client."
        )

    receipts: list[dict[str, Any]] = []
    for path in candidates:
        try:
            path.relative_to(client_root)
        except ValueError as exc:
            raise CompleteProductionError(
                "Visual evidence must come from the current disposable client directory."
            ) from exc
        if path.is_symlink() or any(
                ancestor.is_symlink()
                for ancestor in path.parents
                if ancestor != client_root
                and ancestor.is_relative_to(client_root)):
            raise CompleteProductionError(
                "Visual evidence must not follow screenshot symlinks."
            )

        receipt = runtime_manager.register_screenshot(path)
        if (
            receipt.get("server_running") is not True
            or receipt.get("client_running") is not True
            or not isinstance(receipt.get("sha256"), str)
        ):
            raise CompleteProductionError(
                "Runtime screenshot receipt is not bound to a live client session."
            )

        expected_sha = str(receipt["sha256"])
        digest = expected_sha.removeprefix("sha256:")
        preserved_root = (
            evidence_root.expanduser().resolve()
            if evidence_root is not None
            else (
                Path(runtime_manager.workspace_root).expanduser().resolve()
                / "integration-evidence"
                / "runtime-screenshots"
            )
        )
        preserved_root.mkdir(parents=True, exist_ok=True)
        evidence_path = preserved_root / (digest + path.suffix.lower())

        if evidence_path.exists():
            if (
                evidence_path.is_symlink()
                or not evidence_path.is_file()
                or file_sha256(evidence_path) != expected_sha
            ):
                raise CompleteProductionError(
                    "Existing runtime screenshot evidence does not match its digest."
                )
        else:
            shutil.copy2(path, evidence_path)
            if file_sha256(evidence_path) != expected_sha:
                evidence_path.unlink(missing_ok=True)
                raise CompleteProductionError(
                    "Runtime screenshot changed while preserving visual evidence."
                )

        receipts.append(
            {
                **receipt,
                "runtime_source_path": str(path),
                "path": str(evidence_path),
                "evidence_path": str(evidence_path),
            }
        )
    return receipts


def visual_runtime_evidence_passed(
    visual_receipt: dict[str, Any] | None,
    runtime_receipt: dict[str, Any] | None,
) -> bool:
    if (
        not isinstance(visual_receipt, dict)
        or visual_receipt.get("status") != "PASS"
        or not isinstance(runtime_receipt, dict)
    ):
        return False
    artifact_sha = runtime_receipt.get("artifact_sha256")
    if (
        not isinstance(artifact_sha, str)
        or visual_receipt.get("artifact_sha256") != artifact_sha
    ):
        return False
    screenshots = visual_receipt.get("runtime_screenshots")
    return (
        isinstance(screenshots, list)
        and bool(screenshots)
        and all(
            isinstance(item, dict)
            and item.get("server_running") is True
            and item.get("client_running") is True
            and isinstance(item.get("sha256"), str)
            and bool(item.get("sha256"))
            and isinstance(item.get("evidence_path"), str)
            and Path(str(item["evidence_path"])).is_file()
            and not Path(str(item["evidence_path"])).is_symlink()
            and file_sha256(Path(str(item["evidence_path"]))) == item.get("sha256")
            for item in screenshots
        )
    )


def persisted_runtime_evidence(
    runtime_receipt: dict[str, Any] | None,
    *,
    required: bool,
    artifact_sha256: str,
) -> dict[str, Any]:
    if isinstance(runtime_receipt, dict):
        return dict(runtime_receipt)
    return {
        "schema_version": "mmm/final-runtime-receipt-v1",
        "status": "REQUIRED_NOT_RUN" if required else "NOT_REQUIRED",
        "artifact_sha256": artifact_sha256,
    }


def refresh_runtime_receipt_status(
    receipt: dict[str, Any],
    live_status: dict[str, Any],
    *,
    require_client: bool,
) -> dict[str, Any]:
    server = dict(receipt.get("server") or {})
    server["server_running"] = live_status.get("server_running") is True
    if "server_log_lines" in live_status:
        server["server_log_lines"] = live_status.get("server_log_lines")

    client_value = receipt.get("client")
    client = dict(client_value) if isinstance(client_value, dict) else None
    if client is not None:
        client["client_running"] = live_status.get("client_running") is True
        if "client_log_lines" in live_status:
            client["client_log_lines"] = live_status.get("client_log_lines")

    terminal_ok = server.get("server_running") is True and (
        not require_client
        or (client is not None and client.get("client_running") is True)
    )
    return {
        **receipt,
        # A later liveness probe cannot erase an earlier startup or artifact
        # binding failure; it can only invalidate a previously passing run.
        "status": "PASS" if terminal_ok and receipt.get("status") == "PASS" else "FAIL",
        "server": server,
        "client": client,
        "final_status": dict(live_status),
    }


def _valid_playtest_observation(
    action: str, params: dict[str, Any], result: Any,
) -> bool:
    """Check the native Mineflayer result ABI, not just a success-like flag.

    A model-written log entry with {ok:true} cannot prove walking, crafting,
    item use, or a matched predicate. Each bridge action has a distinct result
    shape defined in integrations/mineflayer/bridge.mjs.
    """
    if not isinstance(result, dict) or result.get("error"):
        return False
    if result.get("ok") is False or result.get("success") is False:
        return False
    if action in {"connect", "status", "walk_to"}:
        if result.get("connected") is not True:
            return False
        if action == "walk_to":
            position = result.get("position")
            return (isinstance(position, dict)
                    and all(type(position.get(axis)) in (int, float)
                            for axis in ("x", "y", "z")))
        return True
    if action == "disconnect":
        return result.get("disconnected") is True
    if action == "inventory":
        return isinstance(result.get("items"), list)
    if action == "interact_block":
        return isinstance(result.get("name"), str) and isinstance(
            result.get("position"), dict)
    if action == "use_item":
        return "used" in result
    if action == "attack_entity":
        return isinstance(result.get("attacked"), str) and type(
            result.get("entityId")) is int
    if action == "chat":
        return isinstance(result.get("sent"), str) and bool(result["sent"])
    if action == "craft":
        return isinstance(result.get("crafted"), str) and type(
            result.get("count")) is int and result["count"] > 0
    if action == "open_container":
        return isinstance(result.get("opened"), str) and isinstance(
            result.get("window"), dict)
    if action == "click_slot":
        return type(result.get("clicked")) is int
    if action == "wait_for":
        condition = params.get("condition")
        expected = (condition.get("type") if isinstance(condition, dict)
                    else condition)
        return (
            isinstance(expected, str)
            and expected in MineflayerBridge.WAIT_FOR_CONDITIONS
            and result.get("type") == expected
            and type(result.get("matched")) is bool
        )
    return False


def playtest_evidence_passed(
    playtest_receipt: dict[str, Any] | None,
    expected_acceptance_tests: Iterable[str] = (),
) -> bool:
    """Require observed gameplay actions and machine-checked assertions.

    A caller-supplied PASS string or assertion_count is not execution proof.
    Each approved acceptance claim must be linked to a matched wait_for result
    from this very playtest session.
    """
    if not isinstance(playtest_receipt, dict) or playtest_receipt.get("status") != "PASS":
        return False
    interactions = playtest_receipt.get("interaction_count")
    assertions = playtest_receipt.get("assertion_count")
    if (type(interactions) is not int or interactions <= 0
            or type(assertions) is not int or assertions <= 0
            or playtest_receipt.get("schema_version") != "mmm/playtest-result-v3"):
        return False
    results = playtest_receipt.get("results")
    if not isinstance(results, list):
        return False
    observed_interactions = 0
    observed_assertions = 0
    matched_acceptance: dict[str, list[dict[str, Any]]] = {}
    phase_version = playtest_receipt.get("phase_evidence_version")
    if phase_version is not None and phase_version != 1:
        return False
    phased = phase_version == 1
    current_phase = -1
    last_action_index = -1
    phase_has_interaction = False
    phase_has_assertion = False
    phase_owner = None
    matched_rows = []
    for row in results:
        if not isinstance(row, dict):
            return False
        action = row.get("action")
        status = row.get("status")
        if (not isinstance(action, str) or not action
                or action not in MineflayerBridge.ACTIONS
                or (isinstance(status, str) and status.upper() in {"FAIL", "ERROR"})
                or row.get("ok") is False or row.get("success") is False):
            return False
        observation = row.get("result", row)
        params = row.get("params", {})
        if not isinstance(params, dict) or not _valid_playtest_observation(
                action, params, observation):
            return False
        if phased and action not in {"connect", "disconnect", "inventory", "status"}:
            phase = row.get("phase_id")
            index = row.get("action_index")
            if type(phase) is not int or type(index) is not int or index <= last_action_index:
                return False
            last_action_index = index
            if action == "wait_for":
                if phase != current_phase or not phase_has_interaction:
                    return False
                phase_has_assertion = True
                owner = row.get("module_id")
                if owner is not None:
                    if (not isinstance(owner, str) or not owner or not row.get("acceptance_test")
                            or (phase_owner is not None and owner != phase_owner)):
                        return False
                    phase_owner = owner
                if isinstance(row.get("acceptance_test"), str):
                    matched_rows.append({"test": row["acceptance_test"], "status": "PASS",
                        "evidence": observation, "phase_id": phase, "action_index": index,
                        "module_id": row.get("module_id")})
            else:
                expected_phase = current_phase + 1 if current_phase < 0 or phase_has_assertion else current_phase
                if phase != expected_phase:
                    return False
                if phase != current_phase:
                    phase_owner = None
                current_phase = phase
                phase_has_interaction = True
                phase_has_assertion = False
        if action == "wait_for":
            precondition = row.get("precondition")
            if (observed_interactions == 0
                    or not _valid_playtest_observation(
                        "wait_for", params, precondition)
                    or precondition.get("matched") is not False
                    or observation.get("matched") is not True):
                return False
            observed_assertions += 1
            title = row.get("acceptance_test")
            if isinstance(title, str):
                matched_acceptance.setdefault(title, []).append(observation)
        elif action not in {"connect", "disconnect", "inventory", "status"}:
            observed_interactions += 1
    if observed_assertions != assertions or observed_interactions != interactions:
        return False

    accepted = playtest_receipt.get("acceptance_test_results", [])
    if not isinstance(accepted, list) or any(
        not isinstance(item, dict) or item.get("status") != "PASS"
        for item in accepted
    ):
        return False
    if phased and accepted != matched_rows:
        return False
    expected = tuple(str(value) for value in expected_acceptance_tests)
    if not expected:
        return True
    if (len(expected) != len(set(expected))
            or playtest_receipt.get("acceptance_tests") != list(expected)
            or playtest_receipt.get("covered_acceptance_tests") != list(expected)):
        return False
    return all(
        any(
            item.get("test") == title
            and any(item.get("evidence") == actual for actual in matched_acceptance.get(title, ()))
            for item in accepted
        )
        for title in expected
    )


def runtime_verification_passed(
    *,
    required: bool,
    runtime_receipt: dict[str, Any] | None,
    playtest_receipt: dict[str, Any] | None,
    visual_receipt: dict[str, Any] | None,
    expected_acceptance_tests: Iterable[str] = (),
) -> bool:
    if not required:
        return True
    if (
        not isinstance(runtime_receipt, dict)
        or runtime_receipt.get("status") != "PASS"
    ):
        return False

    server = runtime_receipt.get("server")
    client = runtime_receipt.get("client")
    if not (
        isinstance(server, dict)
        and server.get("server_running") is True
        and isinstance(client, dict)
        and client.get("client_running") is True
    ):
        return False

    artifact_sha = runtime_receipt.get("artifact_sha256")
    if (
        not isinstance(artifact_sha, str)
        or re.fullmatch(r"sha256:[0-9a-f]{64}", artifact_sha) is None
        or not isinstance(playtest_receipt, dict)
        or playtest_receipt.get("artifact_sha256") != artifact_sha
    ):
        return False

    prepared = runtime_receipt.get("prepared")
    if (
        isinstance(prepared, dict)
        and isinstance(prepared.get("instance_root"), str)
        and playtest_receipt.get("runtime_instance_root")
        != prepared.get("instance_root")
    ):
        return False

    if not playtest_evidence_passed(
        playtest_receipt,
        expected_acceptance_tests,
    ):
        return False
    return visual_runtime_evidence_passed(visual_receipt, runtime_receipt)


__all__ = [
    "collect_runtime_screenshot_receipts",
    "persisted_runtime_evidence",
    "playtest_evidence_passed",
    "refresh_runtime_receipt_status",
    "runtime_verification_passed",
    "runtime_visual_download_artifacts",
    "visual_runtime_evidence_passed",
]
