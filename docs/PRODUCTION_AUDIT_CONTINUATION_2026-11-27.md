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


## Production run 20261127-050640

Archive SHA-256: `8bda4b7923925a854497c08b9febbe7a9223536c52bd749b23227ca579f425ae`; pasted log SHA-256: `4969435bed0c653d97e9990401df060b7b6461ff4a95ef5b9d12229aaf76ea8c`. Base `c76f4619518f3ed5dcefa623742bfb5ebc712b6c`. Archive 471 non-directory entries, 471 distinct content hashes, 39,602,457 uncompressed bytes; 449 unique model requests, all response_finished complete; 170 root trace events including offline-test fixtures (not counted as production failures). Production boundary trace 6e8d228b660f4a59a03414922d813db1, artifact failure trace fee394343ca945819fad13d42c6c5f96 seq 102/103. One observed failed production execution; pasted log and archive refer to same run. 23 independent nodes complete, generate-content-00000023 failed, 24–26 blocked, zero JAR candidates.

JAVA-HEADER-20261127-01: first_pass_java_source.py:513–518 renders opening brace; :1532–1534 used that rendered string as a header ABI; :2280–2287 -> host_callback_body._complete_required_state_effects -> host_typed_callback.value -> host_typed_member_author.author -> scope:238 appended another empty class body, causing JavaRegionParseError missing syntax at 1:106. Actual type metadata must remain unchanged. Normalize producer ABI at source and handle legacy opening-brace format centrally; strict parser validates exact owner and empty body; test plain/open/placeholder headers, inheritance, nested type and malformed/foreign headers. No model or game-version change, no validation bypass. Actual model ran on c76f4619; no JAR/GameTest, new regression tests unexecuted at commit time. Earlier historical archives and feedback recovery still open.


## Production run 20261127-071437

Archive SHA-256 `149336ff184c1e715405e49d6168fadf17b30a84be089a642d98134d3e5ec326`; markdown SHA-256 `6a4fd755013cbca748320c922b2ea17e9141ca7e84777d3395460c58ea49bd44`. Base `3b2ea81acf140d5354fb54a98c4aa8224b94ca2f`. All 471 archive entries read and hashed (39,602,173 uncompressed bytes), parsed 449 model request journals and 170 trace events. 449 requests and 449 complete responses. Production boundary trace 6fe5df1b7e4c4aaebd639a373847c527; artifact failure trace 8586ee79687b4196b69cfdbf93832253 seq 102/103; outer failure seq 104/105. One observed run, not two. 23 independent completions, content node 23 failed, 24–26 blocked, no JAR. Previous class header error no longer occurred on this route.

SYMBOL-ABI-20261127-01: first_pass_java_source.py:2285 -> host_callback_body.py:355 -> host_typed_callback.py:126 -> host_typed_member_author.py:550/545 -> construction_author.py:137 -> construction_retrieval.py:157. Source prerequisite CLASS rows and state accessor CLASS rows omit redundant name required by retrieval. Same omissions in supplemental inspected class and rule owner producers. Correct these producers using a common owner-derived name, preserve qualified owner identity and optional existing alias at retrieval. No guessed API or access bypass. Add actual Java source -> ABI -> scope -> retrieval and legacy nested/ambiguous alias regressions. Exact failing row not logged; both proven producers affected. New tests not yet executed. Full historical audit and gameplay verification remain open.


## Production run 20261127-160518

Archive SHA-256: `bf48ca96d543e65eef733e5b8e050344e14147e79b015fba0b12e95dec213c12`; markdown SHA-256: `08c16137e46778688764903684059adf29cf3eaa6dbc469b1bb092b0fb9e2114`. Tested base `d23602867ed8a69024450e80dbf3722b25274481`. All 472 non-directory entries read/hashed, 472 distinct hashes, 40,027,933 uncompressed bytes; 450 unique model requests with 450 complete responses; 27,656 JSONL records parsed, zero JSON parse errors. One observed production run (archive and markdown duplicate evidence). Artifact failure trace 142aee1b947448f48921013a711a5eb8 seq 102/103, outer trace e288ed9e7b8b485191581f09da5930d2 seq 104/105. 23 independent nodes completed; content 23 failed, 24–26 blocked, zero JAR candidates. Previous header and missing class-name exceptions did not recur on this route.

RETRIEVAL-FOCUS-20261127-01: first_pass_java_source.py:2298 -> host_callback_body.py:921/677 -> host_typed_callback.py:148/124 -> host_typed_member_author.py:553/548 -> construction_author.py:528 -> construction_operation_binding.py:216/62 -> construction_retrieval.py:311/34. prepare:699–731 conflates result-type postings with callable-name postings, promoting absent hinted_prefix (None) into name_weights and strong_name_prefixes and falsely marking exact action available. Split actual successful name focus from bounded result focus; preserve name ranking, typed result filters, semantic admission and access checks. Label distinct retrieval modes. Extend existing exact-return-type regression through intent_compatible and add primitive/reference actual binder regressions and sequential query reset regression. No model/version change, no invented symbol or exception swallowing. New tests not yet executed; actual Minecraft runtime and historical full archive/repository audit remain open.
