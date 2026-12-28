"""Run the installed monitor program and inspect the exact GPU command stream."""
from collections import deque
from pathlib import Path

import pytest

from firmware_machine import FirmwareMachine, GPU
from shamaos.assembler import assemble
from shamaos.gpu import GPUReference, GPUOp, GPUCommand
from shamaos.isa import SYSCALLS
from shamaos.machine_spec import CACHE_BYTES, FLASH_BYTES, RAM_BYTES
from test_usage_and_launcher import AppCPU, GraphicsSession, firmware

BASE = 0x4000
INPUT = 0x02001000
UP, DOWN, LEFT, RIGHT, A, B = range(16, 22)
SOURCE = Path(__file__).resolve().parents[1] / "src/shamaos/firmware/monitor.asm"
MASK = 0xFFFF_FFFF


class Monitor(FirmwareMachine):
    def __init__(self, history=(), counters=((0, 0, 0, 0), (100, 47, 6, 97))):
        super().__init__("monitor")
        binary = assemble(SOURCE.read_text()).to_bytes()
        # Foreground code reads the embedded application-name table via LDW.
        self.memory[:len(binary)] = binary
        self.history = history
        self.counters = deque(counters)
        self.latched = None
        self.reads = []
        self.pages = []
        self.peeked = []
        self.refuse = None
        self.fences = 0
        self.meters = {
            SYSCALLS["SYS_RAM_USAGE"]: (0x1111, RAM_BYTES),
            SYSCALLS["SYS_CACHE_USAGE"]: (0x222, CACHE_BYTES),
            SYSCALLS["SYS_FLASH_USAGE"]: (0x21000, FLASH_BYTES),
        }

    def read_memory(self, address, size):
        if INPUT <= address < INPUT + 4096:
            assert size == 4
            offset = address - INPUT
            self.reads.append(offset)
            if offset == 64:
                assert self.latched is None
                self.latched = self.counters.popleft()
                return self.latched[0]
            assert self.latched is not None
            value = self.latched[{52: 1, 56: 2, 60: 3}[offset]]
            if offset == 60:
                self.latched = None
            return value
        return super().read_memory(address, size)

    def write_memory(self, address, size, value):
        if address < GPU:
            assert BASE <= address and address + size <= BASE + 64
        else:
            assert ((not self.fences and GPU + 0x4a0 <= address < GPU + 0x500)
                    or GPU <= address < GPU+0x40)
        super().write_memory(address, size, value)

    @staticmethod
    def peek(address):
        return (address * 89 + 0x7F123456) & MASK

    def syscall(self, sid):
        index, field = self.regs[1:3]
        if sid == SYSCALLS["SYS_MONITOR_SAMPLE"]:
            assert index < 8 and field < 8
            self.regs[1:3] = ((self.history[index][field], 0) if index < len(self.history)
                              else (MASK, MASK))
        elif sid in self.meters:
            self.regs[1:3] = self.meters[sid]
        elif sid == SYSCALLS["SYS_PEEK_WORD"]:
            assert index % 4 == 0 and (index < RAM_BYTES or
                0x20000 <= index < 0x20000 + CACHE_BYTES or
                0x1000000 <= index < 0x1000000 + FLASH_BYTES)
            self.peeked.append(index)
            self.regs[1:3] = (MASK, MASK) if index == self.refuse else (self.peek(index), 0)
        else:
            super().syscall(sid)
            if sid == SYSCALLS["SYS_DRAW_TEXT"]:
                assert not self.fences
                self.fences = 1
            if sid == SYSCALLS["SYS_GPU_FENCE"]:
                self.fences = 0

    def rows(self):
        result = {}
        for op, args, data in self.draws:
            if op == GPUOp.DRAW_TEXT:
                assert args[0] == 160 and args[1] == len(data) <= 52 and args[2] == 4
                assert 38 <= args[3] <= 133
                result[args[3]] = data.decode("ascii").rstrip()
        return result

    def age(self, counters):
        self.counters.append(counters)
        self.cycle_counter += 1 << 20
        self.settle()


