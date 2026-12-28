# Shama Flash Filesystem

ShamaFS stores files and directories in the machine's persistent flash. The
CPU executes [filesystem.asm](../src/shamaos/firmware/system/filesystem.asm)
directly from the protected system file. It issues ordinary loads and stores
to the RAM and flash adapters. [flashfs.py](../src/shamaos/flashfs.py) creates
and inspects the same media format on the host. Foreground code uses numeric
handles, separate from the host's file objects.

## Working memory

The mounted filesystem reserves 896 bytes of supervisor RAM. The 64-byte
parent check table is live only during mount. Later path queries reuse
those bytes. A 128-bucket directory index uses one byte per head and a
link for each of the 64 slots. The lookup compares the full name on a hit,
including UTF-8 bytes. The [filesystem tests](../tests/test_flash_filesystem.py)
exercise colliding names, rename, deletion, replay and a full directory.
This leaves a separate 256-byte page for Monitor history and keeps all
64 supervisor data stack words available.

## Default image geometry

The flash supervisor accepts this version-1 geometry:

| Region | Blocks | Byte offset | Size |
|---|---:|---:|---:|
| Superblock and transaction journal | 0 | `0x000000` | 256 bytes |
| Allocation bitmap | 1 | `0x000100` | 256 bytes (100 meaningful) |
| File table | 2–17 | `0x000200` | 4,096 bytes |
| File data | 18–799 | `0x001200` | 200,192 bytes |

Flash is **200 KiB**, divided into 800 blocks of 256 bytes. The table contains
64 fixed-size entries, including directories. Metadata reserves 4,608 bytes;
installed files consume additional data blocks. Used space includes reserved
metadata and allocated file blocks, so it is not the sum of logical file sizes.
There is no second superblock or redundant metadata copy in this format.

The 800-bit bitmap occupies 25 complete 32-bit controller words. Other supported
test capacities can end with a partial word; bits outside their physical flash
must never be allocated or counted as free capacity.

The host constructor can create other geometries for tests. That does not make
them bootable on the default controller: mount validates the fixed hardware
geometry before accepting an image.

## Superblock

All multibyte integers are unsigned and little-endian. The first 40 bytes use
Python layout `<8sIIIIIIII`:

| Offset | Bytes | Field |
|---:|---:|---|
| 0 | 8 | Magic `SHAMAFS1` |
| 8 | 4 | Format version: 1 |
| 12 | 4 | Block size: 256 |
| 16 | 4 | Block count: 800 |
| 20 | 4 | Bitmap start block: 1 |
| 24 | 4 | Table start block: 2 |
| 28 | 4 | Data start block: 18 |
| 32 | 4 | Image generation |
| 36 | 4 | Clean flag |

Generation and clean are emitted by the host image serializer. Hardware
recovery uses the transaction journal and validates every live entry; it does
not depend on an automatically maintained clean-shutdown flag or a checksum of
the whole superblock. The tail of this block holds the journal described below.

## File entries and types

Each 64-byte entry uses `<BBHIIIIB43s`:

| Offset | Bytes | Field |
|---:|---:|---|
| 0 | 1 | In-use flag |
| 1 | 1 | Type |
| 2 | 2 | Flags |
| 4 | 4 | Logical size in bytes |
| 8 | 4 | First data block |
| 12 | 4 | Allocated block count |
| 16 | 4 | Entry generation |
| 20 | 1 | Name length in bytes |
| 21 | 43 | Canonical relative path bytes |

| Value | Type | Use |
|---:|---|---|
| 0 | DATA | Generic bytes |
| 1 | TXT | Text document |
| 2 | ASM | Assembly source |
| 3 | BIN | Executable image |
| 4 | SYS | Boot/OS data |
| 5 | LOG | Persistent log |
| 6 | CFG | Settings or saved state |
| 7 | DIR | Directory |

A file occupies one contiguous extent. Its block count is `ceil(size/256)`.
Empty files and directories have size, first block and block count all zero.
A directory uses a table entry but no data block. The CPU increments the
entry generation on committed content/metadata replacement; it is not a wall
clock timestamp.

