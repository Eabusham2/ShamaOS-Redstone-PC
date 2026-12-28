"""Production image for the Shama CPU's flash-resident supervisor."""
from __future__ import annotations

from dataclasses import replace
from hashlib import sha256
from importlib.resources import files
from struct import pack

from .flash_link import BACKING_ADDRESS, FLASH_ADDRESS, KERNEL_WORD, link
from .flashfs import DEFAULT_BLOCK_SIZE, FileType, ShamaFS
from .machine_spec import CACHE_BYTES, FLASH_BYTES, FLASH_WRITE_LIMIT_BYTES, RAM_BYTES
from .memory_map import (
    APP_BACKING_BYTES, APP_HEAP_RESERVED_SPANS, ASSEMBLER_SCRATCH_BYTES, HEAP_BASE, HEAP_PAGE_BYTES, HEAP_PAGES,
    MINER_WORKSPACE_BYTES, TERMINAL_WORKSPACE_BYTES,
)
from .os_image import APP_IDS, OSImage, _factory_files
from .softasm import assembler_tables
from .softfs import filesystem_tables
from .softgui import gui_tables

OS_FILE = "os.sys"
# Frame, both stacks and control state, eight Monitor records, ShamaFS scratch.
RESIDENT_BYTES = 0x300 + 0x100 + 0x380
SOURCES = ("services.asm", "filesystem.asm", "assembler.asm", "gui.asm")


def memory_constants():
    """Bind the OS, ShamaFS and assembler to the physical memory decoder."""
    blocks = FLASH_BYTES // DEFAULT_BLOCK_SIZE
    if blocks % 32 or blocks > 1024:
        raise ValueError("ShamaFS needs complete bitmap words within the 128-byte workspace")
    if not 0 < HEAP_PAGES < 32 or RAM_BYTES > BACKING_ADDRESS:
        raise ValueError("RAM exceeds the heap bitmap or aliases the supervisor backing window")
    if CACHE_BYTES != APP_BACKING_BYTES or ASSEMBLER_SCRATCH_BYTES > CACHE_BYTES:
        raise ValueError("the executable cache must cover the program window and assembler scratch")
    return dict(OS_CACHE=CACHE_BYTES, OS_EXEC=APP_BACKING_BYTES, OS_BACKING=BACKING_ADDRESS,
                OS_RAM=RAM_BYTES, OS_HEAP_BYTES=HEAP_PAGES*HEAP_PAGE_BYTES,
                OS_HEAP_LIMIT=1 << HEAP_PAGES, OS_FLASH_END=FLASH_ADDRESS+FLASH_BYTES,
                FS_BLOCK_COUNT=blocks, FS_BITMAP_BYTES=blocks//8, FS_FLASH_BYTES=FLASH_BYTES,
                FS_THRESHOLD=FLASH_WRITE_LIMIT_BYTES, ASM_SCRATCH=ASSEMBLER_SCRATCH_BYTES)


def service_source():
    folder = files("shamaos").joinpath("firmware", "system")
    return "\n".join(folder.joinpath(name).read_text(encoding="ascii") for name in SOURCES)


def _app_table(image):
    # A live file name, optional immutable rescue record and initial
    # workspace mask. Replacing a .bin does not require relinking os.sys.
    from .software_resources import APP_WORKSPACE_BYTES
    data = bytearray()
    for name in sorted(APP_IDS, key=APP_IDS.get):
        blocked = 0
        for start, count in APP_HEAP_RESERVED_SPANS.get(name, ()):
            for i in range(HEAP_PAGES):
                base = HEAP_BASE + i*HEAP_PAGE_BYTES
                if base < start+count and start < base+HEAP_PAGE_BYTES:
                    blocked |= 1<<i
        path = (name + ".bin").encode("ascii")
        rescue = image.slot_flash_offsets.get(name)
        if len(path) > 15:
            raise ValueError("launcher name exceeds the 32-byte app record")
        data.extend(pack("<4IB15s", FLASH_ADDRESS + rescue if rescue else 0,
                         image.slot_binary_lengths[name] if rescue else 0,
                         APP_WORKSPACE_BYTES[name], blocked, len(path), path))
    return bytes(data)


