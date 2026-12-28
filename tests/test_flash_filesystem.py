"""Drive actual flash filesystem machine code through the Shama CPU ISA.

This harness provides storage and traces the issued writes. File operations,
allocation, recovery, path lookup, ownership and checksums run in assembly.
"""
from pathlib import Path
import struct

import pytest

from shamaos.flash_link import FLASH_ADDRESS
from shamaos.flash_os import memory_constants
from shamaos.flashfs import (
    ENTRY_SIZE, JOURNAL_MAGIC, HISTORY_JOURNAL_MAGIC, ShamaFS, FileType,
)
from shamaos.firmware_cpu import FirmwareCPU
from shamaos.isa import SYSCALLS
from shamaos.machine_spec import FLASH_BYTES, FLASH_WRITE_LIMIT_BYTES, RAM_BYTES
from shamaos.softfs import filesystem_tables


SOURCE = (Path(__file__).resolve().parents[1] / "src/shamaos/firmware/system/filesystem.asm").read_text()
NAME, DATA, DEST = 0x2400, 0x4100, 0x7401
OWNER, USED, PROTECTED = 0x2100, 0x2104, 0x2108


def error(code):
    return (-code & 0xffffffff), 0xffffffff


class FilesystemCPU(FirmwareCPU):
    def __init__(self, *, files=(), fill=None):
        fs = ShamaFS()
        fs.create_file("boot.bundle", b"B"*1027, FileType.SYS)
        fs.create_file("os.sys", b"K"*1001, FileType.SYS)
        fs.mkdir("docs")
        fs.create_file("docs/hi", b"hello", FileType.TXT)
        fs.create_file("miner-history.log", bytes(32768), FileType.LOG)
        fs.create_file("miner-state.cfg", bytes(256), FileType.CFG)
        for name, contents in files:
            fs.create_file(name, contents)
        if fill is not None:
            fs.create_file("fill", bytes(fill - fs.used_bytes))
        self.slots = {f.name:i for i,f in enumerate(fs.list_files())}
        system = fs.stat("os.sys")
        constants = dict(**memory_constants(), OS_BUNDLE_BYTES=len(fs.read_file("boot.bundle")),
                         OS_SYS_INDEX=self.slots["os.sys"],
                         OS_SYS_BLOCKS=system.block_count, OS_SYS_BLOCK=system.start_block,
                         OS_SYS_BYTES=len(system.data), OS_HISTORY_INDEX=self.slots["miner-history.log"],
                         OS_STATE_INDEX=self.slots["miner-state.cfg"])
        super().__init__(SOURCE, flash=fs.serialize(), tables=filesystem_tables(), constants=constants)
        self.writes = []

    def write_memory(self, addr, size, value):
        super().write_memory(addr, size, value)
        if FLASH_ADDRESS <= addr < FLASH_ADDRESS+len(self.flash):
            off = addr-FLASH_ADDRESS
            self.writes.append((off, bytes(self.flash[off:off+size])))

    def enter(self, name, *args):
        return self.call(".fs_entry", args, syscall=SYSCALLS["SYS_"+name])

    def mount(self):
        self.writes.clear()
        return self.enter("BOOT_MOUNT")

    def path(self, text, where=NAME):
        src = (text.encode() if isinstance(text, str) else text) + b"\0"
        assert where+len(src) <= RAM_BYTES
        self.memory[where:where+len(src)] = src
        return where

    def open(self, name):
        handle, status = self.enter("FILE_OPEN",self.path(name))
        assert status == 0 and 1 <= handle <= 64
        return handle

    def entry(self, name):
        return 512 + ENTRY_SIZE*self.slots[name]

    def check(self):
        decoded = ShamaFS.deserialize(self.flash)
        assert self.enter("FLASH_USAGE") == (decoded.used_bytes, FLASH_BYTES)
        assert self.read_memory(USED,4) == decoded.used_bytes
        assert self.read_memory(PROTECTED,4) == int(decoded.write_protected)
        assert self.flash[256:384] == decoded.serialize()[256:384]
        assert self.flash[64:68] == bytes(4)
        return decoded


