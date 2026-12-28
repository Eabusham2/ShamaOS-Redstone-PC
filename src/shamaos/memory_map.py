"""Physical RAM ownership shared by the image, services and resource reports.

The full 8 KiB executable window maps to the physical cache. The CPU
supervisor can also address the underlying RAM through a private alias.
The assembler borrows only the first 4 KiB of that alias for symbols.
Foreground workspaces may overlap only because app replacement drains saves,
frees allocations and clears the outgoing workspace before starting its peer.
"""

from .machine_spec import CACHE_BYTES, RAM_BYTES, VRAM_BYTES


# The original text and sprite windows follow the two full 320x180 frames.
# The upper half of VRAM supplies 16 independently addressable sprite pages.
FRAME_BYTES = (320 * 180 + 7) // 8
TEXT_STAGING_BYTES = 256
SPRITE_PAGE_BYTES = 1024
SPRITE_EXTENSION_BASE = 16 << 10
SPRITE_EXTENSION_PAGES = (VRAM_BYTES - SPRITE_EXTENSION_BASE) // SPRITE_PAGE_BYTES
VIDEO_RESERVED_BYTES = 2 * FRAME_BYTES + TEXT_STAGING_BYTES + (1 + SPRITE_EXTENSION_PAGES) * SPRITE_PAGE_BYTES

APP_SLOT_BYTES = 16 << 10  # assembly/save capacity; execution is limited below
APP_RAM_BASE = 0
APP_BACKING_BYTES = 8 << 10
ASSEMBLER_SCRATCH_BYTES = 4 << 10
KERNEL_RAM_BASE = 0x2000
KERNEL_SLOT_BYTES = 0x400
EDIT_NAME = 0x2400
EDIT_NAME_BYTES = 3 * 48  # selected name, candidate name, binary name/directory path
EDIT_CTX = 0x2600
EDIT_CTX_BYTES = 68
EDIT_BUF = 0x4000
EDIT_BUFFER_BYTES = 64 << 10
RUN_STAGING = 0x14000
MINER_BASE = 0x4000
MINER_HASH = 0x4050
MINER_TARGET = 0x4070
MINER_COMPARE_HASH = 0x4090
MINER_RECORD = 0x40B0
MINER_HISTORY = 0x41B0
MINER_CONFIG = 0x4230
MINER_SOFT_BASE = MINER_CONFIG  # config edits and software compression never overlap
MINER_WORKSPACE_BYTES = MINER_SOFT_BASE - MINER_BASE + 64 + 128 + 256
TERMINAL_BUF = 0x5000
TERMINAL_WORKSPACE_BYTES = 32 + 5 * 24  # command line and reusable GPU list
SETTINGS_BASE = 0x4000
PAINT_BASE = 0x4200
HEAP_BASE = 0x3000
HEAP_PAGE_BYTES = 4096
HEAP_PAGES = (RAM_BYTES - HEAP_BASE) // HEAP_PAGE_BYTES

# Fixed page reservations at launch. Editor borrows a variable-length prefix
# of the document arena from this same page pool through SYS_EDITOR_RESIZE.
# Files maps its selected file directly from flash.
APP_HEAP_RESERVED_SPANS = {
    "miner": ((MINER_BASE, MINER_WORKSPACE_BYTES),),
    "monitor": ((0x4000, 64),),
    "terminal": ((TERMINAL_BUF, TERMINAL_WORKSPACE_BYTES),),
    "settings": ((SETTINGS_BASE, 272),),
    "paint": ((PAINT_BASE, 272),),
}


def app_heap_spans(app: str, *, editor_bytes: int = 0) -> tuple[tuple[int, int], ...]:
    """Return initially allocatable page runs as (base, byte count) pairs.

    This is page capacity, not unused physical byte occupancy: partially used
    workspace pages remain reserved until the foreground app closes.
    Apps without a built-in workspace, including staged user programs, receive
    the complete heap; this is the same fallback as the supervisor app table.
    """
    reserved = APP_HEAP_RESERVED_SPANS.get(app, ())
    if editor_bytes:
        if app != "editor" or not 0 < editor_bytes <= EDIT_BUFFER_BYTES:
            raise ValueError("invalid document reservation")
        reserved = ((EDIT_BUF, editor_bytes),)
    spans: list[tuple[int, int]] = []
    for page in range(HEAP_PAGES):
        base = HEAP_BASE + page * HEAP_PAGE_BYTES
        if any(base < start + size and start < base + HEAP_PAGE_BYTES
               for start, size in reserved):
            continue
        if spans and spans[-1][0] + spans[-1][1] == base:
            start, size = spans[-1]
            spans[-1] = (start, size + HEAP_PAGE_BYTES)
        else:
            spans.append((base, HEAP_PAGE_BYTES))
    return tuple(spans)


RTL_MEMORY_CONSTANTS = {
    "APP_RAM_BASE": APP_RAM_BASE,
    "APP_BACKING_BYTES": APP_BACKING_BYTES,
    "KERNEL_RAM_BASE": KERNEL_RAM_BASE,
    "KERNEL_SLOT_BYTES": KERNEL_SLOT_BYTES,
    "EDIT_NAME": EDIT_NAME,
    "EDIT_NAME_BYTES": EDIT_NAME_BYTES,
    "EDIT_CTX": EDIT_CTX,
    "EDIT_BUF": EDIT_BUF,
    "RUN_STAGING": RUN_STAGING,
    "MINER_BASE": MINER_BASE,
    "MINER_RECORD": MINER_RECORD,
    "MINER_SOFT_BASE": MINER_SOFT_BASE,
    "MINER_WORKSPACE_BYTES": MINER_WORKSPACE_BYTES,
    "TERMINAL_BUF": TERMINAL_BUF,
    "TERMINAL_WORKSPACE_BYTES": TERMINAL_WORKSPACE_BYTES,
    "SETTINGS_BASE": SETTINGS_BASE,
    "PAINT_BASE": PAINT_BASE,
    "HEAP_BASE": HEAP_BASE,
    "HEAP_PAGE_BYTES": HEAP_PAGE_BYTES,
    "HEAP_PAGES": HEAP_PAGES,
}
