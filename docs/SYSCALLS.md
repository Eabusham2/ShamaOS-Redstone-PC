# ShamaOS system call ABI

`SYS symbol` uses the IDs in [`isa.py`](../src/shamaos/isa.py). Arguments are
`r1..r6`; results replace `r1` and `r2`. Ordinary returning syscalls preserve
`r3..r15`. No general-purpose register is implicitly a stack pointer: the CPU
has separate architectural data/call stacks. An app replacement resets CPU app
state and resumes the new executable at PC 0.

## Process, input, and memory

| ID | Symbol | Arguments / result |
|---|---|---|
| `001` | SYS_EXIT | Save and close the foreground app, return to Desktop |
| `002` | SYS_YIELD | Cooperative idle boundary; returns 0 |
| `003` | SYS_GET_EVENT | Consume next event; `r1=0` when empty |
| `004` | SYS_GET_TIME | Raw-clock tick count, low/high words in r1/r2 |
| `005` | SYS_GET_COUNTER | Same system tick counter; CPU retired/cycle counters use the ISA counter instruction |
| `006` | SYS_APP_LAUNCH | r1 app ID; r2 bit 0 explicitly requests forced discard, normally 0 |
| `007` | SYS_APP_EXIT_FOREGROUND | Same normal close path as SYS_EXIT |
| `008` | SYS_BOOT_MOUNT | Mount/recover/validate persistent ShamaFS |
| `009` | SYS_BOOT_LOAD_OS | Resolve and launch Desktop from flash |
| `00A` | SYS_APP_EVENT | Process an app's packed universal event in r1 |
| `00B` | SYS_LIFECYCLE_STATUS | r1 last close error; r2 low nibble target app, bit 4 closing for shutdown |
| `00C` | SYS_SHUTDOWN | Complete persistence/cleanup before permitting clock gating |
| `010` | SYS_ALLOC | r1 requested bytes; return zeroed allocation base; exhaustion initiates visible OS recovery |
| `011` | SYS_FREE | r1 exact allocation base; clear and release allocation |
| `012` | SYS_RAM_USAGE | r1 used bytes, r2 total bytes (98,304) |
| `013` | SYS_CACHE_USAGE | r1 used cached-prefix bytes, r2 physical total (4,096); the complete executable is also counted in RAM |
| `014` | SYS_CACHE_FLUSH_APP | Copy only the active cached prefix to its RAM backing; retain executable contents and the direct-RAM tail; return copied bytes |
| `015` | SYS_EDITOR_RESIZE | Editor only. Request 0–65,536 document bytes in r1. Returns the actual size in whole 4 KiB pages, or −7 and r2 = −1 on a heap conflict. New and released pages are cleared. |
| `016` | SYS_PEEK_WORD | Monitor only. r1 aligned byte address. Returns the word and status zero, or −1 on invalid access. |
| `017` | SYS_MONITOR_SAMPLE | r1 completed app index 0–7, newest first. r2 field 0–7. Returns one value and status zero, or −1 if unavailable. |
| `018` | SYS_NEXT_PROGRAM | Desktop only. r1 one-based slot or 0 before first. r2 direction +1 or −1. Returns slot and flash entry address, or two zeros at the end. |
| `030` | SYS_GET_KEY | Consume a queued key event and return its byte, otherwise 0 |
| `031` | SYS_GET_CONTROLLER | Current/presented 10-bit controller state |
| `032` | SYS_INPUT_STATUS | r1 bits 0–7 queued count, bit 8 sticky overflow, bit 9 keyboard Shift state |

Read the total at input MMIO offset 64 before reading the CPU, SHA and
GPU activity counts at offsets 52, 56 and 60. That read latches all three
values on the same core edge. All four counters wrap at 32 bits.
`SYS_MONITOR_SAMPLE` fields are app ID, elapsed cycles, active CPU cycles,
busy SHA cycles, busy GPU cycles, RAM bytes, FAST bytes and flash bytes.
The eight records occupy protected RAM at `0x2300..0x23FF`. The entire
preceding page belongs to the supervisor data stack.

`SYS_PEEK_WORD` accepts RAM, the backing alias at `0x20000..0x20FFF`,
and the flash aperture. It cannot access MMIO or write anything.
`SYS_NEXT_PROGRAM` skips the installed shortcut names and non-executable
files. The returned address expires on a filesystem mutation.

A packed event has event code in bits 10–17 and key byte in bits 18–25.
Controller bits occupy bits 26–35, so the top four bits are in r2. Events are
`01` key, `10` Up, `11` Down, `12` Left, `13` Right, `14` A, `15` B,
`16` Home, `17` Exit, `18` Editor, and `19` Files. Universal controls are serviced
by a CPU trap into flash firmware even if the foreground app does not poll.

