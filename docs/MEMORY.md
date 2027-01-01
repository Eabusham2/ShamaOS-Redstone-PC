# Memory hierarchy and physical efficiency

## Capacity contract

| Memory | Bytes | 4 KiB banks |
|---|---:|---:|
| Executable cache / fast region | 8,192 | 2 |
| Main RAM | 131,072 | 32 |
| Persistent flash | 262,144 | 64 |
| VRAM | 32,768 | 8 |
| **Total** | **434,176 (424 KiB)** | **106 full banks** |

The four memory systems contain **3,473,408 physical stored bits**. The full
8 KiB application window fits in cache. The history journal still stages one
128-byte record in reserved metadata. Each bank contains 1,024 words of 32
bits and uses all of its cells. The generic half-bank implementation and its
250 KiB regression fixtures remain supported, but the default machine no longer
needs a partial bank. Capacity does not change when banks are stacked vertically.

## Compact bit cell

Each cell stores one binary bit in a locked repeater. The reference bit pitch is
four blocks. The balanced planner uses three-block staggered cells. Both
keep a word pitch of six. Three separated vertical planes carry data,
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

| Metric, one 4 KiB bank | Eight-block pitch | Five-block pitch | Reference four-block pitch |
|---|---:|---:|---:|
| Placed blocks | 2,511,744 | 1,991,552 | 1,864,576 |
| Placed blocks per stored bit | 76.65 | 60.78 | 56.90 |
| X/Z chunks touched at an aligned origin | 6,560 | 4,630 | 3,858 |
| Capacity | 4,096 bytes | 4,096 bytes | 4,096 bytes |

Each shorter horizontal lock and mask line saves 31 conductors and 31 supports
per row. Across 1,024 rows this removes **126,976 blocks per bank**. Across the
106 installed banks it removes **13,459,456 operations** and brings storage and
internal bus emission to **197,645,056**. A 2 KiB bank emits 932,736 blocks.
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

## Staggered storage and selective decoding

The reference bank keeps its four-block pitch. To evaluate the denser bank,
add these keys to the existing `[memory]` section.

```toml
staggered = true
decoder_branches = 1
```

The production shape uses 1,024 rows of 32 bits, six blocks per row and
12 blocks per layer. The optional branch count can be 1, 16 or 32. The
same geometry is available to private banks through
`place_stack_bank(staggered=True, decoder_branches=1)`. These are candidates.
Complete routing, setup and hold, cold-start and saved-world qualification
still apply. The clock and the controller's registered commit protocol remain
unchanged.

At three-block pitch, bit 1 would ordinarily occupy bit 0's read riser.
Moving odd bits one block south separates those devices. One raised mask
line and covers above adjacent lock dust keep the two neighboring rows
isolated. The read towers now accept data along Z. Sideways injection at
this pitch can power the next bit. A buffered front read-enable contact
clears the bank-select tower. Moving the two row gate columns 32 blocks
east shortens the read and write paths. The extra insulators increase the
storage-only count, so compare the whole local tile.

A two-block version of this tap failed a native isolation test. With the
intended data line low, raising only the next line powered the intervening
target and its output torch. The same test passes at three blocks. A
different two-block design would need separate input and return paths.

The 16-branch decoder tests four high bits for each 64-row group. The
32-branch decoder tests five high bits for each 32-row group. In each
case a descending mismatch signal drives the side inputs of subtract
comparators on the local address lines. An extra mismatch line suppresses
row zero in every inactive group. All ten external address wires and all
32 data wires remain parallel. Global address wires still switch. Only
the selected group's low address lines follow low-bit changes after the
group selection settles.

### Equal-capacity comparison

`shamaos.memory_timing.memory_candidate_report()` counts a single 4 KiB
bank at an aligned X/Z origin using the periodic emitter, its selectors,
vertical taps, return paths and complete decoder. Tests compare the counts
and chunk sets with literal blocks. The figures exclude external routes.

