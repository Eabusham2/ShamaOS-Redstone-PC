# ShamaOS

## Boot

The CPU fetches the reset vector at word PC `0x10000` directly from
`os.sys` in the 200 KiB flash image. This works with an empty cache. It
checks the vector, clears supervisor state, mounts ShamaFS, clears the
executable window and loads Desktop at word PC zero. A rejected mount
halts without formatting the disk. An invalid vector halts with fault 1.

The foreground backing occupies RAM `0x0000..0x1FFF`. The CPU executes
the first 4 KiB from cache, then uses RAM directly for the tail. The
[supervisor](FLASH_OS.md) keeps 1,920 bytes of state in protected
RAM and uses a private mapping of the backing page for cache management.

## App lifecycle

Only one foreground app is active. A normal replacement or shutdown:

- waits for a coherent Editor/miner state snapshot;
- saves dirty named Editor content or miner state and waits for storage completion;
- closes the app's remaining file handles;
- releases and clears its heap allocations and fixed workspaces;
- clears app RAM and executable fast memory;
- loads exact executable bytes from flash;
- updates actual RAM/fast-memory usage counters;
- resets CPU app state;
- starts the next app at PC 0, or completes shutdown before clock gating.

Home, Exit, Editor and Files enter the supervisor even for a halted or nonpolling app.
The same save-before-cleanup path applies. A failed save leaves the app, buffer,
and ownership alive; `SYS_LIFECYCLE_STATUS` reports the failure. A modal dialog
defaults to **Keep App**. Left selects Keep App; Right selects **Discard and Leave**. A/Enter
confirms the visible choice, while B/Escape or a universal navigation event
cancels. Cancel resumes the original app without clearing its state. Explicit
discard completes the originally requested app switch or shutdown and preserves
previously committed files. This provides a route to Explorer to reclaim flash
even if an autosave is blocked by the 95% guard. Power-off overrides pause
long enough to complete this path. Reset is immediate recovery, distinct from
orderly power-off.

Explorer-to-Editor handoff explicitly transfers the file handle and preserves
the name, complete source buffer, and context. Other replacements clear those
workspaces after successful persistence. A source sequence counter is odd while
an edit is in progress and even when the buffer/length/dirty flag agree, so an
asynchronous close cannot save half an insertion.

## Desktop

Use the D-pad to select an app and press A to open it. Desktop presents
Editor, File Explorer, Bitcoin Miner, System Monitor, Terminal, Calculator,
Paint and Settings. Continue past Settings for installed programs. These
entries show the full file path. The launcher skips malformed, empty and
oversized binaries and excludes duplicate built-in shortcuts.

After editing an installed source, select Assemble. The next launch reads
the committed binary by name even when a save moved the file. The protected
boot bundle keeps recovery copies of Desktop, Editor and File Explorer.
A missing or malformed copy of one of these three apps falls back to the
protected image. Arbitrary replacement code remains the user's responsibility.

The GUI shows used and total RAM, executable memory and flash in hexadecimal
bytes. It preserves unchanged title, hint and meter rows while switching
selection. A foreground change resets the clip rectangle, cursor, font,
color and any active notice after the application accepts closing.

## Editor

Editor offers New Text, New Program and Open. New Text/Program asks for a name;
Enter creates the file exclusively. Names without a final three-character
extension receive `.TXT`/`.ASM`. Full canonical paths must fit 43 bytes.
Duplicate names and invalid parents report errors without replacing another file.

The Editor menu uses **6,216 bytes** including its executable and the
resident supervisor. Creating a file adds a 4 KiB page. Editor can grow
to 16 pages, accepting 65,535 bytes plus a guard byte. Returning pages clears
them. Requests that conflict with a live allocation fail before text moves.

For short programs the assembler first uses aligned space in the current
page. If it runs out of room, or the source already fills the page, Editor
reads the saved source directly from flash and borrows up to four pages for
output. It restores overwritten source bytes on return, including errors.
The output limit is 16,380 bytes. Execution requires a binary of at most
8,192 bytes, and saving requires available flash space.

Keyboard input inserts at the visible cursor. Left/Right moves by byte;
Up/Down moves between logical lines while preserving the column where possible.
Backspace removes the preceding byte, Delete removes the current byte, Enter
inserts a newline, and Tab inserts a tab. Long lines are shown in 48-character
segments. The viewport displays up to eight lines.

| Control/workflow | Result |
|---|---|
| A while editing | Save the current file |
| B while editing | Open the action menu; Up/Down selects, A activates |
| Save As | Create a separate file, copy the content, then make it active |
| Rename | Change the active file's name without changing its content |
| Delete | Show filename with Cancel initially selected; choose Confirm before A |
| Assemble | Save source, assemble, and save a separate BIN only on success |
| Assemble and Run | Complete the same save/assembly path, then launch the staged program |
| New Text / New Program | Save the previous dirty file before starting another |
| Exit or universal controls | Save dirty named content before replacement |

Assembly diagnostics show an explicit decimal `LINE` and hexadecimal `CODE`,
plus a readable error category. Errors preserve the previous valid executable.
An existing three-character extension is replaced with `.BIN`; otherwise `.BIN`
is appended. A BIN-name/type collision, including an ASM file itself named
`something.BIN`, is refused without overwriting source or unrelated files.
Returning from a diagnostic goes back to the operation that produced it.

## File Explorer

Files renders text from the open file's flash extent. Opening a document for
editing transfers the handle and filename to Editor, which reads the writable
copy into its own workspace. For a BIN, Files rechecks its metadata and the loader
copies the flash extent directly to executable RAM and the cached prefix.

