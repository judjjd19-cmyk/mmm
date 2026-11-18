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

- Full semantic/path coverage of all 1,630 tracked Python source files, including dynamic imports and all catch/rollback branches. A broad exception inventory is only a *candidate* source review list; it cannot be treated as a bug count.
- Full source effect ownership across content expansion, state transfer, client/server authority, registries, network sync, GUI, asset rendering, JVM repair, and runtime gameplay for **arbitrary** requests.
- Successful fresh full-system execution using the actual MiMo 9B model, generated Fabric Java and resources, Gradle build, Minecraft/Fabric GameTest and gameplay assertions.
- Performance improvements measured on real 1,203-call Colab workloads. Fewer schema-page calls and corrected bounded decoder policy are code changes, **not** real-world speed guarantees.
- Real model accuracy, semantics or native runtime observation cannot be established from AST parsing, Python unit checks, or an isolated JVM probe.

**Verdict: source review and repair are ongoing.** A test passing, a successful hash calculation, or a static scan does not close any of the unverified release gates above.

## Expanded complete tracked-file inventory (2026-11-19)

The earlier 741-file figure above was the initially scoped production-source-only pass. This second pass enumerated **all 2,446 Git-tracked files at `93a144f4`**, including tests, notebooks, templates, workflows and tools, rather than silently excluding nonproduction files. A tracked-file inventory was built with relative path, actual SHA256, length, and source-structure metadata. The results below are **static inventory / syntax evidence, not complete semantic proof for every function**:

| Coverage | Actual observation |
| --- | --- |
| All tracked files | 2,446 file contents were read / individually hashed |
| Python | 1,630 files, 392,374 lines; AST parsed; 17,085 function definitions, 1,345 classes; zero parser failures |
| YAML / YML | 614 + 44 = 658 files; all parsed with PyYAML `safe_load`; no parse failures |
| JSON / notebook | 18 JSON and 2 notebook files; all parsed without duplicate-key/JSON exceptions |
| High-risk syntax/name lint | Ruff F82/F811/F601/F602/E9: 2 F811 redefinition warnings; **zero F82 undefined-name reports** |
| Bugbear inspection queue | 145 diagnostics: 64 B023 closure warnings, 42 B905 missing explicit `zip(strict=)`, 13 B904 exception-chain warnings, others; every diagnostic is **not** automatically a real defect |
| Candidate exception handlers | 201 broad/early-return catch sites detected by AST; reasons include expected diagnostic fallback and real code risk, requiring manual path-by-path review |
| Archive extraction | 4 `extractall` calls; inspected paths carry preceding member validation, **not** claimed to be penetration-tested |
| Completion of model/Java/Gradle/Minecraft runtime | **Not verified** by static inspections |

The custom YAML duplicate-key probe reported a merge-key tag in `templates/minecraft/dimension/registry.yaml`. Its own loader lacked YAML merge-key support: this was a **probe defect**, not source corruption. Confirmed by successful standard `yaml.safe_load`.

### New source failures and repairs from the expanded review

8. **Retired Gradle constant imports break executable resource inventory:** `download_resources.py` imported non-existent `GRADLE_VERSION`, `GRADLE_URL`, `GRADLE_SHA256` from `runner.py`. It now resolves the immutable HOST platform and its target-specific Gradle distribution. Executed directly with the default HOST target and observed Minecraft 26.2 / Gradle 9.5.1.
9. **Real item recipe generation TypeError:** `extended_content_generator._item_resources` contained an expression `+ "\\n"` detached from the recipe value assignment; the unary plus on a string failed whenever an ingredients list was present. It now writes the text with a trailing newline; direct function invocation materialized parseable recipe JSON.
10. **Single-job artifact graph bypassed self-dependency validation:** `artifact_graph_executor.execute_artifact_graph` now rejects same-job `requires ∩ produces` and duplicate outputs before its single-job fast path, not just during approval-time validation.
11. **Silent type/arity loss:** several construction/Typed PlanIR/port/resource producer-consumer pairings used `zip` without checking required equal lengths. These proven 1:1 contracts now use `strict=True`; `try/finally` handler pairing explicitly excludes the distinct finally block. Intentionally sliding-window `zip` loops were **not** blindly changed.
12. **Cross-kernel checkpoint last-writer-wins:** `planner_checkpoint._write` used only an instance-local thread lock and atomic rename. The new `checkpoint_transaction` module holds an OS file lock over re-read, three-way merge and publication; independent features merge, conflicting edits fail closed.
13. **Stale semantic work resurrection after canonical finalization:** symmetric design/catalog invalidation checks and completed-feature prefix checks reject an outdated worker reintroducing partial records from a previous source/catalog generation.
14. **False local completion after disk error:** `save_content_design` restores in-memory state when its publication fails, just as other writers roll back.

### Remaining high-priority source-review gates

- **File completeness is not semantic completeness**: examining contents/AST for all 2,446 tracked files does not prove all 17,085 functions correct on all execution paths. The current source inspection has concentrated on high-risk generation, import, persistence, scheduler, network and runtime-source ownership code.
- **Checkpoint cross-process lifecycle**: read-only instances may still use their own cache until a write triggers disk merge; check for duplicate inference and semantics of overlapping same-feature authoring jobs on real Colab kernels. Actual multi-process stress on the production filesystem remains unverified.
- **Real 26.2 Fabric schema and generated Java**: live lookup of the immutable HOST `host_target('auto')` resolved Minecraft 26.2 and `deterministic_module_kinds=[]`; the legacy `extended_content_generator` is **not thereby admitted** as a native executable backend for this target. Separate admitted artifact leaves must be used where supported, otherwise production must remain blocked. Native registry, recipe, GUI, packet ownership, Java source graph and client/server registration need actual pinned classpath compilation and authoritative GameTest. Correct JSON syntax and Python rendering are not equivalent to compatible Minecraft resources.
- **Native runtime source/producer semantics**: generic source observer, writable world/entity/player state, custom event/mixin source, source network adapters and user-visible gameplay need end-to-end verification; discovered static getters or generated Java files alone cannot certify gameplay.
- **Performance under actual model**: prior generation reached 1,203 LLM calls; this scan/repair did not establish a lower total, nor complete MiMo 9B production.
- **Environment constraint during this pass**: the connected Windows test environment selected Java 8 without `javac`; Java module `-m` and `javac` integration tests therefore cannot be called checked. The source-only/Python regressions are evidence strictly for those paths.

Verdict remains **NOT COMPLETE**. No CI/local Python test result upgrades unresolved authoring, Java compilation, target compatibility or Minecraft gameplay status to complete.
