# Release downloads and their gates

The `Release downloads` workflow automatically prepares the world installer,
Litematica schematic, ready-made superflat save, source/tools, short `README.txt`,
checksums and validation downloads when a GitHub release is published. It can
also be rerun from Actions for an existing release tag. Existing assets are
preserved; a rerun skips an identical file and refuses to replace a differing one.

**Complete-world publication is currently closed.** The bounded backend has
saved-world component tests, but the complete production circuit has not passed
placement, routing and runtime acceptance. The flat backend still fails its
mapped-resource preflight. Complete-world timing, loading, usable
screen/console operation and full OS execution have not been accepted. There is
no complete-world acceptance validator in this repository yet. The release code
cannot turn a fixture, a green synthesis job, or a caller's JSON `passed` label
into a verified playable computer.

## What happens automatically

1. Check out the release's exact tag commit and find its successful repository
   CI run. All four OS/Python jobs, every physical partition (currently thirteen,
   including the combined clock-control island), behavioral and
   actual-redstone tests, world backend, RTL and full synthesis must be green.
   All three regression partitions and their exhaustive-coverage aggregate are
   required; the aggregate preserves the original combined JUnit artifact.
2. Download **all** original CI artifacts. Ordinary unique names are retained.
   Reruns with the same logical name use stable GitHub artifact-ID suffixes, so
   every original ZIP remains available without overwriting another attempt.
   Required-artifact checks use the original logical names. Expired or missing
   required artifacts block release instead of silently disappearing.
   The clock-control artifact includes the wrapper and all four nested mapped
   children and synthesis logs. The full report retains the exact mapped shell
   and generated parameterized clock interface used for its reconnection.
3. If a successful same-repository, same-commit run provides
   `shamaos-full-world-candidate-<40-character-commit>`, download it. Pull-request
   artifacts and artifacts from another source commit are rejected. Otherwise
   run `tools/build_release_candidate.py`, which invokes the actual full-capacity
   generator with the **bounded** logic backend, including storage and
   mapped-logic resource preflight. A manual workflow run can explicitly select
   `flat`; a published-release event selects `bounded`. This choice only applies
   when generating a new candidate, and never rewrites a downloaded candidate.
4. Independently read the saved Anvil chunks, validate capacities and above-grass
   placement, verify the source/world/evidence hashes, and run the supported
   complete-world acceptance validator. **No such validator is registered yet,
   so this gate blocks every complete-world release today.** There is no CLI,
   environment or configuration override. `release_acceptance.py` requires a
   repository implementation, not a runner name supplied by an artifact.
5. Once those real gates are implemented and pass, export the actual accepted
   saved blocks to count-safe, multi-region Litematica v6 files. Reopen every
   file's compressed NBT and decode every packed palette entry. Create and read-check ZIP downloads,
   generate the guide with the exact tested settings, and publish the complete
   set only after packaging succeeds.

All CI evidence, checked release bundles and blocked-release diagnostics use
**14-day artifact retention**. This applies to newly uploaded artifacts; existing
uploads keep their original expiry. If any required artifact has expired, rerun
CI for the exact release commit before packaging. The release job refuses a
partial evidence set.

This workflow consumes an independently accepted candidate when available; it
does not yet supply the missing whole-computer runtime harness. The fallback
build currently stops at the concrete resource or runtime gate and uploads its
diagnostics. It never falls back to `fixture-world`.

For a direct candidate build, use `--logic-backend bounded` to select the same
backend as the release workflow. Omitting that option preserves the selected
configuration's backend (currently `flat` for `configs/default.toml`). The
effective backend is recorded in both `generation-preflight.json` and
`generated-manifest.json`, and is included in the effective configuration's
digest together with the effective grass datum. Release generation requires
`generator.validate_after_write = true`. Before recording verified topology,
the builder checks that the native Anvil readback passed for the intended
world version and surface, preserved terrain, and counted saved blocks,
chunks, regions and region bytes. Runtime and publication retain their
separate gates.

## Downloads

| Download | Contents |
|---|---|
| `ShamaOS-world.zip` | Java 1.20.4 grass superflat world with the accepted complete machine |
| `ShamaOS.litematic` or `ShamaOS-schematics.zip` | Exact owned machine states; a large machine uses complete standard parts, one common placement anchor, a checked collection index and instructions |
| `ShamaOS-installer.zip` | Folder picker, Windows/Mac/Linux launch scripts, copy installer and download metadata |
| `ShamaOS-source-and-tools.zip` | Exact tracked source revision, firmware, RTL, scripts, examples and docs |
| `ShamaOS-validation.zip` | Complete-world acceptance evidence, generation manifest, exact CI metadata and schematic readback |
| Original `full-soc-*` and `shamaos-tested-fixture-*` ZIPs | Every original CI artifact, with fixture worlds clearly identified as tests |
| `README.txt` | Short nontechnical setup/use/performance guide plus the release's measured settings |
| `release-manifest.json`, `SHA256SUMS.txt` | File checksums, capacity/version/source metadata and tested runtime setup |

