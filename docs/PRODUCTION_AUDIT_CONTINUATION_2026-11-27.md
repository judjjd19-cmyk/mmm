# Production audit continuation — 2026-11-27

Base: `f48d3de267085d0ed31ae3bdbb0da52ad632674e`. Repository inventory: 2,557 tracked blobs (inventory only, not fully reviewed).
Source: pasted Colab log 20261127-030736, SHA-256 `146ef870d57c2b7b1e280ae058f8264438cb9bd30c133b1342ee434da387a0f7`.
One observed preflight execution, run ID not supplied. Repeated exception summaries within that file are not separate runs.
Checkout/install/import passed; offline preflight failed batches 2 and 9 of 10; actual model and Minecraft runtime were not reached.

| Finding | Evidence / causal path | Candidate change | Verification |
| --- | --- | --- | --- |
| PRE-20261127-01 | tests/test_runtime_source_scheduler.py:467–509 -> source_runtime_values.py:778–791 -> _schedule_missing_runtime_value:598–611 -> runtime_source_scheduler.py:945 onward; fresh() discarded the rejected expression before the caller could classify no progress; generic unavailable reason masked a repeated rejected candidate. | Preserve distinct no-progress reason in blocked DAG, retain all producer checks; assert blocked receipt and bounded attempt. | Pending actual targeted tests. |
| PRE-20261127-02 | tests/test_source_atom_retrieval_scope.py:15 expected a forbidden rendering term in positive search goals; construction_api_admission.py:58–76 deliberately strips host policy; source_platform_partitions.scoped_responsibility adds restriction; production source atom retrieval uses original clause. | Correct contradictory regression assertion, retain affirmative rendering positive control, add both API regression suites to owner-work verification job. | Pending actual targeted tests. |

No claim of production completion or full audit. Earlier 104-log and 63-ZIP summaries are not original-log coverage. Historical archive inventory and unresolved recovery/index atomicity findings remain open; next step: validate candidate, then integrate only verified changes and resume original-log inventory.

## Candidate verification receipt

Candidate commit: `b257210362c57902142010fe9e912bbd984c638b`. Pipeline 3121617106, job 18417412708: `failed / ci_quota_exceeded`; no runner, no start time, no trace. No candidate tests executed. Main remains unchanged; no verified fix or runtime completion claimed. Library-wide inventory attempt exceeded tool-call limits before returning a complete result; total historical coverage remains unknown. Resume at candidate verification and paginated original-file inventory.

## Main integration and additional audit (2026-11-27)

User explicitly requested direct main integration despite unavailable CI. Main cherry-picks: 9cf2284f (candidate), 6f96f881 (verification blocker record). Candidate runtime tests remain unexecuted; no success claim.

INDEX-20261127-01: project_index.py:update_files previously updated _by_path before all files were read; later I/O exception could leave files, _by_path and manifest inconsistent. Stage all reads before updating views. Fault-injection regression added.
INDEX-20261127-02: project_index_execution_reuse_contract.py:_update_from_receipt previously retained partially refreshed policy snapshots after exceptions and treated missing status as unchanged. Evict all root-specific cached instances on failure or unknown empty receipt. Wrapper also evicts after failed tuning that may have committed earlier hardening writes. Root-isolation and unknown-status regressions added.
Remaining: canonical receipt schema consolidation; execution-feedback retry eligibility before ledger invalidation; historical archive inventory and actual model/gameplay verification. Tests for this change not yet executed.

## Colab regression receipt 20261127-032921

Original log SHA-256: `46591d2987854e5353b6058cc36e9ffdb66a2a0ab845d043820b59bec08bfcef` (33,520 bytes). Tested main: `3006eb0745847d50cd9c82cb48a7eb2afc4c16e4`. One observed preflight run; repeated traceback not additional runs. 9/10 batches passed; 1,519 tests passed, 1 failed, 1 skipped. Earlier failing authoring-repair and COMMON API-scope tests no longer appear in failure list; batch 9 passed. New failure is test_runtime_source_scheduler.py:808 (direct scheduler rejection): obsolete expected NOT_MATERIALIZABLE contradicts the new exact no-progress reason at runtime_source_scheduler.py:1191. Production still rejects the compiler-rejected expression. Repository-wide blob search of both error labels found no additional test expectation requiring the old classification for a rejected candidate. Preserve production checks; parameterize direct scheduler regression to separately verify both reasons, producer node identity, unchanged graph and blocked consumer. Existing fresh-path regression retained. No actual MiMo-9B or Minecraft run; new tests not yet executed. Prior index changes and wider audit remain pending verification.
