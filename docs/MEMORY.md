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
screen/controls/debug/clock **2,391,931**, producing **190,035,977 regular-component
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
| Chunk-aligned decoders, staggered flash, display and input probes | 20,627 | 59,094 | 190,035,977 |
| Storage across the back of the console | 20,627 | 51,992 | 190,035,977 |
| **Shorter approach over the front flash stack** | **20,627** | **47,336** | **190,035,977** |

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
verified running world remain open release gates. The console's 80 actuators fit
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

The CPU resets into `os.sys`. A launch resolves the live BIN by its
canonical name and fills the 8 KiB execution window. The visible first
4 KiB is mirrored into a separate physical bank. The Monitor's FAST
meter counts this prefix. The automatic instruction and data caches
inside the CPU have their own tags and consume no application RAM.

The GPU reserves two 7,200-byte frames, 256 bytes of text staging and
1,024 bytes for sprites. That leaves 704 bytes unused in the 16 KiB
VRAM bank group. Its 256-entry command FIFO has four private banks.

### Current software usage snapshot

Run `shamaos software-usage --report build/usage.json` to reproduce the
[complete ledger](evidence/software-usage-current.json). Each line includes
the protected 1,920-byte supervisor workspace and one installed app.
The initial figures exclude optional heap allocations. The peak column
includes all supported document and assembly workspaces.

| App | Code bytes | Initial RAM | RAM used | FAST bytes | Uncached tail | Peak RAM |
|---|---:|---:|---:|---:|---:|---:|
| Desktop | 356 | 2,276 | 2.32% | 356 | 0 | 2,276 |
| Editor | 4,084 | 6,216 | 6.32% | 4,084 | 0 | 71,764 |
| File Explorer | 3,200 | 5,332 | 5.42% | 3,200 | 0 | 5,332 |
| Bitcoin Miner | 5,532 | 8,460 | 8.61% | 4,096 | 1,436 | 8,460 |
| System Monitor | 1,800 | 3,784 | 3.85% | 1,800 | 0 | 3,784 |
| Terminal | 756 | 2,828 | 2.88% | 756 | 0 | 2,828 |
| Calculator | 1,464 | 3,384 | 3.44% | 1,464 | 0 | 3,384 |
| Paint | 704 | 2,896 | 2.95% | 704 | 0 | 2,896 |
| Settings | 616 | 2,808 | 2.86% | 616 | 0 | 2,808 |

Terminal uses 32 bytes for input and 120 bytes for a reusable five-command
list in RAM. This saves 872 workspace bytes. Its smaller executable brings
the total reduction to 1,604 bytes. Miner overlays the history and edit
buffers with temporary data only while those views are inactive.

Editor and Files each have 144 bytes for names and 68 bytes for lifecycle
state. Editor's menu uses no text pages. Each live document uses 1–16
pages starting at `0x4000`. The same 4 KiB pages can serve the heap when
free. Growing a document fails without changing it if the necessary page
already belongs to a live allocation.

Editor first tries aligned space after a short source. When necessary
it assembles from the committed flash extent using the start of the
text area as output. It temporarily reserves up to four pages for that
output and then restores the source and releases unneeded pages.
The maximum sizes remain 65,535 source bytes, 16,380 output bytes and
8,192 bytes of executable code. During assembly the symbol pool
borrows the existing 4 KiB RAM backing under cache. The additional
12 bytes above Editor's 4,084-byte executable bring peak RAM to 71,764 bytes.

### What occupies flash

| Allocation | Bytes | KiB | Share |
|---|---:|---:|---:|
| Filesystem metadata and journal | 4,608 | 4.50 | 2.250% |
| Complete editable program sources | 80,128 | 78.25 | 39.125% |
| Application BIN files | 19,456 | 19.00 | 9.500% |
| Boot and kernel compatibility files | 512 | 0.50 | 0.250% |
| Recovery copies of kernel, Desktop, Editor and Files | 7,680 | 7.50 | 3.750% |
| Shared CPU firmware and read-only tables in os.sys | 22,272 | 21.75 | 10.875% |
| Miner history: 256 complete records | 32,768 | 32.00 | 16.000% |
| Miner saved state | 256 | 0.25 | 0.125% |
| Welcome documents | 1,024 | 1.00 | 0.500% |
| **Total** | **168,704** | **164.75** | **82.375%** |

