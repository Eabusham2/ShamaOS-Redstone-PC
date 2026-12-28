# Memory hierarchy and physical efficiency

## Capacity contract

| Memory | Bytes | 4 KiB banks |
|---|---:|---:|
| Executable cache / fast region | 4,096 | 1 |
| Main RAM | 98,304 | 24 |
| Persistent flash | 204,800 | 50 |
| VRAM | 16,384 | 4 |
| **Total** | **323,584 (316 KiB)** | **79 full banks** |

That total contains **2,588,672 physical stored bits**. The latest owner
instruction selects **200 KiB flash** with a history-save temporary-copy budget
of at most 8 KiB. The implemented 128-byte record journal uses existing reserved
metadata, preserves every record and supports interrupted-save recovery without
allocating a replacement history extent. The renewed cache reduction request halves physical cache to 4 KiB; RAM remains
96 KiB and VRAM 16 KiB. The original 8 KiB executable RAM window remains, with
its first 4 KiB cached and any tail executed directly from RAM. The screen and
application feature contract remain intact; every bit is physical storage.

Each default bank contains 1,024 words of 32 bits. Flash therefore has exactly
204,800 bytes in 50 full banks. The generic half-bank implementation and its
250 KiB regression fixtures remain supported, but the default machine no longer
needs a partial bank. Capacity does not change when banks are stacked vertically.

## Compact bit cell

Each cell stores one binary bit in a locked repeater. The default bit pitch is
four blocks. Word pitch is six. Three separated vertical planes carry data,
storage/read gates, and the read-return bus.

A target block makes the straight data column connect into its two-torch riser
without an extra dust branch. The selected row unlocks the storage repeater;
other rows remain locked. An independent subtract comparator masks read output.
That comparator directly powers the second riser. Directed input and spacing
prevent neighbouring data/read signals from feeding back into storage.

Row-bus refresh repeaters avoid every perpendicular lock/read tap. A fixed
repeater interval that happens to land on a side tap can break a cell despite
looking connected, so refresh placement accounts for the actual bit pitch.
Supported wider pitches are also behaviorally tested.

### Measured cell improvement

Counts below include support blocks and internal bank buses, using the real
emitter. They exclude binary row decoders, bank-selection backbones, synthesized controllers, display,
CPU/GPU logic and external routes.

| Metric, one 4 KiB bank | Eight-block pitch | Five-block pitch | Current four-block pitch |
|---|---:|---:|---:|
| Placed blocks | 2,511,744 | 1,991,552 | 1,864,576 |
| Placed blocks per stored bit | 76.65 | 60.78 | 56.90 |
| X/Z chunks touched at an aligned origin | 6,560 | 4,630 | 3,858 |
| Capacity | 4,096 bytes | 4,096 bytes | 4,096 bytes |

Each shorter horizontal lock and mask line saves 31 conductors and 31 supports
per row. Across 1,024 rows this removes **126,976 blocks per bank**. Across the
79 installed banks it removes **10,031,104 operations** and brings storage and
internal bus emission to **147,301,504**. A 2 KiB bank emits 932,736 blocks.
The input tower now drives south along its own data column. An eastward
three-block tap on the tighter pitch also drove its neighbor during a write.
The [native results](evidence/four-block-memory-runtime.json) cover full and
half banks, all 32 data bits, stacked write broadcasts and shared read returns.

These counts are measured design costs, not physical lower bounds or full-machine
counts. Wider spaces/extra duplicated buses in the previous layout were not an
unavoidable consequence of the required memory capacity.

`shamaos generation-preflight` recalculates counts/chunks against the current
source and exact bank alignment. Reports include source hashes; don't reuse an
old benchmark after a cell/layout change. The native write benchmark and chunk
packing can change generation time and file size without changing physical
capacity or the placed-block count.

## Stacking, wiring and generation are separate optimizations

Stacking the same banks over one another reduces horizontal footprint and the
number of X/Z chunks. It does **not** by itself remove any of their blocks. It can
also shorten shared wiring if the bank-selection, data and read-return
backbones are redesigned around the stack.