def test_assembly_only_mount_rebuild_ownership_and_app_cleanup():
    cpu = FilesystemCPU()
    assert len(cpu.binary) < 12 * 1024
    assert cpu.enter("FILE_LIST",0,NAME) == error(5)
    cpu.flash[256:384] = b"\xff"*128
    expected = ShamaFS.deserialize(cpu.flash)
    assert cpu.mount() == (expected.used_bytes,0)
    assert cpu.enter("FS_SYNC") == (0,0)
    cpu.check()
    slot = cpu.slots["docs/hi"]
    head, size = cpu.enter("FILE_LIST",slot,NAME)
    assert size == 5 and cpu.memory[NAME:NAME+8] == b"docs/hi\0"
    assert head == (expected.stat("docs/hi").start_block << 16) | (7 << 8) | FileType.TXT
    assert cpu.enter("FILE_STAT",slot+1) == error(1)
    assert cpu.enter("FILE_LIST",63,NAME) == (0,0)
    assert cpu.enter("FILE_LIST",64,NAME) == (0,0)
    handle = cpu.open("/docs/hi")
    assert handle == slot + 1 and cpu.open("docs/hi") == handle
    assert cpu.enter("FILE_STAT",handle) == (head,size)
    assert cpu.enter("FILE_TRANSFER",handle,16) == error(1)
    assert cpu.enter("FILE_TRANSFER",handle,2) == (0,0)
    assert cpu.enter("FILE_STAT",handle) == error(1)
    cpu.write_memory(OWNER,4,2)
    assert cpu.enter("FILE_TRANSFER",handle,2) == (0,0)
    assert cpu.enter("FILE_STAT",handle) == (head,size)
    cpu.write_memory(OWNER,4,15)
    assert cpu.open("docs/hi") == handle
    assert cpu.call(".fs_cleanup", [2]) == (0,0)
    assert cpu.enter("FILE_STAT",handle) == (head,size)
    assert cpu.enter("FILE_CLOSE",handle) == (0,0)
    assert cpu.enter("FILE_CLOSE",handle) == error(1)
    cpu.write_memory(OWNER,4,2)
    assert cpu.enter("FILE_STAT",handle) == error(1)
    for invalid in (0,65,0x10000+handle,0xffffffff):
        assert cpu.enter("FILE_STAT",invalid) == error(1)


def test_name_validation_directory_mutations_and_slot_reuse():
    cpu = FilesystemCPU()
    assert cpu.mount()[1] == 0
    for path in ("", "/", "//x", "../x", "./x", "docs/", "docs//x", "docs/..",
                 "x\\y", "x\ny", "no-parent/name", "docs/hi/bad", "z"*44,
                 b"\xc0\x80", b"\xed\xa0\x80", b"\xf4\x90\x80\x80", b"\xe0\x80"):
        assert cpu.enter("FILE_CREATE",cpu.path(path),1) == error(6)
    assert cpu.enter("FILE_CREATE",cpu.path("new"),8) == error(2)
    assert cpu.enter("FILE_CREATE",cpu.path("docs/hi"),1) == error(4)
    assert cpu.enter("FILE_OPEN",cpu.path("new")) == error(1)
    directory, status = cpu.enter("FILE_CREATE",cpu.path("more"),7)
    assert status == 0
    assert cpu.enter("FILE_RENAME",directory,cpu.path("more/sub")) == error(6)
    assert cpu.enter("FILE_WRITE",directory,DATA,0) == error(2)
    assert cpu.enter("FILE_READ",directory,DATA,1) == error(2)
    assert cpu.enter("FILE_TRUNCATE",directory,1) == error(2)
    f,status = cpu.enter("FILE_CREATE",cpu.path("/more/π🪴"),1)
    assert status == 0 and cpu.open("more/π🪴") == f
    assert cpu.enter("FILE_DELETE",directory) == error(7)
    assert cpu.enter("FILE_RENAME",directory,cpu.path("books")) == error(7)
    assert cpu.enter("FILE_RENAME",f,cpu.path("docs/hi")) == error(4)
    assert cpu.enter("FILE_RENAME",f,cpu.path("docs/moved")) == (0,0)
    assert cpu.enter("FILE_OPEN",cpu.path("more/π🪴")) == error(1)
    assert cpu.open("docs/moved") == f
    assert cpu.enter("FILE_DELETE",directory) == (0,0)
    assert cpu.enter("FILE_DELETE",f) == (0,0)
    assert cpu.enter("FILE_STAT",f) == error(1)
    assert cpu.enter("FILE_CREATE",cpu.path("new"),2) == (directory,0)
    assert cpu.enter("FILE_LIST",f-1,NAME) == (0,0)
    assert cpu.check().read_file("new") == b""
    assert cpu.mount()[1] == 0
    assert cpu.open("new") == directory