The host's `list_files()` sorts for display. `table_slots()` returns actual
zero-based media slots. Once an image has been read, renames retain their
slots, deletes leave holes and creates use the first free hole. This keeps
loader and Miner entries stable when user files are added offline.

## Paths and directories

Names are full paths relative to a virtual root, for example
`documents/notes.txt`. The complete encoded path must be **1–43 bytes**. Callers
supply a NUL terminator in a buffer of at least 44 bytes. The API accepts one
leading slash and removes it; stored names never begin with `/`.
The longest such input needs 45 bytes including the optional slash and NUL;
every byte read remains checked against RAM bounds. LIST emits the canonical
name without that slash and therefore needs only 44 bytes.

Paths are case-sensitive. Parent directories must already exist as DIR entries.
Empty components, `.` and `..` components, control bytes below 32, and backslash
are invalid. Spaces are ordinary name characters. The physical keyboard/font
supports printable ASCII; use ASCII paths when editing through the current GUI.

Explorer lists the immediate children of its current directory and keeps nested
children within their parent. Its new-folder and rename prompts accept a name
relative to that current directory. An empty directory can be renamed/deleted.
Renaming or deleting a nonempty directory returns the busy error; moving a
whole directory tree is not implemented.

## Runtime handles and operations

The [syscall ABI](SYSCALLS.md) specifies IDs, registers, errors and metadata
packing. Important operational rules are:

- CREATE is exclusive and returns an opened handle. It does not replace an
  existing name.
- OPEN returns `table_index + 1`. Each entry has an ownership bit for each app
  ID, so the caller must own that handle before accessing it. Repeated OPEN by
  one owner is not reference-counted.
- LIST accepts a table index, returns metadata, and copies the name plus NUL.
  It does **not** open the file. Unused slots can appear between live entries.
- READ takes `(handle, destination, length)`, always starts at byte zero, and
  returns the smaller of requested length and file size. There is no implicit
  cursor; r4 is ignored.
- WRITE takes `(handle, source, length)` and replaces the entire content.
  TRUNCATE retains a prefix or zero-fills an expansion.
- RENAME changes the path after checking collisions and the new parent.
  DELETE removes the entry after the UI has obtained confirmation.
- CLOSE removes the current owner's access. FILE_TRANSFER explicitly moves
  ownership for Explorer-to-Editor handoff. Normal app cleanup closes its
  remaining handles only after persistence succeeds.
- FS_SYNC is a fence for the serialized storage controller. Earlier mutations
  have completed before it returns; it does not maintain a separate write-back
  cache.

Ordinary API calls enforce ownership and RAM bounds. This is resource management
within a single trusted machine, not memory isolation against arbitrary CPU
stores. An invalid or unopened handle fails explicitly. CPU flash stores are
also blocked by the global 95% protection signal; ordinary data writes should
use the filesystem API so allocation and journaling stay consistent.

## 95% write protection

The configured threshold is **760 of 800 blocks**, or **194,560 bytes
(190 KiB / 95%)**, including metadata. Before reserving a copy-on-write extent,
the controller checks current allocation plus the complete temporary extent.
A reservation above the limit returns **`E_PROTECTED = -8`** before any bitmap,
file data or journal write. A transaction admitted exactly at the limit can
finish; subsequent write/create/rename requests are rejected. Existing files
remain readable, and the OS presents a visible storage warning.

Explicit DELETE and TRUNCATE-to-zero remain available to reclaim space. Mount
recovery can replay either journal format and rebuild allocation even when an
imported image is already above the threshold. Reclaiming enough space releases
protection. A zero-length WRITE is still an ordinary write request; callers
must explicitly choose the reclamation operation when protection is active.

The usage count can include a temporary new extent during a permitted save.
The OS reports protection after the serialized operation completes or when a
request is refused, avoiding a transient-reservation warning for a save that
successfully returns below the threshold.

Miner history saves allocate no new extent, but still reject new writes when
current allocation reaches the same 95% threshold. Recovery of an already
committed record remains permitted so protection cannot strand a partial replay.

## Transaction and recovery protocol

The controller serializes mutations through one journal in reserved block 0.
The commit marker selects the journal format. Ordinary file replacements and
metadata changes use `JRN1`; the bounded Miner history update uses `JRN2` below.