Explorer navigates real directories. Its selected entry shows the complete path,
type and exact size in labelled hexadecimal bytes. Up/Down selects another
immediate child; nested descendants remain inside their parent directory.

| Control | Behavior |
|---|---|
| A on a folder | Enter it |
| B / Backspace in the list | Parent folder; B at root returns to Desktop |
| A on TXT | Open the eight-line text viewer; Up/Down scrolls |
| A on ASM | Transfer the full source to Editor |
| Left on TXT/ASM, including the viewer | Transfer to Editor |
| A on BIN | Run it if it fits the executable slot |
| Right in the list | Open Cancel-first delete confirmation |
| Keyboard R | Rename within the current folder |
| Keyboard N | Create a folder within the current folder |
| Other letters, either case | Jump to the first matching filename initial in the current folder |

Empty folders are labelled. New/renamed paths are relative to the visible
directory. Deleting or renaming a nonempty directory is refused to avoid
orphaning children; moving an entire directory tree is not implemented.
The text viewer respects newlines and wraps long lines. Text/source files over
65,535 bytes are refused with a size error rather than silently truncated.

## Bitcoin Miner

The miner has independently implemented native and software double-SHA-256,
editable 80-byte headers/full targets, measured comparisons, stop/resume,
nonce-exhaustion handling, complete live hashes and persistent 128-byte records.
See [MINER.md](MINER.md) for controls, exact units, the 256-slot history and saved
state ABI.

## Updating the display

On a page change the supervisor can prepare the static rows without
displaying them. The foreground app writes its content and presents one
complete frame. Selecting a file replaces the name and metadata rows.
A selection change on the same Editor menu preserves the document.
Moving the Paint cursor leaves the canvas unchanged. [Screen tests](../tests/test_composed_gui.py)
check the actual commands, both buffers and the presented pixels.

## System Monitor

Use Left and Right to move through seven pages. The activity page has
percentages and bars for the current interval and the last eight app sessions.
CPU activity counts running cycles without a stall, SHA counts active hardware
hash cycles, and GPU counts busy cycles including queued work. The values
may overlap. The memory page shows current free bytes and each prior app's
RAM, fast memory and flash usage at close.

Press Left from activity to see allocation details. Each value is a
hexadecimal byte count. The page shows supervisor, executable and working
RAM, the active fast prefix, reserved video memory and free bytes. It
reads all 64 flash directory slots and sums allocated blocks by file
type. META is reserved filesystem space. SYSTEM includes the supervisor
and boot files. PROGRAM and SOURCE cover BIN and ASM. FILES covers
documents and other data. STATE includes logs and configuration.
F FREE includes the reserve. TO CAP shows how many more bytes can be
allocated before the 95% write guard. A refreshes these figures.

The remaining pages show aligned hexadecimal words from the CPU memory map,
active fast bank, hidden RAM backing and flash. Up and Down move by 128 bytes.
The + and − keys move by 4 KiB. Press A to sample again, B to exit.
The browser is read-only and cannot fetch device registers. The history is
stored in volatile supervisor RAM. The monitor reserves 64 bytes of app data.

## Utility apps

Terminal accepts complete, case-insensitive commands without arguments:
`LS`, `EDIT`, `MEM`, `FLASH`, `GPU`, `MINER`, `PAINT`, `CALC`, `RUN`, `CAT`, `RM`,
`MV`, and `CLEAR`. File operations open Explorer's selected-file workflow;
`MEM`/`FLASH`/`GPU` open Monitor. Unknown commands display an error. This is a
small app-launching terminal, not a general command-language parser.

Calculator accepts signed decimal integers from **−2,147,483,648 to
2,147,483,647** and supports `+`, `-`, `*`, `/`, and `%`. A leading `+`/`-`
sets an operand's sign. Enter or `=` evaluates; successive operations evaluate
left to right, without precedence or parentheses. Division truncates toward zero
and a nonzero remainder has the dividend's sign. For example, `-7/3` is `-2`
and `-7%3` is `-1`.

Input/result overflow and division/remainder by zero display explicit errors;
they retain accepted operands instead of wrapping or returning a false zero.
In particular, `−2,147,483,648 / −1` reports overflow, while the corresponding
remainder is zero. B clears the calculation. Backspace first dismisses an error
without deleting accepted input, then edits digits normally. A digit after a
completed result starts a new calculation; an operator continues from it.
The view identifies the active operand/result/error, displays the selected
operator, and presents signed decimal output through a completed GPU fence.

Paint uses D-pad movement,
A to draw, B to erase, and keyboard C to clear. Its cursor is a non-destructive
GPU overlay. Movement preserves canvas pixels; canvas edits use front-to-back
copy, drawing, and presentation. The canvas is temporary app state.

Settings changes cursor visibility and cross/point style, offers Save and
Monitor, and previews the choice. Changes write a 16-byte `settings.cfg` record
before the updated view returns. The record contains magic `0x53434647`, flags
(enable bit 0, point bit 1), version 1 and a reserved word. Paint restores this
record on launch. A failed save is visible and can be retried; it is not reported
as durable success. Settings persistence is tested by serializing flash,
reopening it, and launching both Settings and Paint.
Both apps check the complete record length, magic and version. Paint uses its
enabled-cross default on invalid input without changing the file; Settings
restores and persists its version-1 defaults for an invalid record.

## Syscalls

Implemented families include app/process/event/time, ALLOC/FREE/usage, full ShamaFS file operations, GPU submit/text/rect/message/fence, GUI views, miner persistence, hardware assembly and staged user-binary execution.