The default world has grass at Y=-61 and the lowest circuit support at Y=-60.
The revised **79-bank** layout uses **three horizontal memory columns**. Two
hold flash (30 + 20 full banks). The third
stacks cache's one bank, VRAM's four and RAM's 24, with four-block separators
between independent fabrics. It reaches Y=295; flash reaches Y=299 and the upright screen reaches Y=304. Grass, dirt
and bedrock remain intact. Higher grass presets fall back to fewer layers or
separate columns when the shared stack cannot satisfy world-height and routing
clearance. The complete upright screen separately requires grass at Y=-46 or
lower; fitting the memories alone is not sufficient for a complete build.

Each data bit now has an isolated upward read-return column. Every bank injects
through its own repeater, and the selected word exits beside the top bank.
This replaces the descending return stairs and per-bank horizontal tails while
preserving all stored bits. The local control ceiling does not increase. At the
same 200 KiB capacity and final console geometry, this change removes **781
occupied chunks**, **6,235 envelope chunks** and **977,952 placements**. The
tradeoff is different settling behavior: some paths improve while return-to-zero
and other bank paths take longer. Actual tests enforce explicit settle/clear
boundaries; no whole-machine speedup or shorter production clock is inferred.

The matched 30-bank, two-row, eight-bit comparison measures worst read settling
at 265→208 redstone ticks, mean read at 172.63→207.03, and worst clear at 92→200.
These figures explain why the new circuit is a footprint improvement with a
timing tradeoff. Full-depth and tall-column tests use their own conservative
settling phases; the complete clock still requires route-derived timing closure.
The [matched read/clear report](evidence/upward-return-read-clear.json) retains
the per-bank observations and comparison scope.

The production memory interface uses **10 binary row-address wires per fabric**
plus bank selection and data/read/write signals. Each full tile contains a real
1,024-row decoder; the final partial bank masks uninstalled rows. This replaces four sets of 1,024 system-wide row wires with
four sets of ten, eliminating **4,056 global row-select wires**. Decoder blocks
and local returns are included in the following counts. The tradeoff is local
logic in exchange for fewer long connections; it is not a measured whole-machine
speed claim.

The compact controller latches the address and data at edge E0, then
asserts read enable at E1. Each write uses a registered, reset-guarded
commit pulse and a full hold cycle. No operation seeks through rows.

| Operation | Read sample | Commit pulse | Ready goes high | Clocks per transaction |
|---|---|---|---|---:|
| Read | E3 | None | E3 | 5 |
| Write all four bytes | Unneeded | E2–E3 | E4 | 6 |
| Write with any other byte mask | E3 | E4–E5 | E6 | 8 |

The last column includes the edge that consumes the ready response.
A complete write already has the final word at E0. The shorter path
keeps read enable high across commit but does not need the returning
data. A partial write merges unstrobed bytes from the old word. Even a
zero-byte mask commits once, preserving the word. The controller phase
counts describe the logical interface. Physical clock limits depend on
the final route, decoder and storage timing.

| Fabric | Bank modules | Logical tiles | Storage-only chunks | With local controls and decoder |
|---|---:|---:|---:|---:|
| Cache | 1 | 1 | 3,465 | 7,328 |
| Main RAM | 24 | 1 | 3,465 | 6,558 |
| Flash | 50 | 2 | 6,930 | 13,116 |
| VRAM | 4 | 1 | 3,465 | 6,943 |
| **Occupied union, sharing cache/RAM/VRAM X/Z** | **79** | **3 horizontal columns** | **10,395** | **20,446** |

The three non-flash fabrics share horizontal chunks at different heights.
Their occupied union is **7,330 chunks** with local wiring; adding their separate
counts would overcount **13,499 chunks**. Storage alone occupies 26 region files
and has a **42,790,912-byte** minimum Anvil sector/header cost. That is a lower
bound, not a forecast of the compressed world file size.

