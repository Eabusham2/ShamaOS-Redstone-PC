"""Instruction-level test harness for flash-resident Shama programs.

No service implementations live here. Requests run through the same
linked machine instructions used by the hardware.
"""
from __future__ import annotations

from struct import unpack

from .flash_link import BACKING_ADDRESS, FLASH_ADDRESS, KERNEL_ADDRESS, KERNEL_WORD, link
from .machine_spec import CACHE_BYTES, FLASH_BYTES
from .simulator import CPUReference, Flags


class FirmwareCPU(CPUReference):
    def __init__(self, source, *, tables=None, flash=None, constants=None):
        super().__init__()
        image = link(source, tables=tables, constants=constants)
        self.binary = image.binary
        self.labels = image.labels
        self.tables = image.tables
        self.code_bytes = image.code_bytes
        self.flash = flash if isinstance(flash, bytearray) else bytearray(FLASH_BYTES if flash is None else flash)
        self.backing = bytearray(CACHE_BYTES)
        self._in_supervisor = False
        self.program = [0]*KERNEL_WORD + list(unpack(f"<{image.code_bytes//4}I", self.binary[:image.code_bytes]))

    def _area(self, addr, size):
        if size not in (1,2,4) or addr % size:
            raise ValueError(f"unaligned firmware access 0x{addr:x}/{size}")
        for base, buf in ((0,self.memory), (BACKING_ADDRESS,self.backing),
                          (KERNEL_ADDRESS,self.binary), (FLASH_ADDRESS,self.flash)):
            if base <= addr and addr+size <= base+len(buf):
                return buf, addr-base
        raise IndexError(f"out of range address 0x{addr:x} at word PC 0x{self.pc:x}")

    def read_memory(self, addr, size):
        buf, offset = self._area(addr,size)
        return int.from_bytes(buf[offset:offset+size], "little")

    def write_memory(self, addr, size, value):
        buf, offset = self._area(addr,size)
        if buf is self.binary:
            raise ValueError("read-only kernel text")
        data = (value & ((1 << (size*8))-1)).to_bytes(size, "little")
        buf[offset:offset+size] = data
        # Only a privileged full word broadcasts to both physical stores.
        # The foreground uses the same MMIO harness between calls.
        if self._in_supervisor and size == 4 and addr < CACHE_BYTES:
            self.backing[addr:addr+4] = data

    def call(self, label, args=(), *, syscall=0, max_steps=20_000_000):
        previous, self._in_supervisor = self._in_supervisor, True
        try:
            return self._invoke(label, args, syscall, max_steps)
        finally:
            self._in_supervisor = previous

    def _invoke(self, label, args, syscall, max_steps):
        if len(args) > 6:
            raise ValueError("system calls use r1 through r6")
        self.regs[:] = [0]*16
        for i, value in enumerate(args, 1):
            self._w(i, value)
        self.regs[15] = syscall
        self.pc = self.labels[label.upper()]
        self.flags = Flags()
        self.halted = False
        stop = KERNEL_WORD - 1
        self.call_stack[:] = [stop]
        self.data_stack.clear()
        for _ in range(max_steps):
            if self.pc == stop:
                if self.call_stack or self.data_stack:
                    raise ValueError(f"unbalanced stack after {label}")
                return self.regs[1], self.regs[2]
            if self.halted or self.pc < KERNEL_WORD:
                raise ValueError(f"unexpected exit from {label} at 0x{self.pc:x}")
            self.step()
        raise TimeoutError(f"{label} exceeded {max_steps} instructions at word PC 0x{self.pc:x}")