def test_names_at_last_ram_byte_and_permitted_regions():
    cpu = FilesystemCPU()
    assert cpu.mount()[1] == 0
    text = "m"*43
    handle,status = cpu.enter("FILE_CREATE",cpu.path(text,RAM_BYTES-44),2)
    assert status == 0
    assert cpu.enter("FILE_OPEN",cpu.path("/"+text,RAM_BYTES-45)) == (handle,0)
    assert cpu.enter("FILE_OPEN",cpu.path(text[:-1]+"X")) == error(1)
    assert cpu.enter("FILE_CREATE",cpu.path("/"+text[:-1],RAM_BYTES-44),2)[1] == 0
    cpu.memory[-44:] = ("/"+text).encode()
    assert cpu.enter("FILE_OPEN",RAM_BYTES-44) == error(2)
    for location in (RAM_BYTES-43,0x2000,0x2700,0x2fff,0x1fff,0x26ff,0xfffffffc):
        assert cpu.enter("FILE_LIST",0,location) == error(2)
        assert cpu.enter("FILE_READ",handle,location,44) == error(2)
        assert cpu.enter("FILE_WRITE",handle,location,44) == error(2)
        assert cpu.enter("FILE_OPEN",location) == error(2)
    for location in (0, 0x1fd4, 0x2400, 0x26d4, 0x3000, RAM_BYTES-44):
        assert cpu.enter("FILE_LIST",0,location)[1] != 0xffffffff
    assert cpu.enter("FILE_READ",handle,RAM_BYTES,0) == (0,0)
    assert cpu.enter("FILE_WRITE",handle,DATA,0xffffffff) == error(2)
    assert cpu.enter("FILE_TRUNCATE",handle,0xffffffff) == error(2)


def test_replace_truncate_and_unaligned_tail_keep_every_neighbor():
    cpu = FilesystemCPU()
    cpu.mount()
    handle = cpu.open("docs/hi")
    for size in (0, 1, 3, 4, 255, 256, 257, 31*256+7, 32*256):
        src = DATA + size%4
        data = bytes((i*7 + size)%251 for i in range(size))
        cpu.memory[src:src+size] = data
        assert cpu.enter("FILE_WRITE",handle,src,size) == (size,0)
        assert cpu.check().read_file("docs/hi") == data
        cpu.memory[DEST-1:DEST+size+1] = b"\xff"*(size+2)
        assert cpu.enter("FILE_READ",handle,DEST,size+4,0xdeadbeef) == (size,0)
        assert cpu.memory[DEST-1:DEST+size+1] == b"\xff" + data + b"\xff"
    assert cpu.enter("FILE_TRUNCATE",handle,3) == (0,0)
    assert cpu.enter("FILE_TRUNCATE",handle,296) == (0,0)
    assert cpu.check().read_file("docs/hi") == data[:3]+bytes(293)
    assert cpu.enter("FILE_STAT",handle)[1] == 296
    assert cpu.enter("FILE_TRUNCATE",handle,0) == (0,0)
    assert cpu.check().read_file("docs/hi") == b""


