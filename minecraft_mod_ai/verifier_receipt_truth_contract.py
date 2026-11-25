from __future__ import annotations

"""Validate durable work-node completion evidence before receipt persistence/reuse.

Generation is a phase completion, never semantic verification. Validation/build/package
nodes may become durable SUCCEEDED only when their receipt contains independently
checkable evidence tied to the ledger's exact input hash. Cached verified receipts are
reusable only while verifier input, implementation, and configuration identities match.
"""

from collections.abc import Mapping, Sequence
import hashlib
import json
import marshal
import re
from typing import Any


class VerifierReceiptTruthError(RuntimeError):
    pass


_EVIDENCE_SCHEMA = "mmm/work-completion-evidence-v2"
_VERIFIER_REUSE_CONTRACT = "mmm/verifier-reuse-contract-v1"


def _mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _canonical_hash(value: Any) -> str:
    try:
        rendered = json.dumps(
            value,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        )
    except (TypeError, ValueError) as exc:
        raise VerifierReceiptTruthError(
            "VERIFIER_CONFIG_INVALID: verifier configuration must be canonical JSON."
        ) from exc
    return "sha256:" + hashlib.sha256(rendered.encode("utf-8")).hexdigest()


def _command_is_full_gradle_build(item: Mapping[str, Any]) -> bool:
    """A successful full build, not a skipped or unrelated Gradle invocation."""
    if (type(item.get("exit_code")) is not int
            or item["exit_code"] != 0 or item.get("timed_out") is not False
            or item.get("name") not in {"build", "clean_build", "incremental_build"}):
        return False
    argv = item.get("command")
    if (not isinstance(argv, (list, tuple)) or not argv
            or not all(isinstance(arg, str) for arg in argv)):
        return False
    # The runner invokes Gradle directly, with an optional separate GameTest.
    # Reject dry runs and task exclusions that could skip compilation or tests.
    if argv[0].replace("\\", "/").rsplit("/", 1)[-1].casefold() not in {
            "gradle", "gradle.bat", "gradle.exe", "gradlew", "gradlew.bat"}:
        return False
    tasks = []
    index = 1
    while index < len(argv):
        arg = argv[index]
        if arg in {"-m", "--dry-run"}:
            return False
        if arg in {"-x", "--exclude-task"}:
            index += 1
            if index >= len(argv) or argv[index] != "runGameTest":
                return False
        elif arg.startswith("--exclude-task="):
            if arg.split("=", 1)[1] != "runGameTest":
                return False
        elif arg.startswith("-x") and arg != "-x":
            if arg[2:] != "runGameTest":
                return False
        elif arg in {"-p", "--project-dir", "-g", "--gradle-user-home",
                     "-c", "--settings-file", "-b", "--build-file",
                     "-I", "--init-script", "--max-workers", "--console",
                     "--warning-mode", "--priority"}:
            index += 1
            if index >= len(argv):
                return False
        elif not arg.startswith("-"):
            tasks.append(arg)
        index += 1
    return "build" in tasks


def _commands_passed(build: Mapping[str, Any]) -> bool:
    commands = build.get("commands")
    if (build.get("status") != "PASS"
            or not isinstance(commands, (list, tuple))
            or any(not isinstance(item, Mapping) for item in commands)):
        return False
    builds = [item for item in commands
              if item.get("name") in {"build", "clean_build", "incremental_build"}]
    return bool(builds) and all(_command_is_full_gradle_build(item) for item in builds)


