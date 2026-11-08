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



### Colab native server while GitLab CI identity verification is pending

The GitLab CI CUDA package may not exist yet (HTTP 404) because the GitLab
account has not completed CI identity verification. A missing package is
handled as a **cache miss**, not a corrupted binary. The notebook defaults to
`ALLOW_FIRST_NATIVE_BUILD=True` and `PERSIST_BUILD_CACHE=True`: use a
verified CI prebuilt first; otherwise restore an architecture/source-specific
Google Drive build cache; finally compile the pinned source **once** and save
its verified executable and adjacent libraries for later sessions. The Drive
contains only the build cache and run outputs, not the source repository.
Once a CI package is published, it remains the preferred prebuilt source.
If a published asset fails its SHA-256 or native manifest/ABI checks, setup
fails rather than silently accepting it or compiling a substitute.

### GitLab CI prebuilt dependency cache (canonical)

M.M.M builds pinned Gradle runtime archives and pinned CUDA llama-server binaries
in **manually triggered GitLab CI jobs**, then publishes SHA-256-verified outputs
to the project's GitLab **Generic Package Registry**. Open
[Build > Pipelines](https://gitlab.com/judjjd19/mmm/-/pipelines), create a
pipeline from `main`, then play `bake_gradle_dependencies` or
`bake_native_llama_cuda`. Native CI defaults to SM75 (Colab T4); for
SM80/SM89 set the `MMM_CUDA_ARCH` pipeline variable to 80/89.

The notebook checks a matching verified native bundle/cache before any
compilation. **Until CI has successfully published the packages**, the first
Colab run may need a pinned local CUDA source build. This is enabled by default
(`ALLOW_FIRST_NATIVE_BUILD=True`) and its verified result is preserved to
the user-owned Drive cache (`PERSIST_BUILD_CACHE=True`) for later runs.
Published assets with invalid hashes, manifest or architecture are rejected;
a corrupt package is never silently replaced with an unverified binary.
Gradle uses SHA-256-verified packages or its official distribution as fallback.
No scheduled CI, push-triggered CI, or automatic third-party mirror is used;
trigger these jobs manually only when pinned runtime versions change.

## Google Colab

The M.M.M source repository is **GitLab** `judjjd19/mmm`. Download the
canonical `.ipynb` from GitLab and choose **File → Upload notebook** in Colab.
Cell 2 clones/fetches GitLab `main` at `/content/mmm-gitlab`, refuses dirty local
checkouts, and never destructively resets the workspace. Reopen the notebook
when the GitLab `main` changes, then restart the runtime.

**Cache location and lifecycle**: GitLab CI's Generic Package Registry
remains the preferred immutable binary source. When it has not published the
required CUDA architecture yet, Colab restores a verified user-owned Drive
build cache or runs one explicit pinned-source build. Default options are
`PERSIST_BUILD_CACHE=True`, `ALLOW_FIRST_NATIVE_BUILD=True`, and
`SAVE_TO_GOOGLE_DRIVE=True`. The repository code always comes from GitLab,
not Drive. Disable the fallback manually when CI packages are available.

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

The checked-in notebook currently exposes these model profiles:

- `MiMo-V2.6-9B_6GB`
- `Qwen3.8-27B_18GB`
- `fast_test`

The optional local CUDA llama-server cell uses the same resolved planner configuration. Google Drive storage is enabled by default, and resumable runs reuse completed work instead of rebuilding it unnecessarily.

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