| Layout | Storage | Selectors and return | Decoder | Total placements | Occupied chunks |
|---|---:|---:|---:|---:|---:|
| Reference | 1,864,576 | 461,986 | 712,824 | 3,039,386 | 6,943 |
| Staggered, single decoder | 1,884,032 | 330,938 | 712,824 | 2,927,794 | 5,403 |
| Staggered, 16 × 64 | 1,884,032 | 330,938 | 698,296 | 2,913,266 | 5,789 |
| Staggered, 32 × 32 | 1,884,032 | 330,938 | 646,584 | 2,861,554 | 5,789 |

Across the complete 1,024-row length, each data and return trunk has
410 refresh repeaters instead of 512. Each enable spine has 440 instead
of 616. Branch gating adds local delay. The local reserve charges every
refresh, both decoder helices, both tower climbs and a 128-tick allowance
for local gates. At 256 rows all four designs fit the existing 512-tick
private-bank reserve. These are static allowances.

[Native probes](../tests/test_memory_branch_runtime.py) measure the first
tick after the last mismatching output across all 32 bits. With three banks
of eight rows and nine identical requests, the reference read took at most
66 ticks (mean 58.22), and clear took at most 57 (mean 51). The staggered
single decoder took 57 (mean 49.67) and 48 (mean 42) respectively.
Each full-depth hierarchical decoder separately passed 71 address steps
across all branch boundaries, checking all 1,024 outputs per step. The
short-bank tests cover inactive low rails and out-of-range addressing.
A 30-layer, two-row, 32-bit fixture checks data retention at the first,
middle and last banks. Full-depth staggered storage, real saves and the
complete connected machine still need independent validation.

Manifests record each tile's pitch, staggering, branch count and rotation.
The flash and Editor readers use those values to locate every bit and
reject inconsistent cell maps. Older manifests default to the reference
geometry.

## Stacking, wiring and generation are separate optimizations

Stacking the same banks over one another reduces horizontal footprint and the
number of X/Z chunks. It does **not** by itself remove any of their blocks. It can
also shorten shared wiring if the bank-selection, data and read-return
backbones are redesigned around the stack.

The default world has grass at Y=-61 and the lowest circuit support at Y=-60.
The [connected design](evidence/connected-current.md) uses five columns.
Two cache banks use cell heights Y=−53 and −41. Eight VRAM banks above them
use Y=−25 through 59. Each store has its own decoder, read and write controls.
The two adapters sit just north of the stack at Y=85, five blocks above
the top of the decoders. Their wires cross the bank footprint on the way
to the motherboard. Flash occupies two 27-bank stacks and a ten-bank
tail. Sixteen RAM banks sit over the tail, and a second stack holds the
other sixteen. All 106 banks retain independent addresses.

### Four-column comparison

In the four-column arrangement, starting farthest from
the operator, the first two columns each contain 30 flash banks. Four
flash banks sit below 26 RAM banks in the third column. Its RAM decoder
is inset 32 blocks so the two sets of control circuits clear one another.
The last column contains two cache banks, six RAM banks and eight VRAM
banks. Four blocks separate independent storage layers. The highest local
RAM circuit reaches Y=303 and the screen reaches Y=304. The raised diagnostic
panel fits behind the keyboard at Y=92 through 245. Grass, dirt and bedrock
remain intact. Higher grass presets fall back to fewer layers or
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

### Four-column device comparison

The [device report](evidence/storage-options.json) compares the same four
memory capacities and their independent controls. The balanced plan uses
the three-block staggered bank and one binary decoder. It keeps the
reference and two hierarchically gated decoders for connected comparisons.
All three denser choices keep a clear approach from the controller keys.
The camera, viewing area and keyboard stay in place.

| Fabric | Bank modules | Logical tiles | Storage-only chunks | With local controls and decoder |
|---|---:|---:|---:|---:|
| Cache | 2 | 1 | 3,080 | 6,170 |
| Main RAM | 32 | 2 | 6,160 | 11,570 |
| Flash | 64 | 3 | 9,240 | 16,197 |
| VRAM | 8 | 1 | 3,080 | 5,399 |
| **Occupied union** | **106** | **4 horizontal columns** | **13,090** | **23,142** |