def percent(active, elapsed):
    if not elapsed or active > elapsed:
        return "  -"
    n = active * 100 // elapsed
    bars = n * 8 // 100
    label = " <1%" if active and not n else f"{n:3}%"
    return label + " " + "#"*bars + "."*(8-bars)


def activity(name, elapsed, cpu, sha, gpu):
    return f"{name:6}" + "   ".join(f"{percent(n,elapsed):13}" for n in (cpu,sha,gpu)).rstrip()


HISTORY = [
    (app, elapsed, cpu, sha, gpu, 0x1000+i, 0x500+i, 0x25000+i*256)
    for i, (app, elapsed, cpu, sha, gpu) in enumerate((
        (3, 100, 23, 1, 99),
        (1, 10, 10, 0, 0),
        (2, MASK, MASK-1, 1 << 31, MASK),
        (0, 1, 0, 0, 1),
        (4, 0, 0, 0, 0),
        (5, 42_949_673, 42_949_672, 42_949_673, 23),
        (8, 10_000_000, 5_000_000, 3_333_333, 0),
        (15, 17, 16, 0, 17),
    ))
]


def test_coherent_counters_app_history_and_allocations():
    previous = [MASK-12, MASK-1, MASK-20, MASK-24]
    current = [(a+b) & MASK for a,b in zip(previous, (100,47,6,97))]
    m = Monitor(HISTORY, (previous, current))
    m.settle()
    assert m.reads == [64,52,56,60]*2
    data = m.rows()
    assert sorted(data) == list(range(40,140,10))
    assert data[40].split() == ["APP", "CPU", "SHA", "GPU"]
    assert data[50] == activity("LIVE", 100, 47, 6, 97)
    for i, name in enumerate(("MINE","EDIT","FILE","DESK","MON","TERM","PREF","USER")):
        assert data[60+i*10] == activity(name, *HISTORY[i][1:5])
    assert not m.fences
    m.draws.clear()
    m.event(RIGHT)
    data = m.rows()
    assert data[40].split() == ["APP","RAM","HEX","FAST","HEX","FLSH","HEX"]
    assert data[50].split() == ["FREE"] + [f"{total-used:08X}" for used,total in m.meters.values()]
    for i,row in enumerate(HISTORY):
        assert data[60+i*10].split()[1:] == [f"{value:08X}" for value in row[5:]]


def replay(gpu, draws):
    for op,args,data in draws:
        if op == GPUOp.DRAW_TEXT:
            gpu.write_text(data,args[0])
        gpu.execute(GPUCommand(GPUOp(op),tuple(args)))
        assert not gpu.error


def test_live_sampling_keeps_history_and_avoids_repainting_equal_values():
    m = Monitor(HISTORY)
    m.settle()
    gpu = GPUReference()
    gpu.front.set(7,5)
    gpu.front.set(31,146)
    replay(gpu,m.draws)
    old = gpu.display._rows[:]
    assert gpu.front.packed() == gpu.back.packed()
    m.draws.clear()
    for _ in range(10):
        m.settle()
    assert not m.draws
    m.age((200,94,12,194))
    assert not m.draws
    m.cycle_counter = (1<<32)-8000
    m.age((300,94,12,194))
    assert m.rows() == {50:activity("LIVE",100,0,0,0)}
    replay(gpu,m.draws)
    assert old[50:57] != gpu.display._rows[50:57]
    assert old[:50] == gpu.display._rows[:50] and old[57:] == gpu.display._rows[57:]
    assert gpu.presented_rows == 7
    m.draws.clear()
    m.age((400,194,112,294))
    assert m.rows() == {50:activity("LIVE",100,100,100,100)}
    replay(gpu,m.draws)
    assert old[:50] == gpu.display._rows[:50] and old[57:] == gpu.display._rows[57:]
    assert len(m.views) == 1


