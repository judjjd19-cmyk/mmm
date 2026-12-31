# M.M.M Make Mincraft Mode

[M.M.M Colab 노트북 파일 바로 받기 (GitLab main)](https://gitlab.com/judjjd19/mmm/-/raw/main/M.M.M_Make_Mincraft_Mode_Colab.ipynb)

Colab에서 **파일 → 노트북 업로드**로 열 수 있습니다. Google Colab은 GitHub 노트북은 직접 열 수 있지만 GitLab 노트북을 동일한 형태의 1-click URL로 불러오는 기능은 공식 지원하지 않습니다. 따라서 동작하지 않는 Open in Colab 배지는 표시하지 않습니다.

[GitLab에서 노트북 원본 보기](https://gitlab.com/judjjd19/mmm/-/blob/main/M.M.M_Make_Mincraft_Mode_Colab.ipynb)

M.M.M turns a natural-language request into a Minecraft Java on the host-selected executable target mod plan, lets the user revise and approve that plan, then creates or patches the mod project. It does **not** produce standalone maps, world saves, world ZIPs, schematics, Litematica files, or external Builder block-delta jobs.

World generation is an ordinary mod capability. Structures, biomes, dimensions, ores, configured features, and placed features are generated only when the requested mod needs them, and remain inside the Fabric source project and data resources.

## Mod development methods

Every request starts from the same production baseline and adds only the capabilities the mod requires:

- lock Minecraft, Fabric Loader, Fabric API, Yarn, Loom, Gradle, and Java versions;
- separate common/server-safe code from client rendering, screens, keybinds, and model registration;
- generate typed registries and data resources for items, blocks, recipes, loot, tags, models, blockstates, and language files;
- prefer Fabric events, using Mixins or access wideners only when the public API cannot implement the requested behavior;
- keep networking and state changes server-authoritative with validation, permissions, rate limits, persistent-state schemas, migrations, and restart tests;
- add configuration, entities, rendering, GeckoLib animation, audio, commands, multiplayer systems, or mod-owned worldgen only when requested;
- verify source with static checks, Eclipse JDT LS, Gradle, GameTest, dedicated-server loading, JAR inspection, runtime checks, SBOM, and provenance before release.

The full method matrix is in [docs/MOD_DEVELOPMENT_METHODS.md](docs/MOD_DEVELOPMENT_METHODS.md).



### GitLab CI prebuilt dependency cache

M.M.M uses GitLab CI **manual jobs** to build the pinned CUDA `llama-server`
binaries for SM75 (T4), SM80 (A100) and SM89 (L4), and to fetch SHA-256-pinned
Gradle archives. Artifacts are published in the project's **GitLab Generic
Package Registry** and verified by SHA-256, the native manifest, architecture,
linkage, and the pinned `llama.cpp` source revision.

[Open GitLab pipelines](https://gitlab.com/judjjd19/mmm/-/pipelines) to create
a pipeline on `main`, then start the manual `bake_gradle_dependencies` job
and the relevant native job: `bake_native_llama_cuda_sm75` (T4),
`bake_native_llama_cuda_sm80` (A100), or
`bake_native_llama_cuda_sm89` (L4). These are independent fixed jobs;
pipeline variables or extra permissions to set them are not needed.
GitLab.com may require
[identity verification](https://docs.gitlab.com/ci/debugging/) before the
GitLab-hosted runner can run these jobs; use **Verify my account** in the
pipeline error banner.

**Colab reads only GitLab CI prebuilt native binaries.** It never searches
Google Drive for build caches and never compiles CUDA locally. Missing
unpublished native packages fail explicitly until the corresponding CI job
has succeeded; corrupt packages fail verification. A local disk cache of
previously verified GitLab packages may be reused within the runtime.
`SAVE_TO_GOOGLE_DRIVE` controls **user-generated output files only**, not
build dependencies. Gradle has a SHA-256-verified official distribution
fallback when its GitLab package has not yet been published.

## Google Colab

The M.M.M source repository is **GitLab** `judjjd19/mmm`. Download the
canonical `.ipynb` from GitLab and choose **File → Upload notebook** in Colab.
Cell 2 clones/fetches GitLab `main` at `/content/mmm-gitlab`, refuses dirty local
checkouts, and never destructively resets the workspace. Reopen the notebook
when the GitLab `main` changes, then restart the runtime.

**Cache location and lifecycle**: The pinned native runtime and Gradle
archives are produced by manual GitLab CI jobs and published to the
versioned GitLab Generic Package Registry. Colab downloads verified native
bundles for the detected CUDA architecture. It does **not** read/write
Google Drive build caches and does **not** compile `llama.cpp`. If a required
native package is not published yet, Colab reports the missing GitLab
package instead of silently building it. `SAVE_TO_GOOGLE_DRIVE=True` controls
saving the **generated mod output**, not dependency caches.

**First CI run prerequisite**: GitLab.com Free accounts may require account
identity verification before shared-runner pipelines can be created. An
unverified account may receive `Identity verification is required in order
to run CI jobs`. Complete GitLab's own verification prompt, then start the
manual `bake_gradle_dependencies` job and per-architecture
`bake_native_llama_cuda` jobs. Do not expect the packages to exist until
the jobs actually succeed.


The repository has one canonical notebook: [`M.M.M_Make_Mincraft_Mode_Colab.ipynb`](M.M.M_Make_Mincraft_Mode_Colab.ipynb).

Choose `RUN_MODE` in the first cell:

- **Full** — write and save the plan, then prepare and build the implementation.
- **Plan** — write and save the plan, then stop without preparing production contracts.
- **Revise** — upload an existing source/release ZIP, write a revision plan, then patch the project.
- **Execute** — load a saved plan and build its implementation.

The Planner retrieves local task templates, decomposes the original request into
distinct features and source-search queries, and saves that feature ledger alongside
the supporting design in an `mmm/authored-plan-v2` document. Model responses use small,
bounded JSON pages. The ledger preserves the whole request even when one worksheet
concern has only four records. Irrelevant concerns are skipped, and state authoring
receives the preceding behavior design. Legacy plans remain loadable.
Dense source pages continue after 32 features without expanding each model response.

Runtime worksheet records have one persisted execution owner before Typed IR is
authored. Custom gameplay hooks belong to their feature implementation; retained
UI transactions keep their exact action identities. This prevents the limited
Typed dispatcher and generated feature callbacks from both applying one effect.
After dependencies are generated, the coder receives their actual Java declarations
and bounded source excerpts, alongside assigned state and atomic mutation records.
Independent ownership calls use the measured native model slots and retain input
order. Execution reads pure record/source views without importing planning models.

Production generates feature code directly from the selected Minecraft/Fabric
API and the current project. The planning and execution path does not retrieve
external mod candidates, transplant donor source or install source-reuse proofs.
Compiler diagnostics retain the failed Java source for repair. Real build,
GameTest and runtime evidence remain independent acceptance gates.

Successful model calls emit a compact completion line; failures and periodic progress
remain visible. Set `MMM_LLAMA_LIFECYCLE_VERBOSE=1` for detailed transport lifecycle logs.

The notebook does not require an engine ZIP. The setup cell safely clones or fast-forwards the official GitLab `main` (`https://gitlab.com/judjjd19/mmm.git`), verifies the checkout, and prints the actual commit used. It does not perform destructive `reset --hard` or `git clean`. If a Colab tab predates an engine/setup change, reopen the notebook and restart the runtime before running the cells again.

Colab defaults to `Muse-Glimmer-1.5-30B-Nagi-v2` (10.03 GiB GGUF) with the official 1.88 GB DFlash-2 drafter. Optional profiles are `Muse-Glimmer-1.5-30B-Omega` (14.57 GiB GGUF) and the existing `Qwen4-35B-A3B-KLX-IQ1_S`. Muse uses native engine placement/cache management and native OpenAI tools with effort levels low, medium, high and xhigh. Muse defaults to the official llama.cpp b13741 CUDA 12.8 x64 release (pinned source and both SHA256 asset digests), validates driver API >=12.8, library linkage, exact server version and CUDA-device enumeration before model load. Its separate GitLab immutable CI bundle remains selectable with `MMM_MUSE_NATIVE_DISTRIBUTION=gitlab` when the matching bake job is published. Qwen retains the original GitLab bundle. No fallback to a smaller model.
The explicit Qwen4 profile uses a 32K context with one slot, Flash Attention, Q8 KV cache, lazy
PLE reads via mmap, and native GPU/CPU memory fitting. Speculative decoding is
disabled for Qwen4, not Muse. `fast_test` remains available for deterministic pipeline checks.

Qwen4 uses `high` for open-ended analysis and reviewed tool conversations,
`low` for bounded JSON pages, and `xhigh` for host-confirmed corrections.
The same tool and JSON schemas still govern the final output. Explicit
non-thinking requests and routine required tool emission use `off`.
The token budget reserves room for the answer before allowing reasoning.

The Qwen native CUDA llama-server is fetched from the GitLab CI Generic Package Registry; Muse uses the verified official release as described above. Google Drive output saving is optional and never used for CUDA or Gradle build dependency caches. Resumable model-generation work is independent of build binary distribution.

`PERFORMANCE_MODE` defaults to `Auto`. On a cold or cache-invalid run, the engine measures the live CPU, system RAM, and GPU budget, probes one, two, and—when feasible—four shared llama-server slots, and keeps the best deterministic candidate that clears the minimum-gain gate; an exactly matching cached decision is reused. `Latency` favors one request at a time; `Throughput` favors concurrent independent planning and implementation pages. All slots share one resident model, and each batch is merged and validated deterministically. Large projects remain paginated instead of using an unbounded single model response.

## Local Python

Production compiles declaration-only concerns such as
`persistence.stored_state` directly from canonical records. New authored plans
persist a Typed PlanIR when preparing production. Supported Typed PlanIR operations are
validated and lowered to `AuthoredProgram.java` by a deterministic host compiler;
state operations use the canonical structured-state compiler and
`AuthoredStateModel.java`. These production paths do not invoke the coder, Java
structure assembly, paging, completion decisions, or model repair, and the
orchestrator does not load the model router for Typed PlanIR generation.

Unsupported Typed IR operations are rejected at the planning boundary and checked
again at production. Original gameplay callbacks have their own persisted source
implementation owners and receive actual prerequisite APIs. Legacy saved plans without Typed PlanIR retain the
compatibility path so old artifacts remain readable.

```python
from minecraft_mod_ai import CompleteModAISession, resolve_mod_development_methods

methods = resolve_mod_development_methods(
    "Make a seasonal farming and cooking mod."
)
print(methods["method_ids"])

session = CompleteModAISession(output_root="mmm-output")
plan = session.plan("Make a seasonal farming and cooking mod.")
print(plan.message)
plan = session.revise("Remove combat and add a winter greenhouse.")
result = session.build(plan, source_only=True)
print(result.release_zip)
```

## Codex plugin

The optional plugin bundle is in [`plugins/mmm-minecraft-mod-ai`](plugins/mmm-minecraft-mod-ai). It packages the conversational entry skill and stage-specific M.M.M MCP configuration. Its `mmm-generation` server exposes the mod-only generation surface and does not expose standalone map or external Builder tools. Colab and Python usage do not require the plugin.

## Scale

There is no fixed product-wide cap on feature count, module count, or total mod scope. Large plans are split into bounded, resumable work instead of one oversized prompt or file. Minecraft and Java formats, GPU/RAM, disk, model runtimes, and session quotas remain real execution limits and are treated as per-task resource boundaries.

## License

[MIT](LICENSE)


## Integrity registration and execution evidence

`minecraft_mod_ai.integrity_bootstrap.bootstrap_integrity()` registers all 346
canonical leaf callables, their 692 input/output schemas, executable validators,
and the actual YAML templates as one authority. Missing files, conflicting
registrations and changed source fail closed. There are no `LENIENT` identities.
Registration is separate from production admission: packaged leaf bindings remain
`not_reviewed` until a matching candidate has real compile and GameTest evidence.
A generic registered callable does not prove all 346 Minecraft behaviors.

The generator consumes an explicit HOST render mold and bounded, schema-constrained
slots. A candidate is generated in isolation, tested with Gradle, then admitted
through `integrity_catalog.admit_evidenced_leaves`. Production dispatch checks the
same input contract, generated content, implementation, validators, schemas,
classpath, side and content-addressed evidence before materialization or reuse.

```bash
python tools/integrity_pipeline.py registration --minecraft 1.20.1 --output registration.json
python tools/integrity_pipeline.py inspect --minecraft 1.20.1 --loader fabric --namespace named --java 17 --jar minecraft.jar --mappings mappings.tiny --source-namespace official --output api.json
python tools/integrity_pipeline.py candidate --help
python tools/verify_integrity_minecraft.py --output .mmm/integrity-validation
```

The inspection command parses JVM class files and Tiny v2 names/descriptors;
API epochs are derived from declarations and separated by loader. Java validation
uses the installed JDK compiler for syntax and classpath symbol attribution.
Use a JDK matching the requested target. The reproducible evidence probe requires
JDK 17 and network access, and runs Fabric 1.20.1 item registration through Gradle
and a real GameTest. Its result is scoped to that item fixture and target.
Evidence retains raw source, actual Gradle classpath, compiled classes, logs and
XML test reports under the selected output directory. CI uploads these records.
Missing evidence or zero executed tests never authorizes production.

### Visual resources: no FLUX or standalone texture packs

M.M.M no longer creates standalone texture/resource-pack ZIPs or generates
AI textures using FLUX, diffusers, rembg/BiRefNet or other image backends.
New complete proposals do not schedule image asset jobs, and old proposals with
AI texture assets are rejected until migrated. Colab's normal installation no
longer includes the `image` dependency extra or its image-model preflight.

Fabric mod resource **documents** remain supported: item/block models, blockstates,
recipes, loot tables and their references are required for gameplay. The
extended-content generator uses existing vanilla Minecraft textures as a **generic
temporary appearance** where custom image files were previously generated. It
must not claim original artwork or custom visual quality. Existing valid
mod-owned PNG resources are preserved. Missing entity UV textures or GUI artwork
that cannot be represented by vanilla references must be reported as unsupported
rather than silently invented.

The retired image code remains in some legacy modules for compatibility and
test migration, but it is not an active production backend. The
`generate-textures` skill is retired in both canonical and packaged plugin
skills, and the `asset-generation` capability is not buildable.

### Plugin versus mod dependencies

`capability_plugins.py` is an internal M.M.M capability manifest, not a
generator of separately distributed Bukkit/Paper plugins. The deliverable is
a **Fabric mod JAR** built for the exact version and loader the user selects.
The direct implementation path never searches for external mods, fetches donor
source, or selects replacement implementations. Dependencies explicitly provided
by the user remain subject to selected-target compatibility checks.
A standalone Paper/Bukkit plugin would require a different supported target and
is not produced by this pipeline.

### Direct construction verification

MMM creates Java sources from the selected Minecraft/Fabric API and the current
project's compiled classpath. The pipeline must preserve exact generated Java
on failure, pass compiler diagnostics into repair, and require the real Gradle,
GameTest, and runtime acceptance gates before declaring completion.

External mod catalogue search, donor-source downloads, source transplantation,
reuse candidate plans, and associated model reviews are not production steps.

Run the targeted direct-path contracts with:

```bash
python -m pytest -q tests/test_external_source_reuse_removed.py tests/test_request_feature_implementation.py tests/test_feature_work_order.py
```
