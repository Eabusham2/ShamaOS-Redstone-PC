# Shama GPU

The GPU is an independent, queued raster engine with **32 KiB of physical VRAM**
and a **320×180 monochrome display**. Drawing modifies the back buffer;
presentation controls what reaches the lamp display. The default command queue
holds **256 commands**. A full queue stalls submission until room is available;
an acknowledged command is not dropped during normal operation. A resource
capacity fault discards the remaining app queue at a safe command boundary so
the OS can recover.

### RAM command lists

`SYS_GPU_BATCH` takes a CPU-visible array of six-word records. The
supervisor validates the whole array before feeding the independent
hardware queue. The program can reuse its RAM once the call returns.
The GPU can keep drawing while the CPU works on another list. This
preserves the private queue's independent memory port and avoids
reserving a second full queue in main RAM. There is no GPU DMA reader
on the CPU's main RAM bus.

Terminal keeps 120 bytes at `0x5020` for five records. An appended
glyph needs three commands and an erasure needs five. Miner stages
up to six immutable rows in the text window using descriptors in its
paused-history RAM. It queues the edits, swap and mirror, then resumes
work while the GPU presents the rows. A direct staging write waits for
the queue to drain.

## Command interface

The MMIO base is `0x02000000`. Register accesses are 32-bit words. Write the
arguments, write the opcode, then write `1` to submit. Arguments are captured at
submission, so later register writes do not change a queued command.

| Offset | Register |
|---|---|
| `0x000` | Status: bit 0 engine active; bits 4–12 queued count; bit 16 front-buffer selector; bit 17 sticky command error; bit 18 resource-capacity fault |
| `0x004` | Command opcode |
| `0x008`–`0x024` | Arguments 0–7 |
| `0x028` | Submit; writes wait when the queue is full |
| `0x02C` | Last pixel-read or fence result |
| `0x030` | Completed fence counter |
| `0x034`, `0x038` | Cursor X and Y |
| `0x03C` | Rows emitted by the most recent presentation |
| `0x040` | Cursor flags: enable bit 0, single-pixel style bit 1 |
| `0x044`, `0x048`, `0x04C`, `0x050` | Current clip X0, Y0, X1, Y1; read only |
| `0x054`, `0x058` | Current font ID and monochrome drawing color; read only |
| `0x05C` | Current system notice code, or zero when hidden; read only |
| `0x060` | Sprite page. Zero selects the original region. `0x10`–`0x1F` select the 16 additional pages. |
| `0x400`–`0x4FF` | Direct access to 256-byte text staging RAM |
| `0x800`–`0xBFF` | Direct access to 1024-byte sprite staging RAM |

Busy means status bit 0 **or a nonzero queue count**. Unsupported opcodes/font
IDs, invalid resource spans, and malformed raster arguments set the sticky error
bit, which clears on reset. Text/sprite source-capacity violations also assert
the sticky `capacity_fault` output before any invalid DMA; the OS acknowledges
it with `clear_capacity_fault`. Queued work from the failing app is discarded,
but the front buffer remains intact and recovery commands remain usable.
Malformed coordinates alone do not trigger memory recovery. Unused register
addresses read as zero. Text/sprite accesses wait until queued drawing has
finished before accessing shared VRAM. Byte write strobes are preserved.

## Commands and arguments

Coordinates are signed 32-bit values. Raster shape coordinates are accepted in
`[-4096,4096]`; rectangle dimensions are `0..4096`; circle radius is `0..512`.
These explicit limits bound malformed requests. Valid off-screen portions are
clipped. Invalid resource spans are rejected before any drawing.

