from __future__ import annotations

import hashlib
import json
import os
import zipfile
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from .blockbench_client import BlockbenchMCPClient
from .complete_orchestrator_support import CompleteProductionError
from .complete_spec import CompleteProposal
from .fixed_template_generation import generate_fixed_template_value
from .mineflayer_bridge import MineflayerBridge
from .model_response_templates import response_schema
from .model_router import ModelRouter
from .task_template_catalog import load_template



def _blockbench_tool_payload(call: dict[str, Any], operation: str) -> dict[str, Any]:
    """Unwrap a reviewed MCP tools/call response; never self-certify success."""
    if (
        not isinstance(call, dict)
        or call.get("schema_version") != "mmm/blockbench-call-result-v1"
        or call.get("operation") != operation
        or not isinstance(call.get("result"), dict)
    ):
        raise CompleteProductionError(f"Blockbench {operation} returned an invalid MCP receipt.")
    result = call["result"]
    if result.get("isError") is True:
        raise CompleteProductionError(f"Blockbench {operation} tool returned isError=true.")
    structured = result.get("structuredContent")
    if isinstance(structured, dict):
        return structured
    content = result.get("content")
    if isinstance(content, list):
        parsed: list[dict[str, Any]] = []
        for item in content:
            if not isinstance(item, dict) or item.get("type") != "text":
                continue
            value = item.get("text")
            if not isinstance(value, str):
                continue
            try:
                decoded = json.loads(value)
            except (TypeError, ValueError):
                continue
            if isinstance(decoded, dict):
                parsed.append(decoded)
        if len(parsed) == 1:
            return parsed[0]
        if len(parsed) > 1:
            raise CompleteProductionError(f"Blockbench {operation} returned ambiguous tool payloads.")
    return result


def blockbench_review(
    gecko_receipt: dict[str, Any], run_root: Path
) -> dict[str, Any]:
    geo = next(
        (
            path
            for path in gecko_receipt.get("files", [])
            if str(path).endswith(".geo.json")
        ),
        None,
    )
    if not geo:
        raise CompleteProductionError(
            "GeckoLib receipt did not contain geometry."
        )
    preview = run_root / "blockbench-previews" / (Path(geo).stem + ".png")
    preview.parent.mkdir(parents=True, exist_ok=True)
    client = BlockbenchMCPClient(workspace_root=run_root)
    project_open = False
    try:
        _blockbench_tool_payload(client.call("open_project", {"path": geo}), "open_project")
        project_open = True
        uv = _blockbench_tool_payload(client.call("validate_uv", {}), "validate_uv")
        if uv.get("status") not in {"PASS", "OK"}:
            raise CompleteProductionError("Blockbench UV validation did not return PASS/OK.")
        render = _blockbench_tool_payload(
            client.call("render_preview", {"output_path": str(preview)}), "render_preview"
        )
    finally:
        try:
            if project_open:
                _blockbench_tool_payload(client.call("close_project", {}), "close_project")
        finally:
            client.close()
    if not preview.is_file() or preview.is_symlink():
        raise CompleteProductionError("Blockbench did not produce a regular preview image.")
    preview_bytes = preview.read_bytes()
    if not preview_bytes.startswith(b"\x89PNG\r\n\x1a\n"):
        raise CompleteProductionError("Blockbench preview is not a valid PNG artifact.")
    preview_sha256 = "sha256:" + hashlib.sha256(preview_bytes).hexdigest()
    return {
        "entity": gecko_receipt["entity_id"],
        "uv": uv,
        "render": render,
        "preview": str(preview),
        "preview_sha256": preview_sha256,
    }