Storage cells/internal bank buses emit **147,301,504 placement operations**.
Local selectors/returns add **36,680,118**, binary decoders **3,662,424** and
screen/controls/debug/clock **2,391,919**, producing **190,035,965 regular-component
placement operations**. These are emission operations, not a claim of that many
unique blocks in a complete world. Every default bank is full; the smaller
capacity is implemented by fewer literal banks, without inaccessible padding.

| Measured regular component | Occupied horizontal chunks |
|---|---:|
| Cache + RAM + VRAM shared column, including local wiring | 7,330 |
| Flash, including local wiring | 13,116 |
| Screen | 108 |
| Keyboard/controller circuitry | 47 |
| Debug panel | 9 |
| Clock | 17 |
| **Regular-component union** | **20,627** |

The full 320×180 panel now stands upright, with three-block column pitch and
two-block row pitch. Its **2,371,162 placements / 108 occupied chunks** are
checked against the actual emitter. The previous horizontal five-by-four panel
used 2,482,200 placements and 5,084 chunks: the new panel saves **111,038
placements / 4,976 occupied chunks (97.88%)** without changing logical resolution
or VRAM. Real GPU dirty-row writes pass through the production bridge into the
full physical panel, checking all 57,600 lamps after each of 73 steps. The bridge
corrects alternating row polarity. Rectangular physical pitch widens the image;
the standing-view projection and obstruction checks are distinct from actual
Minecraft-client legibility and complete-world routing.

At the default origin the compact layout spans X = −2,685 through 3,519
and Z = −1,424 through 513. Its 6,205 × 1,938 blocks span 388 × 122 chunks.
The fixed devices touch 34 regions and require at least 84,766,720 bytes
of Anvil sectors and headers. The generator turns the whole storage area
about a chunk corner. Every address retains the same bank, word and bit
order. The flash and RAM readers use the recorded orientation when locating
the locked repeaters. Older saves default to north/south storage.

| Checkpoint | Regular occupied chunks | Envelope chunks | Regular placement operations |
|---|---:|---:|---:|
| 192 KiB RAM / 500 KiB flash | 67,192 | 186,615 | 444,728,976 |
| 96 KiB RAM / 500 KiB flash, shared memory column | 53,482 | 135,993 | 391,253,772 |
| 96 KiB RAM / 250 KiB flash, horizontal 5×4 screen | 36,533 | 116,688 | 235,478,992 |
| 96 KiB RAM / 200 KiB flash, upright screen, final console, descending returns | 24,109 | 92,235 | 203,500,256 |
| 96 KiB RAM / 200 KiB flash, 8 KiB cache and upward returns | 23,328 | 86,000 | 202,522,304 |
| Same memory/screen layout with 4 KiB cache, before clock interlock | 23,328 | 86,000 | 200,066,290 |
| 4 KiB cache with the stopped-clock interlock | 23,328 | 86,000 | 200,067,009 |
| Four-block memory pitch with isolated write taps | 21,397 | 83,600 | 190,035,905 |
| Chunk-aligned decoders, staggered flash, display and input probes | 20,627 | 59,094 | 190,035,965 |
| Storage across the back of the console | 20,627 | 51,992 | 190,035,965 |
| **Shorter approach over the front flash stack** | **20,627** | **47,336** | **190,035,965** |

The 30-bank and 20-bank flash stacks reach different heights. The
[layout calculation](../src/shamaos/layout.py) measures the stair run above
each tile and its decoder. This moves all four memory systems 192 blocks
closer to the operator without moving the display or any control. The bank
and bit addresses are unchanged.

The [four-block-pitch preflight](evidence/four-block-memory-preflight.json)
records the 1,931 fewer occupied chunks and 2,400 fewer envelope chunks at the
same capacity as the [previous layout](evidence/clock-interlock-preflight-2026-11-24.json).
Counts come from the real geometry and exact X/Z chunk union, including overlaps
between independent fabrics. **The CPU, GPU, controllers, private storage and
connecting wires are additional.** A complete-machine chunk total and
verified running world remain open release gates. The console's 79 actuators fit
a connected, walkable 16×16 area, with a nearby viewing lip. Geometry tests see
every screen lamp past the native console and its 30 export routes. In-client
legibility with all final routes remains a gate. Regenerate the report after any
geometry changes.
The [retained 200 KiB profile](evidence/capacity-200-upright-return.json) contains
the exact counts and source hashes for this checkpoint.