| Opcode | Operation | Arguments, starting at 0 |
|---|---|---|
| `00` | NOP | None |
| `01` | CLEAR | Fill value low bit; clears the entire back buffer |
| `02` | SET_PIXEL | X, Y; writes 1 |
| `03` | CLEAR_PIXEL | X, Y; writes 0 |
| `04` | INVERT_PIXEL | X, Y |
| `05` | READ_PIXEL | X, Y; returns back-buffer bit or 0 outside the screen |
| `06` | LINE | X0, Y0, X1, Y1; inclusive Bresenham line |
| `07` | RECT | X, Y, width, height; outline |
| `08` | FILL_RECT | X, Y, width, height |
| `09` | BLIT | Sprite offset, X, Y, width, height |
| `0A` | SPRITE | Same as BLIT; zero source bits are transparent |
| `0B` | DRAW_CHAR | Character byte, X, Y |
| `0C` | DRAW_TEXT | Text offset, byte length, X, Y |
| `0D` | SCROLL | Signed X shift, signed Y shift; exposed pixels become zero |
| `0E` | SET_CLIP | X0, Y0, X1, Y1, inclusive |
| `0F` | RESET_CLIP | Restore whole-screen clip |
| `10` | SET_FONT | 0 for regular, 1 for heavy |
| `11` | SET_COLOR | Low bit becomes the monochrome drawing color |
| `12` | SET_CURSOR | X, Y, flags |
| `13` | COPY_BUFFER | Make the back buffer match the front, skipping clean rows where possible |
| `14` | SWAP_BUFFER | Exchange front/back and present changed rows |
| `15` | PUSH_DIRTY | Present pending rows of current front, including cursor changes |
| `16` | FENCE | Increment completed counter after earlier queued work |
| `17` | CIRCLE | Center X, center Y, radius; ring approximation |
| `18` | NOTICE | Low eight bits select a system warning; zero dismisses it and restores the front image |

Pixel writes, shapes, text, and sprites obey the clip. READ_PIXEL ignores the
clip. CLEAR, SCROLL, and COPY_BUFFER operate on the whole buffer. Empty
rectangles, zero-length text, and zero-area blits are valid no-ops. Reversed clip
bounds permit no writes. Circle pixels satisfy
`(r-1)² <= dx²+dy² <= r²`; radius 0 draws its center. Shapes and text use the
current color; SET_PIXEL/CLEAR_PIXEL explicitly write 1/0.

BLIT/SPRITE use **one byte per source pixel**, selecting its low bit. Source bit
1 draws the current color. BLIT source bit 0 draws the inverse color; SPRITE
source bit 0 leaves the destination unchanged. The complete source rectangle
must fit the 1024-byte sprite area.

Both fonts use transparent 5×7 glyphs and a six-pixel advance. Font 0 is
the reset default. Font 1 thickens strokes one pixel to the right unless
that would fill a one-pixel opening. It preserves the text spacing and all
95 distinct printable ASCII patterns. Characters such as 6 and G remain
distinguishable. The transformation changes 91 glyphs and shares the
[resident ROM](../rtl/shama_font5x7.sv) generated from
[`font5x7.py`](../src/shamaos/font5x7.py). All other bytes render as blanks.
Firmware handles newlines and wrapping.

SET_FONT applies to subsequent DRAW_CHAR and DRAW_TEXT commands in queue
order. Unsupported full-width IDs set the sticky command error and leave
the active font unchanged. A FENCE before reading the ID at `0x054` ensures
that a newly submitted selection has taken effect. System notice text uses
font 0 regardless of the application's selection.

## Buffers, dirty rows, and cursor

The GPU always tracks dirty **rows**. A row records a possible front/back difference
since the last copy. Drawing marks affected rows; clear/scroll marks all rows.
COPY_BUFFER resets the difference set. SWAP_BUFFER presents the union of pending
cursor rows and buffer-difference rows. The difference set survives a swap,
because swapping back must restore the previous image.

For whole-word rows the GPU reuses its scanout row selector to find changed
rows. The reference copy visits each such row in full, independent of the drawing clip. This
preserves both cases where an app wants to keep the displayed image for its
next edit and where it wants to discard unpresented work. The row lookup
uses no VRAM transactions. A copy leaves the cursor, notice, pending display
updates and last presented row count intact. A reset, clear or scroll selects
the sequential whole-frame path. Widths not divisible by 32 always use this
path because neighboring rows can share a VRAM word.

