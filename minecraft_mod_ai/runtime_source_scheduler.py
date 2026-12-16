"""Executable, source-neutral DAG for producing missing runtime values.

The scheduler does not accept a planner label or a JSON shape as a producer.
Its first implementation backend *creates* a checked Java read expression by
composing zero-argument members on actual callback receivers. The owning Java
method is then emitted by first_pass_java_source and compiled by the existing
construction compiler. A failed/ambiguous source is never marked complete.
Other real source-authoring backends can register executors with the same
dependency contract without changing game-specific prompts.
"""
from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Callable, Mapping, Sequence
from copy import deepcopy
from typing import Any


class SourceWorkExecutionBlocked(ValueError):
    def __init__(self, node: str, reason: str):
        self.node = node
        self.reason = reason
        super().__init__("SOURCE_WORK_EXECUTION_BLOCKED: " + node + ": " + reason)


def execute_source_work_dag(
    graph: Mapping[str, Any],
    executors: Mapping[str, Callable[[Mapping[str, Any], Mapping[str, Any]], Mapping[str, Any]]],
    *,
    accepted: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Execute in dependency order, reusing only hash-bound validated receipts.

    The executor result is not itself a gameplay certificate. Status is
    'source_materialized' or 'verified_abi', never 'runtime_verified'. No job is
    acknowledged unless its actual output and dependency identities are bound.
    Unresolved work propagates as a blocking error with the pending DAG intact.
    """
    if not isinstance(graph, Mapping) or graph.get("schema_version") != "mmm/runtime-source-work-v1":
        raise ValueError("SOURCE_WORK_GRAPH_SCHEMA_INVALID")
    tasks = graph.get("tasks")
    if not isinstance(tasks, list) or not tasks:
        raise ValueError("SOURCE_WORK_GRAPH_TASKS_REQUIRED")
    records: dict[str, dict[str, Any]] = {}
    saved = accepted if accepted is not None else {}
    if not isinstance(saved, Mapping):
        raise ValueError("SOURCE_WORK_ACCEPTED_RECEIPTS_INVALID")
    # Validate the complete work order before invoking any executor. A late
    # invalid dependency or orphan checkpoint must not leave earlier model
    # work or producer side effects partially executed.
    seen: set[str] = set()
    for task in tasks:
        if not isinstance(task, Mapping):
            raise ValueError("SOURCE_WORK_TASK_INVALID")
        identity = task.get("id")
        kind = task.get("kind")
        deps = task.get("depends_on")
        if (not isinstance(identity, str) or not identity
                or identity in seen or not isinstance(kind, str) or not kind
                or not isinstance(deps, list) or any(
                    not isinstance(dep, str) or dep not in seen for dep in deps
                ) or len(set(deps)) != len(deps)):
            raise ValueError("SOURCE_WORK_DEPENDENCY_CYCLE_OR_UNKNOWN")
        seen.add(identity)
    if set(saved) - seen:
        raise ValueError("SOURCE_WORK_ACCEPTED_TASK_UNKNOWN")

    for task in tasks:
        identity, kind, deps = task["id"], task["kind"], task["depends_on"]
        digest = hashlib.sha256(json.dumps({
            "task": task, "graph_source": {
                key: graph.get(key) for key in (
                    "behavior_id", "source_name", "required_java_type",
                    "original_source_quote", "source_requirement_id",
                    "available_source_record_refs", "inspected_receiver_types",
                    "binding", "verified_state_access_sha256",
                    "compiler_diagnostic", "rejected_source_expression",
                    "materialized_prerequisite_api_sha256",
                )
            },
            "dependencies": {dep: records[dep]["result_sha256"] for dep in deps},
        }, sort_keys=True, ensure_ascii=False, default=str).encode()).hexdigest()
        prior = saved.get(identity)
        expected_status = (
            "source_materialized" if kind == "runtime_producer" else "verified_abi")
        # The input/output hashes alone cannot defend an already-accepted
        # source-work receipt from field drift on checkpoint replay. Bind the
        # saved row's exact job ID, executor kind and stage to this graph task.
        expected_fields = {
            "task_id", "kind", "input_sha256", "result",
            "result_sha256", "status", "runtime_verified",
        }
        if (isinstance(prior, Mapping)
                and set(prior) == expected_fields
                and prior.get("task_id") == identity
                and prior.get("kind") == kind
                and prior.get("status") == expected_status
                and prior.get("input_sha256") == digest
                and prior.get("runtime_verified") is False
                and isinstance(prior.get("result"), Mapping)):
            check = hashlib.sha256(json.dumps(
                prior["result"], sort_keys=True, ensure_ascii=False, default=str
            ).encode()).hexdigest()
            if check == prior.get("result_sha256"):
                records[identity] = deepcopy(dict(prior))
                continue
        handler = executors.get(kind)
        if not callable(handler):
            raise SourceWorkExecutionBlocked(identity, "NO_EXECUTABLE_SOURCE_BACKEND")
        result = handler(deepcopy(dict(task)),
                         {dep: deepcopy(records[dep]["result"]) for dep in deps})
        if not isinstance(result, Mapping) or not result:
            raise SourceWorkExecutionBlocked(identity, "SOURCE_PRODUCER_NO_RESULT")
        status = "source_materialized" if kind == "runtime_producer" else "verified_abi"
        materialized = deepcopy(dict(result))
        records[identity] = {
            "task_id": identity, "kind": kind, "input_sha256": digest,
            "result": materialized,
            "result_sha256": hashlib.sha256(json.dumps(
                materialized, sort_keys=True, ensure_ascii=False,
                default=str).encode()).hexdigest(),
            "status": status, "runtime_verified": False,
        }
    return {
        "schema": "mmm/runtime-source-execution-v1",
        "graph": deepcopy(dict(graph)),
        "receipts": records,
        "last_result": deepcopy(records[tasks[-1]["id"]]["result"]),
        "runtime_verified": False,
    }


def verify_runtime_source_execution_receipt(plan: Mapping[str, Any], *,
                                             behavior_id: str,
                                             source_name: str) -> None:
    """Check the complete dependency execution, not a model's success flag.

    This runs the exact scheduler in REPLAY-ONLY mode. An invalid row cannot
    trigger new model authoring or be promoted to a producer receipt.
    """
    execution = plan.get("source_work_receipt")
    if (not isinstance(execution, Mapping)
            or execution.get("schema") != "mmm/runtime-source-execution-v1"
            or execution.get("runtime_verified") is not False):
        raise ValueError("SOURCE_WORK_EXECUTION_RECEIPT_REQUIRED")
    graph = execution.get("graph")
    receipts = execution.get("receipts")
    if (not isinstance(graph, Mapping) or not isinstance(receipts, Mapping)
            or graph.get("behavior_id") != behavior_id
            or graph.get("source_name") != source_name):
        raise ValueError("SOURCE_WORK_EXECUTION_OWNER_DRIFT")

    # This receipt is not a generic DAG. A runtime value must travel through
    # the exact occurrence -> producer -> consumer chain for this owner.
    # Self-consistent hashes of a detached terminal task cannot prove it.
    from .runtime_source_graph import pending_runtime_source_work
    expected_graph = pending_runtime_source_work(
        {"behavior_id": behavior_id, "requirement_id": graph.get("source_requirement_id"),
         "source_quote": graph.get("original_source_quote")},
        source_name, required_java_type=graph.get("required_java_type"),
        binding=graph.get("binding"), inspected_callback=(), source_record_refs=(),
    )
    if graph.get("tasks") != expected_graph["tasks"] or graph.get("runtime_verified") is not False:
        raise ValueError("SOURCE_WORK_EXECUTION_GRAPH_DRIFT")
    def do_not_run(task, dependencies):
        raise SourceWorkExecutionBlocked(task["id"], "REPLAY_SOURCE_RECEIPT_INVALID")

    try:
        validated = execute_source_work_dag(
            graph, {
                name: do_not_run for name in (
                    "occurrence_hook", "runtime_producer", "runtime_consumer")
            }, accepted=receipts)
    except (SourceWorkExecutionBlocked, ValueError) as exc:
        raise ValueError("SOURCE_WORK_EXECUTION_RECEIPT_INVALID") from exc
    # Authenticate every receipt and dependency before comparing semantics.
    # An altered result with a stale hash is a corrupt receipt, not merely
    # a disagreement between otherwise valid producer and consumer results.
    producer, consumer = (row["id"] for row in expected_graph["tasks"][1:])
    producer_result = receipts.get(producer)
    consumer_result = receipts.get(consumer)
    if (not isinstance(producer_result, Mapping)
            or not isinstance(consumer_result, Mapping)
            or producer_result.get("result") != consumer_result.get("result")):
        raise ValueError("SOURCE_WORK_EXECUTION_CONSUMER_DRIFT")
    if (validated["receipts"] != receipts
            or validated["last_result"] != execution.get("last_result")
            or validated["last_result"].get("expression") != plan.get("expression")
            or validated["last_result"].get("java_type") != plan.get("java_type")
            or validated["last_result"].get("source_symbol_refs")
               != plan.get("source_symbol_refs")
            or validated["last_result"].get("provenance") not in {
                "host_composed_inspected_source_unverified",
                "host_authored_checked_source_unverified",
                "host_authored_design_data_unverified",
            }):
        raise ValueError("SOURCE_WORK_EXECUTION_RECEIPT_MISMATCH")
    if plan.get("registered_tag_projection") != validated["last_result"].get("registered_tag_projection"):
        raise ValueError("REGISTERED_TAG_EXECUTION_RECEIPT_DRIFT")
    if (plan.get("clock_registry_projection") is not None
            or validated["last_result"].get("clock_registry_projection") is not None):
        from .runtime_registry_projection import verify_clock_registry_projection
        if validated["last_result"].get("clock_registry_projection") != plan.get("clock_registry_projection"):
            raise ValueError("CLOCK_REGISTRY_EXECUTION_RECEIPT_DRIFT")
        verify_clock_registry_projection(plan, graph=graph)
    if plan.get("provenance") == "host_authored_design_data_unverified":
        from .host_authored_data_producer import verify_design_source_receipt
        verify_design_source_receipt(
            plan,
            behavior_id=behavior_id, source_name=source_name,
            source_requirement_id=str(graph.get("source_requirement_id") or ""),
            original_source_quote=str(graph.get("original_source_quote") or ""),
        )
    if plan.get("source_formula_receipt") is not None:
        from .source_formula_producer import verify_formula_plan
        verify_formula_plan(plan, graph)
    # All ABI/provenance fields, including collection element types, must
    # survive replay. Checking only expression and return type let a later
    # consumer silently change its typed input contract.
    for key, value in validated["last_result"].items():
        if plan.get(key) != value or key not in plan:
            raise ValueError("SOURCE_WORK_EXECUTION_RECEIPT_MISMATCH: " + key)


def _inspected_chain_candidates(
    source_name: str, callback_params: Sequence[Mapping[str, Any]],
    symbols: Mapping[str, Any], required_java_type: str | None,
    *, inspected_planner=None,
) -> list[dict[str, Any]]:
    """Compile only unique, complete and *inspected* receiver-to-getter paths.

    A candidate is derived from the target symbols, not Java text proposed by
    the model. Constructor/static/effect calls and implicit casts are excluded.
    No path with a non-value terminal or a guessed return type is admitted.
    """
    from .host_rule_source_plan import RuntimeSourcePlanner
    from .source_runtime_values import _live_value
    from .runtime_source_graph import _receiver_owners

    params = [
        row for row in callback_params
        if isinstance(row, Mapping)
        and isinstance(row.get("name"), str)
        and isinstance(row.get("type"), str)
        and re.fullmatch(r"[A-Za-z_$][A-Za-z0-9_$]*", row["name"])
    ]
    if not params or not symbols:
        return []
    # The host already indexed the 872k-symbol Fabric classpath once for
    # callback selection. Reuse the same index here; rebuilding it for every
    # missing value is a large quadratic production cost.
    planner = (
        inspected_planner
        if isinstance(inspected_planner, RuntimeSourcePlanner)
        and inspected_planner.symbols is symbols
        else RuntimeSourcePlanner(symbols)
    )
    candidates: dict[str, dict[str, Any]] = {}
    for path in planner.plans(source_name, [row["type"] for row in params]):
        index, refs = path.get("input_index"), path.get("symbol_refs")
        if (type(index) is not int or index < 0 or index >= len(params)
                or not isinstance(refs, list) or len(refs) < 2
                or path.get("entity_owner")):
            continue
        current = params[index]["type"]
        expression = params[index]["name"]
        for ref in refs:
            row = symbols.get(ref)
            if not isinstance(row, Mapping):
                break
            kind = row.get("kind")
            name = row.get("name")
            owner = row.get("owner")
            if (kind not in {"METHOD", "FIELD"}
                    or not isinstance(name, str)
                    or not re.fullmatch(r"[A-Za-z_$][A-Za-z0-9_$]*", name)
                    or not isinstance(owner, str)
                    or owner not in _receiver_owners(current, symbols)
                    or not int(row.get("access") or 0) & 1
                    or row.get("static") is True
                    or int(row.get("access") or 0) & 8
                    or row.get("throws")
                    or kind == "METHOD" and row.get("parameters")
                    or not isinstance(row.get("return_type"), str)
                    or row["return_type"] == "void"
                    or name.startswith(("set", "add", "remove", "delete",
                                        "put", "clear", "update", "create"))):
                break
            expression += "." + name + ("()" if kind == "METHOD" else "")
            current = row["return_type"]
        else:
            if required_java_type is not None and current != required_java_type:
                continue
            try:
                plan = _live_value(
                    expression, source_name, params, symbols, required_java_type)
            except ValueError:
                continue
            candidates[expression] = {
                **plan, "source_symbol_refs": list(refs),
                "provenance": "host_composed_inspected_source_unverified",
                "runtime_verified": False,
            }
    return list(candidates.values())



def _materialized_prerequisite_source_candidates(
    source_name: str, declarations: Sequence[Mapping[str, Any]],
    required_java_type: str | None, *, callback_params=(), native_symbols=None,
) -> list[dict[str, Any]]:
    """Only exact, public static read accessors from materialized Java sources.

    Prerequisite Java files are not in the native Minecraft symbol index.
    This backend binds their real parsed declaration ABI; it never guesses a
    method from a model's label. Compiler and gameplay verification still apply.
    """
    from pathlib import PurePosixPath
    from .host_prerequisite_api import inspected_prerequisite_symbols
    from .host_rule_provenance import _canonical_words
    from .producer_port_graph import unique_callback_arguments

    wanted = _canonical_words(source_name)
    if not wanted:
        return []
    trusted = []
    for page in declarations:
        if not isinstance(page, Mapping):
            continue
        path, digest = page.get("path"), page.get("source_sha256")
        if (page.get("authority") != "materialized_prerequisite_declarations"
                or not isinstance(path, str)
                or not path.startswith(("src/main/java/", "src/client/java/"))
                or not path.endswith(".java")
                or ".." in PurePosixPath(path).parts
                or not isinstance(digest, str)
                or re.fullmatch(r"[0-9a-f]{64}", digest) is None):
            continue
        trusted.append(page)

    symbols = inspected_prerequisite_symbols(trusted)
    from collections import ChainMap
    type_symbols = ChainMap(symbols, native_symbols or {})
    options: dict[str, dict[str, Any]] = {}
    for ref, row in symbols.items():
        if (not isinstance(row, Mapping)
                or row.get("kind") != "METHOD"
                or row.get("provenance") != "materialized_prerequisite_declaration"
                or row.get("static") is not True
                or not int(row.get("access") or 0) & 1
                or not isinstance(row.get("parameters"), list)
                or row.get("throws")):
            continue
        owner, method, kind = (
            row.get("owner"), row.get("name"), row.get("return_type"))
        owner_record = symbols.get(owner)
        if (not isinstance(owner, str)
                or not isinstance(method, str)
                or not isinstance(kind, str)
                or not isinstance(owner_record, Mapping)
                or owner_record.get("kind") != "CLASS"
                or owner_record.get("provenance") != "materialized_prerequisite_declaration"
                or not re.fullmatch(r"[A-Za-z_$][A-Za-z0-9_.$]*", owner)
                or not re.fullmatch(r"(?:get|read|is|has)[A-Z][A-Za-z0-9_$]*", method)
                or _canonical_words(re.sub(r"^(?:get|read|is|has)(?=[A-Z])", "", method)) != wanted
                or kind == "void"
                or (required_java_type is not None
                    and kind != required_java_type)):
            continue
        indices = unique_callback_arguments(row["parameters"], callback_params, type_symbols)
        if indices is None:
            continue
        arguments = ", ".join(callback_params[i]["name"] for i in indices)
        expression = owner + "." + method + "(" + arguments + ")"
        options[expression] = {
            "java_type": kind, "expression": expression,
            "source_symbol_refs": [str(ref)],
            "provenance": "host_composed_inspected_source_unverified",
            "key_types": {}, "item_types": [], "runtime_verified": False,
        }
    return list(options.values())


def _canonical_state_producer_candidates(
    source_name: str, verified_state_access: Sequence[Mapping[str, Any]],
    required_java_type: str | None,
    *, callback_params=(), symbols=None, inspected_planner=None,
) -> list[dict[str, Any]]:
    """Bind a materialized state accessor to an actual scoped callback.

    A directly supplied ServerPlayer/ServerLevel has an identity the host
    can prove using the inspected API. Nullable membership and indirect
    receivers still require a guarded callback plan, not a guessed value.
    """
    from .host_typed_state_access import verified_state_accessor_symbols

    if not re.fullmatch(r"[A-Za-z_$][A-Za-z0-9_$]*", source_name):
        return []
    owners = {
        str(contract["owner"]): contract.get("state_owners", {})
        for contract in verified_state_access
        if isinstance(contract, Mapping)
        and isinstance(contract.get("owner"), str)
        and isinstance(contract.get("state_owners"), Mapping)
    }
    available = verified_state_accessor_symbols(verified_state_access)
    options = []
    for ref, row in available.items():
        if not (isinstance(row, Mapping) and row.get("kind") == "METHOD"
                and row.get("name") == "readState_" + source_name
                and isinstance(row.get("owner"), str)):
            continue
        owner = row["owner"]
        scope = owners.get(owner, {}).get(source_name)
        if required_java_type is not None and row["return_type"] != required_java_type:
            continue
        if scope in {"global", "server", "system"} and row.get("parameters") == []:
            expression = owner + "." + row["name"] + "()"
        elif scope in {"player", "world", "dimension"} and row.get("parameters") == ["java.util.Map"]:
            from .host_callback_state_context import _identity, _PLAYERS, _LEVELS
            from .construction_file_api_evidence import FileAPIEvidence
            if not symbols:
                continue
            types = _PLAYERS if scope == "player" else _LEVELS
            direct = [(item["type"], item["name"]) for item in callback_params
                      if item.get("type") in types and isinstance(item.get("name"), str)
                      and re.fullmatch(r"[A-Za-z_$][A-Za-z0-9_$]*", item["name"])]
            if len(direct) != 1:
                continue
            api = getattr(inspected_planner, "_mmm_state_identity_api", None)
            if api is None or api.symbols is not symbols:
                api = FileAPIEvidence(symbols, target_path="src/main/java/", owner=owner)
                if inspected_planner is not None:
                    from .host_rule_source_plan import RuntimeSourcePlanner
                    if isinstance(inspected_planner, RuntimeSourcePlanner):
                        inspected_planner._mmm_state_identity_api = api
            identity = _identity(api, direct, scope)
            if identity is None or identity[0] != direct[0][1]:
                continue
            receiver, getter = identity
            expression = (owner + "." + row["name"] + "(java.util.Map.of("
                          + json.dumps(scope) + ", " + receiver + "." + getter + "))")
        else:
            continue
        options.append({
            "java_type": row["return_type"],
            "expression": expression,
            "source_symbol_refs": [str(ref)],
            "provenance": "host_composed_inspected_source_unverified",
            "key_types": {}, "item_types": [],
            "runtime_verified": False,
        })
    return options


def _source_member_has_semantic_evidence(source_name, member, source_quote=""):
    """Require a matching source concept or original source-language evidence.

    Direct getter bindings use exact source words. Composite derived data may
    instead be grounded in independently supplied original requirement text
    (e.g. a phase map expressly derived from game clock observations). A
    method's mere presence in the JVM index is not such evidence.
    """
    from .host_rule_provenance import observation_words

    member_words = observation_words(member)
    wanted = observation_words(source_name)
    if wanted and wanted <= member_words:
        return True
    # Derived source material requires a DIRECTIONAL original-source
    # relation: the named result precedes an explicit source connector and
    # the complete inspected input concept follows it. One shared word in
    # a long feature quote is never enough to grant data ownership.
    # This is a conservative candidate filter, not runtime-behavior proof.
    quote = str(source_quote or "")
    if not wanted or not member_words:
        return False
    # Clock/tick/time is one typed observation domain, not an arbitrary
    # one-word substring match between different gameplay states.
    def normalize_clock(words):
        return {"time" if word in {"time", "clock", "tick", "ticks"}
                else word for word in words}
    wanted = normalize_clock(wanted)
    member_words = normalize_clock(member_words)
    import re
    links = list(re.finditer(
        r"(?i)\b(?:from|using|via|based\s+on|derived\s+from|"
        r"computed\s+from|sourced\s+from)\b|"
        r"(?:에서|기반으로|사용하여|활용하여)",
        quote,
    ))
    # A relationship belongs to ONE bounded original-source clause. Prior
    # code considered the entire quote preceding/following every connector,
    # so "hunger from food. weather from game time" falsely licensed a
    # game-time getter as a producer of hunger.
    for ordinal, link in enumerate(links):
        previous_link_end = links[ordinal - 1].end() if ordinal else 0
        next_link_start = (links[ordinal + 1].start()
                           if ordinal + 1 < len(links) else len(quote))
        before = quote[previous_link_end:link.start()]
        after = quote[link.end():next_link_start]
        # Punctuation or newline opens an independent source clause.
        # Semicolons and commas are treated as boundaries, not connective
        # evidence between unrelated game systems.
        before = re.split(r"[.;!?\n,]", before)[-1]
        after = re.split(r"[.;!?\n,]", after)[0]
        result_words = normalize_clock(observation_words(before))
        dependency_words = normalize_clock(observation_words(after))
        if wanted <= result_words and member_words <= dependency_words:
            return True
    return False


def _source_semantic_getters(source_name, inspected_getters, *, source_quote=""):
    return {
        key: row for key, row in inspected_getters.items()
        if _source_member_has_semantic_evidence(
            source_name, row.get("member"), source_quote)
    }


def _inspected_authorable_getters(
    callback_params: Sequence[Mapping[str, Any]],
    symbols: Mapping[str, Any], *, inspected_planner=None,
) -> dict[tuple[str, str], dict[str, str]]:
    """Find actual callable receiver reads available to the leaf author.

    The same host-checked evidence determines both whether live authoring is
    feasible and which getters the author may use. An optional design-data
    backend must not consume the source-authoring call when live ABI evidence
    already exists.
    """
    from .host_rule_source_plan import RuntimeSourcePlanner
    from .runtime_source_graph import _receiver_owners

    if not symbols:
        return {}
    planner = (
        inspected_planner
        if isinstance(inspected_planner, RuntimeSourcePlanner)
        and inspected_planner.symbols is symbols
        else RuntimeSourcePlanner(symbols)
    )
    api: dict[tuple[str, str], dict[str, str]] = {}
    for param in callback_params:
        if (not isinstance(param, Mapping)
                or not isinstance(param.get("name"), str)
                or not isinstance(param.get("type"), str)
                or not re.fullmatch(r"[A-Za-z_$][A-Za-z0-9_$]*", param["name"])):
            continue
        for owner in sorted(_receiver_owners(param["type"], symbols)):
            for ref, row in planner.members.get(owner, ()):
                name, output, access = (
                    row.get("name"), row.get("return_type"), row.get("access"))
                if (row.get("kind") != "METHOD"
                        or not isinstance(name, str)
                        or not re.fullmatch(r"[A-Za-z_$][A-Za-z0-9_$]*", name)
                        or not isinstance(output, str) or output == "void"
                        or not isinstance(access, int)
                        or not (access & 1) or (access & 8)
                        or row.get("static") is True
                        or row.get("parameters") not in (None, [], ())
                        or row.get("throws")
                        or name.startswith((
                            "set", "add", "remove", "delete", "put",
                            "clear", "update", "create", "getOrCreate", "getAnd",
                        ))):
                    continue
                api[(param["name"], str(ref))] = {
                    "receiver": param["name"], "member": name,
                    "return_type": output, "ref": str(ref),
                }
    return api


def _author_new_checked_producer(
    router, graph: Mapping[str, Any],
    callback_params: Sequence[Mapping[str, Any]], symbols: Mapping[str, Any],
    required_java_type: str | None, *, inspected_planner=None,
) -> dict[str, Any]:
    """Bounded leaf-code authoring backend for a previously absent producer.

    The model chooses typed operations and operand IDs, never Java text.
    Host checks every invoked runtime method against
    the inspected callback receiver ABI. The *real* Java compiler checks the
    final return type and source after the member is emitted. No expression
    without a live proven dependency can satisfy a missing producer.
    """
    from .host_rule_source_plan import RuntimeSourcePlanner
    from .java_region_parser import _parse, _text
    from .source_runtime_values import inspected_live_value_type
    from .runtime_source_graph import _receiver_owners
    from .fixed_template_generation import _validate_native_arguments

    params = [row for row in callback_params if isinstance(row, Mapping)
              and row.get("name") and row.get("type")]
    if not params or not symbols or router is None:
        raise SourceWorkExecutionBlocked(
            "runtime_producer", "SOURCE_AUTHOR_WITHOUT_VERIFIED_CALLBACK_ABI")
    planner = (inspected_planner
               if isinstance(inspected_planner, RuntimeSourcePlanner)
               and inspected_planner.symbols is symbols
               else RuntimeSourcePlanner(symbols))
    # Use the same checked getter set for feasibility and author context.
    # Never give the model the entire target API inventory.
    api = _source_semantic_getters(
        str(graph.get("source_name") or ""),
        _inspected_authorable_getters(
            params, symbols, inspected_planner=planner),
        source_quote=str(graph.get("original_source_quote") or ""),
    )
    if not api:
        raise SourceWorkExecutionBlocked(
            "runtime_producer", "SOURCE_AUTHOR_WITHOUT_INSPECTED_LIVE_READ")
    allowed_types = list(dict.fromkeys(
        [required_java_type] if required_java_type else [
            "boolean", "int", "long", "double", "java.lang.String",
            "java.util.Map", "java.util.List", "java.util.Set",
        ]
    ))
    schema = {
        "type": "object",
        "properties": {
            "java_type": {"type": "string", "enum": allowed_types},
        },
        "required": ["java_type"],
        "additionalProperties": False,
    }
    evidence = {
        "source_name": graph.get("source_name"),
        "original_source_quote": graph.get("original_source_quote"),
        "original_requirement_id": graph.get("source_requirement_id"),
        "required_java_type": required_java_type,
        "selected_callback_parameters": deepcopy(params),
        "inspected_getters": list(api.values())[:60],
        "source_record_refs": graph.get("available_source_record_refs"),
        "allowed_pure_constructors": ["java.util.Map.of",
                                       "java.util.List.of",
                                       "java.util.Set.of"],
        "compiler_diagnostic": graph.get("compiler_diagnostic") or "",
        "previous_rejected_expression": graph.get(
            "rejected_source_expression") or "",
    }

    def verify_expression(response):
        if not isinstance(response, Mapping):
            raise ValueError("SOURCE_AUTHOR_RESPONSE_NOT_OBJECT")
        expression, kind = response.get("expression"), response.get("java_type")
        if not isinstance(expression, str) or kind not in allowed_types:
            raise ValueError("SOURCE_AUTHOR_RESULT_TYPE_INVALID")
        if len(expression) > 2048 or not expression.strip():
            raise ValueError("SOURCE_AUTHOR_EXPRESSION_EMPTY_OR_UNBOUNDED")
        if (re.search(r"(?<![=!<>])=(?!=)|\+\+|--|->|::|;|[{}]", expression)
                or re.search(r"\b(new|class|import|throw|System|Runtime)\b",
                             expression)):
            raise ValueError("SOURCE_AUTHOR_IMPERATIVE_CODE_FORBIDDEN")
        raw, root = _parse("class MmmProducer {\n Object read() { return "
                           + expression + "; }\n}")
        if root.has_error:
            raise ValueError("SOURCE_AUTHOR_JAVA_EXPRESSION_INVALID")
        # Compiler-valid arithmetic may still invent gameplay thresholds.
        # A generated 1000L divisor is not a source fact unless 1000 occurs
        # in the actual original requirement. Zero and one are neutral
        # arithmetic identities; other numeric literals require source
        # evidence (or a separately materialized typed policy upstream).
        stated = str(graph.get("original_source_quote") or "")
        stated = re.sub(r"(?<=\d),(?=\d{3}(?:\D|$))", "", stated)
        from .host_rule_provenance import observation_words
        wanted_words = observation_words(graph.get("source_name") or "")
        # A numeral elsewhere in the user's feature is NOT a clock divisor.
        # Bind it to the original clause that names this source and its
        # inspected live observation. The model cannot borrow a reward
        # amount from another mechanic to invent timing arithmetic.
        stated_numbers: set[str] = set()
        for clause in re.split(r"[.;!?\n,]", stated):
            if (wanted_words
                    and wanted_words <= observation_words(clause)
                    and any(_source_member_has_semantic_evidence(
                        str(graph.get("source_name") or ""),
                        row.get("member"), clause,
                    ) for row in api.values())):
                stated_numbers.update(re.findall(
                    r"(?<![\w.])[0-9]+(?:\.[0-9]+)?(?![\w.])",
                    clause,
                ))
        seen: set[str] = set()
        visited = [root]
        live_refs: set[str] = set()
        standard = {
            ("java.util.Map", "of"),
            ("java.util.List", "of"),
            ("java.util.Set", "of"),
        }
        while visited:
            node = visited.pop()
            if node.type in {
                "decimal_integer_literal", "decimal_floating_point_literal",
                "hex_integer_literal", "binary_integer_literal",
                "octal_integer_literal", "hex_floating_point_literal",
            }:
                literal = _text(raw, node).replace("_", "").rstrip("lLfFdD")
                if (literal not in {"0", "1", "0.0", "1.0"}
                        and literal not in stated_numbers):
                    raise ValueError(
                        "SOURCE_AUTHOR_UNGROUNDED_NUMERIC_LITERAL: " + literal)
            if node.type == "method_invocation":
                receiver = node.child_by_field_name("object")
                method = node.child_by_field_name("name")
                if receiver is None or method is None:
                    raise ValueError("SOURCE_AUTHOR_UNBOUND_METHOD")
                receiver_text, method_name = (
                    _text(raw, receiver), _text(raw, method))
                if (receiver_text, method_name) in standard:
                    # Do not stamp a model-created immutable factory as a
                    # materialized producer when its actual Java invocation
                    # is already invalid (e.g. Map.of with an odd number of
                    # arguments). Check the standard factory ABI BEFORE
                    # replaying / publishing its source-work receipt.
                    arguments = node.child_by_field_name("arguments")
                    children = (
                        list(arguments.named_children)
                        if arguments is not None else []
                    )
                    if (receiver_text == "java.util.Map"
                            and method_name == "of"
                            and (len(children) % 2 or len(children) > 20)):
                        raise ValueError("SOURCE_AUTHOR_FACTORY_ARITY_INVALID")
                    duplicate_candidates = (
                        children[::2] if receiver_text == "java.util.Map"
                        else children if receiver_text == "java.util.Set"
                        else []
                    )
                    literal_values = [
                        _text(raw, item)
                        for item in duplicate_candidates
                        if item.type.endswith("_literal")
                    ]
                    if len(literal_values) != len(set(literal_values)):
                        raise ValueError("SOURCE_AUTHOR_FACTORY_DUPLICATE_CONSTANT")
                else:
                    invocation = _text(raw, node)
                    if invocation in seen:
                        visited.extend(node.named_children)
                        continue
                    seen.add(invocation)
                    # The host resolves each leaf of a receiver chain against
                    # the ACTUAL JVM symbol inventory. Unchecked static or
                    # fabricated methods cannot be treated as producers.
                    try:
                        result_type = inspected_live_value_type(
                            invocation, params, symbols)
                    except ValueError as exc:
                        raise ValueError(
                            "SOURCE_AUTHOR_UNINSPECTED_MEMBER: " + invocation
                        ) from exc
                    if result_type.startswith(
                            ("java.lang.reflect.", "java.lang.invoke.")):
                        raise ValueError("SOURCE_AUTHOR_REFLECTION_FORBIDDEN")
                    receiver_kind = next((
                        row["type"] for row in params
                        if receiver_text == row["name"]), None)
                    if receiver_kind is None:
                        try:
                            receiver_kind = inspected_live_value_type(
                                receiver_text, params, symbols)
                        except ValueError as exc:
                            raise ValueError(
                                "SOURCE_AUTHOR_UNVERIFIED_RECEIVER") from exc
                    method_refs = [
                        ref for owner in _receiver_owners(
                            receiver_kind, symbols)
                        for ref, row in planner.members.get(owner, ())
                        if row.get("kind") == "METHOD"
                        and row.get("name") == method_name
                        and row.get("return_type") == result_type
                        and not row.get("parameters")
                        and not row.get("throws")
                    ]
                    if not method_refs:
                        raise ValueError(
                            "SOURCE_AUTHOR_RUNTIME_MEMBER_NOT_INDEXED")
                    live_refs.update(str(ref) for ref in method_refs)
            if node.type in {"object_creation_expression", "assignment_expression",
                             "lambda_expression", "method_reference"}:
                raise ValueError("SOURCE_AUTHOR_SIDE_EFFECT_FORBIDDEN")
            visited.extend(node.named_children)
        if not live_refs:
            raise ValueError("SOURCE_AUTHOR_NO_LIVE_DATA_DEPENDENCY")
        # A host-inspected signature proves the call exists, not that its
        # returned datum has the intended semantics. Do not certify code that
        # manufactures an unrelated collection from arbitrary world getters.
        for symbol in live_refs:
            observed = symbols.get(symbol, {})
            if not _source_member_has_semantic_evidence(
                str(graph.get("source_name") or ""),
                str(observed.get("name") or ""),
                str(graph.get("original_source_quote") or ""),
            ):
                raise ValueError(
                    "SOURCE_AUTHOR_SEMANTIC_OWNER_UNVERIFIED: "
                    + str(graph.get("source_name") or "")
                    + " via " + str(symbol)
                )
        return {
            "java_type": kind, "expression": expression,
            "provenance": "host_authored_checked_source_unverified",
            "source_symbol_refs": sorted(live_refs),
            "key_types": {}, "item_types": [],
            "runtime_verified": False,
        }

    # One atomic source expression, never an unbounded retry of the same
    # source guess. The journal only accepts the validated source expression.
    import hashlib as _hashlib
    task_id = _hashlib.sha256((
        str(graph.get("behavior_id")) + "\0" + str(graph.get("source_name"))
        + "\0" + str(graph.get("compiler_diagnostic") or "")
        + "\0" + str(graph.get("rejected_source_expression") or "")
    ).encode()).hexdigest()[:16]
    messages = [
        {"role": "system", "content": (
            "Implement exactly one typed READ expression for a new runtime "
            "producer using inspected callback getters and pure Java value "
            "construction. Do not invent Java APIs or runtime inputs, and do "
            "not use literals alone in place of a changing source. This is "
            "one leaf of a host-owned dependency scheduler, not a full mod."
        )},
        {"role": "user", "content": json.dumps(
            evidence, ensure_ascii=False, sort_keys=True, default=str)},
    ]
    from .construction_journal import JournaledConstructionRouter
    def checked_type(value):
        return _validate_native_arguments(value, schema)["java_type"]
    if len(allowed_types) == 1:
        kind = allowed_types[0]
    elif isinstance(router, JournaledConstructionRouter):
        kind = router.generate_validated_structured_data(
            "coder", messages, data_name="runtime_producer_type_" + task_id,
            parameters=schema, validate=checked_type)
    else:
        kind = checked_type(router.generate_structured_data(
            "coder", messages, data_name="runtime_producer_type_" + task_id,
            parameters=schema))
    from .host_typed_callback import compile_standalone_value
    expression = compile_standalone_value(
        router, messages, symbols=symbols, parameters=params,
        java_type=kind, data_name="runtime_producer_graph_" + task_id,
        purpose="Produce the live value " + str(graph.get("source_name") or "")
                + " using the original requirement: " + str(graph.get("original_source_quote") or ""),
        validate=lambda expression: verify_expression(
            {"expression": expression, "java_type": kind}),
        target_path=graph.get("target_path"),
    )
    return verify_expression({"expression": expression, "java_type": kind})


def execute_missing_runtime_producer(
    graph: Mapping[str, Any], *,
    callback_params: Sequence[Mapping[str, Any]],
    symbols: Mapping[str, Any],
    verified_state_access: Sequence[Mapping[str, Any]] = (),
    materialized_prerequisite_api: Sequence[Mapping[str, Any]] = (),
    inspected_planner=None, router=None, allow_source_authoring: bool = False,
    accepted: Mapping[str, Any] | None = None,
    behavior: Mapping[str, Any] | None = None,
    source_records: Sequence[Mapping[str, Any]] = (),
    allow_design_data: bool = False,
    shared_plan: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Actually materialize a Java producer from inspected receiver chains.

    This runs the DAG rather than merely reporting it. The caller emits its
    resulting expression as a *real Java method*, and the existing compiler,
    source-wire verifier and runtime gate must accept the resulting module.
    If the code cannot be derived, this stage is genuinely blocked and the
    caller keeps its original source-work graph for another authoring backend.
    """
    name = graph.get("source_name")
    requirement = graph.get("required_java_type")
    if not isinstance(name, str) or not name:
        raise ValueError("SOURCE_WORK_NAME_REQUIRED")
    # An external caller or replay must not authorize immutable data just by
    # setting allow_design_data=True. Recompute the exact original-source
    # authority at the FINAL producer boundary, not only at plan setup.
    if allow_design_data:
        from .runtime_source_authority import explicitly_owned_design_data
        allow_design_data = (
            isinstance(behavior, Mapping)
            and explicitly_owned_design_data(
                behavior, name, graph.get("binding"), source_records)
        )

    def exact_design_data_owner() -> bool:
        """Resolve an unmaterialized data work item from its actual owner.

        A canonical, same-feature data-resource declaration is stronger
        evidence of a *design-data* producer than an unrelated world getter.
        Prefer explicit value identity; a single same-owner resource is also
        unambiguous. Multiple different resources without an exact identity
        still require semantic classification instead of arbitrary selection.
        """
        if not isinstance(behavior, Mapping):
            return False
        requirement_id = str(behavior.get("requirement_id") or "")
        if not requirement_id:
            return False
        candidates = [
            entry["record"]
            for entry in source_records
            if isinstance(entry, Mapping)
            and isinstance(entry.get("record"), Mapping)
            and str(entry.get("record_ref") or "").startswith(
                "resources_and_ui.data_resources[")
            and entry["record"].get("source_requirement_id")
                == requirement_id
        ]
        if not candidates:
            return False
        exact = [
            row for row in candidates
            if row.get("source_value_name") == name
        ]
        if len(exact) > 1:
            raise SourceWorkExecutionBlocked(
                "runtime_producer", "DESIGN_DATA_EXACT_SOURCE_OWNER_AMBIGUOUS")
        # Merely sharing a requirement ID or being the only resource in a
        # worksheet does not prove that this data record produces THIS value.
        # Without a named source owner, require a separate semantic decision.
        return len(exact) == 1

    def verified_hook(task, _dependencies):
        # An inspected no-argument callback is a real ABI. Distinguish it
        # from missing or changed callback metadata.
        if (not isinstance(callback_params, (list, tuple))
                or any(not isinstance(row, Mapping)
                       or not isinstance(row.get("type"), str)
                       or not isinstance(row.get("name"), str)
                       or not re.fullmatch(r"[A-Za-z_$][A-Za-z0-9_$]*", row["name"])
                       for row in callback_params)
                or len({row["name"] for row in callback_params}) != len(callback_params)
                or [row["type"] for row in callback_params] != graph.get("inspected_receiver_types")):
            raise SourceWorkExecutionBlocked(
                task["id"], "OCCURRENCE_CALLBACK_ABI_NOT_SELECTED")
        return {"callback_params": deepcopy(list(callback_params))}

    def author_checked_java_producer(task, _dependencies):
        # A compiler-rejected expression cannot be admitted again as a new
        # implementation. Keep all actual source/type checks; choose another
        # inspected path or author a genuinely new expression for this value.
        rejected = graph.get("rejected_source_expression") or ""
        repeated_rejected_expression = False

        def fresh(rows):
            nonlocal repeated_rejected_expression
            candidates = []
            for row in rows:
                if rejected and row.get("expression") == rejected:
                    repeated_rejected_expression = True
                else:
                    candidates.append(row)
            return candidates
        options = fresh([
            *_inspected_chain_candidates(
                name, callback_params, symbols, requirement,
                inspected_planner=inspected_planner),
            *_canonical_state_producer_candidates(
                name, verified_state_access, requirement,
                callback_params=callback_params, symbols=symbols,
                inspected_planner=inspected_planner),
            *_materialized_prerequisite_source_candidates(
                name, materialized_prerequisite_api, requirement,
                callback_params=callback_params, native_symbols=symbols),
        ])
        binding = graph.get("binding") or {}
        if binding.get("semantic_status") == "host_clock_epoch":
            from .clock_owned_state import clock_epoch_getter, clock_epoch_port
            state_name = binding.get("clock_state_name")
            if not isinstance(state_name, str) or name != clock_epoch_port(state_name):
                raise SourceWorkExecutionBlocked(task["id"], "CLOCK_EPOCH_IDENTITY_DRIFT")
            suffix = ".AuthoredStateLifecycle." + clock_epoch_getter(state_name) + "()"
            exact = [row for row in options if row.get("java_type") == "long"
                     and row.get("expression", "").endswith(suffix)]
            if len(exact) != 1:
                raise SourceWorkExecutionBlocked(task["id"], "CLOCK_EPOCH_PRODUCER_REQUIRED")
            return exact[0]
        if not options and isinstance(behavior, Mapping):
            from .runtime_callback_item import interaction_held_item_id
            from .runtime_command_item import command_held_item
            from .runtime_native_projection import (
                inventory_contents_snapshot, inventory_ingredient_snapshot, target_tile_snapshot,
            )
            observed = target_tile_snapshot(
                behavior, name, callback_params, symbols, requirement, inspected_planner)
            if observed is None:
                observed = inventory_ingredient_snapshot(
                    behavior, name, callback_params, symbols, source_records,
                    requirement, inspected_planner)
            if observed is None:
                observed = inventory_contents_snapshot(
                    behavior, name, callback_params, symbols, requirement, inspected_planner)
            if observed is None:
                observed = interaction_held_item_id(
                    behavior, name, callback_params, symbols, requirement, inspected_planner)
            if observed is None:
                observed = command_held_item(
                    behavior, name, callback_params, symbols, requirement, inspected_planner)
            if observed is not None:
                options = fresh([observed])
        pinned = graph.get("binding")
        pinned_ref = pinned.get("verified_symbol_ref") if isinstance(pinned, Mapping) else None
        if pinned_ref is not None:
            # An explicit owner is not a request to invent a new one.
            # Check before any alternative authoring or projection can run.
            if not isinstance(pinned_ref, str) or not pinned_ref:
                raise SourceWorkExecutionBlocked(task["id"], "VERIFIED_SOURCE_SYMBOL_REF_INVALID")
            options = [row for row in options if pinned_ref in row.get("source_symbol_refs", ())]
            if not options:
                raise SourceWorkExecutionBlocked(task["id"], "VERIFIED_SOURCE_SYMBOL_REF_NOT_USED")
        if allow_source_authoring and shared_plan is not None and pinned_ref is None and not rejected:
            from .runtime_shared_level_source import rebind_level_source
            rebound = rebind_level_source(shared_plan, graph, callback_params, symbols)
            if rebound is not None:
                return rebound
        if (allow_source_authoring and shared_plan is not None
                and pinned_ref is None and not rejected
                and ("clock_registry_projection" in shared_plan
                     or (allow_design_data and "design_source_receipt" in shared_plan))):
            from .host_authored_data_producer import rebind_requirement_design_data
            from .runtime_registry_projection import try_clock_registry_projection
            origin = (shared_plan.get("source_work_receipt") or {}).get("graph") or {}
            old_name = origin.get("source_name")
            old_binding = origin.get("binding")
            new_binding = graph.get("binding")
            alias = (old_name != name and allow_design_data
                     and "design_source_receipt" in shared_plan
                     and all(row is None or (
                         isinstance(row, Mapping)
                         and row.get("binding") == "world_state"
                         and row.get("semantic_status") == "host_classified_unbound_read"
                         and not row.get("verified_symbol_ref")
                     ) for row in (old_binding, new_binding)))
            if (origin.get("source_requirement_id") != graph.get("source_requirement_id")
                    or (old_binding != new_binding and not alias)
                    or (old_name != name and not alias)
                    or (requirement is not None and shared_plan.get("java_type") != requirement)):
                raise ValueError("SOURCE_WORK_SHARED_PRODUCER_IDENTITY_DRIFT")
            verify_runtime_source_execution_receipt(
                shared_plan, behavior_id=origin.get("behavior_id"), source_name=old_name)
            if allow_design_data and "design_source_receipt" in shared_plan:
                return rebind_requirement_design_data(
                    shared_plan, behavior=behavior, source_name=name, source_records=source_records)
            if "clock_registry_projection" in shared_plan:
                projection = try_clock_registry_projection(
                    router, graph=graph, behavior=behavior,
                    callback_params=callback_params, symbols=symbols,
                    source_records=source_records, materialized_prerequisite_api=materialized_prerequisite_api,
                    inspected_planner=inspected_planner, shared_plan=shared_plan)
                if projection is not None:
                    return projection
                raise SourceWorkExecutionBlocked(
                    task["id"], "SHARED_REGISTRY_POLICY_CLOCK_UNAVAILABLE")
        if allow_source_authoring and allow_design_data and not rejected and pinned_ref is None:
            from .runtime_source_authority import resolve_owned_design_data_resource
            from .host_authored_data_producer import produce_requirement_design_data
            table_owner = resolve_owned_design_data_resource(behavior, name, graph.get("binding"), source_records)
            from .runtime_data_record_views import data_record_view
            if (table_owner and (table_owner["record"].get("runtime_conversion_table")
                                 or data_record_view(name, table_owner["record"],
                                                     table_owner["record_ref"]) is not None)
                    and requirement in (None, "java.util.Map", "java.util.List")):
                return produce_requirement_design_data(
                    router, behavior=behavior, source_name=name,
                    required_java_type=requirement, source_records=source_records)
        if not options and allow_source_authoring:
            # A formula is a new executable producer, not an existing API
            # whose name happens to resemble the output. Resolve each exact
            # dependency against actual inspected/native or materialized APIs.
            from .source_formula_producer import try_compile_formula
            from .runtime_source_graph import unique_inspected_runtime_read

            def leaf(source):
                native = unique_inspected_runtime_read(source, callback_params, symbols)
                available = ([
                    {**native, "source_symbol_refs": [native["source_symbol_ref"]]}
                ] if native is not None else []) + [
                    *_inspected_chain_candidates(
                        source, callback_params, symbols, None,
                        inspected_planner=inspected_planner),
                    *_canonical_state_producer_candidates(
                        source, verified_state_access, None,
                        callback_params=callback_params, symbols=symbols,
                        inspected_planner=inspected_planner),
                    *_materialized_prerequisite_source_candidates(
                        source, materialized_prerequisite_api, None,
                        callback_params=callback_params, native_symbols=symbols),
                ]
                unique = {(row["expression"], row["java_type"]): row for row in available}
                return next(iter(unique.values())) if len(unique) == 1 else None

            try:
                formula = try_compile_formula(graph=graph, behavior=behavior,
                    source_records=source_records, leaf_resolver=leaf)
            except ValueError as exc:
                raise SourceWorkExecutionBlocked(task["id"], str(exc)) from exc
            if formula is not None:
                options = fresh([formula])
        if not options and allow_source_authoring:
            # A provisional read-only value may require NEW gameplay data,
            # not another guessed Minecraft getter. The model chooses one
            # bounded source WORK class; the host enforces ABI ownership and
            # the Java compiler for both paths.
            # A general-purpose world receiver with 40 unrelated getters is
            # not a live source for every missing design variable. Prefer the
            # real design-data producer when no getter can prove the source
            # concept, instead of fabricating a Set/Map using unrelated facts.
            semantic_live = _source_semantic_getters(
                name, _inspected_authorable_getters(
                    callback_params, symbols,
                    inspected_planner=inspected_planner),
                source_quote=str(graph.get("original_source_quote") or ""),
            )
            # A new mod-owned registry may have no native Minecraft getter.
            # Materialize its actual time-dependent read from existing Java
            # registry members and a checked callback clock before falling
            # back to the native-only expression author. No constant fallback.
            if not semantic_live and pinned_ref is None:
                from .runtime_registry_tags import try_registered_tags
                tags = try_registered_tags(
                    graph=graph, behavior=behavior, source_records=source_records,
                    materialized_prerequisite_api=materialized_prerequisite_api)
                if tags is not None and fresh([tags]):
                    return tags
            if not semantic_live:
                from .runtime_registry_projection import try_clock_registry_projection
                projected = try_clock_registry_projection(
                    router, graph=graph, behavior=behavior,
                    callback_params=callback_params, symbols=symbols,
                    source_records=source_records,
                    materialized_prerequisite_api=materialized_prerequisite_api,
                    inspected_planner=inspected_planner)
                if projected is not None and fresh([projected]):
                    return projected
            # Source ownership is NOT a type. When a same-feature data
            # worksheet is present but its exact source identity and Java ABI
            # are absent, establish a producer contract FIRST. This prevents
            # the model from choosing "string" and then emitting an entire
            # unrelated nested calendar/registry into that scalar.
            contract = None
            if (allow_design_data and requirement is None
                    and isinstance(behavior, Mapping)):
                # The absence of a worksheet data row is not license to let
                # the model pick an arbitrary root during value authoring.
                # Establish the same typed source contract for every
                # provisional read-only owner, with or without resource rows.
                from .runtime_source_contract_authoring import (
                    choose_untyped_source_contract,
                )
                contract = choose_untyped_source_contract(
                    router, behavior=behavior, source_name=name,
                    source_records=source_records,
                    has_live_api=bool(semantic_live),
                )
            effective_type = requirement
            if contract is not None:
                effective_type = contract["java_type"]
                mode = ("live_derived" if contract["format"] == "live_derived"
                        else "new_readonly_design_data")
            else:
                mode = (
                    "new_readonly_design_data"
                    if allow_design_data and (
                        exact_design_data_owner() or not semantic_live)
                    else "live_derived"
                )
            # Exact owned design resources have precedence. Otherwise,
            # a real callable live receiver is stronger evidence than the
            # merely optional ability to invent read-only design data. Only
            # classify when no viable inspected live read is available.
            if (contract is None
                    and allow_design_data
                    and mode != "new_readonly_design_data"
                    and not _inspected_authorable_getters(
                        callback_params, symbols,
                        inspected_planner=inspected_planner)):
                if not isinstance(behavior, Mapping):
                    raise SourceWorkExecutionBlocked(
                        task["id"], "DESIGN_DATA_OWNER_REQUIRED")
                from .fixed_template_generation import _validate_native_arguments
                strategy_schema = {
                    "type": "object",
                    "properties": {"producer": {
                        "type": "string",
                        "enum": ["live_derived", "new_readonly_design_data"],
                    }},
                    "required": ["producer"],
                    "additionalProperties": False,
                }
                try:
                    strategy = router.generate_structured_data(
                        "coder", [
                            {"role": "system", "content": (
                                "Choose an executable source-production class. "
                                "new_readonly_design_data authors a NEW, unverified "
                                "configuration from the original creative design "
                                "requirement; live_derived reads the actual changing "
                                "world via checked Java APIs. Never claim that a "
                                "new design table is native Minecraft state."
                            )},
                            {"role": "user", "content": json.dumps({
                                "original_source_quote": graph.get(
                                    "original_source_quote"),
                                "behavior_intent": behavior.get("intent"),
                                "behavior_effect": behavior.get("effects"),
                                "source_name": name,
                                "required_java_type": requirement,
                                "inspected_callback_parameters": list(callback_params),
                                "data_resource_refs": [
                                    entry.get("record_ref")
                                    for entry in source_records
                                    if isinstance(entry, Mapping)
                                    and str(entry.get("record_ref") or "").startswith(
                                        "resources_and_ui.data_resources[")
                                ],
                            }, sort_keys=True, ensure_ascii=False, default=str)},
                        ],
                        data_name="runtime_producer_source_class_" +
                        str(task["id"]).partition(":")[2],
                        parameters=strategy_schema,
                    )
                    mode = _validate_native_arguments(
                        strategy, strategy_schema)["producer"]
                except (ValueError, RuntimeError) as exc:
                    raise SourceWorkExecutionBlocked(
                        task["id"], "SOURCE_PRODUCER_CLASSIFICATION_FAILED: "
                        + str(exc)[:240]) from exc
            try:
                if mode == "new_readonly_design_data":
                    from .host_authored_data_producer import (
                        produce_requirement_design_data,
                        produce_requirement_cyclic_schedule,
                    )
                    if (contract is not None
                            and contract["format"] == "cyclic_tick_schedule"):
                        # A cyclic table is a policy, not a clock. Before
                        # publishing any table require a real inspected long
                        # clock on this callback, to be wired as its separate
                        # dependency by the first-pass composer.
                        from .runtime_registry_projection import resolve_inspected_clock
                        if resolve_inspected_clock(callback_params, symbols, inspected_planner) is None:
                            raise SourceWorkExecutionBlocked(
                                task["id"], "SOURCE_CYCLIC_CLOCK_PRODUCER_UNAVAILABLE",
                            )
                        options = [produce_requirement_cyclic_schedule(
                            router, behavior=behavior,
                            source_name=name, source_records=source_records,
                        )]
                    else:
                        options = [produce_requirement_design_data(
                            router, behavior=behavior,
                            source_name=name,
                            required_java_type=effective_type,
                            source_records=source_records)]
                else:
                    options = [_author_new_checked_producer(
                        router, graph, callback_params, symbols, effective_type,
                        inspected_planner=inspected_planner)]
            except (ValueError, RuntimeError) as exc:
                raise SourceWorkExecutionBlocked(
                    task["id"], "SOURCE_AUTHORING_FAILED: "
                    + str(exc)[:240]) from exc
        options = fresh(options)
        if not options:
            # Preserve the blocked DAG, but distinguish a repeated rejected
            # implementation from the absence of any materializable producer.
            reason = (
                "SOURCE_RUNTIME_REPAIR_NO_SEMANTIC_PROGRESS"
                if repeated_rejected_expression
                else "INSPECTED_PRODUCER_PATH_NOT_MATERIALIZABLE"
            )
            raise SourceWorkExecutionBlocked(task["id"], reason)
        pinned = graph.get("binding")
        pinned_ref = (pinned.get("verified_symbol_ref")
                      if isinstance(pinned, Mapping) else None)
        if pinned_ref is not None:
            if not isinstance(pinned_ref, str) or not pinned_ref:
                raise SourceWorkExecutionBlocked(
                    task["id"], "VERIFIED_SOURCE_SYMBOL_REF_INVALID")
            options = [row for row in options
                       if pinned_ref in row.get("source_symbol_refs", ())]
            if not options:
                raise SourceWorkExecutionBlocked(
                    task["id"], "VERIFIED_SOURCE_SYMBOL_REF_NOT_USED")
        if len(options) != 1:
            raise SourceWorkExecutionBlocked(
                task["id"], "INSPECTED_PRODUCER_PATH_AMBIGUOUS")
        return options[0]

    def wire_consumer(task, dependencies):
        producer = next((row for row in dependencies.values()
                         if isinstance(row, Mapping)
                         and row.get("source_symbol_refs")), None)
        if producer is None:
            raise SourceWorkExecutionBlocked(task["id"], "PRODUCER_NOT_MATERIALIZED")
        # Return the exact method-body expression. The first-pass composer
        # generates the signature and dispatch, and javac validates it.
        return dict(producer)

    return execute_source_work_dag(
        graph, {
            "occurrence_hook": verified_hook,
            "runtime_producer": author_checked_java_producer,
            "runtime_consumer": wire_consumer,
        }, accepted=accepted,
    )
