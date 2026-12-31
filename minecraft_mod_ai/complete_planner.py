from __future__ import annotations

import hashlib
import json
import uuid
from collections.abc import Mapping, Sequence
from copy import deepcopy
from dataclasses import asdict, replace
from .platform_backend_contract import deterministic_backend_capabilities
from pathlib import Path
from typing import Any

from .authored_content_contract import content_owned_refs, content_request_catalog
from .authored_plan import AuthoredPlan
from .complete_spec import CompleteProposal
from .model_router import ModelRouter
from .planner_trace_artifacts import repository_revision
from .planner_checkpoint import PlannerCheckpoint
from .root_cause_trace import emit_root_cause, trace_scope


def _serialize_content_design(value: Mapping[str, Any]) -> dict[str, Any]:
    """Persist the canonical content graph without leaking runtime dataclass objects."""

    result: dict[str, Any] = {}
    for key, item in value.items():
        if key == "modules":
            result[key] = [
                {
                    "module_id": module.module_id,
                    "kind": module.kind,
                    "config": deepcopy(module.config),
                    "depends_on": list(module.depends_on),
                    "required_gates": list(module.required_gates),
                }
                for module in item
            ]
        elif key == "assets":
            result[key] = [asdict(asset) for asset in item]
        elif key == "_implementation_facts":
            result[key] = [fact.to_dict() for fact in item]
        else:
            result[key] = deepcopy(item)
    return result


def prepare_production_actions(router, sections, request_scope, *, budget=None,
                               minecraft_version="", requested_prompt=""):
    from .typed_action_authoring import (
        preflight_state_guard_semantics, preflight_ui_action_effects,
        preflight_ui_action_source_abi, promote_action_sections,
    )
    from .typed_host_capabilities import typed_host_capability_contracts
    from .source_ui_planning import validated_deferred_ui_interactions, production_checking_sections

    identifiers = {row["requirement_id"] for row in request_scope.get("requirements", ())}
    # A physical screen-open occurrence and a subsequent submitted
    # transaction have different actors, inputs and execution boundaries.
    # Separate them before assigning runtime owners or authoring Typed IR.
    if identifiers and str(minecraft_version) == "26.2":
        from .source_interaction_partition import partition_interactions
        sections = partition_interactions(router, sections, identifiers, budget=budget)
    from .source_interaction_partition import validate_partition_rows
    validate_partition_rows(sections.get("resources_and_ui", {}).get("specification", {}).get("interactions", ()))
    from .state_source_draft_repair import repair_source_state_drafts
    sections = repair_source_state_drafts(sections, request_scope)
    validated_deferred_ui_interactions(sections, request_scope)
    checking = production_checking_sections(sections, enabled=bool(identifiers))
    from .state_identity_repair import repair_state_identity_mutations
    sections = repair_state_identity_mutations(
        router, sections, checking, request_scope,
        requested_prompt=requested_prompt, budget=budget,
    )
    checking = production_checking_sections(sections, enabled=bool(identifiers))
    preflight_state_guard_semantics(checking)
    preflight_ui_action_effects(checking, strict_source=True)
    result = promote_action_sections(router, sections, budget=budget,
        minecraft_version=minecraft_version, requested_prompt=requested_prompt)
    checking = production_checking_sections(result, enabled=bool(identifiers))
    preflight_state_guard_semantics(checking)
    preflight_ui_action_effects(checking, strict_source=True)
    preflight_ui_action_source_abi(result, typed_host_capability_contracts())
    return result