def test_private_system_extents_are_immutable():
    cpu = FilesystemCPU()
    cpu.mount()
    before = bytes(cpu.flash)
    for name in ("boot.bundle","os.sys"):
        h=cpu.open(name)
        assert cpu.enter("FILE_WRITE",h,DATA,3) == error(9)
        assert cpu.enter("FILE_TRUNCATE",h,0) == error(9)
        assert cpu.enter("FILE_RENAME",h,cpu.path("renamed")) == error(9)
        assert cpu.enter("FILE_DELETE",h) == error(9)
        assert cpu.enter("FILE_READ",h,DATA,4) == (4,0)
        assert bytes(cpu.flash) == before


def test_guard_counts_temporary_space_and_allows_reclamation():
    cpu = FilesystemCPU(fill=FLASH_WRITE_LIMIT_BYTES-256)
    cpu.mount()
    f = cpu.open("docs/hi")
    before = bytes(cpu.flash)
    assert cpu.enter("FILE_WRITE",f,DATA,257) == error(8)
    assert bytes(cpu.flash) == before
    assert cpu.enter("FILE_WRITE",f,DATA,256) == (256,0)
    assert cpu.check().used_bytes == FLASH_WRITE_LIMIT_BYTES-256
    g,status = cpu.enter("FILE_CREATE",cpu.path("guard"),1)
    assert status == 0
    assert cpu.enter("FILE_WRITE",g,DATA,256) == (256,0)
    assert cpu.check().write_protected
    before = bytes(cpu.flash)
    assert cpu.enter("FILE_WRITE",g,DATA,0) == error(8)
    assert cpu.enter("FILE_TRUNCATE",g,2) == error(8)
    assert cpu.enter("FILE_RENAME",g,cpu.path("next")) == error(8)
    assert cpu.enter("FILE_CREATE",cpu.path("next"),1) == error(8)
    assert cpu.enter("MINER_LOG_RESULT",DATA,1,255) == error(8)
    assert cpu.enter("MINER_SAVE_STATE",DATA,1) == error(8)
    assert bytes(cpu.flash) == before
    assert cpu.enter("FILE_TRUNCATE",g,0) == (0,0)
    assert not cpu.check().write_protected
    assert cpu.enter("FILE_WRITE",g,DATA,1) == (1,0)
    assert cpu.check().write_protected
    assert cpu.enter("FILE_DELETE",g) == (0,0)
    assert not cpu.check().write_protected


def test_miner_records_and_state_use_exact_slots_and_keep_untouched_bytes():
    cpu = FilesystemCPU()
    cpu.mount()
    for slot,size in [(0,128),(255,122),(1,1),(0,0)]:
        content = bytes((i+slot+1)&255 for i in range(size))
        cpu.memory[DATA+1:DATA+1+size] = content
        assert cpu.enter("MINER_LOG_RESULT",DATA+1,size,slot) == (size,0)
        assert cpu.enter("MINER_LOAD_HISTORY",slot,DEST,128) == (128,0)
        assert cpu.memory[DEST:DEST+128] == content.ljust(128,b"\0")
    assert cpu.enter("MINER_SAVE_STATE",DATA+1,127) == (127,0)
    assert cpu.enter("MINER_LOAD_STATE",DEST,256) == (256,0)
    assert cpu.memory[DEST:DEST+256] == cpu.memory[DATA+1:DATA+128]+bytes(129)
    assert cpu.enter("MINER_LOG_RESULT",DATA,129,0) == error(2)
    assert cpu.enter("MINER_LOG_RESULT",DATA,8,256) == error(2)
    assert cpu.enter("MINER_LOAD_HISTORY",256,DATA,8) == error(2)
    assert cpu.enter("MINER_LOAD_STATE",DATA,257) == error(2)
    assert cpu.enter("MINER_SAVE_STATE",DATA,257) == error(2)
    assert cpu.enter("FILE_DELETE",cpu.open("miner-state.cfg")) == (0,0)
    assert cpu.enter("FILE_CREATE",cpu.path("not-state"),6)[1] == 0
    assert cpu.enter("MINER_SAVE_STATE",DATA,8) == error(5)
    assert cpu.enter("FILE_DELETE",cpu.open("miner-history.log")) == (0,0)
    assert cpu.enter("FILE_CREATE",cpu.path("not-history"),5)[1] == 0
    assert cpu.enter("MINER_LOG_RESULT",DATA,8,1) == error(5)
    cpu.check()

