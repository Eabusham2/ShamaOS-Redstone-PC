"""Physical memory sizes for the compact machine.

The cache covers the complete 8 KiB application window. It retains its
own port and the underlying RAM copy used for saving and assembly.
"""

RAM_BYTES = 128 << 10
FLASH_BYTES = 256 << 10
FLASH_WRITE_LIMIT_PERCENT = 95
FLASH_BLOCK_BYTES = 256
# Only complete ShamaFS blocks may be allocated below the write guard.
FLASH_WRITE_LIMIT_BYTES = (FLASH_BYTES // FLASH_BLOCK_BYTES * FLASH_WRITE_LIMIT_PERCENT // 100) * FLASH_BLOCK_BYTES
CACHE_BYTES = 8 << 10
VRAM_BYTES = 32 << 10
BANK_BYTES = 4 << 10
CACHE_BANKS = CACHE_BYTES // BANK_BYTES
RAM_BANKS = RAM_BYTES // BANK_BYTES
FLASH_BANKS = (FLASH_BYTES + BANK_BYTES - 1) // BANK_BYTES