App IDs are Desktop 0, Editor 1, Files 2, Miner 3, Monitor 4, Terminal 5,
Calculator 6, Paint 7, and Settings 8. Staged user code runs as app 15.

The foreground heap arena is `0x3000..0x17FFF`: 21 candidate pages of 4 KiB,
with up to 16 live allocation records. Pages intersecting the active app's
workspace are excluded. Allocation rounds up to pages, initializes them to zero, and
reports reserved pages in usage. Free/exit clears them before reuse.

| App | Initially allocatable heap | Largest contiguous allocation |
|---|---:|---:|
| Editor menu | 84 KiB | 84 KiB |
| Editor with all 16 pages | 20 KiB | 16 KiB |
| File Explorer | 84 KiB | 84 KiB |
| Miner / Monitor | 80 KiB | 76 KiB |
| Terminal | 80 KiB | 72 KiB |
| Paint / Settings | 80 KiB | 76 KiB |
| Desktop / Calculator / staged user code | 84 KiB | 84 KiB |

Close/save errors preserve the live app and appear in `SYS_LIFECYCLE_STATUS`.
Normal GUI launch calls use a zero forced-discard flag. If saving fails, the
modal dialog defaults to Keep App; Left selects Keep App, Right selects Discard and Leave,
A/Enter confirms, and B/Escape or universal navigation cancels. A selected
discard resumes the original launch/shutdown request only after the overlay's
restore fence completes. Cancel preserves the buffers, handles and ownership.

`SYS_RAM_USAGE` counts 1,920 bytes of supervisor state, the loaded app
code, live page-rounded heap allocations and the foreground app's assigned
workspace below. It does not count nonzero bytes or the length of the current
document. Editor reserves one page for an open empty document and none on its menu.
Unused heap pages, unfilled code-slot capacity and unassigned RAM ranges are not
reported as used. The table above gives available page capacity for each app;
`total - used` is not a contiguous allocation promise. Each allocated 4 KiB page
adds 4.1667 percentage points to RAM use.

| Foreground app | Assigned workspace bytes | RAM ranges |
| --- | ---: | --- |
| Editor | 212 + requested pages | `0x2400..0x248F`, `0x2600..0x2643`, up to `0x4000..0x13FFF` |
| Monitor | 64 | `0x4000..0x403F` |
| File Explorer | 212 | `0x2400..0x248F`, `0x2600..0x2643` |
| Miner | 1,008 | `0x4000..0x43EF` |
| Terminal | 152 | `0x5000..0x5097` |
| Settings | 272 | `0x4000..0x410F` |
| Paint | 272 | `0x4200..0x430F` |
| Desktop / Calculator / staged user code (app 15) | 0 | No fixed main-RAM workspace |

