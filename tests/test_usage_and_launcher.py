"""Check the linked services, CPU-driven Desktop, GPU and actual initial image."""
import struct

import pytest

from shamaos.assembler import assemble
from shamaos.flashfs import FileType, ShamaFS
from shamaos.isa import SYSCALLS
from shamaos.machine_spec import CACHE_BYTES, FLASH_BYTES, RAM_BYTES
from shamaos.simulator import CPUReference
from test_app_departure import GraphicsSession
from test_flash_supervisor import firmware, cpu, Launch, ERROR


def test_read_only_monitor_has_no_device_or_unaligned_access(cpu):
    peek = "SYS_PEEK_WORD"
    assert cpu.service(peek,0)==(ERROR,ERROR)
    cpu.switch("monitor")
    cpu.memory[0:4]=b"LIVE"
    cpu.backing[0:4]=b"RAM!"
    cpu.controls.append(0x14)
    for addr,expected in [(0,b"LIVE"),(0x20000,b"RAM!"),(RAM_BYTES-4,bytes(4)),
                          (0x20000+CACHE_BYTES-4,cpu.backing[-4:]),
                          (0x01000000,b"SHAM"),(0x01000000+FLASH_BYTES-4,cpu.flash[-4:])]:
        assert cpu.service(peek, addr)==(int.from_bytes(expected,"little"),0)
    for addr in (3,0x20000+CACHE_BYTES,0x1000000+FLASH_BYTES,0x2000000,0x2001018,0xffff_fffc):
        assert cpu.service(peek, addr)==(ERROR,ERROR)
    assert list(cpu.controls)==[0x14]


def test_history_retains_eight_complete_deltas_and_per_app_occupancy(cpu):
    sample="SYS_MONITOR_SAMPLE"
    assert cpu.service(sample,0,0)==(ERROR,ERROR)
    expected=[]
    cpu.telemetry[:]=[0xfffffffe]*4
    cpu.switch("paint")
    for n in range(11):
        delta=[1000+n,300+n,65+n,100+n]
        expected.append([cpu.state(0),*delta,cpu.state(12),cpu.state(16),cpu.state(4)])
        cpu.telemetry[:]=[(a+b)&0xffffffff for a,b in zip(cpu.telemetry,delta)]
        cpu.switch("terminal" if n%2==0 else "calculator")
    for i,row in enumerate(reversed(expected[-8:])):
        assert [cpu.service(sample,i,k) for k in range(8)]==[(value,0) for value in row]
    assert cpu.service(sample,0,8)==cpu.service(sample,8,1)==(ERROR,ERROR)


class AppCPU(CPUReference):
    def __init__(self,os):
        super().__init__()
        self.os=os
        self.memory=os.memory
        self.load_program(struct.unpack("<2048I",self.memory[:8192]))

    def syscall(self,number):
        self.regs[1:3]=self.os.service(number,*self.regs[1:7])
        if number==SYSCALLS["SYS_YIELD"]:
            self.idle=True

    def write_memory(self,addr,size,value):
        self.os.write_memory(addr,size,value)

    def read_memory(self,addr,size):
        return self.os.read_memory(addr,size)

    def event(self,code=None):
        if code is not None:
            self.os.controls.append(code)
        self.idle=False
        for _ in range(10000):
            self.step()
            if self.idle:
                return
        raise AssertionError("desktop did not return to polling")


def test_desktop_discovers_real_programs_and_launches_after_reboot(firmware):
    system=GraphicsSession(firmware)
    fs=ShamaFS.deserialize(bytes(system.flash))
    fs.create_file("invalid.BIN", b"abc", FileType.BIN)
    fs.create_file("notes.TXT", b"test", FileType.TXT)
    programs=["projects/MY.BIN","Y.BIN"]
    for i,name in enumerate(programs):
        fs.create_file(name,assemble(f"LDI r1 {42+i}\nHLT").to_bytes(),FileType.BIN)
    system.flash[:]=fs.serialize()
    system.boot()
    app=AppCPU(system)
    app.event()
    start=system.display.frame_count
    app.event()
    assert system.display.frame_count==start  # no redraw for an idle poll
    for _ in range(8):
        app.event(0x11)
    assert app.regs[8]==9
    assert system.display.lines[48]==programs[0]
    app.event(0x11)
    assert system.display.lines[48]==programs[1]
    app.event(0x10)
    assert system.display.lines[48]==programs[0]
    with pytest.raises(Launch):
        app.event(0x14)
    assert system.state(0)==15 and system.memory[:12]==fs.read_file(programs[0])
    launched=AppCPU(system)
    launched.run(5)
    assert launched.halted and launched.regs[1]==42

def test_ram_command_list_is_snapshotted_before_return(firmware):
    session=GraphicsSession(firmware)
    screen=session.display
    commands=[(2,31,14),(2,190,107),(16,1),(20,)]
    data=b"".join(struct.pack("<6I", *item, *([0]*(6-len(item)))) for item in commands)
    src=RAM_BYTES-len(data)
    session.memory[src:]=data
    assert session.service("SYS_GPU_BATCH",src,len(commands))==(4,0)
    assert screen.queue and screen.queue[-1].op == 20
    session.memory[src:]=bytes(len(data))
    session.service("SYS_GPU_FENCE")
    assert screen.gpu.display.get(31,14) and screen.gpu.display.get(190,107)
    assert screen.gpu.font==1
    count=len(screen.commands)
    for address,n in ((src,5),(src+1,3),(0x1ff8,1),(0x2100,1),(0x26f0,2),
                      (0x2000000,1),(0xfffffff0,1),(0x4000,257)):
        assert session.service("SYS_GPU_BATCH",address,n)[1]==ERROR
    session.memory[src:]=data
    session.memory[-24]=255
    assert session.service("SYS_GPU_BATCH",src,4)==(ERROR,ERROR)
    assert len(screen.commands)==count  # no partial submissions
    assert session.service("SYS_GPU_BATCH",src,0)==(0,0)

def test_sprite_page_example_assembles_on_board_and_retains_all_seventeen_images(firmware):
    from pathlib import Path
    from shamaos.gpu import GPUOp

    source = (Path(__file__).resolve().parents[1]/"examples/vram_pages.asm").read_bytes()
    machine = GraphicsSession(firmware)
    machine.memory[0x4000:0x4000+len(source)] = source
    size, status = machine.service("SYS_ASSEMBLE",0x4000,len(source),0x14000,8192)
    assert status == 0 and 0 < size <= 8192
    assert machine.memory[0x14000:0x14000+size] == assemble(source.decode()).to_bytes()
    with pytest.raises(Launch):
        machine.service("SYS_RUN_BUFFER",0x14000,size)
    app = AppCPU(machine)
    app.run(max_steps=15000)
    screen = machine.display
    assert not screen.queue and screen.gpu.sprite_page == 0
    assert sum(cmd.op == GPUOp.BLIT for cmd in screen.commands) == 17
    for y in range(180):
        for x in range(320):
            page, offset = divmod(x-8,18)
            lit = 0 <= page < 17 and offset < 16 and 115-3*(page+1) <= y < 115
            assert screen.gpu.display.get(x,y) == int(lit), (x,y)