def system_inputs(base: OSImage):
    fs = ShamaFS.deserialize(base.image)
    # The distribution image is allocated in one run. Verify the actual
    # start and length after inserting the linked payload.
    indices = {name:i for i,name in enumerate(sorted((*base.files, OS_FILE),key=str.lower))}
    constants = dict(**memory_constants(), OS_BUNDLE_BYTES=base.bundle_bytes, OS_SYS_INDEX=indices[OS_FILE],
                     OS_SYS_BLOCK=fs.used_bytes//fs.block_size, OS_SYS_BYTES=0, OS_SYS_BLOCKS=0,
                     OS_HISTORY_INDEX=indices["miner-history.log"], OS_STATE_INDEX=indices["miner-state.cfg"],
                     OS_RESIDENT=RESIDENT_BYTES, OS_MINER_SPACE=MINER_WORKSPACE_BYTES,
                     OS_TERMINAL_SPACE=TERMINAL_WORKSPACE_BYTES)
    tables = {"OS_APP_RECORDS": _app_table(base)}
    for group in (assembler_tables(), filesystem_tables(), gui_tables()):
        if tables.keys() & group.keys():
            raise ValueError("duplicate table in the supervisor image")
        tables.update(group)
    source = service_source()
    initial = link(source, tables=tables, constants=constants)
    constants["OS_SYS_BYTES"] = len(initial.binary)
    constants["OS_SYS_BLOCKS"] = (len(initial.binary) + fs.block_size - 1)//fs.block_size
    return source, tables, constants


def build_flash_os_image(flash_bytes: int = FLASH_BYTES) -> OSImage:
    """Install executable system code in an immutable ShamaFS file."""
    if flash_bytes != FLASH_BYTES:
        raise ValueError(f"CPU firmware requires the {FLASH_BYTES // 1024} KiB ShamaFS layout")
    fs, base = _factory_files(flash_bytes)
    source, tables, constants = system_inputs(base)
    linked = link(source, tables=tables, constants=constants)
    if linked.labels[".OS_RESET"] != KERNEL_WORD or linked.labels[".OS_TRAP"] != KERNEL_WORD + 1:
        raise ValueError("supervisor entry vectors moved")
    fs.create_file(OS_FILE, linked.binary, FileType.SYS)
    os_entry = fs.stat(OS_FILE)
    entries = fs.table_slots()
    if (os_entry.start_block != constants["OS_SYS_BLOCK"] or len(linked.binary) != constants["OS_SYS_BYTES"]
            or os_entry.block_count != constants["OS_SYS_BLOCKS"] or entries[OS_FILE] != constants["OS_SYS_INDEX"]):
        raise ValueError("flash kernel location differs from link-time address")
    if fs.used_bytes >= FLASH_WRITE_LIMIT_BYTES:
        raise ValueError("the system image must leave write space on flash")
    return replace(base, image=fs.serialize(), files=tuple(entries), file_entry_indices=entries,
                   boot_binary=b"", supervisor_code_bytes=linked.code_bytes)


def supervisor_manifest(image: OSImage) -> dict:
    """Identify the exact executable and its read-only data in the flashed image."""
    fs = ShamaFS.deserialize(image.image)
    entry = fs.stat(OS_FILE)
    if not 8 <= image.supervisor_code_bytes <= len(entry.data) or image.supervisor_code_bytes % 4:
        raise ValueError("invalid supervisor instruction boundary")
    return {
        "execution": "shama-cpu-flash",
        "file": OS_FILE,
        "offset_bytes": entry.start_block * fs.block_size,
        "reset_pc_word": KERNEL_WORD,
        "trap_pc_word": KERNEL_WORD + 1,
        "code_bytes": image.supervisor_code_bytes,
        "table_bytes": len(entry.data) - image.supervisor_code_bytes,
        "file_bytes": len(entry.data),
        "allocated_bytes": entry.block_count * fs.block_size,
        "resident_ram_bytes": RESIDENT_BYTES,
        "sha256": sha256(entry.data).hexdigest(),
    }


def render_flash_parameters(image=None):
    image = image or build_flash_os_image()
    fs = ShamaFS.deserialize(image.image)
    entry = fs.stat(OS_FILE)
    return (
        "// Generated from the physical extent of os.sys by shamaos.flash_os.\n"
        f"\x60define SHAMA_OS_FLASH 32'h{entry.start_block * fs.block_size:08x}\n"
        f"\x60define SHAMA_OS_BYTES 32'h{len(entry.data):08x}\n"
        f"\x60define SHAMA_OS_CODE_BYTES 32'h{image.supervisor_code_bytes:08x}\n"
        f"\x60define SHAMA_OS_RESET_VECTOR 32'h{int.from_bytes(entry.data[:4], 'little'):08x}\n"
        f"\x60define SHAMA_OS_TRAP_VECTOR 32'h{int.from_bytes(entry.data[4:8], 'little'):08x}\n"
    )
