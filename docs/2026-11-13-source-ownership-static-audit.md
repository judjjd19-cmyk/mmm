# MMM source-ownership and semantic-effect audit (2026-11-13)

## Scope and assurance

Repository: `judjjd19/mmm`; baseline: `main` at `707e2211`.
Checked the complete repository tree (2,394 tracked blobs). Retrieved **all 699 `minecraft_mod_ai/**/*.py` production Python files** and all 33 additional `tools/*.py`, `scripts/*.py`, integration `.mjs`, project-owner `.java`, and top-level entrypoint files for broad static checks. Deep call-path review covered state reconciliation, route selection, runtime source work graph, source planning and event binding, Java first-pass authoring, repair, effect receipt validation, checkpointing, release gates and runtime controls. Inspected relevant tests and created new regression tests.

**Limitations:** This is full source enumeration plus pattern-based inspection, **not** semantic line-by-line proof for every file. Tests, notebooks, Gradle/YAML templates and generated artifacts were inventoried, not all exhaustively semantically reviewed. The targeted tests are not claimed to pass: GitLab pipeline `3060839973` reported `ci_quota_exceeded` before starting jobs. No Minecraft server/Mineflayer E2E or full Colab run executed. Main remains unchanged.

## Confirmed and repaired in this draft MR

1. **Selected-callback runtime reads were resolved before the required source existed.** `first_pass_java_source.py` called `compile_callback_values()` for `season_start_times` and `crop_season_map` even though the work graph only planned producer obligations. The selected-event partition now creates separate observer-method units and enforces their presence before the callback effect.
2. **New observer methods were lost in compiler repair.** `observeRuntime<source-work-id>` was not recognized by the specialized `host_callback_repair.py` path, allowing an unscoped generic Java rewrite. Recovery now reconstructs exact behavior/read identity and rejects unknown reserved names.
3. **Unrelated getter falsely discharged a source observer.** Before repair, any receiver method or field access passed `validate_runtime_observation_predicate()`. The validator now requires member words corresponding to the named observation; original occurrence predicates cannot substitute for data producers.
4. **Compiler repair could drop source-platform registry/data ownership.** `linkSourceRecord<id>` entered free-form member repair without its record. Recovery now retains the exact original source record and uses atomic statement authoring; unrecognized records fail closed.
5. **Passive operations counted as gameplay effects.** `_executable_effect()` accepted logging, getter calls, object construction and thrown exceptions as successful feature effects. These no longer satisfy the structural effect gate; pure Java object/collection queries are excluded from `_effect_operation()`.
6. **Empty optional Java model slots skipped real classpath verification.** Host-owned Java entrypoints now require the inspected Fabric classpath regardless of whether an optional model slot was requested.
7. **Targeted tests needed a JDK.** The draft CI job now installs the JDK used by the Java-compiling tests. This CI configuration change is unverified until runners execute.
8. **Runtime verification could be marked unnecessary by default.** Although `CompleteProposal.external_runtime_required` defaulted to `True`, `complete_proposal_from_parts()` defaulted to `False` and normal `authored_production` calls omitted it. Meanwhile `complete_runtime_evidence.runtime_verification_passed(required=False)` returns true with no game evidence. The factory default is now `True`; explicit source-only opt-outs are still distinct from verified gameplay. Added `test_default_runtime_attestation.py`.

## Still unresolved—do not claim release success

### P0: Data producer/type mismatch

`construction_behavior_state._resolve_unbound_state()` maps any read-only reference with no canonical writer to `world_state`. `structured_state_runtime._STATE_SCALAR_TYPES` supports only boolean, int, long, double and string. Thus independently authored read-only maps/tables (e.g. `crop_season_map`, `season_start_times`) do not become typed configuration/data producers automatically. The newly introduced `observeRuntime...` boolean gating methods cannot substitute for actual maps or transmit values into effects. A general solution must plan typed producer modules, materialize their source/data, bind typed outputs to consumers, and verify exact use and persistence when required. Hardcoded season/crop classes or prompt-specific fallbacks are prohibited.

### P0: Work graph plan versus implemented behavior

`feature_source_work_graph.build_source_work_graph()` records `runtime_producer`, `runtime_mutation`, `gameplay_effect`, `event_registration` dependencies, but task creation alone does not establish producer source bytes, callable bindings or runtime success. `completion_verified` is deliberately false in that planner; release verification needs independently proven source evidence for every obligation. Never set it true merely because Java compiled or a condition evaluated true.

### P1: Structural effect proof versus semantic effect proof