def test_short_nonzero_intervals_have_a_distinct_label_and_refresh_key():
    m = Monitor(counters=[(0,)*4, (1000,0,1,10)])
    m.settle()
    assert m.rows()[50] == activity("LIVE", 1000, 0, 1, 10)
    assert m.rows()[50].split()[1::2] == ["0%", "<1%", "1%"]
    m.draws.clear()
    m.age((2000,1,1,20))
    assert m.rows()[50].split()[1::2] == ["<1%", "0%", "1%"]
    m.draws.clear()
    m.age((3000,3,1,30))
    assert not m.draws


def test_empty_history_manual_and_idle_intervals():
    m = Monitor(counters=[(0,0,0,0)]*2)
    m.settle()
    assert sorted(m.rows()) == [40,50]
    assert m.rows()[50] == activity("LIVE",0,0,0,0)
    m.counters.append((10,4,0,6))
    m.event(A)
    assert len(m.views) == 1
    assert m.rows()[50] == activity("LIVE",10,4,0,6)
    m.event(RIGHT)
    m.draws.clear()
    m.age((18,7,1,8))
    assert not m.draws and not m.counters
    m.counters.append((118,9,9,107))
    m.event(LEFT)
    assert m.rows()[50] == activity("LIVE",100,2,8,99)
    m.event(B)
    assert m.pending_app == 0


@pytest.mark.parametrize("steps,title,base,size", [
    (2,"RAM",0,RAM_BYTES), (3,"FAST",0,CACHE_BYTES),
    (4,"BACK",0x20000,CACHE_BYTES), (5,"FLSH",0x1000000,FLASH_BYTES),
])
def test_browse_words_page_steps_fast_jump_clamping_and_error(steps,title,base,size):
    m = Monitor()
    m.settle()
    for _ in range(steps):
        m.event(RIGHT)
    def check(offset):
        start=base+offset
        assert m.peeked[-32:] == list(range(start,start+128,4))
        rows=m.rows()
        assert rows[40].split()[0] == title and "+/-4K" in rows[40]
        for i in range(8):
            pos=start+16*i
            expected=[f"{pos:08X}"]
            expected.extend("-" if a==m.refuse else f"{m.peek(a):08X}" for a in range(pos,pos+16,4))
            assert rows[50+10*i].split() == expected
        c,cycles,ins,retired=rows[130].split()
        assert (c,ins)==("CYC","INST") and 0<int(cycles,16)<m.cycle_counter and 0<int(retired,16)<m.retired_counter
    check(0)
    m.event(UP)
    check(0)
    m.event(DOWN)
    check(128)
    m.event(UP)
    check(0)
    m.type("+")
    check(min(size-128,4096))
    m.type("-")
    check(0)
    m.regs[12]=size-256
    m.event(DOWN)
    check(size-128)
    m.event(DOWN)
    check(size-128)
    m.refuse=base+size-4
    m.event(A)
    check(size-128)
    m.event(B)
    assert m.pending_app == 0


def test_monitor_reaches_linked_history_and_read_only_browser(firmware):
    class LiveSystem(GraphicsSession):
        def read_memory(self, address, size):
            if address == INPUT + 64:
                self.telemetry[:] = [(previous + delta) & MASK for previous, delta
                                     in zip(self.telemetry, (200, 91, 12, 98))]
            return super().read_memory(address, size)

    system = LiveSystem(firmware)
    system.switch("miner")
    previous = [system.state(i) for i in (12, 16, 4)]
    system.switch("monitor")
    app = AppCPU(system)
    app.event()
    lines = system.display.lines
    assert lines[4].strip() == "SYSTEM MONITOR"
    assert lines[50].strip() == activity("LIVE", 200, 91, 12, 98)
    assert lines[60].strip() == activity("MINE", 200, 91, 12, 98)
    assert lines[70].strip() == activity("DESK", 200, 91, 12, 98)
    app.event(RIGHT)
    assert lines[60].split() == ["MINE"] + [f"{x:08X}" for x in previous]
    app.event(RIGHT)
    # Read the current program directly from its executable memory.
    assert lines[50].split()[1] == f"{system.read_memory(0,4):08X}"
    app.event(1 | (ord("+") << 8))
    app.event(1 | (ord("+") << 8))
    assert lines[50].split()[0] == "00002000"  # protected supervisor area
    app.event(RIGHT)
    assert lines[40].startswith("FAST")
    app.event(RIGHT)
    assert lines[50].split()[0] == "00020000"
    app.event(RIGHT)
    assert lines[50].split()[:3] == ["01000000", "4D414853", "31534641"]
    assert lines[130].startswith("CYC ") and "INST " in lines[130]
    assert lines[144].startswith("RAM") and lines[156].startswith("FAST")
    assert lines[168].startswith("FLASH") and not system.display.queue