def _validation_evidence(stage: str, node_id: str, receipt: Mapping[str, Any],
                         *, payload: Mapping[str, Any]) -> dict[str, Any]:
    status = str(receipt.get("status") or "").strip().upper()
    if status != "PASS" and not (stage == "validate:runtime" and status == "NOT_REQUIRED"):
        raise VerifierReceiptTruthError(
            f"VERIFIER_RECEIPT_STATUS_INVALID: {node_id} cannot succeed with status {status!r}."
        )
    if stage in {"validate:source", "validate:source-final"}:
        checks = receipt.get("checks_run")
        manifest = str(receipt.get("project_manifest") or "")
        if type(checks) is not int or checks <= 0 or not manifest:
            raise VerifierReceiptTruthError(
                "VERIFIER_RECEIPT_MISSING: source validation requires positive checks_run and project_manifest."
            )
        return {"verifier": "source_validator", "checks_run": checks, "project_manifest": manifest}
    if stage == "validate:jar":
        checks = receipt.get("checks_run")
        jar_sha = str(receipt.get("jar_sha256") or "")
        if type(checks) is not int or checks <= 0 or not jar_sha.startswith("sha256:"):
            raise VerifierReceiptTruthError(
                "VERIFIER_RECEIPT_MISSING: JAR validation requires checks_run and jar_sha256."
            )
        return {"verifier": "jar_validator", "checks_run": checks, "artifact_sha256": jar_sha}
    if stage == "validate:quality":
        receipt_id = str(receipt.get("receipt_id") or "")
        receipt_sha = str(receipt.get("receipt_sha256") or "")
        dimension_id = str(receipt.get("dimension_id") or "")
        if not receipt_id or not dimension_id or not receipt_sha.startswith("sha256:"):
            raise VerifierReceiptTruthError(
                "VERIFIER_RECEIPT_MISSING: quality validation requires dimension/receipt identity and hash."
            )
        return {
            "verifier": "quality_contract",
            "dimension_id": dimension_id,
            "receipt_id": receipt_id,
            "receipt_sha256": receipt_sha,
        }
    if stage == "validate:runtime":
        required = payload.get("external_runtime_required")
        if type(required) is not bool:
            raise VerifierReceiptTruthError(
                "VERIFIER_RECEIPT_MISSING: exact external-runtime policy required."
            )
        if status == "NOT_REQUIRED":
            if required:
                raise VerifierReceiptTruthError(
                    "VERIFIER_RECEIPT_MISSING: required external runtime cannot be skipped."
                )
            return {"verifier": "runtime_policy", "status": "NOT_REQUIRED"}
        managed = receipt.get("managed_server_gametest")
        if not required and isinstance(managed, Mapping):
            # This is real server-side registration/recipe GameTest evidence,
            # NOT evidence of an external client, visual review or Mineflayer.
            digest_keys = ("source_sha256", "report_sha256", "artifact_sha256")
            content, recipes = managed.get("content"), managed.get("recipes")
            if (managed.get("schema_version") != "mmm/managed-content-gametest-runtime-v1"
                    or managed.get("status") != "PASS"
                    or managed.get("runtime_kind") != "live_minecraft_server_gametest"
                    or not isinstance(managed.get("mod_id"), str)
                    or not re.fullmatch(r"[a-z][a-z0-9_]{1,63}", managed["mod_id"])
                    or any(not isinstance(managed.get(k), str)
                           or not re.fullmatch(r"sha256:[a-f0-9]{64}", managed[k])
                           for k in digest_keys)
                    or managed["artifact_sha256"] != receipt.get("artifact_sha256")
                    or managed["report_sha256"] != receipt.get("gametest_report_sha256")
                    or not isinstance(content, list) or not content
                    or any(not isinstance(row, list) or len(row) != 2
                           or not isinstance(row[0], str)
                           or not re.fullmatch(r"[a-z][a-z0-9_]{1,63}", row[0])
                           or row[1] not in {"item", "block"} for row in content)
                    or not isinstance(recipes, list)
                    or any(not isinstance(name, str)
                           or not re.fullmatch(r"[a-z][a-z0-9_]{1,63}", name)
                           for name in recipes)):
                raise VerifierReceiptTruthError(
                    "VERIFIER_RECEIPT_MISSING: managed GameTest needs exact source, report and artifact evidence."
                )
            return {"verifier": "managed_server_gametest", **{
                k: managed[k] for k in (*digest_keys, "mod_id", "content", "recipes")
            }}
        from .complete_runtime_evidence import runtime_verification_passed
        runtime = receipt.get("runtime")
        playtest = receipt.get("playtest")
        visual = receipt.get("visual")
        expected = payload.get("acceptance_tests", [])
        if (not isinstance(expected, list) or any(not isinstance(x, str) for x in expected)
                or not runtime_verification_passed(
                    required=True, runtime_receipt=runtime, playtest_receipt=playtest,
                    visual_receipt=visual, expected_acceptance_tests=expected)):
            raise VerifierReceiptTruthError(
                "VERIFIER_RECEIPT_MISSING: runtime PASS requires native assertion-bearing playtest and visual evidence for the same artifact."
            )
        return {
            "verifier": "runtime_playtest_visual",
            "artifact_sha256": runtime["artifact_sha256"],
            "server_running": True,
            "client_verified": True,
            "interaction_count": playtest["interaction_count"],
            "assertion_count": playtest["assertion_count"],
            "playtest_sha256": _canonical_hash(playtest),
            "visual_sha256": _canonical_hash(visual),
        }
    raise VerifierReceiptTruthError(
        f"VERIFIER_RECEIPT_UNSUPPORTED_STAGE: no verifier truth contract for {stage!r}."
    )