### Ordinary file and metadata transactions (`JRN1`)

Ordinary mutations use copy-on-write data plus a single-entry redo journal:

| Offset | Bytes | Meaning |
|---:|---:|---|
| 64 | 4 | Commit marker `0x314E524A` (`JRN1`), or zero |
| 68 | 4 | Destination table index |
| 72 | 64 | Complete replacement entry |
| 136 | 4 | Checksum |

The checksum is `0x53464A31 XOR table_index XOR each_of_the_16_entry_words`.
It protects the journal payload; it is not a checksum of file data.

For a content replacement, the controller:

1. Reserves a new contiguous extent while retaining the old extent.
2. Writes the complete new data, including required zero-fill for TRUNCATE.
3. Writes journal index, replacement entry and checksum.
4. Writes the commit marker.
5. Copies the replacement entry into the file table.
6. Clears the commit marker.
7. Reclaims the old extent and returns success.

Create, rename and delete use the same entry commit mechanism; delete journals
an unused replacement entry. The controller finishes one operation before
accepting the next.

On mount it validates geometry, checks/replays any committed journal, then
reconstructs allocation from all live entries. It rejects invalid extents,
overlapping allocations, invalid paths, duplicates and missing parents. A
partial uncommitted payload does not replace the old entry; a valid committed
payload can replay a partially copied table entry. Bitmap reconstruction reclaims
unreferenced extents left by an interruption.

Tests interrupt transactions at acknowledged memory-word boundaries and verify
that recovery yields the complete old or complete new content. These tests do
not claim protection from arbitrary physical corruption of a word, nor from a
bad data bit that the format does not checksum. An invalid image is rejected;
boot halts with the error in the debug registers instead of auto-formatting
persistent storage.

Copy-on-write temporarily needs room for both versions. A save can therefore
fail even when the final file would fit after deleting its old copy. Contiguous
allocation can also fail despite enough total free bytes. Such failures retain
the last valid file and return an error; the GUI retains unsaved source.

### Miner history record transactions (`JRN2`)

`SYS_MINER_LOG_RESULT` replaces one complete 128-byte record within the existing
32,768-byte history extent. It stages that record in the already reserved
superblock instead of allocating and copying another 32 KiB history file.
The file still contains all **256 complete records** and remains contiguous.
No additional flash data block, RAM buffer or executable-cache space is reserved.

| Offset | Bytes | Meaning |
|---:|---:|---|
| 64 | 4 | Commit marker `0x324E524A` (`JRN2`), or zero |
| 68 | 4 | Destination table index |
| 72 | 4 | History record slot, 0–255 |
| 76 | 4 | Existing history extent's first block |
| 80 | 4 | Previous entry generation |
| 84 | 4 | Checksum |
| 88 | 128 | Complete replacement record |

The checksum is `0x53464A32 XOR table_index XOR slot XOR first_block XOR
previous_generation XOR each_of_the_32_record_words`. It covers the descriptor
and the entire replacement record. The format ends at byte 215, within the
original 256-byte superblock.

For a history save, the controller:

1. Validates the canonical history entry, record slot, source RAM range and 95%
   guard without changing storage.
2. Copies the replacement record to journal bytes 88–215. Inputs shorter than
   128 bytes are zero-padded to a complete record.
3. Writes the table index, slot, first block, previous generation and checksum.
4. Writes the `JRN2` commit marker after all payload and descriptor writes finish.
5. Copies the complete staged record into the selected existing history slot.
6. Writes the entry generation as the previous generation plus one, modulo
   2³², and clears the commit marker before reporting success.

A reset before step 4 retains the old record. A reset after step 4 leaves a
committed journal, which mount validates before replay. The target must be the
generated Miner history table index with the exact name `miner-history.log`,
LOG type, 32,768-byte size, matching extent and either the previous or next
generation. Mount reads all 64 table entries without writing storage to validate
extent metadata and ensure that no other live entry overlaps the history extent.
A bad marker, checksum, identity, generation or overlapping owner fails before
any history data or allocation bitmap write.