def test_live_memory_breakdown_reads_changed_heap_and_directory_without_touching_stacks(firmware):
    from shamaos.flashfs import ShamaFS, FileType
    from shamaos.flash_os import RESIDENT_BYTES
    from shamaos.machine_spec import FLASH_WRITE_LIMIT_BYTES, VRAM_BYTES
    from shamaos.software_resources import software_resource_usage

    os = GraphicsSession(firmware)
    os.switch("monitor")
    app = AppCPU(os)
    app.event()
    original = bytes(os.memory[0x2200:0x2400])
    guard = bytes(os.memory[0x2040:0x20c0])
    start = os.state(12)
    used = os.state(4)
    app.event(LEFT)

    def fields(y):
        line = os.display.lines[y]
        return int(line[8:16],16), int(line[24:32],16)

    def inspect():
        assert os.display.lines[4].strip() == "SYSTEM MONITOR > ALLOCATIONS"
        assert os.display.lines[40].startswith("RAM AND VIDEO")
        assert os.display.lines[90].startswith("FLASH ALLOCATION")
        assert fields(50) == (RESIDENT_BYTES, os.state(28))
        assert fields(60) == (os.state(12)-sum(fields(50)), RAM_BYTES-os.state(12))
        assert fields(70) == (os.state(16), CACHE_BYTES-os.state(16))
        video = software_resource_usage(os.os_image)["vram"]["total_reserved_bytes"]
        assert fields(80) == (video, VRAM_BYTES-video)
        fs = ShamaFS.deserialize(os.flash)
        def allocated(*kinds):
            return sum(f.block_count*fs.block_size for f in fs.list_files() if f.file_type in kinds)
        assert fields(100) == (18*256, allocated(FileType.SYS))
        assert fields(110) == (allocated(FileType.BIN), allocated(FileType.ASM))
        assert fields(120) == (allocated(FileType.TXT,FileType.DATA,FileType.DIR),
                               allocated(FileType.LOG,FileType.CFG))
        assert sum(sum(fields(y)) for y in (100,110,120)) == fs.used_bytes
        assert fields(130) == (FLASH_BYTES-fs.used_bytes,max(0,FLASH_WRITE_LIMIT_BYTES-fs.used_bytes))
        assert bytes(os.memory[0x2200:0x2400]) == original
        assert bytes(os.memory[0x2040:0x20c0]) == guard

    inspect()
    for y in range(40,140,10):
        del os.display.lines[y]  # The unchanged title and help stay on screen.
    block, status = os.service("SYS_ALLOC", 1)
    assert status == 0 and os.state(12) == start+4096
    os.memory[block:block+13] = b"SAMPLES.TXT\0\0"
    fd,status = os.service("SYS_FILE_CREATE", block, int(FileType.TXT))
    assert status == 0 and fd>0
    assert os.service("SYS_FILE_WRITE",fd,block,257)[0] == 257
    assert os.state(4)==used+512
    app.event(A)
    inspect()
    app.event(DOWN)
    app.event(UP)
    assert app.regs[13]==6 and app.regs[12]==0
    app.event(RIGHT)
    assert os.display.lines[4].strip()=="SYSTEM MONITOR"
    app.event(LEFT)
    inspect()