def _build_evidence(node_id: str, receipt: Mapping[str, Any]) -> dict[str, Any]:
    if node_id != "build-project":
        raise VerifierReceiptTruthError(f"VERIFIER_RECEIPT_UNSUPPORTED_BUILD_NODE: {node_id!r}.")
    build = _mapping(receipt.get("build"))
    final = _mapping(receipt.get("final_build_receipt"))
    artifact = _mapping(build.get("artifact_receipt"))
    if build.get("status") != "PASS" or not _commands_passed(build):
        raise VerifierReceiptTruthError(
            "VERIFIER_RECEIPT_MISSING: build success requires a passing full Gradle command receipt."
        )
    if final.get("status") != "PASS" or final.get("production_jar") != "PASS":
        raise VerifierReceiptTruthError(
            "VERIFIER_RECEIPT_MISSING: build success requires final production-JAR attestation."
        )
    artifact_sha = str(artifact.get("sha256") or "")
    final_sha = str(final.get("artifact_sha256") or "")
    if (not artifact_sha.startswith("sha256:") or artifact_sha != final_sha
            or ("jar_sha256" in build and build["jar_sha256"] != artifact_sha)
            or final.get("toolchain_attested") is not True):
        raise VerifierReceiptTruthError(
            "VERIFIER_RECEIPT_MISSING: build success requires matching artifact identities and toolchain attestation."
        )
    return {
        "verifier": "gradle_and_final_artifact",
        "artifact_sha256": artifact_sha,
        "toolchain_attested": final.get("toolchain_attested") is True,
    }


def _package_evidence(node_id: str, receipt: Mapping[str, Any]) -> dict[str, Any]:
    if node_id == "package-build-artifact":
        # A PASS label alone is not a produced artifact: the current packaging
        # node must identify its output and the release-gate decision.
        bundle = str(receipt.get("build_bundle_zip") or "").strip()
        release_ready = receipt.get("release_ready")
        unresolved = receipt.get("unresolved_gates")
        if (
            str(receipt.get("status") or "").upper() != "PASS"
            or not bundle
            or type(release_ready) is not bool
            or not isinstance(unresolved, list)
            or any(not isinstance(gate, str) or not gate.strip() for gate in unresolved)
            or (release_ready and unresolved)
        ):
            raise VerifierReceiptTruthError(
                "VERIFIER_RECEIPT_MISSING: build artifact package requires PASS, "
                "a bundle path, a boolean release decision, and consistent unresolved gates."
            )
        return {
            "verifier": "package_phase",
            "status": "PASS",
            "build_bundle_zip": bundle,
            "release_ready": release_ready,
            "unresolved_gates": list(unresolved),
        }
    if node_id != "package-release":
        raise VerifierReceiptTruthError(
            f"VERIFIER_RECEIPT_UNSUPPORTED_PACKAGE_NODE: {node_id!r}."
        )
    release_zip = str(receipt.get("release_zip") or "")
    if str(receipt.get("status") or "").upper() != "PASS" or not release_zip:
        raise VerifierReceiptTruthError(
            "VERIFIER_RECEIPT_MISSING: release package success requires an explicit release artifact path."
        )
    return {"verifier": "release_package", "release_zip": release_zip}


def _verifier_implementation_hash(verifier: str) -> str:
    if verifier in {
        "source_validator",
        "jar_validator",
        "quality_contract",
        "runtime_policy",
        "runtime_playtest_visual",
        "managed_server_gametest",
    }:
        function = _validation_evidence
    elif verifier == "gradle_and_final_artifact":
        function = _build_evidence
    elif verifier in {"package_phase", "release_package"}:
        function = _package_evidence
    else:
        raise VerifierReceiptTruthError(
            f"VERIFIER_ID_UNKNOWN: no implementation identity for verifier {verifier!r}."
        )
    functions = [function]
    if verifier == "gradle_and_final_artifact":
        functions.extend((_commands_passed, _command_is_full_gradle_build))
    code_hash = "sha256:" + hashlib.sha256(b"".join(
        marshal.dumps(item.__code__) for item in functions)).hexdigest()
    return _canonical_hash(
        {"contract": _VERIFIER_REUSE_CONTRACT, "verifier": verifier, "implementation_code_hash": code_hash}
    )


def _stage_evidence(stage: str, node_id: str, receipt: Mapping[str, Any],
                    *, payload: Mapping[str, Any]) -> dict[str, Any]:
    if stage.startswith("generate:"):
        return {"completion_scope": "phase_only", "verifier": None}
    if stage.startswith("validate:"):
        return {"completion_scope": "verified_stage", **_validation_evidence(stage, node_id, receipt, payload=payload)}
    if stage == "build":
        return {"completion_scope": "verified_stage", **_build_evidence(node_id, receipt)}
    if stage.startswith("package"):
        return {"completion_scope": "packaging_stage", **_package_evidence(node_id, receipt)}
    return {"completion_scope": "phase_only", "verifier": None}