class CompleteGameDesignPlanner:
    """Write a design freely; compile executable contracts only for production."""

    def __init__(
        self,
        router: ModelRouter,
        *,
        adapter: Any = None,
        deterministic_module_kinds: Sequence[str] | frozenset[str] | None = None,
    ) -> None:
        self.planning_recovery_archive: Path | None = None
        self.active_planning_checkpoint: Path | None = None
        self.active_production_checkpoint: Path | None = None
        self.production_recovery_archive: Path | None = None
        self.router = router
        self.adapter = adapter
        self.deterministic_module_kinds = (
            frozenset(str(k).strip() for k in deterministic_module_kinds if str(k).strip())
            if deterministic_module_kinds is not None
            else None
        )

    def plan(
        self,
        prompt: str,
        *,
        media_paths: Sequence[str | Path] = (),
        existing_input_sha256: str = "",
        adapter: Any = None,
        deterministic_module_kinds: Sequence[str] | frozenset[str] | None = None,
    ) -> AuthoredPlan:
        """Write the design itself; no schema, critic, evidence or production gate."""
        from .authored_structured_design import render_structured_sections
        from .planner_budget import PlannerBudget

        # Every planner loop is host-bounded at its own structural boundary.
        # Keep one ledger for accounting, but do not impose a second unrelated
        # global call ceiling across later typed-plan stages.
        budget = PlannerBudget()
        target_adapter = adapter or self.adapter or getattr(
            self.router, "_mmm_target_adapter", None,
        )
        target_version = str(
            getattr(target_adapter, "minecraft_version", "") or ""
        ).strip()
        target_loader = str(
            getattr(target_adapter, "loader", "") or ""
        ).strip()
        try:
            role_config = self.router.registry.role(self.router.profile, "planner")
            planner_model_id = str(getattr(role_config, "model_id", "") or "")
        except (AttributeError, KeyError, ValueError, TypeError):
            planner_model_id = str(getattr(self.router, "profile", "") or "")
        self.active_planning_checkpoint = None
        checkpoint = PlannerCheckpoint(
            recovery_archive=self.planning_recovery_archive,
            prompt=prompt,
            media_paths=media_paths,
            existing_input_sha256=existing_input_sha256,
            model_id=planner_model_id,
            target_version=target_version,
            target_loader=target_loader,
            source_revision=str(repository_revision().get("git_commit", "")),
        )
        self.active_planning_checkpoint = checkpoint.path if checkpoint.enabled else None
        self.planning_recovery_archive = None
        from .request_scope import request_scope_context
        from .request_structured_design import load_or_author_reviewed_design
        request_scope, structured_sections, restored_sections = load_or_author_reviewed_design(
            self.router, prompt, media_paths=media_paths, budget=budget, checkpoint=checkpoint)

        print("PLANNER_STAGE_COST: " + json.dumps({
            "stage": "author_design",
            "model_calls": budget.call_count,
            "breakdown": dict(sorted(budget.stage_counts.items())),
            "restored_checkpoint": restored_sections,
        }, ensure_ascii=False), flush=True)

        text = request_scope_context(request_scope).strip() + "\n\n" + render_structured_sections(structured_sections)
        return AuthoredPlan(
            requested_prompt=prompt,
            text=text,
            existing_input_sha256=existing_input_sha256,
            media_paths=tuple(str(path) for path in media_paths),
            structured_sections=structured_sections,
            content_design={},
            request_scope=request_scope,
        )

    def _production_target_adapter(self):
        adapter = self.adapter or getattr(self.router, "_mmm_target_adapter", None)
        if adapter is not None:
            return adapter
        for mode in ("requested", "existing"):
            version = getattr(self.router, f"_mmm_{mode}_minecraft_version", None)
            loader = getattr(self.router, f"_mmm_{mode}_loader", None)
            if version and loader:
                from .platform_catalog import adapter_for_target

                return adapter_for_target(str(version), str(loader))
        return None

    def _author_for_production(self, plan: AuthoredPlan) -> AuthoredPlan:
        """Use the saved design to author executable code directly.

        Do not gate creation of the user-facing plan on availability of a
        specific state, currency, gameplay capability or Java backend.
        """
        from .planner_operation import planner_operation
        from .planner_budget import PlannerBudget
        from .authored_structured_design import (
            render_structured_sections,
        )
        from .typed_host_capabilities import typed_host_capability_contracts
        from .typed_plan_ir import validate_typed_host_capability_contracts
        from .typed_plan_authoring import author_typed_plan_ir

        prompt = plan.requested_prompt
        media_paths = plan.media_paths
        existing_input_sha256 = plan.existing_input_sha256
        from .structured_state_runtime import canonicalize_boolean_context_keywords

        # Saved model-generated state IR may encode the literal true/false
        # as illegal Java context identifiers. Migrate only these reserved
        # keywords before the expensive content graph and typed compilation.
        # Other undeclared input references are never guessed or rewritten.
        structured_sections = canonicalize_boolean_context_keywords(
            plan.structured_sections
        )
        # Review an authored transfer only if that worksheet concern is active.
        # A source-grounded, schema-constrained semantic decision distinguishes
        # an accidental worksheet row from an actual lifecycle state transfer.
        # This applies identically to every user request: no prompt keyword
        # lists, hard-coded gameplay examples, or dropping source obligations.
        from .persistence_transfer_semantics import resolve_transfer_obligations
        structured_sections, transfer_adjudications = resolve_transfer_obligations(
            self.router, structured_sections,
            {**plan.request_scope, "requested_prompt": prompt},
        )
        # Vague asset packages authored by the model are not themselves
        # evidence that the user requested custom artwork. Adjudicate them
        # from verified original source spans before the costly content graph;
        # preserve all concrete texture/model/sound records and source-required
        # independent assets for a genuine producer.
        from .asset_requirement_semantics import resolve_auxiliary_asset_bundles
        structured_sections, asset_adjudications = resolve_auxiliary_asset_bundles(
            self.router, structured_sections,
            {**plan.request_scope, "requested_prompt": prompt},
            media_paths=tuple(str(path) for path in media_paths),
        )
        from .request_scope import request_scope_context

        request_scope = plan.request_scope
        prior_content_design = dict(plan.content_design or {})
        for stale in ("_host_source_reuse", "_pre_design_source_handoff",
                      "_requested_curseforge_dependencies", "repository_candidates"):
            prior_content_design.pop(stale, None)
        budget = PlannerBudget()
        capability_contracts = typed_host_capability_contracts()
        validate_typed_host_capability_contracts(capability_contracts)
        target_adapter = self._production_target_adapter()
        before_actions = structured_sections
        structured_sections = prepare_production_actions(
            self.router, structured_sections, request_scope, budget=budget,
            requested_prompt=prompt,
            minecraft_version=getattr(target_adapter, "minecraft_version", ""),
        )
        if structured_sections != before_actions:
            prior_content_design.pop("_request_runtime_owners", None)
        # State producer authority precedes content, typed actions and
        # behavior generation. All three consume the same canonical state.
        from .clock_owned_state import bind_clock_owned_state
        phase_input = replace(plan, structured_sections=structured_sections,
                              request_scope=request_scope, typed_plan_ir={})
        from .source_state_producer_authority import reconcile_source_state_producer_owners
        if getattr(target_adapter, "minecraft_version", "") == "26.2":
            reconciled = reconcile_source_state_producer_owners(phase_input)
            if reconciled is not phase_input:
                prior_content_design.pop("_request_runtime_owners", None)
                phase_input = reconciled
        from .source_phase_authority import needs_source_review, invalidate_behavior_projection
        if (getattr(target_adapter, "minecraft_version", "") == "26.2"
                and needs_source_review(phase_input.structured_sections, phase_input.request_scope)):
            phase_input = invalidate_behavior_projection(phase_input)
        phase_plan = bind_clock_owned_state(
            self.router, phase_input, getattr(target_adapter, "minecraft_version", ""),
            resolve_source_candidates=True)
        structured_sections, request_scope = phase_plan.structured_sections, phase_plan.request_scope
        from .source_ui_planning import production_ui_capabilities
        capability_contracts = production_ui_capabilities(
            capability_contracts, structured_sections, request_scope)
        validate_typed_host_capability_contracts(capability_contracts)
        target_version = str(
            getattr(target_adapter, "minecraft_version", "") or ""
        ).strip()
        target_loader = str(
            getattr(target_adapter, "loader", "") or ""
        ).strip()
        try:
            role_config = self.router.registry.role(self.router.profile, "planner")
            planner_model_id = str(getattr(role_config, "model_id", "") or "")
        except (AttributeError, KeyError, ValueError, TypeError):
            planner_model_id = str(getattr(self.router, "profile", "") or "")
        checkpoint = PlannerCheckpoint(
            prompt=prompt,
            media_paths=media_paths,
            existing_input_sha256=existing_input_sha256,
            model_id=planner_model_id,
            target_version=target_version,
            target_loader=target_loader,
            source_revision=str(repository_revision().get("git_commit", "")),
        )
        # Only an exact input/contract identity can restore accepted work.
        # A source change must not silently admit an incompatible checkpoint.
        archive = self.production_recovery_archive
        self.production_recovery_archive = None
        if archive is not None and checkpoint.enabled:
            from .planner_checkpoint import _restore_planner_checkpoint
            try:
                _restore_planner_checkpoint(archive, checkpoint.path, checkpoint._key)
            except ValueError as exc:
                if not str(exc).startswith(("PLANNING_CHECKPOINT_MISSING", "PLANNING_CHECKPOINT_INPUT_MISMATCH")):
                    raise
                print("PRODUCTION_CHECKPOINT_NOT_REUSED: " + str(exc), flush=True)
            else:
                checkpoint = PlannerCheckpoint(
                    prompt=prompt, media_paths=media_paths,
                    existing_input_sha256=existing_input_sha256, model_id=planner_model_id,
                    target_version=target_version, target_loader=target_loader,
                    source_revision=str(repository_revision().get("git_commit", "")),
                )
                print("PRODUCTION_CHECKPOINT_RESTORED: exact compatible ledger", flush=True)
        self.active_production_checkpoint = checkpoint.path if checkpoint.enabled else None
        # Retain the original action ABI across interrupted production.
        # The checkpoint fingerprint includes the source revision and request.
        if structured_sections != plan.structured_sections:
            checkpoint.save_sections(structured_sections)
            print("UI_ACTION_ABI_CHECKPOINT: input contracts persisted", flush=True)

        # Production consumes the authored plan without injecting new features,
        # commands, resources or gameplay mechanics into the user's design.
        text = request_scope_context(request_scope) + render_structured_sections(structured_sections)

        kinds = self.deterministic_module_kinds
        if kinds is None and self.adapter is not None:
            kinds = deterministic_backend_capabilities(self.adapter)
        if kinds is None:
            kinds = getattr(self.router, "_mmm_deterministic_module_kinds", None)
        if kinds is None and target_adapter is not None:
            kinds = deterministic_backend_capabilities(target_adapter)
        effective_kinds = tuple(sorted(kinds)) if kinds is not None else None

        from .source_platform_work import (
            fully_routed_source_platform_refs, source_platform_work,
            unresolved_authoring_concern_refs,
        )
        from .source_platform_partitions import PARTITION_KEY, author_asset_partitions

        planning_plan = replace(plan, structured_sections=structured_sections,
                                request_scope=request_scope, content_design={})
        # Establish source-bound execution ownership before feasibility and
        # content discovery. A free-form asset kind is not a producer contract.
        early_partitions = author_asset_partitions(
            self.router, planning_plan,
            prior=prior_content_design.get(PARTITION_KEY, {}), budget=budget,
            checkpoint=checkpoint,
        )
        if early_partitions:
            planning_plan = replace(planning_plan, content_design={PARTITION_KEY: early_partitions})
        source_work = source_platform_work(planning_plan, target_adapter, deterministic_kinds=effective_kinds)
        from .production_backend_preflight import (
            assert_unassigned_asset_resources_have_backend,
        )
        if target_adapter is not None:
            # AUTO plans without an immutable target cannot prove that a
            # producer is absent; leave target admission to the later binder.
            assert_unassigned_asset_resources_have_backend(
                structured_sections, source_work, deterministic_kinds=effective_kinds,
            )
        content_catalog = content_request_catalog(
            structured_sections,
            requested_prompt=prompt,
            request_scope=request_scope,
            source_platform_refs=fully_routed_source_platform_refs(planning_plan, source_work),
        )
        content_design: dict[str, Any] = {}
        if content_catalog["requirements"]:
            from .content_design_graph import compile_content_graph

            content_mod_id = (
                "authored_" + hashlib.sha256(prompt.encode("utf-8")).hexdigest()[:12]
            )
            cached_design = checkpoint.load_content_design(content_catalog)
            from .runtime_material_contract import needs_material_reauthoring
            from .content_state_access import CONSTRAINT, lookup_projection_current
            from .authoring_omissions import needs_authoring_retry
            if cached_design is not None and needs_authoring_retry(cached_design):
                # A partial graph is not the final cache. Retain its accepted
                # per-record checkpoints so only missing/rejected units need
                # new inference on the next production attempt.
                cached_design = None
                print("PLAN_CHECKPOINT: retry unresolved independent authoring units", flush=True)
            if cached_design is not None and (
                    needs_material_reauthoring(cached_design)
                    or not lookup_projection_current(cached_design,
                        content_catalog["host_constraints"].get(CONSTRAINT, {}))):
                cached_design = None
                checkpoint.invalidate_content(content_catalog)
                print("PLAN_CHECKPOINT: invalidated stale material projection", flush=True)
            if cached_design is not None:
                content_design = cached_design
                print("PLAN_CHECKPOINT: restored completed content graph", flush=True)
            else:
                restored_progress = checkpoint.content_progress(content_catalog)
                if restored_progress:
                    print(
                        "PLAN_CHECKPOINT: resumed content graph records="
                        f"{len(restored_progress)}",
                        flush=True,
                    )
                with planner_operation("author_content_design_graph"):
                    content_design = _serialize_content_design(
                        compile_content_graph(
                            prompt,
                            self.router,
                            request_catalog=content_catalog,
                            mod_id=content_mod_id,
                            progress=restored_progress,
                            checkpoint=checkpoint.save_content_record,
                        )
                    )
                checkpoint.save_content_design(content_catalog, content_design)
        if transfer_adjudications:
            content_design["_rejected_authored_transfer_rows"] = deepcopy(
                transfer_adjudications
            )
        if asset_adjudications:
            content_design["_rejected_unrequested_asset_bundles"] = deepcopy(
                asset_adjudications
            )
        # A resumed production plan may already carry host-stamped research
        # results. Preserve those receipts across content graph regeneration;
        # they remain reference-only until source inspection and compile proof.

        for field in (
            "_planning_state",
        ):
            prior = prior_content_design.get(field)
            if isinstance(prior, Mapping):
                content_design[field] = deepcopy(dict(prior))
        # An accepted correction must not lose its complete audit trail when
        # the next production stage regenerates only the content graph.
        prior_transfer_audit = prior_content_design.get(
            "_rejected_authored_transfer_rows",
        )
        if isinstance(prior_transfer_audit, list):
            accepted_audit = content_design.setdefault(
                "_rejected_authored_transfer_rows", [],
            )
            for decision in prior_transfer_audit:
                if decision not in accepted_audit:
                    accepted_audit.append(deepcopy(decision))
        prior_asset_audit = prior_content_design.get(
            "_rejected_unrequested_asset_bundles",
        )
        if isinstance(prior_asset_audit, list):
            accepted_asset_audit = content_design.setdefault(
                "_rejected_unrequested_asset_bundles", [],
            )
            for decision in prior_asset_audit:
                if decision not in accepted_asset_audit:
                    accepted_asset_audit.append(deepcopy(decision))
        if asset_adjudications:
            checkpoint.save_content_design(content_catalog, content_design)
        external_content_refs = content_owned_refs(
            structured_sections,
            content_design,
        )
        from .request_runtime_ownership import author_runtime_ownership

        if request_scope and "_request_runtime_owners" not in content_design:
            content_design["_request_runtime_owners"] = author_runtime_ownership(
                self.router, request_scope, structured_sections, budget=budget,
            )
            checkpoint.save_content_design(content_catalog, content_design)
        runtime_owners = content_design.get("_request_runtime_owners", ())
        from .state_source_draft_repair import assert_source_draft_owners
        assert_source_draft_owners(structured_sections, request_scope, runtime_owners)

        # When no target is bound yet, do not pre-filter semantic platform kinds
        # using speculative provider discovery. The canonical target binder later
        # receives the authored module kinds and selects one immutable target via
        # platform_resolver._require_supported_kinds(). Duplicating that admission
        # here caused an empty/partial discovery frontier to collapse AUTO planning
        # to host-only kinds before the real target selection could run.
        auto_allowed_platform_kinds: frozenset[str] | None = None
        # Reuse the earlier decisions, including cached read bindings only
        # when the exact record digest and routes still match. Actual content
        # producers are reconciled separately below.
        cached_partitions = content_design.get(PARTITION_KEY, {})
        if not isinstance(cached_partitions, Mapping):
            raise ValueError("SOURCE_PLATFORM_PARTITION_MANIFEST_INVALID")
        previous_partitions = dict(early_partitions)
        for ref, prior in cached_partitions.items():
            early = previous_partitions.get(ref)
            if (isinstance(early, Mapping) and isinstance(prior, Mapping)
                    and early.get("record_sha256") == prior.get("record_sha256")
                    and early.get("source_authority_sha256") == prior.get("source_authority_sha256")
                    and early.get("source_asset_guard") == prior.get("source_asset_guard")
                    and early.get("routes") == prior.get("routes")):
                previous_partitions[ref] = prior
        planning_plan = replace(planning_plan, request_scope=request_scope, content_design=content_design)
        partitions = author_asset_partitions(
            self.router, planning_plan, prior=previous_partitions, budget=budget,
            checkpoint=checkpoint)
        from .source_cross_side_reads import author_cross_side_read_bindings
        partitions = author_cross_side_read_bindings(
            self.router, planning_plan, partitions, budget=budget)
        if partitions:
            content_design[PARTITION_KEY] = partitions
        else:
            content_design.pop(PARTITION_KEY, None)
        planning_plan = replace(planning_plan, content_design=content_design)
        from .source_ui_delivery import RECIPIENT_BINDING_KEY, author_ui_recipient_bindings
        recipients = author_ui_recipient_bindings(
            self.router, planning_plan, budget=budget,
            prior=content_design.get(RECIPIENT_BINDING_KEY,
                        prior_content_design.get(RECIPIENT_BINDING_KEY, {})))
        if recipients:
            content_design[RECIPIENT_BINDING_KEY] = recipients
        else:
            content_design.pop(RECIPIENT_BINDING_KEY, None)
        checkpoint.save_content_design(content_catalog, content_design)
        planning_plan = replace(planning_plan, content_design=content_design)
        # Content authoring can produce a real resource artifact after source
        # work was provisionally routed. Reconcile that ownership before Typed
        # IR so candidate Java and resource artifacts are never double-owned.
        source_work = source_platform_work(
            planning_plan, target_adapter, deterministic_kinds=effective_kinds,
        )
        # Work assignment is not proof of successful implementation. Actual
        # artifact jobs, Java compilation, resource validation and runtime
        # checks still own acceptance.
        external_content_refs |= fully_routed_source_platform_refs(planning_plan, source_work)
        unresolved_authoring_refs = unresolved_authoring_concern_refs(planning_plan, source_work)
        external_content_refs -= unresolved_authoring_refs

        with planner_operation("author_typed_plan_ir"):
            typed_plan_ir = author_typed_plan_ir(
                self.router,
                text,
                structured_sections,
                capability_contracts,
                deterministic_module_kinds=effective_kinds,
                allowed_platform_kinds=auto_allowed_platform_kinds,
                externally_covered_refs=external_content_refs,
                unresolved_authoring_refs=unresolved_authoring_refs,
                runtime_owners=runtime_owners,
                budget=budget,
            )
        from .typed_plan_support import assert_typed_plan_host_support

        assert_typed_plan_host_support(
            structured_sections,
            typed_plan_ir,
            externally_covered_refs=external_content_refs,
            unresolved_authoring_refs=unresolved_authoring_refs,
            runtime_owners=runtime_owners,
        )
        print("PLANNER_STAGE_COST: " + json.dumps({
            "stage": "author_for_production",
            "model_calls": budget.call_count,
            "breakdown": dict(sorted(budget.stage_counts.items())),
            "owned_runtime_groups": len(runtime_owners),
        }, ensure_ascii=False), flush=True)
        return AuthoredPlan(
            requested_prompt=prompt,
            text=text,
            existing_input_sha256=existing_input_sha256,
            media_paths=tuple(str(path) for path in media_paths),
            structured_sections=structured_sections,
            content_design=content_design,
            typed_plan_ir=typed_plan_ir,
            request_scope=request_scope,
        )

    @staticmethod
    def _refresh_source_authority(plan, bound_adapter):
        from .source_phase_authority import needs_source_review, invalidate_behavior_projection
        from .source_interaction_partition import needs_exact_interaction_partition
        if getattr(bound_adapter, "minecraft_version", "") == "26.2":
            from .source_state_producer_authority import reconcile_source_state_producer_owners
            plan = reconcile_source_state_producer_owners(plan)
        if (getattr(bound_adapter, "minecraft_version", "") == "26.2"
                and needs_exact_interaction_partition(plan.structured_sections)):
            plan = invalidate_behavior_projection(plan)
            print("PLAN_TYPED_IR_INVALIDATED: separate source opening from submission", flush=True)
        from .state_source_draft_repair import (
            has_predicate_context_write_conflict, repair_source_state_drafts,
        )
        if (getattr(bound_adapter, "minecraft_version", "") == "26.2"
                and needs_source_review(plan.structured_sections, plan.request_scope)):
            plan = invalidate_behavior_projection(plan)
            print("PLAN_TYPED_IR_INVALIDATED: bind source state producer before consumers", flush=True)
        if has_predicate_context_write_conflict(plan.structured_sections):
            repaired = repair_source_state_drafts(plan.structured_sections, plan.request_scope)
            if repaired != plan.structured_sections:
                plan = invalidate_behavior_projection(replace(plan, structured_sections=repaired))
        return plan

    def compile_for_production(
        self,
        prompt: AuthoredPlan,
        *,
        media_paths: Sequence[str | Path] = (),
        existing_input_sha256: str = "",
    ) -> CompleteProposal:
        if not isinstance(prompt, AuthoredPlan):
            raise TypeError("compile_for_production requires AuthoredPlan")
        from .request_structured_design import recover_plan_request_scope
        from .planner_budget import PlannerBudget

        # Old proposals may have a fully quoted source but an omitted action.
        # Recover before target-dependent content/typed authoring, not after
        # many model calls and a terminal construction-source error.
        plan = recover_plan_request_scope(self.router, prompt, budget=PlannerBudget())
        from .authoring_omissions import needs_authoring_retry
        if needs_authoring_retry(plan.content_design):
            plan = replace(plan, typed_plan_ir={})
        from .runtime_material_contract import invalidate_stale_material_projection
        current = invalidate_stale_material_projection(plan)
        if current is not plan:
            print("PLAN_TYPED_IR_INVALIDATED: stale material ownership; preserve authored worksheet", flush=True)
            plan = current
        # API.build performs this preflight before Gradle/bootstrap. Callers
        # compiling an AuthoredPlan directly must satisfy the same immutable
        # target feasibility gate before spending model tokens on typed
        # production. A missing/unbound target is handled at target binding.
        bound_adapter = self._production_target_adapter()
        plan = self._refresh_source_authority(plan, bound_adapter)
        if bound_adapter is not None:
            from .production_backend_preflight import (
                assert_resource_content_target_viable,
            )
            assert_resource_content_target_viable(
                plan.structured_sections, bound_adapter,
            )
        if plan.typed_plan_ir:
            # A cached typed plan is not proof that its free-text transfer
            # proposal is bound to a real runtime event. Recheck the source
            # requirement even when the saved event spells "player_respawn".
            # No model review is needed when no transfers exist.
            from .persistence_transfer_semantics import (
                assert_supported_transfer_coverage,
                resolve_transfer_obligations,
                transfer_bindings_are_host_verified,
            )
            persistence = plan.structured_sections.get("persistence", {})
            transfer_rows = persistence.get("specification", {}).get(
                "transfers", (),
            ) if isinstance(persistence, Mapping) else ()
            source_scope = {
                **plan.request_scope, "requested_prompt": plan.requested_prompt,
            }
            if transfer_rows and not transfer_bindings_are_host_verified(
                plan.structured_sections, source_scope,
            ):
                normalized, adjudications = resolve_transfer_obligations(
                    self.router, plan.structured_sections, source_scope,
                )
                assert_supported_transfer_coverage(normalized)
                if normalized != plan.structured_sections:
                    prior = dict(plan.content_design or {})
                    prior.pop("_request_runtime_owners", None)
                    prior["_rejected_authored_transfer_rows"] = deepcopy(
                        adjudications,
                    )
                    plan = replace(
                        plan, structured_sections=normalized,
                        content_design=prior, typed_plan_ir={},
                    )
                    print(
                        "PLAN_TYPED_IR_INVALIDATED: previously authored "
                        "transfer record has no executable runtime binding",
                        flush=True,
                    )
            elif transfer_rows:
                # Only an exact host-owned receipt can reuse the old typed IR
                # without another semantic model call on the same source.
                assert_supported_transfer_coverage(plan.structured_sections)
        return self._compile_reviewed_plan(plan, bound_adapter, existing_input_sha256)

    def _compile_reviewed_plan(self, plan, bound_adapter, existing_input_sha256):
        from .authored_production import compile_authored_design
        from .prepared_plan_snapshot import persist_prepared_plan
        from .request_scope_coverage import (
            RequestScopeRepairRequired, new_request_features, unresolved_feedback_key,
        )
        from .request_structured_design import recover_plan_request_scope
        from .planner_budget import PlannerBudget
        from .production_backend_preflight import assert_resource_content_target_viable

        attempted_feedback = set()
        while True:
            if not plan.typed_plan_ir:
                plan = self._author_for_production(plan)
            persist_prepared_plan(plan)
            try:
                with trace_scope("production_preparation", trace_id=uuid.uuid4().hex):
                    emit_root_cause(
                        "production_preparation_start", stage="production", result="START",
                        details={**repository_revision(), "input": "saved_authored_design"},
                    )
                    return compile_authored_design(
                        self.router, plan, existing_input_sha256=existing_input_sha256,
                    )
            except RequestScopeRepairRequired as exc:
                feedback = unresolved_feedback_key(exc.plan.request_scope)
                if not feedback or feedback in attempted_feedback:
                    raise
                attempted_feedback.add(feedback)
                repaired = recover_plan_request_scope(self.router, exc.plan, budget=PlannerBudget())
                if not new_request_features(exc.plan.request_scope, repaired.request_scope):
                    # The remaining source is not an omitted top-level feature.
                    # Preserve the review without claiming executable coverage.
                    persist_prepared_plan(repaired)
                    raise
                if bound_adapter is not None:
                    assert_resource_content_target_viable(repaired.structured_sections, bound_adapter)
                plan = repaired

__all__ = ["CompleteGameDesignPlanner"]