Flash has **36,096 bytes free**, including the reserved 5%. New allocations
can use **25,856 bytes** before reaching the 190 KiB guard.
The 7,668-byte recovery bundle holds the kernel and protected copies of
Desktop, Editor and Files. All nine applications also have normal editable
assembly source and live binary files. Launching from a shortcut re-resolves
the saved binary. A history update preserves all 256 entries
and uses the bounded [recovery journal](FILESYSTEM.md).

| App | Source bytes | BIN bytes | Recovery record | Persistent data | Total attributed |
|---|---:|---:|---:|---:|---:|
| Desktop | 1,792 | 512 | 360 | 0 | 2,664 |
| Editor | 18,688 | 4,096 | 4,088 | 0 | 26,872 |
| File Explorer | 15,360 | 3,328 | 3,204 | 0 | 21,892 |
| Bitcoin Miner | 22,272 | 5,632 | 0 | 33,024 | 60,928 |
| System Monitor | 6,144 | 2,048 | 0 | 0 | 8,192 |
| Terminal | 2,816 | 768 | 0 | 0 | 3,584 |
| Calculator | 6,912 | 1,536 | 0 | 0 | 8,448 |
| Paint | 2,816 | 768 | 0 | 0 | 3,584 |
| Settings | 2,560 | 768 | 0 | 0 | 3,328 |

Source and binary allocations include block rounding. Recovery records
are packed together. Shared metadata, unused block tails on the bundle,
system code and welcome documents are accounted for separately.

### Compact main-RAM address map

| Region | Inclusive physical RAM byte addresses | Size |
|---|---|---:|
| Foreground executable backing, including the hidden prefix | `0x0000..0x1FFF` | 8 KiB |
| Supervisor frame and 32 return addresses | `0x2000..0x20BF` | 192 bytes |
| Monitor allocation totals during display | `0x20C0..0x20FF` | 64 bytes |
| Supervisor state and heap records | `0x2100..0x21FF` | 256 bytes |
| Supervisor data stack | `0x2200..0x22FF` | 256 bytes |
| Monitor history, eight 32-byte records | `0x2300..0x23FF` | 256 bytes |
| Filename workspace | `0x2400..0x248F` | 144 bytes |
| Editor lifecycle context | `0x2600..0x2643` | 68 bytes |
| Filesystem workspace | `0x2700..0x2A7F` | 896 bytes |
| General page arena, with per-app exclusions below | `0x3000..0x17FFF` | 84 KiB |
| On-demand Editor document and assembly output | `0x4000..0x13FFF` | 64 KiB |
| Optional user-program RAM staging | `0x14000..0x17FFF` | 16 KiB |
| Miner header / digests / state / history / software SHA, overlays source | `0x4000..0x43EF` | 1,008 bytes |
| Monitor counters and viewer state | `0x4000..0x403F` | 64 bytes |
| Terminal workspace, overlays source | `0x5000..0x5097` | 152 bytes |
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

The allocator tracks up to 16 live allocations across 21 pages.
An open document uses the same bitmap as the heap. With a maximum-size
document 20 KiB remains available. The longest run is then 16 KiB.
The last column combines the largest workspace and remaining heap.

| App | Initial heap | Longest initial run | Heap at peak workspace | Peak RAM with remaining heap |
|---|---:|---:|---:|---:|
| Desktop | 84 KiB | 84 KiB | 84 KiB | 89.84% |
| Editor | 84 KiB | 84 KiB | 20 KiB | 93.84% |
| File Explorer | 84 KiB | 84 KiB | 84 KiB | 92.93% |
| Bitcoin Miner | 80 KiB | 76 KiB | 80 KiB | 92.22% |
| System Monitor | 80 KiB | 76 KiB | 80 KiB | 87.17% |
| Terminal | 80 KiB | 72 KiB | 80 KiB | 87.84% |
| Calculator | 84 KiB | 84 KiB | 84 KiB | 90.93% |
| Paint | 80 KiB | 76 KiB | 80 KiB | 86.27% |
| Settings | 80 KiB | 76 KiB | 80 KiB | 86.18% |

Staged user code has 84 KiB available before its own allocations.
Freeing memory clears the released pages. Every app replacement scrubs
unused executable words and the outgoing app's owned workspaces.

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