def _completion_evidence(row: Mapping[str, Any], receipt: Mapping[str, Any]) -> dict[str, Any]:
    node_id = str(row.get("node_id") or "")
    stage = str(row.get("stage") or "")
    input_hash = str(row.get("input_hash") or "")
    payload = row.get("payload", {})
    if not isinstance(payload, Mapping):
        raise VerifierReceiptTruthError("VERIFIER_CONFIG_INVALID: payload must be an object.")
    evidence = _stage_evidence(stage, node_id, receipt, payload=payload)
    result = {
        "schema_version": _EVIDENCE_SCHEMA,
        "node_id": node_id,
        "stage": stage,
        "input_hash": input_hash,
        **evidence,
    }
    verifier = evidence.get("verifier")
    if verifier:
        result.update(
            {
                "verifier_input_hash": input_hash,
                "verifier_version_hash": _verifier_implementation_hash(str(verifier)),
                "verifier_config_hash": _canonical_hash({"stage": stage, "payload": dict(payload)}),
            }
        )
    return result


def _assert_reusable(node_id: str, expected: Mapping[str, Any], existing: Mapping[str, Any]) -> None:
    if existing.get("input_hash") != expected.get("input_hash") or existing.get("stage") != expected.get("stage"):
        raise VerifierReceiptTruthError(
            f"VERIFIER_RECEIPT_STALE: work node {node_id!r} carries mismatched completion evidence."
        )
    if expected.get("verifier") is None:
        return
    required = (
        "schema_version",
        "completion_scope",
        "verifier",
        "verifier_input_hash",
        "verifier_version_hash",
        "verifier_config_hash",
    )
    # Compare the complete evidence, not only its shared fingerprints.
    # Otherwise changing a receipt's artifact path, gate decision, check count,
    # or JAR identity could leave a prior verifier signature attached to new
    # contents and pass reuse validation.
    if any(existing.get(key) != expected.get(key) for key in required) or (
        _canonical_hash(dict(existing)) != _canonical_hash(dict(expected))
    ):
        raise VerifierReceiptTruthError(
            f"VERIFIER_RECEIPT_STALE: work node {node_id!r} verifier identity, version, configuration, inputs, or attested facts changed."
        )


def _validate_arguments(row: Mapping[str, Any], receipt: Mapping[str, Any]) -> tuple[str, dict[str, Any]]:
    if not isinstance(row, Mapping):
        raise VerifierReceiptTruthError("VERIFIER_RECEIPT_INVALID: work row must be an object.")
    node_id = str(row.get("node_id") or "")
    if not isinstance(receipt, Mapping):
        raise VerifierReceiptTruthError(
            f"VERIFIER_RECEIPT_INVALID: work node {node_id!r} receipt must be an object."
        )
    if not str(row.get("input_hash") or ""):
        raise VerifierReceiptTruthError(
            f"VERIFIER_INPUT_HASH_MISSING: work node {node_id!r} has no exact input identity."
        )
    return node_id, dict(receipt)


def _decorate_receipt(row: Mapping[str, Any], receipt: Mapping[str, Any]) -> dict[str, Any]:
    node_id, result = _validate_arguments(row, receipt)
    expected = _completion_evidence(row, result)
    existing = result.get("_mmm_completion_evidence")
    if existing is not None:
        _assert_reusable(node_id, expected, _mapping(existing))
        return result
    # Phase-only work has no independent verifier identity to persist. Keeping its
    # receipt payload unchanged preserves the producer contract and makes receipt_hash
    # an integrity hash of exactly what the producer returned. Verified stages still
    # persist fingerprints because they need verifier-version/config reuse protection.
    if expected.get("verifier") is None:
        return result
    result["_mmm_completion_evidence"] = expected
    return result


def _assert_receipt_reusable(row: Mapping[str, Any], receipt: Mapping[str, Any]) -> dict[str, Any]:
    """Validate an already-persisted receipt without silently upgrading legacy evidence.

    Cache/read paths must never decorate an old verified receipt on demand: that would
    convert an unverifiable historical PASS into a current PASS. Verified stages fail
    closed unless persisted reuse fingerprints match the current verifier contract.
    """

    node_id, result = _validate_arguments(row, receipt)
    expected = _completion_evidence(row, result)
    existing = result.get("_mmm_completion_evidence")
    if existing is None:
        if expected.get("verifier") is not None:
            raise VerifierReceiptTruthError(
                f"VERIFIER_RECEIPT_STALE: work node {node_id!r} lacks verifier reuse fingerprints."
            )
        return result
    _assert_reusable(node_id, expected, _mapping(existing))
    return result


def install(work_graph_module: Any) -> None:
    """Fail closed unless verifier truth is owned by the canonical receipt wrapper."""
    succeed = work_graph_module.DurableWorkLedger.succeed
    if not getattr(succeed, "_mmm_verifier_receipt_truth_integrated", False):
        raise RuntimeError(
            "verifier receipt truth is not integrated into the canonical durable receipt owner"
        )


__all__ = [
    "VerifierReceiptTruthError",
    "_assert_receipt_reusable",
    "_decorate_receipt",
    "install",
]
