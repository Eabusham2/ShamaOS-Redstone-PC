"""Link ordinary Shama machine code and word-aligned constants for flash."""
from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Mapping

from .assembler import AssemblyError, assemble

KERNEL_ADDRESS = 0x40000
KERNEL_WORD = KERNEL_ADDRESS // 4
KERNEL_LIMIT = 0x10000
BACKING_ADDRESS = 0x20000
FLASH_ADDRESS = 0x01000000


@dataclass(frozen=True)
class LinkedFirmware:
    binary: bytes
    labels: dict[str, int]
    tables: dict[str, int]
    code_bytes: int


def link(source: str, *, tables: Mapping[str, bytes] | None = None,
         constants: Mapping[str, int] | None = None) -> LinkedFirmware:
    """Place code first. The second pass fixes absolute addresses of data."""
    values = dict(constants or {})
    tables = tables or {}
    for key in (*values, *tables):
        if not re.fullmatch(r"[A-Z_][A-Z_0-9]*", key):
            raise AssemblyError(f"invalid firmware symbol {key!r}")
    if values.keys() & tables.keys():
        raise AssemblyError("duplicate firmware table or constant")

    def build(symbols):
        definitions = "\n".join(f"define {k} {v}" for k, v in symbols.items())
        return assemble(definitions + "\n" + source, origin_word=KERNEL_WORD)

    provisional = build({**values, **dict.fromkeys(tables, 0)})
    code_size = len(provisional.words)*4
    data, addresses = bytearray(), {}
    for key, payload in tables.items():
        addresses[key] = KERNEL_ADDRESS + code_size + len(data)
        data.extend(payload)
        data.extend(bytes(-len(data) % 4))
    result = build({**values, **addresses}) if tables else provisional
    if len(result.words)*4 != code_size or len(data)+code_size > KERNEL_LIMIT:
        raise AssemblyError("linked firmware exceeds its flash address window")
    return LinkedFirmware(result.to_bytes() + bytes(data), result.labels, addresses, code_size)