Counting overlaps once saves 16,194 horizontal positions across these
fabric envelopes, including their local wiring. The storage cells alone
touch 39 regions with a minimum sector and header cost of 53,936,128
bytes. Compression and other devices change the final save size.

| Regular circuits | Reference placements | Staggered placements |
|---|---:|---:|
| Storage and internal bank buses | 197,645,056 | 199,707,392 |
| Local selectors and read returns | 49,215,640 | 35,322,176 |
| Binary row decoders | 5,120,840 | 5,120,840 |
| Screen, controls, diagnostics and oscillator | 2,391,931 | 2,391,931 |
| **Total** | **254,373,467** | **242,542,339** |

A placement operation can revisit a coordinate. The screen, controls,
diagnostic wall and oscillator add 108, 47, 9 and 17 horizontal chunks.
The resulting union is **23,323 chunks**. Most of the savings come
from the shorter selection and return wiring. More supports and isolated
read taps are required inside the staggered rows.

The [adapter comparison](evidence/controller-routes.json) holds the contact
height, component keepout, pin order and all four routed controllers
constant while rerouting every device connection. The interval is the
largest bank requirement with zero shell delay. Every layout matched
the same 23 bus groups and 638 memory contacts.

| Storage geometry | Fixed device chunks | Wire chunks | Wire steps | Longest wire, ticks | Bank interval, ticks |
|---|---:|---:|---:|---:|---:|
| Four-block reference | 28,725 | 49,019 | 6,511,175 | 595 | 4,358 |
| Staggered, one decoder | 23,323 | 43,115 | 6,095,551 | 577 | 3,628 |
| Staggered, 16 branches | 26,405 | 46,192 | 6,330,555 | 589 | 3,696 |
| Staggered, 32 branches | 26,405 | 46,192 | 6,330,555 | 589 | 3,672 |

The single decoder gave the smallest fixture and lowest required interval.
The [bank timing model](../src/shamaos/memory_timing.py) follows the serial
repeater and torch stages, including row selection, returns and branch
gating, instead of assigning a tick to every block in the bank's physical
span. Hardware with unknown geometry keeps the conservative length bound.
These figures are static timing limits for the controller fixture.
Branch isolation can reduce switching on unselected addresses. The
[generator](OPTIMIZATION.md) compares the complete routed candidates before
accepting any substitution.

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

At the default origin the compact layout spans X = −2,637 through 3,583
and Z = −1,408 through 513. Its 6,221 × 1,922 blocks span 389 × 121 chunks.
The fixed devices touch 44 regions and require at least 118,018,048 bytes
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
| Shorter approach over the front flash stack | 20,627 | 47,336 | 190,035,977 |
| 106 banks with shared end columns and raised diagnostics | 28,725 | 47,069 | 254,373,467 |
| **106 staggered banks and isolated control risers** | **23,323** | **41,623** | **242,542,339** |

In the previous layout the 30-bank and 20-bank flash stacks reached different heights. The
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

### Fixed-table experiments

[ConstantROM](../src/shamaos/hardware/constant_rom.py) emits two circuits
with identical binary addresses and outputs. One selects fixed binary taps.
The other encodes four bits by the length of a dust run. A subtract
comparator chain preserves each selected strength. At the output, three
compare-and-subtract stages recover bits 3, 2 and 1 using references of
8, 4 and 2. The remaining unit gives bit 0. The comparators start at zero.
The circuit reconstructs the strengths from fixed blocks, so it requires
neither containers nor a preloaded intermediate comparator value.

The table includes the decoder, vertical taps, supported wiring, all return
stages and binary converters. The chunk counts use the same origin. The
[interpreted MCHPRS test](../tests/test_constant_rom.py) observed every
binary output each tick, exercising all 64 constants and 15 font addresses
including invalid characters and row 7. The glyph circuit has all 11
address wires and 5 output wires.

