# Main source audit — 2026-11-19 (in progress)

## Scope and truth conditions

This is a **code-first audit**, not a CI completion certificate. The full `main` checkout was enumerated and parsed with Python AST, and high-impact production paths were inspected at the source level. **Not every branch of every file has been semantically reviewed.** No MiMo 9B Colab production run, real Fabric mod compilation from the user request, or Minecraft playtest is certified by this audit.

The source inventory at the start of this review consisted of **741 production Python files** under `minecraft_mod_ai/`, `tools/`, and `scripts/`, with **248,534 lines**, **8,373 functions**, **519 classes**, and **no Python AST syntax errors**. From the selected public production entry points, the static import graph contained **467 modules** and **171,715 lines**. Dynamic imports and plugin-provided execution paths require additional inspection. These figures are a source inventory, **not** evidence that every method works.

## Main execution boundaries traced in source

- Request and authored design: `request_structured_design.py`, `authored_structured_design.py`, `worksheet_concern_batch_author.py`, `planner_checkpoint.py`, `content_design_graph.py`.
- Plan to production work: `authored_production.py`, `work_graph.py`, `production_checkpoint_policy.py`, `complete_orchestrator.py`.
- Artifact execution: `artifact_graph_executor.py`, `artifact_ports.py`, `artifact_job_checkpoint.py`, `source_platform_data_compiler.py`.
- Source/member creation: `construction_planner.py`, `construction_journal.py`, `construction_implementation.py`, `first_pass_java_source.py`, `runtime_source_scheduler.py`, `source_runtime_values.py`, `host_authored_data_producer.py`, `host_callback_dispatch.py`, `host_rule_source_plan.py`.
- Model transport and output schema: `model_router.py`, `generation_output_budget.py`, `fixed_template_generation.py`, `structured_output.py`, `llama_completion_liveness_contract.py`.

## Confirmed source defects corrected

1. **Unvalidated structured decisions were checkpointed as success.** `JournaledConstructionRouter.generate_structured_data` previously used an identity validation callback. Now ordinary direct structured decisions are validated against their declared host schema **before initial journal publication and again on replay**. Multi-page transactions retain their own atomic aggregate validation.
2. **Ungrounded behavior source quotes entered the model journal.** `construction_planner.py` now checks exact source-span grounding and previously accepted behavior identity inside the publication gate, preserving unmatched original text as unresolved source work without recording the invalid model decision as accepted.
3. **Invalid Java callback result expressions were journaled.** `host_callback_dispatch.py` now applies the Java expression parser within the source decision's checkpoint acceptance boundary.
4. **Old output reused after a helper's implementation changed.** `production_checkpoint_policy.py` and `planner_checkpoint.py` now include the transitive static Python import graph in code identity. The new `implementation_source_closure.py` reevaluates actual file bytes and handles source imports inside functions. Dynamic code loading requires explicit stage ownership and still needs separate review.
5. **Unsafe legacy v1 planning migration.** Since old receipts cannot prove original transitive implementation identity, their migration requires the entire installed package to be unchanged since the referenced revision; current v2 caches use narrower transitive hashes.
6. **Production work scales source hashing with shard count.** `work_graph.py` computes each stage fingerprint once per immutable approval graph, not once for every content shard; the next graph build rechecks source.
7. **Unrelated getters and resources could be selected as missing value producers.** The runtime producer chooser no longer treats any accessible getter or the only same-requirement resource as proof of a particular value. An exact typed source binding takes priority; otherwise the producer still requires a checked semantic source class and code/data materialization.

## Not yet demonstrated

- Full semantic/path coverage of all 741 Python source files, including dynamic imports and all catch/rollback branches. A broad exception inventory is only a *candidate* source review list; it cannot be treated as a bug count.
- Full source effect ownership across content expansion, state transfer, client/server authority, registries, network sync, GUI, asset rendering, JVM repair, and runtime gameplay for **arbitrary** requests.
- Successful fresh full-system execution using the actual MiMo 9B model, generated Fabric Java and resources, Gradle build, Minecraft/Fabric GameTest and gameplay assertions.
- Performance improvements measured on real 1,203-call Colab workloads. Fewer schema-page calls and corrected bounded decoder policy are code changes, **not** real-world speed guarantees.
- Real model accuracy, semantics or native runtime observation cannot be established from AST parsing, Python unit checks, or an isolated JVM probe.

**Verdict: source review and repair are ongoing.** A test passing, a successful hash calculation, or a static scan does not close any of the unverified release gates above.
