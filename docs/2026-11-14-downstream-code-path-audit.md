# MMM downstream code-path audit — 2026-11-14

## Scope and verification discipline

Base: `judjjd19/mmm` feature branch `fix/source-owned-runtime-producers-20261113` at `fb6cd3f8`.
Continuation branch: `fix/source-owned-runtime-downstream-20261114`.

Enumerated the full tracked repository tree (2,404 blobs at the pre-report source snapshot (2,405 including this audit file)): 701 production Python modules under `minecraft_mod_ai/`, 849 Python test files, plus notebook, configuration, native Java, JavaScript, CI, tooling and docs. This is **repository-wide inventory and targeted cross-component code review**, not a claim that every line of every file received manual semantic verification.

Investigated production chains:
- Qwen/llama model structured output and typed action source ABI;
- source-owned Java producers, callback statement effect admission, event registration and compilation context;
- artifact job materialization → output ports → independent graph validation → checkpoint/retry;
- source coverage → independent Mineflayer/GameTest/visual runtime evidence → release gates;
- clean-room reproducibility, Java bootstrap extraction, and stale release replacement.

Native `git` checkout, complete Python test suite and Minecraft runtime were not available in this connector-only review. New regression tests were committed but **not executed**. GitLab pipeline [3066142895](https://gitlab.com/judjjd19/mmm/-/pipelines/3066142895) reported `ci_quota_exceeded` on all 21 jobs with `started_at=null`; the CI runner never reached Python. No Fabric/Gradle/JDK or Mineflayer acceptance is claimed.

## Confirmed defects repaired on the continuation branch

| Area | File / condition | Repair |
|---|---|---|
| Evidence | Generic Gradle GameTest success previously manufactured synthetic testcase-specific XML | Require exact native passing testcase and refuse legacy synthetic attestation |
| Release | Proposal factory defaulted to `external_runtime_required=False` despite dataclass default True | Require runtime evidence unless explicitly opted out |
| Source effect | Return-only, literal-false branches, detached temporary mutations qualified as effects | AST-aware synchronous reachable effect guard and negative regressions |
| Runtime data | Immutable configuration map/list direct, aliased or nested mutations could compile then throw | Bound source provenance across direct/local/nested collection mutation paths |
| Producer wiring | Unexecuted producer/consumer handler code qualified as connected | Reject unreachable calls inside handler |
| Event registration | Unreachable listener or registrar code appeared connected | Require reachable real registered callback |
| Parser liveness | Malformed listener parsing could retry the same `register(` position forever | Advance scanner on every rejected candidate |
| Checkpoint | Failed post-publication validation stranded modified file bytes, making retries drift | Roll back uncommitted file bytes and validate before checkpointing |
| Ports | Generator could publish a port, then fail after exposing unverified graph state | Retract this job's newly published uncommitted ports |
| Artifact receipt | Existence alone accepted as final proof, ignoring bytes, symlinks or path escape | Verify materialization status, regular in-project file and exact SHA-256 |
| Packaging | `.resolve()` before stale-target symlink test followed external symlinks into delete | Reject symlinked destination and parent hops before unlink/rmtree |
| Clean room | Verification snapshot directory cleanup could follow symlink to unrelated files | Reject symlinked workspace target/parent and unexpected path type |
| Java bootstrap | JDK tar could write a file under an archive symlink descendant | Reject special tar nodes and archive-link descendants |
| Runtime status | Later process liveness could promote an earlier FAIL receipt to PASS | Preserve earlier failure across terminal status refresh |
| JSON transport | A valid nested object could be salvaged from a broken enclosing model JSON object | Recover only top-level JSON candidates; preserve prose-wrapped JSON support |
| Typed execution | Literal-false/short-circuited event guards counted as live gameplay mutation | Shared event-aware mutation proof; tri-state boolean branch reasoning |
| Typed UI | Explicit `action(a,b)` signature discarded when saved metadata had `inputs=[]` | Restore named operands at the source ABI boundary; do not count AI-authored empty form as waiver |

A focused CI job `verify_downstream_source_integrity` checks Python compilation and affected regression suites when an executable runner becomes available. CI submission is not CI success.

## Remaining risks and blocks — NOT fixed or validated

1. **No grounded child behavior-observation producer found.** `construction_coverage.summarize_construction_coverage()` consumes `construction_behavior_observations` from runtime/playtest receipts. Branch-scoped repository code search finds that key only in its consumer, with no producer. Requirement-level release evidence stays `RUNTIME_UNVERIFIED` (fail closed). Do not invent PASS records.
2. **Acceptance-test labels are not semantic entailment.** `run_playtest()` binds a real precondition-false and postcondition-true Mineflayer `wait_for` to an approved acceptance title. This shows a state transition, not by itself proof that it implements the original specific behavior. Require a requirement-owned stimulus/effect assertion contract, original source IDs and independently observed outcomes before treating it as gameplay semantics.
3. **Structural source effects remain necessary but not sufficient.** A reachable external Java call may target the wrong world, player, owner or state. Real targeted game tests and ownership checks remain necessary.
4. **Checkpoint transaction covers primary artifact bytes and ports, not every sidecar or legacy cleanup.** `integrity_dispatcher.execute_generator_job()` may write coverage metadata and retire an old client candidate before the independent graph validator commits the job. These must be staged/committed or separately reversible to claim full transactionality.
5. **Manual per-line inspection of all 701 Python production files plus 849 tests and notebooks not completed.** A complete evidence claim requires code scanners and an executable full-project test runner. Pattern-only suspicious matches (e.g. `ast.literal_eval`, `model.eval()`) were not mislabeled as arbitrary Python code execution.

## Required acceptance before merge

- `python -m compileall -q minecraft_mod_ai tests tools` and focused PyTest regressions pass;
- all affected source and checkpoint suites pass, including concurrency, cancellation and replay;
- complete Java 25 / Fabric 26.2 build, native GameTest XML, independent Mineflayer behavior assertions and visual receipts;
- negative tests show unchanged original requirements are not silently projected away, state writes hit the verified owner, and no release proof is fabricated;
- only then consider a merge request into `main`.

**Assurance today:** source patches and regression cases committed; test execution blocked by GitLab CI quota; correctness of every change and whole-system E2E **unverified**.