A checked non-getter call or field assignment can still mutate an unrelated object or detached temporary. The amended `_executable_effect()` is a **necessary** structural filter, not a game-action certification. Accept only effects connected to the original owned state/participant; route native state writes through `runtime_mutation_author` receipts, and prove behavior in runtime/GameTest/Mineflayer scenarios. For source-platform records, require registry/resource reachability, not just an arbitrary executable call.

### P1: Production verification unavailable

All jobs on the attempted GitLab pipeline were marked `ci_quota_exceeded` with `started_at=null`. No test result or runtime coverage was obtained. The new tests and earlier existing suites may still expose further defects. Keep the MR draft/unmerged.

## Additional examined suspicious patterns not treated as confirmed faults

- `final_artifact._has_symlink_hop()` returns `True` on OS error to **reject** unsafe paths (fail closed).
- `work_graph._verified_receipt_digest()` returns `None` for invalid receipts; stored succeeded entries undergo independent integrity validation.
- `mineflayer_bridge.close()`, `java_lsp.close()` suppress cleanup/shutdown errors; original error handling and actual validation occur elsewhere.
- `generation_verifier_resilience` suppresses failure of an abort attempt, but returns an unavailable verifier receipt rather than a success.
- `artifact_dependency_graph.build_from_files()` discards model/blockstate JSON parse exceptions while extracting edges. It is currently not found in an active GitLab call path; determine execution reachability before treating this as an active production failure.

## Evidence and regression

Existing reproduction: production trace `generate-content-00000002` with `RULE_RUNTIME_PRODUCER_REQUIRED`, missing `season_start_times` and `crop_season_map`.

New/updated targeted tests: `test_source_owned_runtime_producer_handoff.py`, `test_host_callback_repair.py`, `test_source_runtime_observation_grounding.py`, `test_construction_classpath_contract.py`, `test_host_java_statement_author.py`, `test_construction_host_member_repair.py`. CI job: `verify_source_owned_runtime_producer_handoff`.

**Acceptance contract for closure**: target classpath and typed source producer materialized; no missing runtime producer obligations; original trigger/callback provenance preserved across repair and resume; exact native/host state mutations verified; all target sources compile; independent GameTest plus Minecraft/Mineflayer interactions demonstrate requested behavior; final quality/release receipts match those runs.


## 2026-11-13 follow-up: typed source materialization instead of boolean observation

The source-owned Java route now authors one distinct `produceRuntime<id>(verified event parameters)` **value-returning** method for each previously missing data read, rather than a boolean `observeRuntime<id>` flag. `source_runtime_values.py` supports checked live callback expressions or immutable requirement-authored map/list/scalar source data, with bounded JSON decoding, duplicate-map-key rejection, nonfinite/empty-collection guards and deterministic Java literal rendering. No feature-specific crop, season or planet vocabulary is used in the source generation algorithm.

The callback handler materializes each value once and passes the real typed local into both predicate and effect method ABIs. A repair cannot downgrade that source to a generic free-form Java rewrite; it retains the exact named state and declared return type.

A separate **host-stamped pre-compilation manifest** lists every required source producer by original behavior. This remains independent of Java source: deleting a producer **and** its call no longer makes the proof trivially empty. The manifest and source graph survive failed-compile candidate checkpoints and restarts; successful compilation creates SHA-bound receipts. A parser checks the expected producer method, local assignment, invocation and actual use, while a source-graph projection records `source_materialized` and `source_compiled` distinctly from runtime success. Both `completion_verified` and `runtime_verified` remain false at source-projection time.

Additional regression files: `tests/test_source_runtime_values.py`, `tests/test_source_work_materialization.py`.

