"""Execute the complete linked supervisor with the ISA model and a small MMIO sink."""
from collections import deque
from hashlib import sha256
from pathlib import Path

import pytest

from shamaos.assembler import assemble, AssemblyError
from shamaos.firmware_cpu import FirmwareCPU
from shamaos.flash_link import link, KERNEL_ADDRESS, KERNEL_WORD, FLASH_ADDRESS
from shamaos.flash_os import (OS_FILE, RESIDENT_BYTES, build_flash_os_image,
                              render_flash_parameters, supervisor_manifest, system_inputs)
from shamaos.flashfs import BootBundleReadOnlyError, FileType, ShamaFS
from shamaos.os_image import APP_IDS, build_default_os_image, _factory_files
from shamaos.machine_spec import CACHE_BYTES, FLASH_BYTES, RAM_BYTES
from shamaos.software_resources import software_resource_usage
from shamaos.isa import SYSCALLS


ROOT = Path(__file__).resolve().parents[1]
IO = 0x02001000
GPU = 0x02000000
ERROR = 0xffffffff


class Launch(Exception):
    """The supervisor's final instruction transfers control to PC zero."""


class PowerOff(Exception):
    """A store to the power acknowledgment port stops the clock."""


@pytest.fixture(scope="module")
def firmware():
    _, base = _factory_files(FLASH_BYTES)
    return system_inputs(base), build_default_os_image()