The [timing check](../tests/rtl/gpu_copy_latency.sv) counts core cycles with
the compact VRAM controller at 320×180. It measures from the first copy
state through the final response, excluding queue and command dispatch.

| Starting condition | VRAM reads and writes combined | Core cycles |
|---|---:|---:|
| Reset, clear or scroll | 3,600 | 19,800 |
| One changed row other than the last | 20 | 291 |
| Only the last row changed | 20 | 290 |
| No changed rows | 0 | 181 |

The compact adapter reads one word in five cycles. Each complete word write
takes six cycles, including the response handshake. Skipping the merge
saves two cycles per word, reducing a full copy from 23,400 to 19,800 cycles.
Writes with partial byte enables still take eight cycles. A sparse copy
checks 180 rows plus one termination cycle, except when the last transfer
reaches the end of VRAM's destination frame directly. [Additional RTL
tests](../tests/test_gpu_sparse.py) compare full frame contents with a
reference that always copies the complete image. They also cover interrupted
copies, stalled buses, final rows, both fonts and active overlays. The cycle
counts describe the logical controller with simulated storage.

### Balanced drawing and queue storage

The [balanced machine](../rtl/shama_balanced_machine.svh) enables
`SHAMA_PACKED_GPU` and `SHAMA_GPU_SELECTIVE_COPY`. The same queue depth,
MMIO addresses, display handshake, fonts, staging windows and 17 sprite
pages work in both processor configurations.

* A glyph row uses a five-bit mask. The engine skips blank fragments, clips
  each lane and splits rows crossing bit 31 into two word updates.
* Each aligned BLIT or SPRITE read supplies the low bits of four source
  bytes. Clipped pixels and transparent tails consume the correct source
  positions, even across rows and staging-word boundaries.
* Lines, partial fills and sprites open the destination word on the first
  visible point. Each later point in the run merges in one edge. A row
  change, word boundary or command end flushes the accumulated word.
  Aligned complete fills still bypass the destination read.
* The counters advance as the GPU captures a point, including the signed
  Bresenham update. A stalled read or write keeps its address, output
  data and continuation through acknowledgment. A circle initializes its
  squared-distance margin separately, then advances the recurrence while
  testing each point.
* Widths whose rows share words keep single-pixel destination edits,
  sequential whole-frame copy and single-pixel scanout.

The private FIFO has four parallel banks and one extra tag per command.
Each tag distinguishes an unrestricted four-word SET_CLIP payload from
a packed drawing command. With 256 slots, the tags are arranged as 16
independent columns. A submission shifts only the column selected by the
low four tail bits. The oldest entry has `q_count − 1` newer entries,
so shifting that count right by four selects the read level in the head
column. A read samples the tag on address launch. The subsequent edge
can pop the sampled command and simultaneously accept a new submission.
Queue depths that do not divide evenly into 16-slot groups retain the
addressed tag array.

The first three MMIO argument registers also drive the low 96 queue
write pins. The GPU can backpressure writes to those registers for two
edges following a submission to preserve setup, pulse and hold. The
upper 32 pins still use a latched header. Reset preserves the pins even
if it interrupts a write. The first active read sees zeros, and the
tag count hides stale entries. The [bank tests](../tests/test_gpu_selective_copy.py)
check payloads, writes under contention, cancellations, resets and wrap.

### Selective framebuffer copies

The balanced layout records one bit per 32-pixel column for each of
three sets. The first two distinct rows written since the last copy
each own a set. Later rows share the third set. This takes 30 mask bits
on the native screen plus two row tags and two valid bits. The ordinary
180-bit dirty-row map stays authoritative.

* A copy of up to three changed rows visits exactly the words written.
  A repeated write to the same word uses the same bit.
* With four or more changed rows, the first two remain exact. Remaining
  rows copy the union of their touched columns. A column untouched in
  that union is skipped. No edit can evict an earlier word.
* A group bit allows a single clock to skip 16 clean native rows.
  The final partial group stops at the panel height. Discovery and
  column selection use no VRAM transactions.