Validated replay always copies the complete record and writes the same next
generation, making another reset during replay, generation update or marker
clearing safe to retry. Mount then rebuilds allocation and validates the full
namespace as for other transactions. This guarantees complete old-or-new
records at the acknowledged DMA-write interruption boundaries exercised by the
tests; it does not promise recovery from arbitrary flash-bit corruption.

The current 200 KiB image allocates 147,968 bytes (144.50 KiB, 72.250%).
The journal updates one history record within that allocation. The earlier
image allocated 162,304 bytes. Copying its entire 32 KiB history would have
reached 195,072 bytes, 512 bytes above the 194,560-byte write guard. The
separate 256-byte Miner state save still uses ordinary copy-on-write.
[Earlier resource ledger](evidence/software-usage-2026-11-25.json); regenerate current usage with `shamaos software-usage`.

## Paired Miner checkpoint

Home, Exit, app switches and shutdown save the resumable state and history
slot under one commit marker, `JRN3`. The state file reserves one new
256-byte data block. Its first 128 bytes are exactly the history record.
Offsets 68–136 of the superblock contain the normal post-image entry and
checksum. Offsets 140, 144 and 148 contain the history file index, start
block and old generation. The seal at 152 covers the entry checksum, those
fields and all 64 state words. A store at byte 64 commits the pair.

Recovery checks directory ownership, both file identities, ranges and
checksums first. It uses the low generation byte at state offset 8 as the
record index. Updating the record again sets the same next generation,
even if power failed while finishing the prior replay. Finally it publishes
the state entry, clears the marker and reconstructs the bitmap. The
[interruption tests](../tests/test_miner_checkpoint.py) replay both host
and CPU recovery at each original write and interrupt recovery itself.

## Source, executables and persistent app data

`boot.bundle` and `os.sys` have fixed addresses. Normal file operations cannot
overwrite, truncate, rename or delete them. The bundle contains a recovery
kernel record and rescue copies of Desktop, Editor and Files. The CPU looks
up each installed binary in the live directory, so a successful reassembly
changes what its shortcut launches. The six remaining apps use a single
executable allocation each. User program binaries appear after Settings
on Desktop as well as in File Explorer.

ASM and BIN are separate files. Editor saves source before assembly and replaces
a BIN only after successful assembly. Diagnostic failures and destination-type
collisions preserve the previous executable. Editor can hold 65,535 content
bytes, enough for every shipped app source; it explicitly refuses larger files.
Assembly output and saved binaries can contain up to 16,380 bytes. The executable
window is **8,192 bytes**. The first 4,096 bytes use cache and the remainder
execute from RAM. A larger binary triggers a capacity-recovery notice before
the loader copies it.

TXT contents are plain bytes. Settings uses a versioned 16-byte `settings.cfg`
record, restored by Settings and Paint. The canvas itself is temporary. Miner
uses the installed `miner-history.log` and `miner-state.cfg` files; their exact
history/state layouts and generations are documented in [MINER.md](MINER.md).
The dedicated Miner save/load calls require their canonical name, LOG/CFG type
and 32,768/256-byte size at the generated table indices. If one is deleted and
an unrelated file reuses its slot, those calls return an error before reading
or modifying that file.

The supplied image contains real `documents`, `programs`, `projects`, `logs`, and
`config` directory entries. Boot, shipped app source/binary files and the two
miner persistence files retain their established root names for ABI
compatibility; directory existence does not imply that every installed file has
been relocated into a directory.

## Behavioral evidence

`tests/test_flash_filesystem.py` executes the linked ShamaFS program. Its
Icarus test runs the real CPU through a committed write and reset recovery.
`tests/test_flash_supervisor.py` checks the surrounding ownership, power
and cleanup paths. `tools/compact_screen.py --session --program` exercises
the complete CPU, GPU, input, display and real controller interfaces with
passive bank models. It creates a text file, saves it on Home, powers off,
reboots, reopens it, then saves and runs a separate program.

`tests/test_flashfs.py` checks the host image format. The older
`rtl/tb_fs_accel.sv` and `tests/rtl/tb_history_journal.sv` are regression
fixtures for the original accelerator. Their results apply to that design.
The bank cells are still simulated storage; physical cells and generated-world
OS execution have separate validation gates.
