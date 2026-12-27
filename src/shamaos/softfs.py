"""Read-only names and format signature used by the CPU's ShamaFS routine."""

from struct import pack

from .flashfs import MAGIC, VERSION, DEFAULT_BLOCK_SIZE
from .machine_spec import FLASH_BYTES


def filesystem_tables() -> dict[str, bytes]:
    """Static comparison strings only. The CPU reads and mutates the live filesystem."""
    return {
        "FS_SUPER": pack("<8s6I", MAGIC, VERSION, DEFAULT_BLOCK_SIZE,
                         FLASH_BYTES // DEFAULT_BLOCK_SIZE, 1, 2, 18),
        "FS_BUNDLE_NAME": b"boot.bundle",
        "FS_SYSTEM_NAME": b"os.sys",
        "FS_HISTORY_NAME": b"miner-history.log",
        "FS_STATE_NAME": b"miner-state.cfg",
    }