**Verification evidence and non-evidence:** The follow-up GitLab pipeline [3061196584](https://gitlab.com/judjjd19/mmm/-/pipelines/3061196584) again failed before executing any test (`ci_quota_exceeded` on every job). Separately, an isolated Java 21 smoke harness compiled and executed a nested `Map.ofEntries`/ `List.of` producer passed into condition and effect methods (javac exit 0, runtime exit 0). This shows the chosen literal/dispatch syntax can compile on Java 21; it is NOT a Python test run, Fabric 26.2/Java 25 build, complete source closure, or gameplay acceptance.

**Still unverified:** The model-authored data must be semantically consistent with the actual request and materialized content IDs; a real target classpath and the user's original gameplay trigger must be exercised end-to-end on Minecraft. The source materialization receipt does not claim either. Keep this MR draft and main untouched until the complete Python/Java/Gradle/GameTest/Mineflayer acceptance suite executes.


## Follow-up: checked collection consumption and repair provenance

Materialization alone does not help when a consumer has no legal operation on a returned map. A generic typed predicate path now uses only **actual keys** in the authored data to construct Java `Map.containsKey`, Boolean flag checks, and numerical-boundary comparisons using a verified callback numeric value. The host emits the collection operation and `Number.longValue()/doubleValue()` conversion, not a model-authored Java statement. These are general Map operations, not prompt-specific crop or season cases. The same original Map key/type catalogue is retained for compiler repair and candidate replay, so late edits cannot silently change the predicate's source vocabulary.

The checkpoint code was cross-checked against `construction_direct_writer._save_checkpoint/_read_checkpoint`: its ledger accepts **only nonempty string fields**. Both source data and source work evidence are stored as JSON string fields, with identity/digest checks on replay, instead of untyped nested checkpoint members which would have caused a fresh restart failure.

The isolated Java 21 smoke test verified the nested Java Map/List literal, local producer, condition and effect dispatch pattern. The full GitLab Python suite still has **zero completed test jobs**, and Minecraft 26.2/Java 25 end-to-end verification remains unavailable until an executable runner is available.


## Second independent review: confirmed defects and targeted repairs (2026-11-13)

The prior source-owned producer changes were re-read against the actual construction,
compiler-repair, journal, checkpoint, runtime receipt and immutable collection code.
The following are **code-established defects** rather than hypothetical semantics:

1. **Rejected method shadowed during repair:** `host_callback_repair.repair_callback_body`
   reused `original` for a producer-plan dictionary; downstream rejected-member
   comparison and repair diagnostics then received a dictionary in place of
   the original Java source. Renamed the inner binding and added a targeted
   regression around the original source string.
2. **Data-type erasure:** live `produceRuntime` getters were unconditionally
   declared `java.lang.Object`; typed numeric/String consumers consequently
   could not use their actual primitive return types. A new indexed-symbol
   resolution binds the declared return type to the selected callback receiver
   and matching public zero-argument method/field. Uninspected signatures and
   methods with checked exceptions fail closed.
3. **Overbroad reserved-name rejection:** source verification rejected *any*
   method starting with `observeRuntime`, including unrelated Java helpers.
   It now rejects only exact immutable observer names for this feature's
   original runtime-read obligations.
4. **Retry/candidate drift:** rebuilding the same behavior with an already
   present source manifest raised a spurious duplicate error. An unchanged
   manifest is idempotent; a changed one fails explicitly. The first-pass
   producer graph and its typed plan/keys are retained through candidate
   replay.
5. **Repair silently replacing user-design data:** typed producer repair
   formerly made a fresh model data request even for immutable authored
   configuration. The original plan/content are now mandatory; repair cannot
   change a map's entries under the same method name. Final compilation
   receipts re-check the exact return expression and plan hash against
   original source-owner metadata; a live producer plan can change only to
   another member verified against inspected target APIs and the same
   immutable semantic source name.
6. **No-source behavior false rejection:** the newly introduced integrity
   checker demanded an empty per-behavior plan even where no missing runtime
   value existed. It now accepts an empty obligation list while rejecting
   unexplained producer identities.
7. **Immutable collection runtime crash:** `Map.ofEntries()` and
   `List.of()` create immutable collections, yet a model-authored
   `put()`/`add()` call can compile and throw at runtime. A representative
   Java 21 `Map.ofEntries().put()` reproducer throws
   `UnsupportedOperationException`; a separate positive Java 21 smoke test
   of nested map/list data passed to a predicate and effect returns PASS.
   Source admission now rejects a direct mutator against an authored
   immutable producer local before publishing compilation evidence.

Regressions cover member shadowing, checked native return types, original
content tampering, candidate/receipt replay, unowned observer prefixes,
legitimate empty producer sets, and illegal immutable collection mutation.

**Evidence tiers:** the variable shadow, Object return and manifest conditions
are directly established by repository code; the immutable map crash was
reproduced with Java 21 and is not a Minecraft 26.2 E2E test.
The GitLab CI runner remains unavailable because the last invoked pipeline
was rejected with `ci_quota_exceeded` before jobs started. Therefore new
Python tests are **authored but not executed**, full Fabric 26.2/Java 25
compilation is **not verified**, and release/runtime acceptance is **not
verified**. Do not merge this draft MR to main on these static findings alone.

**Remaining semantic risk:** an authored map value can still be inconsistent
with requirement records or real content identifiers, and indirect mutation
of nested immutable collections or aliasing may not be identified by the
direct-local AST guard. Those require richer provenance tracking and actual
runtime assertions; the current source receipt must not claim gameplay
correctness.
