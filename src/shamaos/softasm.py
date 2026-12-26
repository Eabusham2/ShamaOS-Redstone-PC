"""Read-only tables for the flash-resident Shama assembler.

The host serializes the ISA description once while creating the OS image.
The firmware scans and resolves user source on the Shama CPU.
"""
from __future__ import annotations

from .isa import ALIASES, BY_NAME, CONDITION_ALIASES, Format, SYSCALLS


# Normal descriptors contain the register count in bits 2:0, immediate
# encoding in 5:3, and a store-register shift flag in bit 6. Bit 7 marks
# a branch or an alias whose format depends on the following tokens.
_FORMATS = {
    Format.NONE: 0, Format.R: 1, Format.RR: 2, Format.RRR: 3, Format.RRRR: 4,
    Format.RI32: 1 | (1 << 3), Format.J32: 2 << 3,
    Format.RI20: 1 | (3 << 3), Format.J24: 5 << 3, Format.MEM: 2 | (6 << 3),
    Format.SYS: 7 << 3, Format.R_SYS: 1 | (7 << 3),
    Format.BR32: 0x91, Format.BR20: 0x90,
}


def _index(word: bytes) -> int:
    value = 0
    for byte in word:
        value = (value * 9) ^ (byte | 32)
    return value & 0xff


def assembler_tables() -> dict[str, bytes]:
    """Build an offset directory and length-prefixed, exact-match names."""
    buckets = [bytearray() for _ in range(256)]

    def add(name, kind, code, fmt=0):
        key = name.lower().encode("ascii")
        buckets[_index(key)].extend(bytes((len(key), kind, code, fmt)) + key)

    for name, spec in BY_NAME.items():
        fmt = _FORMATS[spec.fmt]
        if name in ("STB", "STH", "STW"):
            fmt |= 0x40
        add(name, 1, spec.opcode, fmt)
    for name, canonical in ALIASES.items():
        spec = BY_NAME[canonical]
        fmt = {"BRH": 0x90, "RSH": 0x92}.get(name, _FORMATS[spec.fmt])
        add(name, 1, spec.opcode, fmt | (0x40 if canonical == "STW" else 0))
    add("DEFINE", 1, 0xff)
    for condition, value in CONDITION_ALIASES.items():
        add(condition, 2, value)
        for branch in ("BR", "BRS"):
            add(f"{branch}.{condition}", 1, BY_NAME[branch].opcode, 0x80 | value)
    for name, value in SYSCALLS.items():
        add(name, 3, value)

    # Each directory entry points to a bucket or is zero for a miss.
    directory = bytearray(512)
    for i, names in enumerate(buckets):
        if names:
            directory[i*2:i*2+2] = len(directory).to_bytes(2, "little")
            directory.extend(names)
            directory.append(0)

    # Token scanning is one indexed byte load per character. Quoted
    # literals and comment bodies use separate scanning loops.
    classes = bytearray([7] * 256)
    for i in range(128):
        if chr(i).isalnum() or chr(i) in "._+-":
            classes[i] = 0
    for kind, chars in enumerate((" \t\v\f,", "\r\n", ";", "/", ":", "'\""), 1):
        for c in chars:
            classes[ord(c)] = kind
    digits = bytearray([255] * 256)
    for value, c in enumerate("0123456789abcdef"):
        digits[ord(c)] = digits[ord(c.upper())] = value
    return {"ASM_NAMES": bytes(directory), "ASM_CHARSET": bytes(classes), "ASM_DIGITS": bytes(digits)}