| Fixed table | Encoding | Non-air blocks | Occupied chunks | Worst observed read, ticks |
|---|---|---:|---:|---:|
| Round constants | Binary | 75,432 | 175 | 85 |
| Round constants | Strength | 64,590 | 203 | 282 |
| Font | Binary | 870,192 | 2,695 | 453 |
| Font | Strength | 845,946 | 2,966 | 2,427 |

The comparator design reduced block count but increased footprint and
delay. Neither experimental emitter replaces mapped logic or user storage.
The comparison excludes external routes. Accelerated execution, saved
strengths and cold reopen remain unverified. Use `constant_rom_report()`
for counts or pass `runner=` with the native checker path to measure timing.

### Cached serial experiment

The [eight-byte line](../src/shamaos/hardware/serial_storage.py) has two
sets of locked repeaters. One captures the previous bit, and one advances
the stored bits. A feedback loop recirculates the outgoing bit unless a
write forces a zero or one. The [in-memory test](../tests/test_serial_storage.py)
tracks all 64 stored bits through a full rotation, an overwrite and another
rotation. A pause after one shift leaves the word rotated. At the tested
14 ticks per phase and four phases per shift, restoring the canonical
position takes 3,584 ticks for each miss or write.

One line occupies 1,404 blocks. For 4 KiB of backing, 512 such lines
plus a physical 64-byte payload cache total **760,712 blocks** before
selection wires, conversion, timing control and tag/replacement circuitry.
The eight-way model also needs 104 bits for tags, valid flags and recency
ranks. In 32 reads, touching eight lines twice in word order missed eight
times, sequential reads missed 16 times and cycling nine lines missed all
32 times. Those figures come from a traffic model. The line and the
payload bank are separate circuits. A miss cannot supply an immediate
parallel word, so this arrangement remains outside the machine.

## Runtime allocation and persistence

The CPU resets into `os.sys`. A launch resolves the live BIN by its
canonical name and fills the 8 KiB execution window. The loader writes the full program
to cache and backing RAM in parallel. The Monitor's FAST meter counts the
program bytes in cache. Automatic instruction and data caches inside the
CPU have their own tags and consume no application RAM.