GitHub limits each release asset to less than 2 GiB. Large ZIPs or schematics are
split into 1 GiB `.001`, `.002`, ... downloads, each independently hashed, with a
hash for the joined file. The installer joins world parts automatically. The
whole machine is retained; splitting downloads does not reduce capacity.
Litematica v6's `RegionCount`, `TotalBlocks` and `TotalVolume` metadata are signed
32-bit Int tags. The exporter starts another complete standard `.litematic`
before any per-file count exceeds 2,147,483,647. Each occupied native chunk
section remains a tightly cropped region of at most 4,096 cells, avoiding dense
expansion of distant gaps. Small exports retain the `ShamaOS.litematic` filename.
Larger exports use `ShamaOS-schematics.zip`, containing all parts,
`schematic-index.json` and `PLACEMENT.txt`. The index binds ordered part names,
file hashes, individual readback reports, complete aggregate counts and the full
ordered semantic digest. Every part retains the same whole-machine origin and
relative region positions: place **all parts at exactly the same anchor**, with
the same orientation, rather than aligning their separate bounding boxes.
The collection's readback digest must equal the single ordered source scan; no
region or storage capacity is omitted. Each part's metadata is checked again
against its decoded geometry and block states. All output stays staged until
readback succeeds, and existing outputs are never replaced. Binary download
splitting may still divide the collection ZIP; join those download pieces before
unzipping it. The world installer continues to use the accepted world ZIP.
Schematic regions preserve the saved comparator block entities, including their
exact 0–15 output strengths and extra NBT fields. Only their coordinates change
to the region's local origin; a powered comparator is not approximated as 15.
World ZIPs hash the bytes actually copied against the accepted world inventory,
then reopen and rehash every archived member. A changed world cannot pass merely
because the ZIP has valid CRCs or the source files are restored afterward.

## Existing-world installer

The installer asks for a closed Java 1.20.4 grass superflat save and creates a
new sibling save ending in ` - ShamaOS`. It holds a read-only lock on the original,
checks its file inventory, verifies a complete copy before adding anything, and
leaves the original unchanged. It picks chunk-aligned unused ground beyond all
existing overworld chunks, checks world-border and ground-height constraints,
and appends only absent chunks. It does not decode/rewrite existing chunk
payloads, player inventory files or unrelated dimensions. Installed block states,
comparator entities and scheduled block/fluid ticks are checked again after
horizontal translation. Template entity, POI, extra-dimension and world-data
sidecars, or unsupported structure/chunk tags, are rejected rather than silently
dropped; use the ready-made save for such a template. The
finished copy is renamed into place only after verification; interrupted or
failed copies are removed.

The current package layout requires the same grass height as the accepted
template. A taller superflat preset gets a clear error and the option to use the
ready-made save. The program does not push the machine into bedrock or past the
height limit. A future alternative layout must itself pass complete acceptance.

The accepted candidate must include tested translated loading/startup directions.
They may use `{x}`, `{y}`, `{z}`, `{offset_x}` and `{offset_z}` placeholders. The
new save's `START-HERE.txt` gives its actual console teleport and loading setup.
Moving block states alone does not establish that distant circuits stay active;
the separate relocation/loading gate is mandatory.

## Candidate evidence contract

A candidate directory contains `world/`, `generated-manifest.json`,
`acceptance.json` and `evidence/`. Its acceptance record uses
`format: shamaos-full-world-acceptance-v1`, `scope: complete-machine`, the clean
40-character `source_commit`, the installed `observed_capacity_bytes`, and
`world_inventory_sha256` calculated by `release_io.inventory_digest` over the
entire saved-world file inventory. Each gate references nonempty hashed evidence
under `evidence/`.

Required gates are literal physical capacity, global routing, timing, full-world
runtime, controls/screen, app lifecycle, persistence, both mining paths, capacity
faults, loaded chunks, and relocated installation. The record also includes the
usable `console` coordinates; runtime name/version, clock, loading setup,
simulation/render distances and setup steps; and `installer_setup_steps`.

Each gate needs a structured `shamaos-full-world-trace-v1` report bound to the
same source commit, world inventory, complete-machine scope and runner. These
fields are integrity checks only. A future registered validator must replay or
independently assess the actual trace observations for every required case;
merely adding a name or trusting `status: passed` is insufficient. No supported
validator exists at this checkpoint, and tests ensure even invented,
correctly-shaped pass reports cannot pass publication.

## Current tests

The release tests use deliberately small, explicitly named fixtures to check
schematic palette packing, comparator metadata, exact states, count-boundary
collection splitting and shared-anchor reconstruction, split/join and
archive readback, invalid paths/downloads, copied-world preservation, locked
saves, existing-chunk rejection, ground-height rejection and release-gate
failures. These are packaging/installer tests and do not claim a full-world boot.

Sources for the user guide and formats:

- [Mojang tick command documentation](https://www.minecraft.net/en-us/article/minecraft-java-edition-1-20-3)
- [MCHPRS commands and Redpiler](https://github.com/MCHPR/MCHPRS)
- [Distant Horizons versions and setup](https://modrinth.com/mod/distanthorizons)
- [Horizon runtime and mod compatibility](https://playhorizon.dev/docs/faq)
- [Litematica Java 1.20.4 Fabric download](https://modrinth.com/mod/litematica/version/0.17.4)
- [Litematica loading and placement instructions](https://github.com/maruohon/litematica/wiki/Frequently-Asked-Questions)
- [Litematica Creative-mode paste instructions](https://github.com/maruohon/litematica/wiki/Schematic-Pasting)
- [Litematica schematic reader/writer](https://github.com/maruohon/litematica/blob/pre-rewrite/fabric/1.20.x/src/main/java/fi/dy/masa/litematica/schematic/LitematicaSchematic.java)
- [Litematica metadata fields](https://github.com/maruohon/litematica/blob/pre-rewrite/fabric/1.20.x/src/main/java/fi/dy/masa/litematica/schematic/SchematicMetadata.java)
- [GitHub release asset size/count limits](https://docs.github.com/en/repositories/releasing-projects-on-github/about-releases)