* Swapping preserves all differences. A completed copy consumes them
  independently of pending cursor moves or notices. Reset, CLEAR and
  SCROLL retain the sequential full-copy path.
* Standalone packed drawing without `SHAMA_GPU_SELECTIVE_COPY` keeps
  the simpler shared first and last word bounds for comparison.

The [raster benchmark](../tests/rtl/gpu_raster_latency.sv) drives a
256-command private queue and the compact VRAM adapter with simulated
storage. These core counts include dispatch through retirement and
exclude queue time. It checks every changed word and the physical
write pulses. The two packed columns use the same drawing engine.

| Command | Reference clocks | Packed with bounds | Balanced clocks | Reference → balanced VRAM transfers |
|---|---:|---:|---:|---:|
| Full copy | 19,801 | 19,801 | 19,801 | 3,600 → 3,600 |
| One word changed on row 42 | 292 | 193 | 40 | 20 → 2 |
| Clean copy | 182 | 1 | 1 | 0 → 0 |
| Draw W at X=4 | 258 | 92 | 92 | 34 → 14 |
| Draw W at X=30 | 258 | 183 | 183 | 34 → 28 |
| Draw 12 characters | 3,047 | 1,259 | 1,259 | 402 → 194 |
| BLIT 32×8 | 4,609 | 665 | 665 | 768 → 80 |
| SPRITE 33×3 | 1,244 | 285 | 285 | 199 → 36 |
| Aligned 32×1 fill | 9 | 8 | 8 | 1 → 1 |
| Unaligned 94×5 fill | 4,071 | 456 | 456 | 625 → 25 |
| Right-to-left line, 320 pixels | 4,161 | 431 | 431 | 640 → 20 |
| Radius 40 circle at (48,82) | 15,983 | 9,423 | 9,423 | 520 → 520 |
| Radius 4 circle at (−4,−4) | 3 | 3 | 3 | 0 → 0 |