class System(FirmwareCPU):
    def __init__(self, firmware):
        (source, tables, constants), image = firmware
        self.os_image = image
        super().__init__(source, tables=tables, constants=constants, flash=image.image)
        self.power = []
        self.controls = deque()
        self.notices = []
        self.counter = 0
        self.gpu_registers = {}
        self.stopped = False
        self.fault = 0
        self.telemetry = [0,0,0,0]

    def syscall(self, ident):
        assert ident == 0xfff and not self.data_stack
        raise Launch

    def read_memory(self, addr, size):
        if addr == GPU:
            return 0
        if addr == GPU+92:
            return self.notices[-1] if self.notices else 0
        if addr == GPU+48:
            return self.counter
        if addr in (IO+64, IO+52, IO+56, IO+60):
            return self.telemetry[(addr-IO-48)//4%4]
        if addr == IO+12:
            return len(self.controls)
        if addr == IO+44:
            return int(self.stopped)
        if addr == IO+48:
            return self.fault
        if addr in (IO+20,IO+24,IO+28,IO+32):
            if not self.controls:
                return 0
            raw = self.controls[0]
            code = raw & 255
            if (addr == IO+28 and code!=1) or (addr==IO+32 and code not in range(22,26)):
                return 0
            if addr != IO+20:
                self.controls.popleft()
            return raw
        return super().read_memory(addr,size)

    def write_memory(self, addr, size, value):
        if addr == IO+36:
            self.power.append(value)
            if value & 1:
                raise PowerOff
        elif GPU <= addr < GPU+4096:
            self.gpu_registers[addr-GPU] = value
            if addr == GPU+40:
                if self.gpu_registers[4] == 22:
                    self.counter += 1
                if self.gpu_registers[4] == 24:
                    self.notices.append(self.gpu_registers[8])
        else:
            super().write_memory(addr,size,value)

    def service(self, name, *args):
        cause = SYSCALLS[name] if isinstance(name,str) else name
        return self.call(".os_trap",args,syscall=cause,max_steps=500_000)

    def state(self, offset):
        return self.read_memory(0x2100+offset,4)

    def boot(self):
        with pytest.raises(Launch):
            self.call(".os_reset")
        assert self.state(0) == 0

    def switch(self, app):
        with pytest.raises(Launch):
            self.service("SYS_APP_LAUNCH",APP_IDS[app])
        assert self.state(0)==APP_IDS[app]


@pytest.fixture
def cpu(firmware):
    c = System(firmware)
    c.boot()
    return c


def test_embedded_os_is_the_linked_machine_program(firmware):
    (source,tables,constants), image = firmware
    fs = ShamaFS.deserialize(image.image)
    code = link(source, tables=tables, constants=constants)
    assert fs.read_file("os.sys") == code.binary
    assert image == build_flash_os_image() and not image.boot_binary
    assert (ROOT/"rtl/shama_flash_params.svh").read_text() == render_flash_parameters(image)
    assert code.labels[".OS_TRAP"] == KERNEL_WORD+1
    assert code.labels[".OS_RESET"] == KERNEL_WORD
    assert all(KERNEL_ADDRESS+code.code_bytes <= address < KERNEL_ADDRESS+len(code.binary)
               and address%4 == 0 for address in code.tables.values())
    assert len(code.binary) < 24*1024
    report = supervisor_manifest(image)
    assert report["code_bytes"] == code.code_bytes
    assert report["table_bytes"] + report["code_bytes"] == len(code.binary)
    start = report["offset_bytes"]
    assert sha256(image.image[start:start+report["file_bytes"]]).hexdigest() == report["sha256"]
    assert fs.write_limit_bytes-fs.used_bytes >= 16*1024
    before=sha256(fs.serialize()).hexdigest()
    for fn in (lambda:fs.write_file(OS_FILE,b"X"),lambda:fs.delete(OS_FILE),
               lambda:fs.truncate(OS_FILE,0),lambda:fs.rename(OS_FILE,"broken.sys")):
        with pytest.raises(BootBundleReadOnlyError):
            fn()
        assert sha256(fs.serialize()).hexdigest() == before


def test_linker_absolute_branches_literals_and_symbol_guards():
    linked = link("JMPS .next\n.next\nLDIS r1 VALUE\nRET",tables={"VALUE":b"ab","MORE":b"X"})
    assert int.from_bytes(linked.binary[:4],"little") == 0x46010001
    assert linked.tables["MORE"] == linked.tables["VALUE"]+4
    assert linked.binary[-8:] == b"ab\0\0X\0\0\0"
    for options in ({"tables":{"BAD NAME":b""}}, {"tables":{"VAL":b""},"constants":{"VAL":1}},
                    {"tables":{"LARGE":bytes(65536)}}):
        with pytest.raises(AssemblyError):
            link("HLT",**options)
    with pytest.raises(AssemblyError):
        assemble("LDI r1 1",origin_word=0xffffffff)


def test_host_edits_do_not_renumber_live_supervisor_and_miner_slots(firmware):
    _, image = firmware
    fs = ShamaFS.deserialize(image.image)
    # These edits change the sorted listing on either side of os.sys.
    fs.create_file("000.txt", b"one")
    fs.rename("welcome.txt", "0000.txt")
    fs.delete("calculator.asm")
    fs.create_file("zzz.txt", b"two")
    media = fs.serialize()
    for key in (OS_FILE, "boot.bundle", "miner-state.cfg", "miner-history.log"):
        start = fs.table_start * fs.block_size + 64*image.file_entry_indices[key]
        assert media[start:start+64] == image.image[start:start+64]
    cpu = System(firmware)
    cpu.flash[:] = media
    cpu.boot()
    cpu.switch("miner")
    assert cpu.service("SYS_MINER_LOAD_STATE",0x40b0,256)==(256,0)
    assert ShamaFS.deserialize(bytes(cpu.flash)).read_file("000.txt") == b"one"


def test_cpu_loads_every_app_and_releases_previous_workspace(cpu):
    fs = ShamaFS.deserialize(bytes(cpu.flash))
    expected = software_resource_usage(cpu.os_image)
    for row in expected["apps"]:
        app = row["app"]
        cpu.switch(app)
        code = fs.read_file(f"{app}.bin")
        size = len(code)
        assert cpu.memory[:size] == code
        assert cpu.backing == code.ljust(CACHE_BYTES,b"\0")
        assert not any(cpu.memory[size:8192])
        assert cpu.service("SYS_RAM_USAGE") == (row["ram_bytes"], RAM_BYTES)
        assert cpu.service("SYS_CACHE_USAGE") == (row["fast_bytes"],CACHE_BYTES)
        assert cpu.service("SYS_FLASH_USAGE") == (expected["flash"]["used_bytes"],FLASH_BYTES)
        if app == "editor":
            assert cpu.service("SYS_EDITOR_RESIZE",65536)==(65536,0)
            cpu.memory[0x4000:0x14000]=b"q"*65536
        if app == "files":
            assert not any(cpu.memory[0x4000:0x14000])


def test_switch_and_cache_coherence_survive_use_of_assembler_scratch(cpu):
    cpu.switch("editor")
    assert cpu.service("SYS_EDITOR_RESIZE",0x8000)==(0x8000,0)
    cpu.memory[100:104]=b"auth"
    raw = b"LDI r1 42\nHLT\n"
    cpu.memory[0x4000:0x4000+len(raw)] = raw
    for text,success in ((b"BAD",False),(raw,True)):
        cpu.memory[0x4000:0x4000+len(text)] = text
        result = cpu.service("SYS_ASSEMBLE",0x4000,len(text),0x8000,16380)
        assert (result == (12,0)) == success
        assert cpu.backing == cpu.memory[:CACHE_BYTES]
    assert cpu.memory[0x8000:0x800c] == assemble(raw.decode()).to_bytes()
    with pytest.raises(Launch):
        cpu.service("SYS_RUN_BUFFER",0x8000,12)
    assert cpu.state(0)==15
    assert cpu.memory[:12] == assemble(raw.decode()).to_bytes()
    assert cpu.backing == cpu.memory[:CACHE_BYTES]
    assert not any(cpu.memory[0x4000:0x14000])
    assert cpu.state(12)==RESIDENT_BYTES+12


def test_first_fit_ownership_zeroing_and_staged_aliased_launch(cpu):
    cpu.switch("editor")
    assert cpu.service("SYS_EDITOR_RESIZE",65536)==(65536,0)
    a,b = cpu.service("SYS_ALLOC",1)
    assert (a,b)==(0x3000,0)
    base,b = cpu.service("SYS_ALLOC",16384)
    assert (base,b)==(0x14000,0)
    assert cpu.service("SYS_FREE",base+1)==(ERROR,ERROR)
    cpu.memory[a:a+4096]=bytes([55])*4096
    assert cpu.service("SYS_FREE",a)==(0,0)
    assert not any(cpu.memory[a:a+4096])
    binary = bytes((i*7)%256 for i in range(8192))
    cpu.memory[base:base+8192]=binary
    with pytest.raises(Launch):
        cpu.service("SYS_RUN_BUFFER",base,8192)
    assert cpu.memory[:8192] == binary
    assert cpu.backing == binary
    assert not any(cpu.memory[base:base+16384])
    assert cpu.service("SYS_ALLOC",4096)==(0x3000,0)


def test_interrupt_and_multibit_keyboard_ack(cpu):
    frame = bytes(cpu.memory[0x2000:0x2040])
    assert cpu.service("SYS_YIELD",7,9) == (0,0)
    assert cpu.service("SYS_GET_EVENT",7,9) == (0,0)
    assert cpu.memory[0x2000:0x2040] == frame
    record = 1 | (65 << 8) | (0x2D5 << 16)
    cpu.controls.append(record)
    assert cpu.service("SYS_GET_EVENT") == ((record<<10)&ERROR,record>>22)
    assert not cpu.controls
    cpu.controls.append(0x10)
    assert cpu.service("SYS_GET_KEY")== (0,0)
    assert cpu.controls[0]==0x10
    assert cpu.service("SYS_GET_EVENT")==(0x10<<10,0)
    cpu.controls.append(0x18)
    with pytest.raises(Launch):
        cpu.service(0x1001)
    assert cpu.state(0)==1 and not cpu.controls
    cpu.write_memory(0x2600+36,4,1)
    cpu.controls.append(0x16)
    assert cpu.service(0x1001,7,9)==(7,9)
    assert cpu.controls and cpu.state(0)==1
    cpu.write_memory(0x2600+36,4,2)
    with pytest.raises(Launch):
        cpu.service(0x1001)
    assert cpu.state(0)==0 and not cpu.controls


def test_stopped_writer_has_no_more_instructions_to_finish_an_odd_snapshot(cpu):
    cpu.switch("editor")
    cpu.stopped = True
    cpu.write_memory(0x2600+36,4,1)
    cpu.controls.append(0x14)
    with pytest.raises(Launch):
        cpu.service(0x1000)
    assert cpu.state(0)==0 and cpu.notices[-2:]==[0x85,0]


def test_memory_fault_reports_ram_and_returns_to_desktop(cpu):
    cpu.switch("terminal")
    cpu.fault = 8
    cpu.controls.append(0x14)
    with pytest.raises(Launch):
        cpu.service(0x1003)
    assert cpu.state(0)==0 and cpu.notices[-2:]==[2,0]


def test_software_save_refusal_preserves_then_explicit_discard(cpu):
    cpu.switch("editor")
    assert cpu.service("SYS_EDITOR_RESIZE",3)==(4096,0)
    cpu.write_memory(0x2600+20,4,1)
    cpu.memory[0x4000:0x4003] = b"bad"
    cpu.controls.append(0x14)
    assert cpu.service("SYS_EXIT") == (ERROR-5, ERROR)
    assert cpu.state(0)==1 and cpu.memory[0x4000:0x4003]==b"bad"
    assert cpu.notices==[6,0]
    assert cpu.service("SYS_LIFECYCLE_STATUS")==(ERROR-5,0)
    cpu.controls.extend([0x13,0x14])
    with pytest.raises(Launch):
        cpu.service("SYS_EXIT")
    assert cpu.state(0)==0 and cpu.memory[0x4000:0x4003]==bytes(3)
    assert cpu.notices[-3:]==[6,7,0]


def test_poweroff_saves_dirty_file_then_clears_cache(cpu):
    cpu.switch("editor")
    assert cpu.service("SYS_EDITOR_RESIZE",1)==(4096,0)
    cpu.memory[0x2400:0x2406]=b"Y.TXT\0"
    handle,err = cpu.service("SYS_FILE_CREATE",0x2400,1)
    assert handle and err==0
    for off,val in [(0,handle),(8,3),(20,1)]:
        cpu.write_memory(0x2600+off,4,val)
    cpu.memory[0x4000:0x4003]=b"CPU"
    with pytest.raises(PowerOff):
        cpu.service(0x1000)
    assert cpu.power==[2,1]
    assert not any(cpu.memory[:8192]) and not any(cpu.backing)
    assert ShamaFS.deserialize(bytes(cpu.flash)).read_file("Y.TXT")==b"CPU"


@pytest.mark.parametrize("name,args,code", [
    ("SYS_ALLOC",(RAM_BYTES,),2),("SYS_RUN_BUFFER",(0x14000,8196),3),
    ("SYS_RUN_BUFFER",(RAM_BYTES,4),2),(0x1002,(),4),(0x1003,(),5)])
def test_faults_recover_to_clean_desktop(cpu,name,args,code):
    cpu.switch("paint")
    cpu.controls.append(0x14)
    with pytest.raises(Launch):
        cpu.service(name,*args)
    assert cpu.state(0)==0 and cpu.notices[-2:]==[code,0]
    assert cpu.service("SYS_CACHE_USAGE") == (cpu.os_image.slot_binary_lengths["desktop"],CACHE_BYTES)


def test_staged_flash_launch_and_invalid_boundaries(cpu):
    assert cpu.service("SYS_RUN_BUFFER",0x14001,4)==(ERROR-5,ERROR)
    assert cpu.service("SYS_RUN_BUFFER",0x2000,40)==(ERROR-5,ERROR)
    fs=ShamaFS.deserialize(bytes(cpu.flash))
    app=fs.stat("desktop.bin")
    with pytest.raises(Launch):
        cpu.service("SYS_RUN_BUFFER", FLASH_ADDRESS+app.start_block*256,len(app.data))
    assert cpu.memory[:len(app.data)]==app.data and cpu.state(0)==15

def test_editor_resize_and_heap_share_the_same_arena(cpu):
    resize = "SYS_EDITOR_RESIZE"
    assert cpu.service(resize, 1) == (ERROR,ERROR)
    cpu.switch("editor")
    initial = cpu.state(12)
    assert initial == RESIDENT_BYTES + cpu.os_image.slot_binary_lengths["editor"] + 212
    assert cpu.state(32) == cpu.state(76) == 0
    for count in (-1,65537):
        assert cpu.service(resize,count)==(ERROR,ERROR)
    cpu.memory[0x4000:0x6000]=b"p"*8192
    assert cpu.service(resize,4096)==(4096,0)
    assert not any(cpu.memory[0x4000:0x5000])
    assert cpu.memory[0x5000]==ord("p")
    cpu.memory[0x4000:0x4004]=b"keep"
    assert cpu.service(resize,4097)==(8192,0)
    assert cpu.memory[0x4000:0x4004]==b"keep"
    assert cpu.state(32)==6 and cpu.state(12)==initial+8192
    assert cpu.service("SYS_ALLOC",1)==(0x3000,0)
    assert cpu.service("SYS_ALLOC",1)==(0x6000,0)
    cpu.memory[0x6000:0x6004]=b"heap"
    assert cpu.service(resize,8193)==(ERROR-6,ERROR)
    assert cpu.state(32)==15 and cpu.state(12)==initial+16384
    cpu.memory[0x5000:0x5004]=b"gone"
    assert cpu.service(resize,1)==(4096,0)
    assert not any(cpu.memory[0x5000:0x6000])
    assert cpu.memory[0x6000:0x6004]==b"heap"
    assert cpu.state(12)==initial+12288 and cpu.state(32)==11
    assert cpu.service("SYS_FREE",0x6000)==(0,0)
    assert cpu.service(resize,65535)==(65536,0)
    assert cpu.state(32)==0x1ffff
    assert cpu.service(resize,0)==(0,0)
    assert cpu.state(12)==initial+4096 and cpu.state(32)==1
    assert cpu.service("SYS_FREE",0x3000)==(0,0)
    assert cpu.state(12)==initial
    assert not any(cpu.memory[0x4000:0x14000])

@pytest.mark.parametrize("name", ["desktop","editor","files","miner","monitor","paint","settings"])
def test_launch_uses_the_newly_committed_binary_after_relocation_and_reboot(cpu, name):
    path = (name+".bin").encode()+b"\0"
    cpu.memory[0x2400:0x2400+len(path)] = path
    handle, status = cpu.service("SYS_FILE_OPEN",0x2400)
    assert status == 0
    expected = assemble("LDI r1 123\nHLT").to_bytes()
    cpu.memory[0x5000:0x5000+len(expected)]=expected
    assert cpu.service("SYS_FILE_WRITE",handle,0x5000,len(expected)) == (len(expected),0)
    cpu.boot()
    cpu.switch(name)
    assert cpu.memory[:len(expected)] == expected
    assert cpu.state(16) == cpu.state(28) == len(expected)
    assert not any(cpu.memory[len(expected):8192])


def test_malformed_rescue_app_uses_immutable_record(cpu):
    cpu.memory[0x2400:0x240b] = b"editor.bin\0"
    handle, status = cpu.service("SYS_FILE_OPEN",0x2400)
    assert status == 0
    assert cpu.service("SYS_FILE_WRITE",handle,0x5000,3) == (3,0)
    cpu.switch("editor")
    expected = ShamaFS.deserialize(cpu.os_image.image).read_file("editor.bin")
    assert cpu.memory[:len(expected)] == expected

@pytest.mark.parametrize("size", [4,4092,4096,4100,8192])
def test_launch_overwrites_each_executable_word_once_and_zeroes_every_tail(cpu,size):
    image=bytes((i*31+15)&255 for i in range(size))
    cpu.memory[0x14000:0x14000+size]=image
    cpu.memory[:8192]=b"x"*8192
    cpu.backing[:]=b"y"*CACHE_BYTES
    writes=[]
    original=cpu.write_memory
    def trace(address,n,value):
        if address<CACHE_BYTES or 0x20000<=address<0x20000+CACHE_BYTES:
            writes.append(address)
            assert n==4
        original(address,n,value)
    cpu.write_memory=trace
    with pytest.raises(Launch):
        cpu.service("SYS_RUN_BUFFER",0x14000,size)
    # Full-word supervisor writes hit both memories in one transaction.
    assert sorted(writes)==list(range(0,CACHE_BYTES,4))
    assert cpu.memory[:8192]==image.ljust(8192,b"\0")
    assert cpu.backing==image.ljust(CACHE_BYTES,b"\0")


def test_register_only_ack_handles_controls_and_dispatches_the_captured_record(cpu):
    # The top four controller bits are in r2. A control must not discard
    # the key already behind it in the hardware input queue.
    raw = 21 | (0xff << 8) | (0x3ff << 16)
    cpu.controls.extend([raw, 24, 1 | (65 << 8)])
    frame = bytes(range(64))
    cpu.memory[0x2000:0x2040] = frame
    preserved = (0xabcdef, 19, 55, 72)
    assert cpu.service("SYS_GET_EVENT", 0, 0, *preserved) == ((raw << 10) & ERROR, 15)
    assert tuple(cpu.regs[3:7]) == preserved
    assert cpu.memory[0x2000:0x2040] == frame
    with pytest.raises(Launch):
        cpu.service("SYS_GET_EVENT")
    assert cpu.state(0) == APP_IDS["editor"]
    assert list(cpu.controls) == [1 | (65 << 8)]
    assert cpu.service("SYS_GET_EVENT") == ((1 | (65 << 8)) << 10, 0)
    assert not cpu.controls


def test_new_heap_pages_remain_distinct_from_the_backing_alias(cpu):
    from shamaos.memory_map import HEAP_BASE, HEAP_PAGES, HEAP_PAGE_BYTES

    assert HEAP_PAGES == 29 and RAM_BYTES == 0x20000
    arena = RAM_BYTES - HEAP_BASE
    shadow = bytes(cpu.backing)
    # Fill the original 21 pages, then the eight high pages. The last
    # byte in page 29 is immediately before the privileged cache alias.
    assert cpu.service("SYS_ALLOC", 21*HEAP_PAGE_BYTES) == (HEAP_BASE, 0)
    last, status = cpu.service("SYS_ALLOC", 8*HEAP_PAGE_BYTES)
    assert (last, status) == (0x18000, 0)
    assert cpu.state(32) == (1 << HEAP_PAGES)-1
    cpu.memory[-4:] = b"HIGH"
    assert cpu.service("SYS_FREE", last) == (0, 0)
    assert not any(cpu.memory[last:]) and cpu.state(32) == (1 << 21)-1
    assert cpu.service("SYS_FREE", HEAP_BASE) == (0, 0)
    assert cpu.service("SYS_ALLOC", arena) == (HEAP_BASE, 0)
    assert cpu.state(32) == (1 << HEAP_PAGES)-1
    assert cpu.service("SYS_FREE", HEAP_BASE) == (0, 0)
    assert not cpu.state(32) and cpu.backing == shadow


@pytest.mark.parametrize("start", [0x17ffc, 0x18000, RAM_BYTES - 12])
def test_staged_launch_cleans_high_memory_through_last_word(cpu, start):
    payload = assemble("LDI r1 42\nHLT").to_bytes()
    cpu.memory[start:start+len(payload)] = payload
    with pytest.raises(Launch):
        cpu.service("SYS_RUN_BUFFER", start, len(payload))
    assert cpu.memory[:len(payload)] == payload
    assert cpu.backing == cpu.memory[:CACHE_BYTES]
    assert not any(cpu.memory[start:start+len(payload)])


def test_user_stores_need_flush_and_upper_cache_keeps_its_own_backing(cpu):
    cpu.switch("miner")
    size = cpu.os_image.slot_binary_lengths["miner"]
    assert 4096 < size <= CACHE_BYTES and cpu.state(16) == size
    before = bytes(cpu.backing)
    addr = size-4
    value = int.from_bytes(before[addr:size], "little") ^ 0xffffffff
    # An ordinary user access occurs outside a supervisor invocation.
    cpu.write_memory(addr, 4, value)
    assert cpu.backing == before and cpu.read_memory(addr,4) == value
    assert cpu.service("SYS_CACHE_FLUSH_APP") == (size,0)
    assert cpu.backing == cpu.memory[:CACHE_BYTES]
    assert cpu.read_memory(0x20000 + addr, 4) == value


@pytest.mark.parametrize("dest", [0, 4, 512, 1024, 4092, 4096, CACHE_BYTES-24])
def test_assembly_output_can_overlap_hidden_symbol_addresses_without_corruption(cpu, dest):
    # The assembler uses backing offsets 0..4095 for its request, token
    # slices, bucket heads and symbol table. Cache outputs there must
    # preserve the live symbols until the last forward/backward reference.
    text = "start: LDI r1 42\nJMPS last\nJMPS start\nlast: HLT\n"
    expected = assemble(text).to_bytes()
    source = RAM_BYTES - len(text)
    cpu.memory[source:] = text.encode()
    assert cpu.service("SYS_ASSEMBLE", source, len(text), dest, len(expected)) == (len(expected),0)
    assert cpu.memory[dest:dest+len(expected)] == expected
    assert cpu.memory[source:] == text.encode()
    assert cpu.backing == cpu.memory[:CACHE_BYTES]


def test_partial_supervisor_cache_stores_do_not_overwrite_live_backing():
    # Halfword stores directed to executable memory never clobber the
    # opposite half of the word or the live assembler page underneath.
    machine = FirmwareCPU("""
.start
LDI r1 0x01234567
LDI r2 0x89abcdef
STW r0 r1 0
STH r0 r2 2
STB r0 r2 0
RET
""")
    machine.call(".start")
    assert machine.read_memory(0,4) == 0xcdef45ef
    assert machine.read_memory(0x20000,4) == 0x01234567


def test_installed_editor_can_save_and_reopen_maximum_file_with_all_apps_present(cpu):
    cpu.switch("editor")
    assert cpu.service("SYS_EDITOR_RESIZE", 65535) == (65536,0)
    name = b"documents/FULL.TXT\0"
    cpu.memory[0x2400:0x2400+len(name)] = name
    handle, status = cpu.service("SYS_FILE_CREATE", 0x2400, int(FileType.TXT))
    assert handle and not status
    text = (b"0123456789abcdef"*4096)[:-1]
    cpu.memory[0x4000:0x4000+len(text)] = text
    for offset, value in ((0,handle), (8,len(text)), (20,1)):
        cpu.write_memory(0x2600+offset,4,value)
    with pytest.raises(Launch):
        cpu.service("SYS_EXIT")
    assert cpu.state(0) == APP_IDS["desktop"]
    assert not any(cpu.memory[0x4000:0x14000])
    mounted = ShamaFS.deserialize(cpu.flash)
    assert mounted.read_file("documents/FULL.TXT") == text
    assert all(mounted.exists(f"{name}.bin") for name in APP_IDS)
    assert mounted.used_bytes < mounted.write_limit_bytes
    cpu.boot()
    cpu.switch("editor")
    assert cpu.service("SYS_EDITOR_RESIZE", 65535) == (65536,0)
    cpu.memory[0x2400:0x2400+len(name)] = name
    handle,status = cpu.service("SYS_FILE_OPEN",0x2400)
    assert handle and not status
    assert cpu.service("SYS_FILE_READ", handle, 0x4000, 65536) == (65535,0)
    assert cpu.memory[0x4000:0x13fff] == text and cpu.memory[0x13fff] == 0