def run_playtest(
    actions: Iterable[dict[str, Any]],
    acceptance_tests: Iterable[str] = (),
) -> dict[str, Any]:
    requested = tuple(actions)
    expected_tests = tuple(str(value) for value in acceptance_tests)
    if not requested:
        raise CompleteProductionError(
            "Complete runtime verification requires explicit playtest actions; an empty bot session cannot prove functionality."
        )
    allowed = MineflayerBridge.ACTIONS - {"connect", "disconnect"}
    observational = {"status", "inventory"}
    normalized: list[tuple[str, dict[str, Any], str | None]] = []
    # Observed failures may request a retry only for an explicitly identified owner.
    scoped_assertions: dict[int, str] = {}
    has_interaction = False
    has_assertion = False
    covered_tests: set[str] = set()
    expected_set = set(expected_tests)
    if len(expected_set) != len(expected_tests):
        raise CompleteProductionError(
            "Approved acceptance tests must be unique for runtime playtesting."
        )
    for action in requested:
        if not isinstance(action, dict) or set(action) - {
            "action",
            "params",
            "acceptance_test",
            "module_id",
        }:
            raise CompleteProductionError(
                "Every playtest action may contain only action, params, and acceptance_test."
            )
        if "action" not in action:
            raise CompleteProductionError(
                "Every playtest action must contain action."
            )
        name = str(action["action"])
        if name not in allowed:
            raise CompleteProductionError(
                f"Unsupported playtest action: {name}"
            )
        params = action.get("params", {})
        if not isinstance(params, dict):
            raise CompleteProductionError(
                "Playtest params must be an object."
            )
        acceptance_test = action.get("acceptance_test")
        if acceptance_test is not None:
            acceptance_test = str(acceptance_test)
        owner = action.get("module_id")
        if owner is not None:
            if (name != "wait_for" or not isinstance(owner, str)
                    or not owner.strip() or owner != owner.strip()):
                raise CompleteProductionError(
                    "PLAYTEST_OWNER_BINDING_INVALID: module_id is valid only on "
                    "wait_for and must name a nonempty exact module owner."
                )
            scoped_assertions[len(normalized)] = owner
        if name not in observational and name != "wait_for":
            has_interaction = True
        if name == "wait_for":
            condition = params.get("condition")
            spec = condition if isinstance(condition, dict) else {"type": condition}
            type_name = spec.get("type")
            if (not isinstance(type_name, str)
                    or type_name not in MineflayerBridge.WAIT_FOR_CONDITIONS):
                raise CompleteProductionError(
                    "PLAYTEST_CONDITION_UNSUPPORTED: " + str(type_name)
                )
            required_any = {
                "inventory_contains": (("item", "name"),),
                "held_item": (("item", "name"),),
                "health": (("value", "min", "max"),),
                "food": (("value", "min", "max"),),
                "position_near": (("x",), ("y",), ("z",)),
                "block_at": (("x",), ("y",), ("z",), ("name", "block")),
                "entity_present": (("name", "entity"),),
            }.get(type_name, ())
            if any(not any(spec.get(option) is not None for option in options)
                   for options in required_any):
                raise CompleteProductionError(
                    "PLAYTEST_CONDITION_INCOMPLETE: " + str(type_name)
                )
            if not has_interaction:
                raise CompleteProductionError(
                    "A playtest assertion must follow a gameplay interaction; "
                    "a preexisting condition does not prove that the action worked."
                )
            has_assertion = True
            if expected_tests:
                if not acceptance_test or acceptance_test not in expected_set:
                    raise CompleteProductionError(
                        "Each wait_for must bind to one approved acceptance_test."
                    )
                covered_tests.add(acceptance_test)
        elif acceptance_test is not None:
            raise CompleteProductionError(
                "acceptance_test is only valid on wait_for assertions."
            )
        normalized.append((name, params, acceptance_test))
    if not has_interaction:
        raise CompleteProductionError(
            "Complete playtesting must perform at least one gameplay interaction, not only status or inventory reads."
        )
    if not has_assertion:
        raise CompleteProductionError(
            "Complete playtesting must include wait_for so the requested outcome is machine-checked."
        )
    if expected_tests and covered_tests != expected_set:
        missing = [test for test in expected_tests if test not in covered_tests]
        raise CompleteProductionError(
            "Mineflayer playtest does not cover every approved acceptance test: "
            + ", ".join(missing)
        )

    # An owner-bound assertion needs an owner-specific interaction phase.
    # Different modules must not share the same action baseline, otherwise
    # a failure cannot isolate their source. Multiple assertions about one
    # module may deliberately share one interaction.
    phase_owners = set()
    seen_assertion = False
    for index, (name, _params, acceptance_test) in enumerate(normalized):
        if name == "wait_for":
            seen_assertion = True
            owner = scoped_assertions.get(index)
            if owner is not None:
                if not acceptance_test:
                    raise CompleteProductionError("PLAYTEST_OWNER_ACCEPTANCE_REQUIRED")
                phase_owners.add(owner)
                if len(phase_owners) > 1:
                    raise CompleteProductionError(
                        "PLAYTEST_FEATURE_PHASE_AMBIGUOUS: separate interactions required for "
                        + ", ".join(sorted(phase_owners)))
        elif name not in observational and seen_assertion:
            phase_owners.clear()
            seen_assertion = False

    from .complete_runtime_evidence import _valid_playtest_observation

    bridge = MineflayerBridge()
    results: list[dict[str, Any]] = []
    try:
        connected = bridge.call(
            "connect", host="127.0.0.1", port=25565, username="MMMTestBot",
        )
        if not _valid_playtest_observation("connect", {}, connected):
            raise CompleteProductionError("PLAYTEST_CONNECTION_EVIDENCE_INVALID")
        results.append({"action": "connect", "result": connected})
        # Every action phase owns its preconditions. Probe immediately
        # BEFORE that phase's first gameplay interaction, not only at session
        # connect: later assertions (e.g. open then close a window) may be
        # initially true and only become false after an earlier action.
        preconditions: dict[int, dict[str, Any]] = {}
        assertion_phases: dict[int, int] = {}
        phase_interactions: dict[int, list[dict[str, Any]]] = {}
        acceptance_results: list[dict[str, Any]] = []
        phase_id = -1
        need_phase_baseline = True
        for index, (name, params, acceptance_test) in enumerate(normalized):
            gameplay_action = name not in observational and name != "wait_for"
            if gameplay_action and need_phase_baseline:
                phase_id += 1
                phase_interactions[phase_id] = []
                phase_assertions: list[int] = []
                saw_assertion = False
                for future in range(index + 1, len(normalized)):
                    future_name = normalized[future][0]
                    if future_name == "wait_for":
                        phase_assertions.append(future)
                        saw_assertion = True
                    elif (saw_assertion and future_name not in observational):
                        break
                for future in phase_assertions:
                    _, future_params, future_acceptance = normalized[future]
                    baseline = bridge.call(
                        "wait_for", **{**future_params, "timeout_ms": 1}
                    )
                    if (not _valid_playtest_observation(
                            "wait_for", future_params, baseline)
                            or baseline.get("matched") is not False):
                        raise CompleteProductionError(
                            "PLAYTEST_PREEXISTING_OUTCOME: wait_for condition "
                            "already satisfied before its gameplay action phase; "
                            "use a state transition, not a static postcondition. "
                            + str(
                                future_acceptance
                                or future_params.get("condition")
                                or ""
                            )
                        )
                    preconditions[future] = baseline
                    assertion_phases[future] = phase_id
                need_phase_baseline = False
            result = bridge.call(name, **params)
            if not _valid_playtest_observation(name, params, result):
                raise CompleteProductionError(
                    "PLAYTEST_ACTION_EVIDENCE_INVALID: " + name)
            if name == "wait_for":
                need_phase_baseline = True
            if name == "wait_for":
                assertion_phase = assertion_phases.get(index)
                if assertion_phase is None or not phase_interactions.get(assertion_phase):
                    raise CompleteProductionError("PLAYTEST_ASSERTION_PHASE_UNBOUND")
            if name == "wait_for" and result.get("matched") is not True:
                # Only a well-formed negative observation following a proven
                # false baseline is semantic repair evidence. Timeouts, broken
                # bridges, and malformed ABI results are not model-repairable.
                from .runtime_gameplay_feedback import RuntimeGameplayFailure
                raise RuntimeGameplayFailure(
                    acceptance_test=acceptance_test,
                    module_id=scoped_assertions.get(index),
                    condition=params.get("condition"),
                    precondition=preconditions.get(index),
                    observation=result,
                    interaction_results=phase_interactions[assertion_phase],
                    phase_id=assertion_phase, action_index=index,
                    passed_assertions=acceptance_results,
                )
            result_row = {
                "action": name,
                "params": params,
                "result": result,
            }
            if gameplay_action:
                result_row["phase_id"] = phase_id
                result_row["action_index"] = index
                phase_interactions[phase_id].append(result_row)
            if name == "wait_for":
                result_row["precondition"] = preconditions[index]
                result_row["phase_id"] = assertion_phase
                result_row["action_index"] = index
            if acceptance_test is not None:
                result_row["acceptance_test"] = acceptance_test
            if name == "wait_for" and index in scoped_assertions:
                result_row["module_id"] = scoped_assertions[index]
            results.append(result_row)
            if name == "wait_for" and acceptance_test is not None:
                acceptance_results.append(
                    {
                        "test": acceptance_test,
                        "status": "PASS",
                        "evidence": result,
                        "phase_id": assertion_phase,
                        "action_index": index,
                        "module_id": scoped_assertions.get(index),
                    }
                )
        inventory = bridge.call("inventory")
        if not _valid_playtest_observation("inventory", {}, inventory):
            raise CompleteProductionError("PLAYTEST_INVENTORY_EVIDENCE_INVALID")
        results.append({"action": "inventory", "result": inventory})
        return {
            "schema_version": "mmm/playtest-result-v3",
            "phase_evidence_version": 1,
            "status": "PASS",
            "interaction_count": sum(
                1
                for name, _, _ in normalized
                if name not in observational and name != "wait_for"
            ),
            "assertion_count": sum(
                1 for name, _, _ in normalized if name == "wait_for"
            ),
            "acceptance_tests": list(expected_tests),
            "covered_acceptance_tests": [
                test for test in expected_tests if test in covered_tests
            ],
            "acceptance_test_results": acceptance_results,
            "results": results,
        }
    finally:
        bridge.close()