Production placement requires world-height bounds, no block collisions or
unintended electrical joins, isolated reads/writes across layers, initialization
retention and sufficient timing for actual routes. The shared-stack fixture
covers all 30 cache/VRAM/RAM bank selections with real MCHPRS updates and is
saved, independently reopened and replayed from serialized blocks. A full
1,024-address binary decoder is exercised separately, as are full-height
external-pin escapes. The complete 4 KiB storage bank separately checks long-bus
reads/writes and all 32,768 stored bits. Those complementary fixtures do not
substitute for a fully generated default-capacity machine.

Generation locality and reusable verified chunk sections can reduce export time
without changing runtime capacity or execution speed. Every physical block must
still be written at its real translated coordinates, including nonzero flash
initialization, and pass saved-file readback.

## Revisited source designs

The original [MattBatWings data-memory design](https://github.com/mattbatwings/Logical-Redstone-Archive/tree/6d054aa0a87d8f58f672625b3e6d0e727bd97016/Archive/RWM_read-write-memory/RWM001_256x_8_bit_Data_Memory)
provides 256 addresses × 8 bits and demonstrates denser vertical organization.
Its archived schematic is 69×38×71; counting its non-air blocks gives 79,999,
including its own decoder/interfaces. That is a useful design reference, not a
like-for-like timing or capacity test of ShamaOS's 4 KiB bank. Its archived
Minecraft version is 1.21.4; our target remains 1.20.4.

The archive also contains
[LLucas's cached serial RAM](https://github.com/mattbatwings/Logical-Redstone-Archive/tree/6d054aa0a87d8f58f672625b3e6d0e727bd97016/Archive/RWM_read-write-memory/RWM002_256_Byte_Cached_Serial_RAM).
Its density claim warrants investigation, but the archive currently tags that
entry **Broken**. It has not been installed as working ShamaOS storage.
Analog multi-bit and serial storage additionally require proven encoding,
read/write timing, refresh/persistence and binary interfaces before they can
replace the current bank. Density claims alone are insufficient.

## Runtime allocation and persistence

The CPU resets into `os.sys` in flash. The supervisor saves the old app as
needed, closes its handles, loads the selected executable from `boot.bundle`
and jumps to word PC zero. The first 4 KiB of the app run in the separate
cache. Its remaining code runs directly from RAM. See [the execution map](FLASH_OS.md).

Main RAM includes fixed OS/app workspaces and a foreground-owned allocator using
4 KiB pages. Released allocations are cleared; app replacement releases the old
owner's outstanding allocations. Workspaces include the complete 64 KiB Editor
buffer and all miner scratch/state, not merely the visible screen region.

Two 320×180 one-bit frames consume 14,400 bytes of the 16 KiB VRAM. The GPU owns
VRAM independently and maintains dirty-row/cursor state. CPU byte/halfword writes
to the memory fabric perform read-modify-write so untouched lanes survive.

Flash contains ShamaFS metadata, boot/app/source data, documents, directories,
settings and complete miner records. Ordinary data replacement is copy-on-write; history records use a bounded redo
journal. Both paths preserve recovery after an interrupted commit. Flash is writable
persistent redstone storage, not a read-only program ROM.

### Current software usage snapshot

The [previous ledger](evidence/software-usage-2026-11-25.json) predates the
flash supervisor. Reproduce the current factory image allocations and all
nine workspace and heap maps with

```bash
shamaos software-usage --report build/software-usage.json
```

These are software allocations within the four physical capacities. They are
not CPU/GPU load, redstone gate utilization, measured Minecraft speed or project
completion. **Only one foreground app runs at a time.** RAM counts
1,920 bytes of OS state, foreground code backing and the app workspace.
Optional heap allocations are additional. Cache counts the executable
prefix. Miner has a 908-byte directly executable tail in its existing RAM backing.

| Foreground app | Code bytes | RAM bytes | Of 96 KiB RAM | Cache bytes | Of 4 KiB cache | Peak RAM without heap |
|---|---:|---:|---:|---:|---:|---:|
| Desktop | 184 | 2,104 | 2.1403% | 184 | 4.4922% | 2.1403% |
| Editor | 3,412 | 71,080 | 72.3063% | 3,412 | 83.3008% | 73.0021% |
| File Explorer | 3,212 | 5,344 | 5.4362% | 3,212 | 78.4180% | 5.4362% |
| Bitcoin Miner | 5,004 | 8,300 | 8.4432% | 4,096 | 100.0000% | 8.4432% |
| System Monitor | 40 | 1,960 | 1.9938% | 40 | 0.9766% | 1.9938% |
| Terminal | 1,488 | 4,432 | 4.5085% | 1,488 | 36.3281% | 4.5085% |
| Calculator | 1,448 | 3,368 | 3.4261% | 1,448 | 35.3516% | 3.4261% |
| Paint | 696 | 2,888 | 2.9378% | 696 | 16.9922% | 2.9378% |
| Settings | 608 | 2,800 | 2.8483% | 608 | 14.8438% | 2.8483% |

Editor reserves a 65,536-byte document buffer, 144 bytes for filenames and
68 bytes of context. A source of up to 49,152 bytes leaves enough space in its
aligned tail for assembly output. For longer sources the CPU assembler
reads the committed flash extent and writes into the beginning of the document
buffer. Editor restores the overwritten prefix before returning to the document,
including after a failed assembly or BIN save. The **65,535-byte edit limit**
and **16,380-byte assembly/save limit** still apply. Execution accepts up to
**8,192 bytes**. Explorer uses only the filename and context areas. It reads
text from flash and launches a validated BIN directly into the program window.

During assembly, Editor borrows 4,096 bytes of RAM under the cache. Its
3,412-byte executable backing already occupies most of that space, so the
additional 684 bytes bring peak use to **71,764 bytes (73.00%)**. Removing a
single bank would raise that to 76.18%. Main RAM stays at 24 banks.

Miner includes all software-SHA scratch, state and complete digests in a
1,376-byte contiguous workspace. Packing its separately live regions removes
4,000 unused bytes and frees a 4 KiB heap page; no digest or history fields were
removed. Redundant register loads/saves and address-only immediates were also
removed from its executable. Shared rendering/state routines and short
instruction forms then reduce the restored 6,904-byte Miner to 5,004 bytes.
Editor falls from 4,696 to 3,412 bytes and Files from 5,320 to 3,212. Every
complete source and software-SHA constant remains installed. See
[CACHE_REDUCTION.md](CACHE_REDUCTION.md) for all nine before/after sizes.

All apps share the same **15,680-byte / 95.7031% VRAM reservation**, leaving
704 bytes. Two 320×180 one-bit frames consume 14,400 bytes (87.8906%), text
staging uses 256 and sprite staging 1,024. Scrolling needs no extra frame.
VRAM use is a reserved capacity, not a count of lit pixels or a new reservation
for every app. The screen, double buffering and GPU primitives remain intact.

The four pools total **316 KiB**. Explorer, including the initial flash image
and shared VRAM, accounts for **188,588 bytes (58.2810%)**.
Editor peaks at **255,208 bytes (78.8692%)** before heap allocations.
The CPU stacks and GPU queue use six additional private 1 KiB stores.

### What occupies flash

The initial image allocates **164,352 bytes (160.50 KiB), or 80.250% of 200 KiB**.
Allocation includes metadata, whole-file block rounding and zero-filled files.

| Category | Allocated bytes | KiB | Of 200 KiB flash |
|---|---:|---:|---:|
| Filesystem metadata and journal | 4,608 | 4.50 | 2.250% |
| Complete editable program sources | 73,216 | 71.50 | 35.750% |
| Separate program executable files | 17,664 | 17.25 | 8.625% |
| Packed boot and application loader bundle | 16,384 | 16.00 | 8.000% |
| Miner history: 256 complete records | 32,768 | 32.00 | 16.000% |
| Miner saved state | 256 | 0.25 | 0.125% |
| Welcome documents | 1,024 | 1.00 | 0.500% |
| Flash supervisor and read-only data | 18,432 | 18.00 | 9.000% |
| **Total** | **164,352** | **160.50** | **80.250%** |

There are **33 of 64 entries used**, including 28 files and five real directories.
**40,448 bytes (39.50 KiB)** remain unallocated. Ordinary writes stop at
**194,560 bytes (190 KiB / 95%)**, leaving **30,208 bytes (29.50 KiB)** of
allocation headroom. Ordinary copy-on-write replacement still needs its second
extent to fit; the guard refuses an excessive reservation before changing the
original file. DELETE and zero-length truncation can reclaim space at the limit.
An OS popup explains protection.

History updates use a separate 128-byte record redo journal in already reserved
metadata space. The complete 32 KiB history stays installed; updating one record
no longer reserves a second 32 KiB extent. This is below the owner's 8 KiB
transaction budget. It does not create extra capacity for unrelated files.

The full 65,535-byte source and 16,380-byte assembly/save limits remain, but
29.50 KiB of initial allocation headroom cannot hold a new 64 KiB-rounded maximum
source beside all shipped data. Reclaim space in Explorer when required. A
replacement save can need more free space than a new file because its previous
good copy remains until commit. Failed saves preserve that copy and the live
app; they do not truncate the document to fit.

The packed loader file contains **16,144 logical bytes**, allocated in 16,384
bytes of filesystem blocks. Packing removes 147,696 bytes of unused old record
padding while retaining all editable sources and separate executable files.
Each loader record has a length word and complete word-aligned code. The private
`boot.bundle` is immutable through normal file APIs; editable files remain usable.
Miner's 32 KiB history is allocated from installation, including unused records.
Settings creates its persistent defaults on first launch when its file is
missing. Paint reads those settings; its canvas remains temporary and it does
not create a separate saved file.

| Installed program | Source allocated bytes | Executable allocated bytes | Packed loader record bytes | Persistent bytes | Total attributed flash bytes | Of flash |
|---|---:|---:|---:|---:|---:|---:|
| Boot | 512 | 256 | 0 | 0 | 768 | 0.3750% |
| Kernel | 256 | 256 | 16 | 0 | 528 | 0.2578% |
| Desktop | 1,280 | 256 | 188 | 0 | 1,724 | 0.8418% |
| Editor | 15,872 | 3,584 | 3,416 | 0 | 22,872 | 11.1680% |
| File Explorer | 15,360 | 3,328 | 3,216 | 0 | 21,904 | 10.6953% |
| Bitcoin Miner | 20,992 | 5,120 | 5,008 | 33,024 | 64,144 | 31.3203% |
| System Monitor | 512 | 256 | 44 | 0 | 812 | 0.3965% |
| Terminal | 6,144 | 1,536 | 1,492 | 0 | 9,172 | 4.4785% |
| Calculator | 6,912 | 1,536 | 1,452 | 0 | 9,900 | 4.8340% |
| Paint | 2,816 | 768 | 700 | 0 | 4,284 | 2.0918% |
| Settings | 2,560 | 768 | 612 | 0 | 3,940 | 1.9238% |

These program shares are attribution, not additional copies on top of the
category table. They count each source, separate binary, exact loader record and
installed persistent data once. The shared supervisor, metadata, welcome documents and final loader padding
contribute **24,304 bytes**, bringing the total to 164,352 bytes. New user files,
saves and copy-on-write reservations change occupancy; regenerate the report
rather than treating this snapshot as a permanent limit.

### Compact main-RAM address map

| Region | Inclusive physical RAM byte addresses | Size |
|---|---|---:|
| Foreground executable backing, including the hidden prefix | `0x0000..0x1FFF` | 8 KiB |
| Supervisor frame, state and stacks | `0x2000..0x22FF` | 768 bytes |
| Filename workspace | `0x2400..0x248F` | 144 bytes |
| Editor lifecycle context | `0x2600..0x2643` | 68 bytes |
| Filesystem workspace | `0x2700..0x2B7F` | 1,152 bytes |
| General page arena, with per-app exclusions below | `0x3000..0x17FFF` | 84 KiB |
| Editor document and assembly output | `0x4000..0x13FFF` | 64 KiB |
| Optional user-program RAM staging | `0x14000..0x17FFF` | 16 KiB |
| Miner header / digests / state / history / software SHA, overlays source | `0x4000..0x455F` | 1,376 bytes |
| Terminal workspace, overlays source | `0x5000..0x53FF` | 1,024 bytes |
| Settings record and filename, overlays source | `0x4000..0x410F` | 272 bytes |
| Paint record and filename, overlays source | `0x4200..0x430F` | 272 bytes |

CPU reads and writes below `0x1000` reach cache. Addresses `0x1000..0x1FFF`
reach the executable RAM tail directly. Only supervisor code can use
`0x20000..0x20FFF` to write the backing page under the cache. A flush writes
the executable prefix back to RAM. Foreground accesses are excluded from
`0x2000..0x23FF` and `0x2700..0x2FFF`, including unused space around state.
The small legacy `kernel.sys` and `boot.sys` files remain for compatibility.
The live supervisor executes from `os.sys` in flash.

The source, Miner, Terminal, Settings and Paint workspaces overlap because their
apps are mutually exclusive. Replacement completes persistence, releases the
old allocations, clears outgoing data and initializes the next app before it
runs. Explorer transfers the filename and open handle. Editor reads the document
into its own buffer after replacement.
Staged launch retains source words until the complete RAM copy and cached prefix finish, including
when the staging region is part of an outstanding heap allocation.

The allocator considers 21 pages of 4 KiB, excludes every page touched by the
active workspace, and permits up to 16 live allocation records. Editor's 16
document pages stay reserved while it runs. Explorer can allocate the whole arena.

| Foreground app | Available heap | Largest initial contiguous allocation | Peak RAM with all available heap |
|---|---:|---:|---:|
| Desktop | 84 KiB | 84 KiB | 87.6994% |
| Editor | 20 KiB | 16 KiB | 91.2720% |
| File Explorer | 84 KiB | 84 KiB | 91.1499% |
| Bitcoin Miner | 80 KiB | 76 KiB | 89.8356% |
| System Monitor | 84 KiB | 84 KiB | 87.5529% |
| Terminal | 80 KiB | 72 KiB | 85.9009% |
| Calculator | 84 KiB | 84 KiB | 88.9852% |
| Paint | 80 KiB | 76 KiB | 84.3302% |
| Settings | 80 KiB | 76 KiB | 84.2407% |

Staged user code, like Desktop/Monitor/Calculator, has 84 KiB available before
its own allocations. Each allocated page adds **4.1667 percentage points** to
RAM use. Fragmentation and workspace ownership mean `total - used` is not a
promise of a single allocation of that size. Free and app exit clear released
pages; exhaustion invokes the requested graceful recovery path.

The report comes from [`software_resources.py`](../src/shamaos/software_resources.py),
the actual assembled image and [`memory_map.py`](../src/shamaos/memory_map.py).
The same map generates RTL service constants; firmware, allocator, boundary,
full-source assembly/save/run and per-app ownership tests check its behavior.

## Timing and release evidence

Compact-cell validation covers preloaded state, all-zero/all-one and walking-bit
writes, randomized words, data changes while locked, adjacent-word readback, and
bit/row isolation using actual MCHPRS updates. Saved-world block verification and
full-machine timing/loading are additional gates.

The default core divider is deliberately conservative for long routes. A slow
clock alone does not prove clock-skew/hold safety or guarantee that all chunks
are ticking. See [VALIDATION.md](VALIDATION.md) and
[RUNNING_AND_ACCELERATION.md](RUNNING_AND_ACCELERATION.md). Increasing tick rate
or using compatible acceleration is recommended, after the relevant physical
paths and loading configuration have been validated.