def test_mounted_parent_scratch_and_utf8_bucket_collisions_are_bounded():
    # Both names hash to the same low seven bits. Reuse the mount-only
    # parent scratch for a new query without damaging either chain.
    pair = ("Ca", "é")
    assert {((s.encode()[0] ^ len(s.encode())) & 127) for s in pair} == {65}
    cpu = FilesystemCPU(files=[(s, s.encode()) for s in pair])
    stop = 0x2700 + 896
    guard = b"!" * 256
    cpu.memory[stop:stop+len(guard)] = guard
    assert cpu.mount()[1] == 0
    a,b = map(cpu.open, pair)
    assert a != b
    assert cpu.enter("FILE_RENAME",b,cpu.path("docs/é")) == (0,0)
    assert cpu.open("docs/é") == b and cpu.open("Ca") == a
    assert cpu.mount()[1] == 0 and cpu.open("docs/é") == b
    assert cpu.open("docs/hi") != b and cpu.open("Ca") == a
    assert cpu.memory[stop:stop+len(guard)] == guard
    cpu.check()


def test_full_table_all_handles_and_bucket_collisions():
    # Populate one chain (same first character and byte length).
    cpu = FilesystemCPU(files=[(f"a{i:02d}",bytes([i])) for i in range(58)])
    assert cpu.mount()[1] == 0
    assert cpu.enter("FILE_CREATE",cpu.path("more"),1) == error(3)
    assert cpu.open("os.sys") == 64
    handles = [cpu.open(f"a{i:02d}") for i in (0,8,19,29,57)]
    for h, name in zip(handles,("a00","a08","a19","a29","a57")):
        assert cpu.enter("FILE_RENAME",h,cpu.path("b"+name[1:])) == (0,0)
        assert cpu.open("b"+name[1:]) == h
    assert cpu.enter("FILE_DELETE",handles[2]) == (0,0)
    assert cpu.enter("FILE_CREATE",cpu.path("test"),1) == (handles[2],0)
    assert len(cpu.check().list_files()) == 64
    assert cpu.mount()[1] == 0
    assert cpu.open("b29") == handles[3]


def test_rebuild_and_range_checks_reject_invalid_names_extents_and_header_before_writes():
    cpu = FilesystemCPU()
    initial = bytes(cpu.flash)
    off = cpu.entry("docs/hi")
    other = cpu.entry("docs")
    os = cpu.entry("os.sys")
    boot = cpu.entry("boot.bundle")
    faults = [
        (0,b"x",5), (20,b"\xff",5), (64,b"\x01",5),
        (os+8, struct.pack("<I",0),5),
        (os+21,b"x",5), (os+4,struct.pack("<I",1002),5),
        (boot+21,b"x",5), (boot+4,struct.pack("<I",1028),5),
        (off,b"\x03",5), (off+1,b"\x08",5),
        (off+4,struct.pack("<I",0xffffffff),5),
        (off+8,struct.pack("<I",0xffffffff),5),
        (off+8,struct.pack("<I",18),5),
        (off+12,struct.pack("<I",2),5), (off+20,b"\x00",5),
        (off+20,b"\x2c",5), (off+20,b"\x04docs",4),
        (off+21,b"docs/..",6), (off+21,b"none/hi",6),
        (other+1,b"\x01",6), (off+21,b"docs/\xf0A",6),
    ]
    for at, data, code in faults:
        cpu.flash[:] = initial
        cpu.flash[at:at+len(data)] = data
        assert cpu.mount() == error(code), (at,data)
        assert not cpu.writes
        assert cpu.enter("FLASH_USAGE") == error(5)
    cpu.flash[:] = initial
    assert cpu.mount()[1] == 0
    cpu.check()