def _visual_review_instruction() -> tuple[str, str]:
    """Load the semantic visual-review policy from the runtime template authority."""
    template = load_template("validation/visual_review")
    declared_input = template.get("input")
    expected_input = {"game_design", "acceptance_tests", "runtime_screenshots"}
    if not isinstance(declared_input, dict) or set(declared_input) != expected_input:
        raise CompleteProductionError(
            "Visual-review template input contract does not match the production consumer."
        )
    task = str(template.get("task") or "").strip()
    rules = template.get("rules")
    if not task or not isinstance(rules, list) or not rules or any(
        not str(rule).strip() for rule in rules
    ):
        raise CompleteProductionError(
            "Visual-review template must provide one task and explicit non-empty rules."
        )
    response_contract = str(template.get("response_contract") or "").strip()
    if not response_contract:
        raise CompleteProductionError(
            "Visual-review template must name its fixed response contract."
        )
    # Resolve now so an invalid contract fails before the multimodal model call.
    response_schema(response_contract)
    instruction = task + "\nRules:\n" + "\n".join(
        f"- {str(rule).strip()}" for rule in rules
    )
    return instruction, response_contract


def visual_review(
    router: ModelRouter,
    proposal: CompleteProposal,
    screenshots: tuple[str, ...],
) -> dict[str, Any]:
    paths = [Path(value).expanduser().resolve() for value in screenshots]
    if not paths:
        raise CompleteProductionError(
            "Visual review requires at least one runtime screenshot."
        )
    if any(not path.is_file() or path.is_symlink() for path in paths):
        raise CompleteProductionError(
            "Every visual-review screenshot must be a regular file."
        )
    instruction, response_contract = _visual_review_instruction()
    value = generate_fixed_template_value(
        router,
        "visual_critic",
        [
            {
                "role": "system",
                "content": instruction,
            },
            {
                "role": "user",
                "content": json.dumps(
                    {
                        "game_design": proposal.game_design,
                        "acceptance_tests": list(proposal.acceptance_tests),
                    },
                    ensure_ascii=False,
                ),
            },
        ],
        media_paths=paths,
        response_schema=response_schema(response_contract),
    )
    if not isinstance(value, dict):
        raise CompleteProductionError(
            "VisualCritic returned a non-object result."
        )
    if set(value) != {
        "status",
        "findings",
        "acceptance_test_results",
    }:
        raise CompleteProductionError(
            "VisualCritic returned invalid top-level fields."
        )
    findings = value["findings"]
    test_results = value["acceptance_test_results"]
    if value["status"] not in {"PASS", "FAIL"} or not isinstance(
        findings, list
    ) or not isinstance(test_results, list):
        raise CompleteProductionError(
            "VisualCritic returned an invalid result contract."
        )
    if len(test_results) != len(proposal.acceptance_tests):
        raise CompleteProductionError(
            "VisualCritic did not return one result per acceptance test."
        )
    expected = list(proposal.acceptance_tests)
    for index, result in enumerate(test_results):
        if not isinstance(result, dict) or set(result) != {
            "test",
            "status",
            "evidence",
        }:
            raise CompleteProductionError(
                "VisualCritic acceptance result fields are invalid."
            )
        if str(result["test"]) != expected[index]:
            raise CompleteProductionError(
                "VisualCritic acceptance results changed or reordered the approved tests."
            )
        if result["status"] not in {"PASS", "FAIL"} or not str(
            result["evidence"]
        ).strip():
            raise CompleteProductionError(
                "VisualCritic acceptance result lacks a valid status or evidence."
            )
    if value["status"] == "PASS" and any(
        result["status"] != "PASS" for result in test_results
    ):
        raise CompleteProductionError(
            "VisualCritic overall PASS conflicts with a failed acceptance test."
        )
    return {
        "schema_version": "mmm/visual-review-v2",
        **value,
        "screenshots": [str(path) for path in paths],
    }