The GPU reserves two 7,200-byte frames, 256 bytes of text staging and
17 sprite pages of 1,024 bytes each. The original page remains the default.
The [page selector](GPU.md#physical-vram-layout) makes the upper 16 KiB
available to applications. The 32 KiB VRAM bank group has 704 bytes spare.
The 256-entry command FIFO has four private banks.

### Current software usage snapshot

Run `shamaos software-usage --report build/usage.json` to reproduce the
[complete ledger](evidence/software-usage-current.json). Each line includes
the protected 1,920-byte supervisor workspace and one installed app.
The initial figures exclude optional heap allocations. The peak column
includes all supported document and assembly workspaces.

| App | Code bytes | Initial RAM | RAM used | FAST bytes | Uncached tail | Peak RAM |
|---|---:|---:|---:|---:|---:|---:|
| Desktop | 356 | 2,276 | 1.74% | 356 | 0 | 2,276 |
| Editor | 4,084 | 6,216 | 4.74% | 4,084 | 0 | 71,764 |
| File Explorer | 3,200 | 5,332 | 4.07% | 3,200 | 0 | 5,332 |
| Bitcoin Miner | 5,532 | 8,460 | 6.45% | 5,532 | 0 | 8,460 |
| System Monitor | 1,800 | 3,784 | 2.89% | 1,800 | 0 | 3,784 |
| Terminal | 756 | 2,828 | 2.16% | 756 | 0 | 2,828 |
| Calculator | 1,464 | 3,384 | 2.58% | 1,464 | 0 | 3,384 |
| Paint | 704 | 2,896 | 2.21% | 704 | 0 | 2,896 |
| Settings | 616 | 2,808 | 2.14% | 616 | 0 | 2,808 |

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
| Filesystem metadata and journal | 4,608 | 4.50 | 1.758% |
| Complete editable program sources | 80,128 | 78.25 | 30.566% |
| Application binaries and two compatibility files | 19,968 | 19.50 | 7.617% |
| Recovery copies of kernel, Desktop, Editor and Files | 7,680 | 7.50 | 2.930% |
| Shared CPU firmware and read-only tables in os.sys | 22,528 | 22.00 | 8.594% |
| Miner history with all 256 records | 32,768 | 32.00 | 12.500% |
| Miner saved state | 256 | 0.25 | 0.098% |
| Welcome documents | 1,024 | 1.00 | 0.391% |
| **Total** | **168,960** | **165.00** | **64.453%** |

Flash has **93,184 bytes free**, with **79,872 bytes** available for new
allocations below the guard. ShamaFS rounds the 95% ceiling down to 972
whole 256-byte blocks (243 KiB). A fresh installation can save and reopen a
65,535-byte source file. A subsequent copy-on-write save still needs enough
space for the replacement before it releases the old extent.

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
| Foreground executable backing, covered by both fast banks | `0x0000..0x1FFF` | 8 KiB |
| Supervisor frame and 32 return addresses | `0x2000..0x20BF` | 192 bytes |
| Monitor allocation totals during display | `0x20C0..0x20FF` | 64 bytes |
| Supervisor state and heap records | `0x2100..0x21FF` | 256 bytes |
| Supervisor data stack | `0x2200..0x22FF` | 256 bytes |
| Monitor history, eight 32-byte records | `0x2300..0x23FF` | 256 bytes |
| Filename workspace | `0x2400..0x248F` | 144 bytes |
| Editor lifecycle context | `0x2600..0x2643` | 68 bytes |
| Filesystem workspace | `0x2700..0x2A7F` | 896 bytes |
| General page arena, with per-app exclusions below | `0x3000..0x1FFFF` | 116 KiB |
| On-demand Editor document and assembly output | `0x4000..0x13FFF` | 64 KiB |
| Optional user-program RAM staging | `0x14000..0x17FFF` | 16 KiB |
| Miner header / digests / state / history / software SHA, overlays source | `0x4000..0x43EF` | 1,008 bytes |
| Monitor counters and viewer state | `0x4000..0x403F` | 64 bytes |
| Terminal workspace, overlays source | `0x5000..0x5097` | 152 bytes |
| Settings record and filename, overlays source | `0x4000..0x410F` | 272 bytes |
| Paint record and filename, overlays source | `0x4200..0x430F` | 272 bytes |

Addresses `0x0000..0x1FFF` reach the two executable cache banks. Aligned
supervisor word stores write the RAM backing at the same time. Partial
stores and foreground stores update only cache. The supervisor can also
use `0x20000..0x21FFF` for direct access to the backing RAM. A flush writes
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

The allocator tracks up to 16 live allocations across 29 pages.
An open document uses the same bitmap as the heap. With a maximum-size
document 52 KiB remains available. The longest run is then 48 KiB.
The last column combines the largest workspace and remaining heap.

| App | Initial heap | Longest initial run | Heap at peak workspace | Peak RAM with remaining heap |
|---|---:|---:|---:|---:|
| Desktop | 116 KiB | 116 KiB | 116 KiB | 92.36% |
| Editor | 116 KiB | 116 KiB | 52 KiB | 95.38% |
| File Explorer | 116 KiB | 116 KiB | 116 KiB | 94.69% |
| Bitcoin Miner | 112 KiB | 108 KiB | 112 KiB | 93.95% |
| System Monitor | 112 KiB | 108 KiB | 112 KiB | 90.39% |
| Terminal | 112 KiB | 104 KiB | 112 KiB | 89.66% |
| Calculator | 116 KiB | 116 KiB | 116 KiB | 93.21% |
| Paint | 112 KiB | 108 KiB | 112 KiB | 89.71% |
| Settings | 112 KiB | 108 KiB | 112 KiB | 89.64% |

Staged user code has 116 KiB available before its own allocations.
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