@pytest.mark.parametrize("history", [False,True])
def test_transaction_reboots_at_every_write_boundary_and_interrupts_replay(history):
    cpu = FilesystemCPU()
    cpu.mount()
    original = bytes(cpu.flash)
    cpu.writes.clear()
    name = "miner-history.log" if history else "docs/hi"
    marker = HISTORY_JOURNAL_MAGIC if history else JOURNAL_MAGIC
    data = b"replacement!"
    cpu.memory[DATA:DATA+len(data)] = data
    if history:
        assert cpu.enter("MINER_LOG_RESULT",DATA,len(data),17) == (len(data),0)
    else:
        assert cpu.enter("FILE_WRITE",cpu.open(name),DATA,len(data)) == (len(data),0)
    entries = cpu.writes.copy()
    final = cpu.check().read_file(name)
    prior = ShamaFS.deserialize(original).read_file(name)
    assert final != prior
    commit = entries.index((64,struct.pack("<I",marker)))
    assert entries[commit+1][0] >= 512
    assert entries.count((64,bytes(4))) == 1
    # Reuse only the immutable instruction image. Lose all RAM and registers
    # at each boundary and recover using the machine-code mount routine.
    prefix = bytearray(original)
    recovery_start = None
    for i,(address,payload) in enumerate(entries):
        prefix[address:address+len(payload)] = payload
        if i == commit:
            recovery_start = bytes(prefix)
        cpu.memory[:] = bytes(RAM_BYTES)
        cpu.flash[:] = prefix
        assert cpu.mount()[1] == 0, i
        decoded = cpu.check()
        assert decoded.read_file(name) == (prior if i < commit else final)
        if i == commit:
            replay = cpu.writes.copy()
    prefix[:] = recovery_start
    for address,payload in replay:
        prefix[address:address+len(payload)] = payload
        cpu.memory[:] = bytes(RAM_BYTES)
        cpu.flash[:] = prefix
        assert cpu.mount()[1] == 0
        assert cpu.check().read_file(name) == final


@pytest.mark.parametrize("history", [False,True])
def test_invalid_journal_has_zero_media_writes(history):
    cpu = FilesystemCPU()
    cpu.mount()
    original = bytes(cpu.flash)
    cpu.writes.clear()
    if history:
        cpu.enter("MINER_LOG_RESULT",DATA,5,7)
    else:
        cpu.enter("FILE_WRITE",cpu.open("docs/hi"),DATA,5)
    snap = bytearray(original)
    for off, data in cpu.writes:
        snap[off:off+len(data)] = data
        if off == 64:
            break
    assert any(snap[64:68])
    for pos in ((68,72,76,80,84,88,215) if history else (68,72,135,136)):
        cpu.flash[:] = snap
        cpu.flash[pos] ^= 1
        assert cpu.mount() == error(5)
        assert not cpu.writes
    if history:
        for pos in (72,76,80):
            cpu.flash[:] = snap
            struct.pack_into("<I",cpu.flash,pos,0xffffffff)
            # A correctly checksummed but invalid descriptor must still be rejected.
            fields = struct.unpack_from("<4I",cpu.flash,68)
            check = ShamaFS.history_journal_checksum(*fields,bytes(cpu.flash[88:216]))
            struct.pack_into("<I",cpu.flash,84,check)
            assert cpu.mount() == error(5)
            assert not cpu.writes
        cpu.flash[:] = snap
        at=cpu.entry("docs/hi")
        cpu.flash[at+8:at+12] = snap[76:80]
        assert cpu.mount() == error(5)
        assert not cpu.writes
    else:
        cpu.flash[:] = snap
        struct.pack_into("<I",cpu.flash,80,18)
        index, = struct.unpack_from("<I",cpu.flash,68)
        check = ShamaFS.journal_checksum(index,bytes(cpu.flash[72:136]))
        struct.pack_into("<I",cpu.flash,136,check)
        assert cpu.mount() == error(5)
        assert not cpu.writes