Compared with the [prior packed engine](https://github.com/Eabusham2/ShamaOS-Redstone-PC/blob/8117b6ac41a6609b0ad4af604b2ea21b66a671ba/docs/GPU.md),
the horizontal line fell from 1,061 to 431 clocks, the unaligned fill
from 1,071 to 456 and BLIT from 1,169 to 665. The serial multiplier
experiment (`SHAMA_SERIAL_GPU_PRODUCT`) still adds up to nine clocks per
product. The default uses a parallel ten-bit multiplier with explicit
1,024-byte boundary checks. A nonempty image with a dimension of
1,024 must occupy exactly one page starting at byte zero.

The [isolated processor map](evidence/processor-folds.json) uses Yosys
0.33, `abc-data`, wide gates and compound folding. The previous balanced
GPU at `8117b6a` used 14,021 folded cells including 1,646 registers.
This version used 13,455 cells including 1,607 registers. Summed
template blocks fell from 797,467 to 776,963 and the estimated gate
path from 283 to 263 ticks. Peak mapped data fanout rose by one load,
from 156 to 157. These counts exclude wiring between templates,
connected clock delivery and in-game execution.

### Optional exact dirty-word journal

`SHAMA_GPU_WORD_JOURNAL` adds a short stack of distinct framebuffer word
addresses. `JOURNAL_WORDS` defaults to eight. The balanced engine uses
the three column sets without the additional address stack.

Only completed writes enter the journal. A repeated word takes no extra
slot. COPY_BUFFER reads each recorded word from the current front and
writes it to the back. The relative addresses survive swaps. The next
distinct write beyond capacity selects the underlying copy path for
that entire copy. No staging bytes or unreserved VRAM are consumed.

The [copy tests](../tests/test_gpu_selective_copy.py) reuse the
[exact-journal benchmark](../tests/test_gpu_word_journal.py). The last
two columns below add the optional eight-address stack to the balanced
configuration. A pair is one VRAM read and its matching write.

| Starting condition | Shared bounds clocks | Balanced clocks | Balanced pairs | With journal clocks | With journal pairs |
|---|---:|---:|---:|---:|---:|
| One changed word | 193 | 40 | 1 | 12 | 1 |
| Two ends of the same row | 292 | 51 | 2 | 23 | 2 |
| Opposite screen corners | 401 | 53 | 2 | 23 | 2 |
| W covering seven rows | 259 | 106 | 7 | 78 | 7 |
| One word on each of eight rows | 1,062 | 288 | 14 | 89 | 8 |
| Ninth distinct word on a ninth row | 1,172 | 325 | 16 | 325 | 16 |
| All words edited by FILL_RECT | 19,981 | 19,981 | 1,800 | 19,981 | 1,800 |
| After clear or interrupted copy and reset | 19,801 | 19,801 | 1,800 | 19,801 | 1,800 |

Run the paired raster, sparse-transfer, overflow and pixel checks with

```sh
python -m pytest -q -s tests/test_gpu_packed.py tests/test_gpu_selective_copy.py tests/test_gpu_word_journal.py
```

### Presentation and cursor

PUSH_DIRTY never swaps and does not expose unpresented back-buffer edits. With
no pending rows it emits no pixels. Tracking is conservative: writing an
unchanged value can still mark its row.

The cursor is an **inverting scanout overlay**; it never changes VRAM. Flag bit 0
enables it. With bit 1 clear it is a cross five pixels wide and high (nine pixels
total before clipping); bit 1 selects one pixel. Moving/hiding it marks old/new
rows, restoring the underlying image on presentation. It ignores the drawing
clip but is clipped to the screen.

The balanced engine leaves all 184 possible cursor centers stationary.
A four-bit history and the next center selected by the row decoder cover
the current five-row window. A cursor-only word composes at most five
lanes. The row and word remain stable during display stalls.

For incremental drawing, use COPY_BUFFER, draw, then SWAP_BUFFER. For cursor-only
movement use SET_CURSOR then PUSH_DIRTY. Wait for completion before reusing
staging memory referenced by queued text or sprite commands.

### System warning overlay

NOTICE presents the current front buffer with a fixed system warning over it.
It uses the resident font during scanout and performs **no VRAM writes**. Showing
or dismissing it preserves both framebuffers, unfinished back-buffer edits, text
and sprite staging, the front selector, clip, font, color, cursor and the set of
front/back differences. It reserves no additional VRAM. Each NOTICE command
refreshes the warning's 72 rows plus any already-pending cursor rows; a following
FENCE waits for that presentation to finish. With no pending rows elsewhere,
the native screen receives 23,040 pixel updates. The balanced engine
needs 144 VRAM reads while the warning is visible. Words 1 through 8
of each row are opaque and can start at black. The six text words use
font fragments with the same shifter as normal drawing. Words 0 and 9
retain the original uncovered pixels and any cursor overlay. Dismissal
reads all 720 words to restore the original image.

| Low seven bits of code | Warning |
|---|---|
| `1` | Flash writes paused at 95%; delete files to restore writing |
| `2` | RAM limit; OS restarted |
| `3` | Executable-cache limit; OS restarted |
| `4` | VRAM limit; OS restarted |
| `6` | Save failed; Keep App selected |
| `7` | Save failed; Discard and Leave selected |
| Other nonzero code | App fault; OS restarted |

For recovery warnings, bit 7 reports that unsaved edits could not be saved;
otherwise the message confirms preservation of previously saved files. The
services control modal input and dismiss ordinary warnings with NOTICE 0 after
A/B or Enter/Escape. Codes 6 and 7 instead present a failed-close decision:
Left/Right chooses, A/Enter confirms, and B/Escape cancels. The initial selection
is always Keep App. The kernel fences each changed selection before accepting
confirmation, so the committed choice is the one already visible on the screen.
The GPU renders the notice; it does not perform recovery or consume input.

Before submitting a show, selection change or dismissal, the kernel drains
older GPU work. Otherwise a queued invalid app command could discard the
NOTICE before it rendered while a later fence still appeared to succeed.
After draining, the kernel rechecks the desired notice, submits it and waits
for its presentation fence. A changed or cancelled request cannot make an
undisplayed choice ready for confirmation.

On the native screen the warning occupies X=24..295, Y=48..119. It overrides the
cursor inside that rectangle while preserving the cursor state. Dismissal
restores the exact front image and cursor without exposing the unfinished back
buffer. Notices use white text on black independently of an app's drawing color
or clip, so a restrictive custom clip cannot hide a capacity warning.

## Physical VRAM layout

| Byte offset | Use |
|---|---|
| `0x0000` | Framebuffer 0 |
| `0x1C20` | Framebuffer 1 |
| `0x3840` | Text staging, 256 bytes |
| `0x3940` | Sprite staging, 1024 bytes |
| `0x3D40..0x3FFF` | 704 bytes unreserved |
| `0x4000..0x7FFF` | 16 additional sprite pages of 1,024 bytes each |

The original 1 KiB sprite window at GPU offsets `0x800..0xBFF` can
now reach 17 KiB of independent graphics data. Writing the low byte at
`0x02000060` selects the page. Bit 4 enables the upper 16 KiB and bits
0–3 choose a page there. Higher bits are ignored. With bit 4 clear the
register reads as zero and the original page is active. All prior commands
drain before a page change. BLIT and SPRITE can reuse resident images
without uploading them again. A draw may not cross the 1 KiB boundary.
Reset and an accepted app close restore page zero.

The [page test](../tests/test_gpu_locality.py) checks the first and last
words of every page, partial byte writes, queued draws, the original
text area and rejection of an overrun on the last page.

[The sprite-page example](../examples/vram_pages.asm) fits in 228 bytes.
It fills the last 816 bytes of each page before it draws anything. It then
blits in reverse order. The [captured staircase](evidence/sprite-pages/pages.png)
has 17 steps, one per page. Sharing an address accidentally would duplicate
steps. The [hardware simulation](evidence/sprite-pages/pages.json) booted a
temporary flash image with `PAGES.BIN`, launched it from Desktop, checked
3,468 sprite words and 57,600 displayed pixels, then returned Home. The nine
default apps and their installation size stay unchanged. To repeat this
check, run `PYTHONPATH=src python tools/check_sprite_pages.py --output build/sprite-pages`.

Pixels are packed linearly at bit `Y×320+X`, least-significant bit first. Each
visible plane uses 7,200 bytes. The packed reservation is **32,064 bytes / 97.8516%**
of eight physical 4 KiB banks. MMIO resource window offsets are unchanged; these
are physical VRAM offsets. Each display transfer carries an explicit
address, so skipped clean rows do not shift later updates to the wrong row.
Physical placement/loading/runtime checks are
covered separately by the hardware and validation documents.

Scrolling uses no snapshot buffer. It visits destination words in the direction
that preserves unread source data, reads up to two adjacent source words,
shifts/masks them and writes one destination word. Exposed columns/rows become
zero; the front buffer and resource staging remain untouched. Native 320-pixel
rows need at most **5,400 VRAM transactions** for a nontrivial full-screen
scroll (three per 32-pixel word). A zero shift needs none; a completely offscreen
shift uses the ordinary clear path. Odd-width test configurations use the same
overlap-safe order with a bounded pixel fallback.

## Behavioral evidence

[`test_gpu_execution.py`](../tests/test_gpu_execution.py) compares real RTL to
[`GPUReference`](../src/shamaos/gpu.py) with stalled VRAM/display interfaces. It
checks every front/back/display pixel, readback, fences, errors, queue behavior,
and dirty rows. Cases include every command and printable glyph, randomized
signed-coordinate lines, transparency, scrolling, edge cursors, malformed
requests, queue depths 1/4/256, and native 320×180 presentation of the final pixel.
Notice tests additionally compare every VRAM word and both visible images across
show/dismiss, restrictive clips, black drawing color, active cursors and pending
back-buffer edits. Kernel/GPU integration verifies the modal input and retained
application state through the actual warning path.
RTL tests alone do not establish the generated world's redstone timing.

## Upright physical display

The default generator uses an upright X/Y lamp face viewed from the north,
with **3×2 physical pixel pitch**. Every logical pixel still has its own lamp
and locked storage repeater. The native 320×180 panel has **2,371,162 unique
blocks** and occupies **108 horizontal chunks**, versus 5,084 chunks for the
previous 5×4 horizontal panel at its production alignment. This is a 97.88%
reduction in native screen chunks; the external interconnect has its own
footprint. The visible face is 958×359 blocks and the full circuit bounds are
(489,−60,512)..(1808,304,529) in the default classic-superflat world.

The internal scanout link transfers a beat when the GPU asserts valid and the
display bridge asserts ready. In the guarded build, the GPU sends its
eight-bit row and four-bit word column directly. The physical bridge uses
the row for polarity and the column for slot selection. It has no pixel
index divider. The standalone indexed bridge accepts the first pixel's
linear address for compatibility. The [shell check](../src/shamaos/display_timing.py)
verifies all 47 private scanout wires and all 510 external panel contacts.
When the row width is divisible by 32, the payload holds one packed VRAM word
with the leftmost pixel in bit zero. Ten beats fill a production row. Widths
such as 37 use single-pixel beats because packed VRAM words can span two rows.
The GPU holds the address and payload stable while the bridge stalls. Words that
intersect the cursor or warning overlay pass through the shared pixel and font
logic before transmission. Composition modifies only the fetched copy of the
front-buffer word.

In the compact word path, scanout shares the sequential VRAM address
counter and the pixel edit register with drawing. Scanout cannot overlap
another GPU command. Only a valid beat exposes the register to the
panel. The [full-frame test](../rtl/tb_display_bridge.sv) covers indexed,
guarded and packed configurations with the panel holding the final row
pending and a fence queued behind it.

The consumer also supplies an explicit drained signal. Ready allows the next
beat; drained confirms that every accepted beat has finished presentation.
The bridge keeps drained low while assembling a row, waiting for panel ready,
or issuing its registered row commit. A presentation keeps the GPU busy until
drained, so a queued FENCE cannot complete while the final panel row is pending.
Standalone consumers that present each accepted beat immediately drive drained
high explicitly; a buffered consumer must report its own retirement state.

With all 180 rows dirty, overlays off and the panel ready, the production RTL
uses 10,983 core cycles from the first row search through return to idle. The
GPU spends 9,000 cycles on 1,800 VRAM reads, 1,800 transferring their data, and
181 checking rows, plus two cycles to retire the final row commit. The previous
single-pixel transfer took 66,781 cycles under the same conditions. Drawing,
command dispatch and physical route delays are outside this count.

Logical row 0 maps to the top of the face. Alternating stages in the vertical
column torch tower invert alternate physical rows. The bridge encodes the
incoming beat using its addressed row, including after skipped clean rows.
For the 180-row production panel, it inverts every bit of logical odd rows.
The completed 320-bit row and its index remain stable until the panel accepts
the commit. `UPRIGHT_PANEL=1` is the bridge module default itself, so the
separately synthesized bridge partition and its unparameterized SoC instance
agree. Complete-system generation requires upright mode; the horizontal panel
API remains available for standalone regression fixtures.

[`test_upright_display.py`](../tests/test_upright_display.py) runs real GPU
commands through the RTL bridge, checks the initial 180-row clear and 24 dirty
row commits, then replays their encoded data into the complete native lamp
panel in MCHPRS. All 57,600 lamp outputs are checked after every one of 73
steps (75,776 redstone ticks), covering top/bottom and odd/even rows with
checkerboard, all-one and all-zero values. Saved/reopened 8×3, 8×4 and 8×180
panels verify native block states, row order, parity and preserved ground.
Separate full-height/full-width fixtures verify the panel's native ports at
70-tick setup and 70-tick commit pulses.

These are circuit and protocol proofs. The long external routes, complete
machine timing and in-client OS view still require their own acceptance runs.
The physical 3×2 pitch stretches the image horizontally; see
[CONTROLS.md](CONTROLS.md#screen-viewing-position) for the measured standing
position, complete-view projection and its practical limits.