def package_source_only(
    run_root: Path,
    project_root: Path,
    proposal: CompleteProposal,
) -> str:
    target = run_root / "releases/complete-source.zip"
    target.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(
        target,
        "w",
        compression=zipfile.ZIP_DEFLATED,
    ) as archive:
        from .release_source_files import release_source_files

        for path in release_source_files(project_root, include_build_evidence=False):
            if path.resolve() == target.resolve():
                continue
            relative = path.relative_to(project_root)
            archive.write(path, Path("source") / relative)
        archive.writestr(
            "complete-proposal-location.json",
            json.dumps(
                {
                    "schema_version": "mmm/complete-proposal-location-v1",
                    "path": "source/.minecraft_ai/complete-proposal.json",
                    "proposal_hash": proposal.calculate_hash(),
                },
                ensure_ascii=False,
                indent=2,
                sort_keys=True,
            )
            + "\n",
        )
    return str(target)


def runtime_profile(run_root: Path, memory_mb: int) -> Path:
    version = os.environ.get("MMM_MINECRAFT_VERSION", "").strip()
    loader = os.environ.get("MMM_LOADER", "").strip().casefold()
    java_raw = os.environ.get("MMM_JAVA_VERSION", "").strip()
    if not version or not loader or not java_raw:
        raise CompleteProductionError(
            "Runtime profile requires an explicit approved Minecraft target; "
            "the platform runtime contract normally supplies it."
        )
    try:
        java_version = int(java_raw)
    except ValueError as exc:
        raise CompleteProductionError("MMM_JAVA_VERSION must be an integer.") from exc
    path = run_root / "integration-inputs/runtime-profile.yaml"
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "schema_version": "mmm/runtime-profiles-v1",
        "profiles": {
            "fabric_target_disposable": {
                "minecraft_version": version,
                "loader": loader,
                "java_project_version": java_version,
                "server_java_command": "java",
                "server_memory_mb": memory_mb,
                "server_launcher_relative": "runtime/fabric-server-launch.jar",
                "client_command_env": "MMM_MINECRAFT_CLIENT_COMMAND_JSON",
                "allowed_server_commands": [
                    "^list$", "^stop$", "^say [A-Za-z0-9 _.,!?-]{1,120}$",
                    "^gametest runall$",
                    "^tp testplayer -?[0-9]{1,7} -?[0-9]{1,7} -?[0-9]{1,7}$",
                    "^give testplayer [a-z0-9_.-]+:[a-z0-9_./-]+( [1-9][0-9]{0,3})?$",
                ],
                "startup_ready_patterns": [
                    "Done \\([0-9.]+s\\)! For help, type",
                    "For help, type \"help\"",
                ],
                "disposable_only": True,
                "eula_must_be_explicitly_accepted": True,
            }
        },
    }
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return path