def test_live_cpu_runs_shamafs_from_its_own_flash_and_recovers_a_committed_write(tmp_path):
    """Stalled data and instruction reads share a persistent flash array.

    Reset is asserted after the second commit marker, before any of the
    replacement entry can reach the table. Every volatile byte is lost.
    """
    import shutil
    import subprocess

    from shamaos.flash_link import link

    if not (shutil.which("iverilog") and shutil.which("vvp")):
        pytest.skip("Icarus required")
    program = """
LDIS r15 SYS_BOOT_MOUNT
CALLS .fs_entry
CMP r2 r0
BRS.NE .failed
LDIS r1 0x2400
LDI r2 0x00757063
STW r1 r2 0
LDIS r15 SYS_FILE_OPEN
CALLS .fs_entry
CMP r2 r0
BRS.EQ .reopened
LDIS r1 0x2400
LDIS r2 1
LDIS r15 SYS_FILE_CREATE
CALLS .fs_entry
CMP r2 r0
BRS.NE .failed
LDIS r2 0x4000
LDI r3 0x434241ff
STW r2 r3 0
LDI r3 0x7e7e2144
STW r2 r3 4
INC r2
LDIS r3 5
LDIS r15 SYS_FILE_WRITE
CALLS .fs_entry
.failed
LDIS r1 -1
HLT
.reopened
LDIS r2 0x4303
LDIS r3 7
LDIS r15 SYS_FILE_READ
CALLS .fs_entry
HLT
"""
    fs = ShamaFS()
    fs.create_file("boot.bundle", b"abcd", FileType.SYS)
    start = fs.used_bytes//256
    constants = dict(**memory_constants(), OS_SYS_INDEX=1, OS_SYS_BLOCK=start, OS_SYS_BYTES=0, OS_SYS_BLOCKS=0,
                     OS_BUNDLE_BYTES=4, OS_HISTORY_INDEX=2, OS_STATE_INDEX=3)
    def kernel():
        return link(program + SOURCE, tables=filesystem_tables(), constants=constants).binary
    size = len(kernel())
    constants.update(OS_SYS_BYTES=size, OS_SYS_BLOCKS=(size+255)//256)
    fs.create_file("os.sys",kernel(),FileType.SYS)
    assert fs.stat("os.sys").start_block == start
    image = fs.serialize()
    (tmp_path/"flash.hex").write_text("".join(f"{word:08x}\n" for word, in struct.iter_unpack("<I",image)))
    bench = tmp_path/"fs.sv"
    bench.write_text("""
module flash_fs #(parameter integer OFFSET=0);
    reg clk=0, rst=1;
    always #1 clk=~clk;
    integer cycles=0, commits=0, lane;
    wire valid,we,supervisor,halted,commit_call,commit_data;
    wire [31:0] addr,wdata,pc;
    wire [7:0] fault;
    wire [511:0] regs;
    wire [3:0] strobe;
    reg [31:0] ram[0:32767], flash[0:65535];
    wire ready = valid && cycles%7!=3 && cycles%7!=4;
    wire is_flash = addr>=32'h01000000 && addr<32'h01040000;
    wire [31:0] value =
        addr<32'h20000 ? ram[addr>>2] :
        addr>=32'h40000 && addr<32'h50000 ? flash[(OFFSET+addr-32'h40000)>>2] :
        is_flash ? flash[(addr-32'h01000000)>>2] : 32'hxxxxxxxx;
    shama_cpu cpu(
        .clk,.rst,.mem_valid(valid),.mem_we(we),.mem_addr(addr),.mem_wdata(wdata),
        .mem_wstrb(strobe),.mem_ready(ready),.mem_rdata(value),
        .time_counter(64'd0),.external_hold(1'b0),.shutdown_request(1'b0),
        .gpu_capacity_fault(1'b0),.flash_notice(1'b0),.event_valid(1'b0),
        .keyboard_shift(1'b0),.input_overflow(1'b0),.event_code(8'd0),.key_code(8'd0),
        .input_queued_count(8'd0),.controller_latched(10'd0),
        .supervisor,.halted,.fault_code(fault),.debug_pc(pc),.debug_registers(regs),
        .call_write_commit(commit_call),.data_write_commit(commit_data),
        .call_selected_word(32'd0),.data_selected_word(32'd0));
    initial $readmemh("flash.hex",flash);
    always @(posedge clk) begin
        cycles<=cycles+1;
        if (rst) begin
            for(lane=0;lane<32768;lane=lane+1) ram[lane]<=0;
            rst<=0;
        end else begin
            if (cycles>300000 || fault!==0 || supervisor!==1 || commit_call!==0 || commit_data!==0)
                $fatal(1,"bad CPU state fault=%h cycles=%d pc=%h",fault,cycles,pc);
            if(ready && we) begin
                if (is_flash) begin
                    for(lane=0;lane<4;lane=lane+1)
                        if(strobe[lane]) flash[(addr-32'h01000000)>>2][lane*8+:8]<=wdata[lane*8+:8];
                    if(addr==32'h01000040 && wdata==32'h314e524a) begin
                        commits<=commits+1;
                        if(commits==1) rst<=1;
                    end
                end else if(addr<32'h20000) begin
                    for(lane=0;lane<4;lane=lane+1)
                        if(strobe[lane]) ram[addr>>2][lane*8+:8]<=wdata[lane*8+:8];
                end else $fatal(1,"invalid store to %h",addr);
            end
            if(halted) begin
                if(commits!=2 || flash[16]!==0 || regs[63:32]!==5 || regs[95:64]!==0 ||
                   ram['h4300>>2]!==32'h41000000 || ram['h4304>>2]!==32'h21444342)
                    $fatal(1,"failed reboot pc=%h commits=%d count=%h",pc,commits,regs[63:32]);
                $writememh("saved.hex",flash);
                $display("FLASH FS PASS cycles=%d",cycles);
                $finish;
            end
        end
    end
endmodule
""")
    rtl = Path(__file__).resolve().parents[1]/"rtl"
    binary = tmp_path/"fs.vvp"
    built = subprocess.run(["iverilog","-g2012","-I",str(rtl),"-DSHAMA_FLASH_OS",
                            "-DSHAMA_PRIVATE_STACKS","-DSHAMA_COMPACT_ARITHMETIC",
                            "-s","flash_fs",f"-Pflash_fs.OFFSET={start*256}","-o",binary,
                            rtl/"shama_native_cells.svh",rtl/"sha256_compress.sv",
                            rtl/"sha256_fixed64.sv",rtl/"bitcoin_dsha256.sv",rtl/"shama_cpu.sv",bench],
                           cwd=tmp_path, capture_output=True, text=True, timeout=30)
    assert built.returncode == 0, built.stderr[-2000:]
    result = subprocess.run(["vvp",binary],cwd=tmp_path,capture_output=True,text=True,timeout=60)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "FLASH FS PASS" in result.stdout
    words = (line for line in (tmp_path/"saved.hex").read_text().splitlines() if not line.startswith("//"))
    saved = ShamaFS.deserialize(b"".join(struct.pack("<I",int(word,16)) for word in words))
    assert saved.read_file("cpu") == b"ABCD!"
    assert saved.read_file("os.sys") == fs.read_file("os.sys")
    assert saved.read_file("boot.bundle") == b"abcd"


def test_last_flash_block_is_rebuilt_and_read_on_import():
    cpu = FilesystemCPU()
    entry = cpu.entry("docs/hi")
    # Firmware may mount an existing extent in the reserved top 5%.
    # Only new reservations must obey the write guard.
    struct.pack_into("<I", cpu.flash, entry+8, 1023)
    cpu.flash[-256:] = b"final".ljust(256,b"\0")
    cpu.flash[256:384] = bytes(128)
    assert cpu.mount()[1] == 0
    assert cpu.flash[383] & 0x80
    handle = cpu.open("docs/hi")
    assert cpu.enter("FILE_READ",handle,RAM_BYTES-5,5) == (5,0)
    assert cpu.memory[-5:] == b"final"
    assert cpu.check().read_file("docs/hi") == b"final"
    assert cpu.enter("FILE_DELETE",handle) == (0,0)
    assert not cpu.flash[383] & 0x80
    assert not cpu.check().exists("docs/hi")