Fast-memory usage counts the executable prefix up to 4,096 bytes. The CPU
stacks and GPU queue use private banks. Filesystem state is included in the
supervisor's RAM total. During `SYS_ASSEMBLE` the supervisor borrows the
backing page under the cache, then restores all 4 KiB before returning.
See [the transient Editor peak](MEMORY.md#current-software-usage-snapshot).

Files reads text directly from its flash extent. Editor receives the open handle
and loads its own editable copy. For short programs Editor tries the
unused aligned tail of a single page. For longer sources or an overflow
it reads from committed flash, temporarily reusing the start of its text
buffer as output. Returning to editing restores the changed prefix.
A close requested during an edit lets the writer finish its external calls
before the CPU supervisor saves or clears its workspace.

Allocation exhaustion, an excessive executable length, CPU address/stack faults,
or a GPU resource-range fault trigger cleanup and a fresh Desktop execution.
The system first attempts a safe Editor/Miner save. A faulted CPU cannot finish
an odd sequence-protected edit: recovery preserves the previous committed file,
discards the incomplete working state, and explicitly warns that unsaved edits
could not be saved. Ordinary user-requested close failures still preserve the
live app until a discard is explicitly selected. Recovery messages and
storage-protection messages pause the app until A/B or Enter/Escape
acknowledgement. The notice is a scanout-only overlay: it preserves both
framebuffers (including an unfinished back frame), text/sprite staging, clip,
font, drawing color and cursor settings. Dismissal re-presents the original
front and completes a GPU fence before execution resumes. No extra RAM or VRAM
framebuffer is reserved. Boot corruption before the OS is loaded remains a
diagnostic halt.

## Filesystem

Paths are NUL-terminated strings in RAM; use a buffer of at least 44 bytes for a
43-byte path plus terminator. Handles belong to the foreground app. LIST returns
metadata, **not an opened handle**; OPEN before reading, writing, renaming,
deleting, or transferring a listed file.
If an input includes the optional leading slash, reserve 45 bytes for the
longest path plus slash and terminator; the stored/LIST name remains 43 bytes.

| ID | Symbol | Arguments / successful result |
|---|---|---|
| `020` | SYS_FILE_CREATE | r1 path pointer, r2 file type; exclusive create, return opened handle |
| `021` | SYS_FILE_OPEN | r1 path pointer; return handle |
| `022` | SYS_FILE_CLOSE | r1 handle; remove this app's open ownership |
| `023` | SYS_FILE_READ | r1 handle, r2 destination, r3 requested length; read from byte 0, return bytes copied |
| `024` | SYS_FILE_WRITE | r1 handle, r2 source, r3 length; replace complete content transactionally, return bytes written |
| `025` | SYS_FILE_TRUNCATE | r1 handle, r2 new length; retain prefix, zero-fill expansion |
| `026` | SYS_FILE_RENAME | r1 handle, r2 new path pointer |
| `027` | SYS_FILE_DELETE | r1 handle; GUI confirmation must already have occurred |
| `028` | SYS_FILE_STAT | r1 handle; return packed metadata in r1 and size in r2 |
| `029` | SYS_FILE_LIST | r1 table index 0–63, r2 name destination; return metadata/size, copy name plus NUL |
| `02A` | SYS_FLASH_USAGE | r1 allocated bytes, r2 total bytes (204,800) |
| `02B` | SYS_FILE_TRANSFER | r1 handle, r2 new owner app ID 0–15; transfer an open handle before app replacement |
| `02C` | SYS_FS_SYNC | Complete prior serialized storage work; return 0 |

READ has **three arguments**. r4 is ignored; there is no implicit seek offset or
handle cursor. READ copies `min(requested length, file size)`. WRITE replaces the
whole file. All byte transfers retain CPU-style byte strobes. Mutation success
is returned only after its journal/metadata work and reclamation complete.

Metadata r1 has type in bits 0–7, name-byte length in 8–15, and starting block in
16–31. r2 is the file size. An unused LIST slot returns zero metadata; scan all
64 slots rather than assuming an unused slot marks the end. Types are DATA 0,
TXT 1, ASM 2, BIN 3, SYS 4, LOG 5, CFG 6, and DIR 7. CREATE with DIR creates an
empty directory. See [the filesystem format](FILESYSTEM.md) for path/transaction
rules and nonempty-directory restrictions.

Filesystem errors return `r2=0xFFFFFFFF` and the signed code in r1:

| r1 | Meaning |
|---|---|
| -1 | Invalid/unopened handle or unavailable operation |
| -2 | Invalid buffer/length/type range |
| -3 | No free table slot or suitable contiguous storage extent |
| -4 | Destination already exists |
| -5 | Filesystem metadata/I/O validation failure |
| -6 | Invalid path or missing/non-directory parent |
| -7 | Busy/nonempty directory |
| -8 | Flash write protection at the 95% allocation limit |
| -9 | Attempt to mutate the protected `boot.bundle` or `os.sys` |

At 760 allocated blocks (194,560 bytes), new mutations are refused with `-8`
and an OS popup. Copy-on-write reservations are checked before writes begin;
an admitted transaction may finish at the limit. DELETE and truncation to zero
remain available to free space, and journal recovery remains available at mount.
The bus blocks raw foreground stores to protected metadata and the two
immutable system extents. It also blocks foreground flash stores at the
limit. The supervisor can finish admitted transactions and recover the
journal. Neither privileged nor foreground stores can overwrite the live
`os.sys` or `boot.bundle` data. Both files reject WRITE, TRUNCATE, DELETE
and RENAME with `-9`. The other installed files remain editable.

For STAT/LIST, a nonzero r2 is normally the size, not an error. Check specifically
for `0xFFFFFFFF`. File contents and metadata remain intact on rejected operations.
The handle implementation is not a security boundary against arbitrary CPU
memory writes, but ordinary calls enforce ownership and buffer bounds.

## Graphics and UI

| ID | Symbol | Arguments / behavior |
|---|---|---|
| `040` | SYS_GPU_SUBMIT | r1 opcode, r2..r6 GPU arguments 0..4; enqueue |
| `041` | SYS_DRAW_TEXT | r1 GPU text offset, r2 length, r3 X, r4 Y |
| `042` | SYS_DRAW_RECT | r1 X, r2 Y, r3 width, r4 height, r5 bit 0 filled |
| `043` | SYS_MESSAGE_BOX | Text drawing convenience with the same arguments as DRAW_TEXT; firmware supplies layout/interaction |
| `044` | SYS_GPU_FENCE | Wait for completion of queued GPU work; return fence count |
| `045` | SYS_UI_REDRAW | Desktop view, r1 selected app |
| `046` | SYS_UI_STATUSBAR | Refresh actual usage counters without erasing the foreground canvas |
| `047` | SYS_UI_FILE_LIST | r1 selected table slot, r2 mode, r3 confirmation choice, r4 error |
| `048` | SYS_UI_EDITOR_VIEW | r1 mode, r2 action/confirmation choice, r3 diagnostic |
| `049` | SYS_UI_MINER_VIEW | Miner view; app supplies full data pages |
| `04A` | SYS_UI_MONITOR_VIEW | Draw the Monitor header and usage. When Monitor passes r1 = 6, draw current allocation details from the counters and mounted directory |
| `04B` | SYS_UI_TERMINAL_VIEW | r1 unknown-command flag |
| `04C` | SYS_UI_PAINT_VIEW | Paint view |
| `04D` | SYS_UI_SETTINGS_VIEW | r1 selected action, r2 cursor flags, r3 save-error flag |
| `04E` | SYS_UI_CALCULATOR_VIEW | r1 mode (0 first operand, 1 second, 2 result), r2 ASCII operator, r3 error (0 none, 1 zero divisor, 2 overflow) |
| `04F` | SYS_GPU_BATCH | r1 aligned RAM address, r2 command count 0–256. Returns the count once submitted. |

Each RAM command consists of six 32-bit words. The first holds the opcode and
the next five hold its arguments. The supervisor checks the entire buffer,
rejects inaccessible ranges and unknown opcodes before queuing any commands,
and submits the records through the GPU's independent FIFO. The CPU can reuse
the RAM list after return. Use a fence before relying on the rendered result.

Text offsets refer to GPU text staging. Applications
write staging through MMIO before drawing and must respect queued-use lifetime.
By default the supervisor presents and fences a complete view. Built-in
view calls can also use one of two mutually exclusive additions to r1.

* Add 256 for a selection within the current menu. The existing content
  must still be valid. The supervisor can repaint just the changed title.
* Add 512 to prepare the back buffer for application drawing. When r2
  returns 1, append the content and issue a single SWAP and fence.
  A zero in r2 means the supervisor finished an ordinary presentation.
  Check for errors before using the result.

The direct text window waits for earlier draws. A single fence at the end
of a composed frame suffices. The fast fence path drains older commands,
preserves the capacity error and matches the next 32-bit fence value even
at wraparound. [GPU.md](GPU.md) defines the commands and bounds.

## Assembly and execution

`SYS_ASSEMBLE` (`060`) takes a source pointer in r1, source length in r2,
output RAM pointer in r3 and output capacity in r4. The complete source must
fit in RAM or in mapped flash (`0x01000000..0x01031FFF`) and span 1 through
65,536 bytes. Output must fit in word-aligned RAM. When both buffers are in RAM,
their ranges must be disjoint.
The CPU assembler shares 256 slots between labels and definitions, with up to eight tokens
per source line, and at most 48 bytes per token.

On success r1 is emitted byte count and r2 is 0. On failure **r1 is 0** and
r2 is `(source_line << 8) | error_code`. Source lines are one-based. Codes are
1 invalid source/output range, 2 invalid token/number, 3 duplicate label or symbol
capacity, 4 invalid/duplicate definition, 5 unknown instruction, 6 bad operands
or undefined name, and 7 insufficient output space. Failed staging is never a
valid executable; callers must retain their previous BIN until assembly succeeds.

`SYS_RUN_BUFFER` (`061`) takes the source pointer in r1 and length in r2.
Files may pass a mapped flash address after `SYS_FILE_STAT` validates the
selected BIN. The loader checks the complete range before cleanup and copies
that extent directly to executable RAM and the cache prefix. The calling CPU
waits throughout cleanup and loading. Closing a read handle leaves the committed
extent in place. RAM-staged launches use the same original address ranges.
Staging normally lies within `0x14000..0x17FFF`; Editor and Files may instead
borrow a nonoverrunning range within `0x4000..0x13FFF`. The pointer and byte
length must be word aligned and the length nonzero. Executables may use at most
8,192 bytes in the existing executable RAM window. Its first 4,096 bytes also
reside in physical cache; any tail executes directly from RAM. Larger results can still be assembled and saved,
but attempting to execute them initiates the visible code-capacity recovery.
Normal close/save precedes loading; the staging
workspace is cleared only after the complete RAM copy and cached prefix finish, before control
transfers. Packed built-in boot records are additionally bounded by their
generated individual lengths so a corrupted length cannot read the next record.

## Miner persistence

The reserved IDs are `050` SYS_MINER_LOG_RESULT, `051` SYS_MINER_SAVE_STATE,
`052` SYS_MINER_LOAD_HISTORY, and `053` SYS_MINER_LOAD_STATE. They use the same
serialized filesystem controller. Record layouts, arguments, and software/native
mode behavior are documented in [MINER.md](MINER.md).
