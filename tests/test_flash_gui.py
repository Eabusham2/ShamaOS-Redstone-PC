"""Drive the flash GUI instructions over a queued GPU memory interface."""
from collections import deque
import json
from pathlib import Path

import pytest

from shamaos.firmware_cpu import FirmwareCPU
from shamaos.gpu import GPUCommand, GPUOp, GPUReference
from shamaos.isa import SYSCALLS
from shamaos.softgui import gui_tables


ROOT = Path(__file__).resolve().parents[1]
SOURCE = (ROOT/"src/shamaos/firmware/system/gui.asm").read_text()
EVENT = """
.os_get_event
LDI r1 0x02001200
LDW r1 r1 0
MOV r2 r0
RET
"""
GPU = 0x02000000


class Screen(FirmwareCPU):
    """The CPU supplies each command and its arguments through ordinary stores."""

    def __init__(self):
        super().__init__(SOURCE + EVENT, tables=gui_tables())
        self.gpu = GPUReference()
        self.queue = deque()
        self.commands = []
        self.registers = {}
        self.events = deque()
        self.lines = {}
        self.fault = False
        self.draw = True
        self.frame_count = 0
        self.notices = []
        self.text_writes = []

    def retire(self):
        if not self.queue:
            return
        cmd = self.queue.popleft()
        if cmd.op == GPUOp.DRAW_TEXT:
            offset, size, x, y = cmd.args[:4]
            self.lines[y] = bytes(self.gpu.text[offset:offset+size]).decode("ascii")
        if cmd.op == GPUOp.NOTICE:
            self.notices.append(cmd.args[0])
        if self.draw or cmd.op == GPUOp.FENCE:
            self.gpu.execute(cmd)
        if cmd.op == GPUOp.SWAP_BUFFER:
            self.frame_count += 1

    def read_memory(self, addr, size):
        if addr == 0x02001200:
            # An input may be acted on only after the choice is visible.
            assert not self.queue and self.gpu.notice_code != 0
            return self.events.popleft()
        if addr == GPU:
            assert size == 4
            status = len(self.queue) << 4 | int(self.fault) << 18
            self.retire()
            return status
        if addr == GPU + 92:
            return self.gpu.notice_code
        if addr == GPU + 96:
            return self.gpu.sprite_page
        if addr == GPU + 48:
            self.retire()
            return self.gpu.fence_count
        return super().read_memory(addr, size)

    def write_memory(self, addr, size, value):
        if GPU + 0x400 <= addr < GPU + 0x500:
            while self.queue:
                self.retire()
            offset = addr-GPU-0x400
            # The VRAM adapter also accepts the CPU's aligned halfword lane mask.
            assert size in (1, 2, 4) and offset % size == 0 and offset+size <= 256
            self.text_writes.append((offset, size))
            self.gpu.text[offset:offset+size] = value.to_bytes(size, "little")
        elif GPU + 0x800 <= addr < GPU + 0xC00:
            while self.queue:
                self.retire()
            assert size in (1, 2, 4) and addr % size == 0
            self.gpu.write_sprites(value.to_bytes(size, "little"), addr-GPU-0x800)
        elif addr == GPU + 96:
            assert size == 4 and not self.queue
            self.gpu.select_sprite_page(value)
        elif GPU <= addr < GPU+4096:
            assert size == 4
            if addr == GPU + 40:
                assert value == 1
                cmd = GPUCommand(GPUOp(self.registers[4] & 255),
                                 tuple(self.registers.get(8+i*4, 0) for i in range(5)))
                self.commands.append(cmd)
                self.queue.append(cmd)
            else:
                assert addr-GPU in (4, 8, 12, 16, 20, 24)
                self.registers[addr-GPU] = value
        else:
            super().write_memory(addr,size,value)

    def meters(self, ram, cache, flash):
        for addr, value in ((0x2104,flash), (0x210c,ram), (0x2110,cache)):
            self.write_memory(addr,4,value)

    def invoke(self, name, *args):
        return self.call(".gui_entry", args, syscall=SYSCALLS["SYS_"+name], max_steps=3000)


@pytest.mark.parametrize("name, args, title, help_line", [
    ("UI_REDRAW", (1,), "DESKTOP > EDITOR", "A OPEN  EDITOR  FILES  EXIT"),
    ("UI_REDRAW", (8,), "DESKTOP > SETTINGS", "A OPEN  EDITOR  FILES  EXIT"),
    ("UI_FILE_LIST", (0,0), "FILE EXPLORER", "A OPEN LEFT EDIT RIGHT DELETE"),
    ("UI_FILE_LIST", (0,1,1), "DELETE > CONFIRM   B CANCEL", "A OPEN  B BACK  EDITOR  EXIT"),
    ("UI_FILE_LIST", (0,2), "TEXT VIEW  UP/DOWN SCROLL", "A OPEN  B BACK  EDITOR  EXIT"),
    ("UI_FILE_LIST", (0,3), "RENAME  TYPE NAME ENTER", "A OPEN  B BACK  EDITOR  EXIT"),
    ("UI_FILE_LIST", (0,4,0,9), "ERROR - A/B BACK; FILE PRESERVED", "FILE TOO LARGE - NOT MODIFIED"),
    ("UI_FILE_LIST", (0,5), "NEW FOLDER - TYPE PATH ENTER", "A OPEN  B BACK  EDITOR  EXIT"),
    ("UI_EDITOR_VIEW", (0,1), "EDITOR > NEW PROGRAM", "KEYBOARD  SAVE  FILES  EXIT"),
    ("UI_EDITOR_VIEW", (3,), "EDITOR > EDIT  A SAVE B MENU", "KEYBOARD  SAVE  FILES  EXIT"),
    ("UI_EDITOR_VIEW", (4,5), "ACTION > ASSEMBLE AND RUN", "KEYBOARD  SAVE  FILES  EXIT"),
    ("UI_EDITOR_VIEW", (5,0), "DELETE > CANCEL   A SELECT", "KEYBOARD  SAVE  FILES  EXIT"),
    ("UI_EDITOR_VIEW", (8,0,0xc02), "ERROR - A/B BACK; FILE PRESERVED", "INVALID TOKEN OR NUMBER"),
    ("UI_MINER_VIEW", (), "BITCOIN MINER", "A START  B STOP  RUNS  EXIT"),
    ("UI_MONITOR_VIEW", (0xfedcba98,0xcafe), "SYSTEM MONITOR", "L/R PAGE  U/D SCROLL  A SAMPLE"),
    ("UI_TERMINAL_VIEW", (0,), "TERMINAL", "TYPE COMMAND  ENTER  EXIT"),
    ("UI_TERMINAL_VIEW", (1,), "TERMINAL", "UNKNOWN COMMAND - LS EDIT MEM"),
    ("UI_PAINT_VIEW", (), "PAINT", "DPAD MOVE  A DRAW  B ERASE"),
    ("UI_SETTINGS_VIEW", (0,1,0), "SETTINGS > CURSOR VISIBILITY", "CURSOR ON CROSS   A TOGGLE"),
    ("UI_SETTINGS_VIEW", (2,3,1), "SETTINGS > SAVE", "SAVE FAILED - SELECT SAVE RETRY"),
    ("UI_CALCULATOR_VIEW", (1,37,0), "CALCULATOR > SECOND OPERAND", "SIGNED + - * / % ENTER B CLEAR"),
    ("UI_CALCULATOR_VIEW", (1,37,1), "CALCULATOR > ERROR", "ZERO DIVISOR - BACKSPACE/B CLEAR"),
    ("UI_CALCULATOR_VIEW", (2,37,2), "CALCULATOR > ERROR", "OVERFLOW - BACKSPACE OR B CLEAR"),
])
def test_full_views_are_chosen_by_the_cpu(name, args, title, help_line):
    cpu = Screen()
    cpu.draw = False
    cpu.meters(0x12345,0xc00,0x30123)
    before = bytes(cpu.memory)
    assert cpu.invoke(name, *args) == (1,0)
    assert cpu.lines == {4:title.ljust(32), 28:help_line.ljust(32),
                         144:"RAM     00012345/00020000 B HEX ",
                         156:"FAST    00000C00/00002000 B HEX ",
                         168:"FLASH   00030123/00040000 B HEX "}
    assert cpu.frame_count == 1 and not cpu.queue
    assert cpu.memory[:0x2168] == before[:0x2168] and cpu.memory[0x2180:] == before[0x2180:]
    assert cpu.commands[-1].op == GPUOp.FENCE
    assert len(cpu.binary) <= 9*1024
    assert all(size == 4 for _,size in cpu.text_writes[:8])


@pytest.mark.parametrize("screen, name, args", [
    ("desktop", "UI_REDRAW", [1]),
    ("editor", "UI_EDITOR_VIEW", [0,0]),
])
def test_all_lamp_bits_match_the_reference_frames(screen, name, args):
    folder = ROOT / "docs/evidence/compact-rtl"
    info = json.loads((folder / "pixels.json").read_text())[screen]
    cpu = Screen()
    cpu.meters(info["ram_bytes"],info["cache_bytes"],info["flash_bytes"])
    assert cpu.invoke(name,*args) == (1,0)
    original = [int(line,16) for line in (folder / (screen+".hex")).read_text().splitlines()]
    assert cpu.gpu.display._rows == original


def test_status_refresh_keeps_all_canvas_pixels_and_updates_meters():
    cpu = Screen()
    cpu.invoke("UI_REDRAW", 3)
    cpu.gpu.execute(GPUCommand(GPUOp.COPY_BUFFER))
    cpu.gpu.execute(GPUCommand(GPUOp.SET_PIXEL,(99,70)))
    cpu.gpu.execute(GPUCommand(GPUOp.SET_PIXEL,(200,145)))
    cpu.gpu.execute(GPUCommand(GPUOp.SWAP_BUFFER))
    original = cpu.gpu.front._rows[:140]
    cpu.meters(0xabc,0xf0,0x23456)
    cpu.commands.clear()
    assert cpu.invoke("UI_STATUSBAR") == (2,0)
    assert cpu.gpu.display._rows[:140] == original
    assert not cpu.gpu.front.get(200,145)
    assert [c.op for c in cpu.commands[:3]] == [GPUOp.COPY_BUFFER,GPUOp.SET_COLOR,GPUOp.FILL_RECT]
    assert cpu.lines[144] == "RAM     00000ABC/00020000 B HEX "


def test_raw_submit_text_rectangle_and_fence_wrap_with_an_older_fence():
    cpu = Screen()
    cpu.gpu.fence_count = 0xfffffffe
    cpu.queue.extend([GPUCommand(GPUOp.FENCE), GPUCommand(GPUOp.CLEAR), GPUCommand(GPUOp.SET_PIXEL,(43,19))])
    assert cpu.invoke("GPU_FENCE") == (0,0)
    assert not cpu.queue and cpu.gpu.back.get(43,19)
    assert cpu.invoke("GPU_SUBMIT", 0x09, 5, 1, 42, 2, 5) == (0,0)
    assert cpu.commands[-1] == GPUCommand(GPUOp.BLIT,(5,1,42,2,5))
    for control in (0,1,2):
        assert cpu.invoke("DRAW_RECT", 1,2,3,4,control) == (0,0)
        op = GPUOp.FILL_RECT if control & 1 else GPUOp.RECT
        assert cpu.commands[-1] == GPUCommand(op,(1,2,3,4,0))
    for op in ("DRAW_TEXT","MESSAGE_BOX"):
        assert cpu.invoke(op, 5,7,9,11) == (0,0)
        assert cpu.commands[-1] == GPUCommand(GPUOp.DRAW_TEXT,(5,7,9,11,0))
    cpu.fault = True
    assert cpu.call(".gui_fence") == (0xfffffff6,0xffffffff)


def key(code):
    return (code << 18) | (1 << 10)


@pytest.mark.parametrize("code, offered, events, overlays, discard", [
    (0x82, 0, [0, key(65), 0x13<<10, key(13)], [0x82,0], 0),
    (4, 0, [0x15<<10], [4,0], 0),
    (1, 0, [key(27)], [1,0], 0),
    (0, 1, [0x14<<10], [6,0], 0),
    (0, 1, [0x13<<10,0x14<<10], [6,7,0], 1),
    (0, 1, [key(131),key(130),key(13)], [6,7,6,0], 0),
    (0, 1, [0x13<<10,0x19<<10], [6,7,0], 0),
])
def test_modal_input_waits_for_presented_choice_and_keeps_all_drawing_state(
        code, offered, events, overlays, discard):
    cpu = Screen()
    cpu.gpu.front.set(71,65)
    cpu.gpu.back.set(140,26)
    cpu.gpu.text[:] = bytes(range(256))
    cpu.gpu.cursor = (20,23,3)
    cpu.gpu.clip = (1,6,30,100)
    cpu.gpu.color = 0
    cpu.gpu.execute(GPUCommand(GPUOp.PUSH_DIRTY))
    def state():
        return (cpu.gpu.front.packed(),cpu.gpu.back.packed(),cpu.gpu.display.packed(),
                cpu.gpu.cursor,cpu.gpu.clip,cpu.gpu.color,bytes(cpu.gpu.text))
    before = state()
    cpu.events.extend(events)
    cpu.fault = code == 4
    cpu.queue.append(GPUCommand(GPUOp.NOP))
    assert cpu.call(".gui_notice", [code, offered], max_steps=3000) == (discard,0)
    assert cpu.notices == overlays
    assert len(overlays) == cpu.gpu.fence_count
    assert not cpu.queue and not cpu.events
    assert state() == before



def test_real_cpu_executes_gui_from_flash_and_drives_the_gpu(tmp_path):
    """Exercise the production supervisor and queued GPU with passive memories."""
    import shutil
    import subprocess
    from shamaos.flash_link import link

    if not shutil.which("iverilog") or not shutil.which("vvp"):
        pytest.skip("Icarus is required to run the CPU and GPU RTL")
    folder = ROOT / "docs/evidence/compact-rtl"
    meters = json.loads((folder/"pixels.json").read_text())

    def draw(name, syscall, choice):
        m = meters[name]
        return f"""
            LDIS r5 0x2100
            LDIS r6 {m['ram_bytes']}
            STW r5 r6 12
            LDIS r6 {m['cache_bytes']}
            STW r5 r6 16
            LDIS r6 {m['flash_bytes']}
            STW r5 r6 4
            LDIS r15 {syscall}
            LDIS r1 {choice}
            MOV r2 r0
            CALLS .gui_entry
        """
    # Match the real supervisor's cold start. The standalone fixture enters
    # GUI code directly, so initialize the app id and view tag here.
    program = "LDIS r5 0x2100\nSTW r5 r0 0\nSTW r5 r0 104\n" + draw("desktop","SYS_UI_REDRAW",1) + """
        LDIS r1 6
        LDIS r2 1
        CALLS .gui_notice
        LDIS r5 0x2100
        STW r5 r1 28
    """ + draw("editor","SYS_UI_EDITOR_VIEW",0) + "\nHLT\n"
    image = link(program + SOURCE + EVENT, tables=gui_tables())
    words = [int.from_bytes(image.binary[i:i+4],"little") for i in range(0,len(image.binary),4)]
    (tmp_path/"flash.hex").write_text("".join(f"{word:08x}\n" for word in words))
    for name in ("desktop","editor"):
        shutil.copyfile(folder/(name+".hex"),tmp_path/(name+".hex"))
    bench = tmp_path/"bench.sv"
    bench.write_text(RTL_BENCH.replace("WORD_COUNT",str(len(words))))
    sources = ["sha256_compress.sv","sha256_fixed64.sv","bitcoin_dsha256.sv",
               "shama_cpu.sv","shama_gpu.sv","shama_font5x7.sv"]
    built = subprocess.run(["iverilog","-g2012","-DSHAMA_FLASH_OS","-DSHAMA_COMPACT_ARITHMETIC",
                            "-I",ROOT/"rtl","-s","flash_gui","-o","bench.vvp",
                            *(ROOT/"rtl"/n for n in sources),bench],
                           cwd=tmp_path,capture_output=True,text=True,timeout=20)
    assert built.returncode == 0, built.stderr[-1800:]
    result = subprocess.run(["vvp","bench.vvp"],cwd=tmp_path,capture_output=True,text=True,timeout=120)
    assert result.returncode == 0, result.stdout[-1500:] + result.stderr[-1500:]
    assert "FLASH GUI PASS" in result.stdout


RTL_BENCH = r"""
module flash_gui;
    logic clk=0, rst=1;
    always #5 clk=~clk;
    logic [31:0] flash[0:WORD_COUNT-1], ram[0:255], vram[0:8191];
    logic [319:0] desktop[0:179],editor[0:179];
    logic [31:0] scan[0:1799];
    wire [31:0] addr, data, rd, pc;
    wire [3:0] strobe;
    wire [7:0] fault;
    wire valid, we, ready, halted, supervisor;
    wire [31:0] gpu_word, vdata, scan_word;
    wire [15:0] scan_addr;
    wire [14:0] vaddr;
    wire [3:0] vstrobe;
    wire gpu_ready, capacity, busy, vvalid, vwe, disp;
    wire device = addr[31:12]==20'h02000;
    wire event_read = addr==32'h02001200;
    wire kernel = addr[31:16]==16'h0004;
    integer cycles=0, events=0, last_fence=0;
    wire vready = vvalid && cycles%4!=0;
    wire allowed = cycles%3!=0;
    assign ready = valid && (device ? gpu_ready : allowed);
    assign rd = device ? gpu_word :
                event_read ? (events==0 ? (32'h13<<10) : (32'h14<<10)) :
                kernel ? flash[addr[15:2]] : ram[addr[9:2]];
    shama_cpu cpu(.clk,.rst,.supervisor,.mem_valid(valid),.mem_we(we),.mem_addr(addr),
        .mem_wdata(data),.mem_wstrb(strobe),.mem_ready(ready),.mem_rdata(rd),
        .time_counter(64'd0),.external_hold(1'b0),.shutdown_request(1'b0),
        .event_valid(1'b0),.event_code(8'd0),.key_code(8'd0),.input_queued_count(8'd0),
        .keyboard_shift(1'b0),.input_overflow(1'b0),.controller_latched(10'd0),
        .gpu_capacity_fault(capacity),.flash_notice(1'b0),.halted,
        .fault_code(fault),.debug_pc(pc));
    shama_gpu #(.QUEUE_DEPTH(8)) gpu(.clk,.rst,.mmio_valid(valid && device),.mmio_we(we),
        .mmio_addr(addr[11:0]),.mmio_wdata(data),.mmio_wstrb(strobe),.mmio_ready(gpu_ready),
        .mmio_rdata(gpu_word),.busy,.capacity_fault(capacity),.clear_capacity_fault(1'b0),
        .vram_valid(vvalid),.vram_we(vwe),.vram_addr(vaddr),.vram_wdata(vdata),.vram_wstrb(vstrobe),
        .vram_rdata(vram[vaddr>>2]),.vram_ready(vready),
        .disp_valid(disp),.disp_index(scan_addr),.disp_data(scan_word),.disp_ready(allowed),.disp_drained(1'b1));

    task automatic check_pixels(input bit final_view);
        for (integer i=0; i<1800; i=i+1)
            if (scan[i] !== (final_view ? editor[i/10][32*(i%10)+:32] : desktop[i/10][32*(i%10)+:32]))
                $fatal(1,"pixel mismatch word %d after fence %d",i,gpu.fence_count);
    endtask
    always @(posedge clk) if(!rst) begin
        cycles <= cycles+1;
        if(cycles>500000 || (^pc)===1'bx || fault!==0 || capacity || !supervisor)
            $fatal(1,"flash GUI failure at %h, fault=%d cycles=%d",pc,fault,cycles);
        if(ready && !device) begin
            if (kernel && (!we && addr[15:2]<WORD_COUNT)) begin end
            else if(event_read && !we) begin
                if(busy || events>1 || gpu.fence_count!==events+2 || gpu.notice_code!==6+events)
                    $fatal(1,"accepting input before the overlay is visible");
                events <= events+1;
            end else if(addr>=32'h2000 && addr<32'h2400) begin
                if(we) begin
                    if(strobe!==15) $fatal(1,"partial supervisor write");
                    ram[addr[9:2]] <= data;
                end
            end else $fatal(1,"out-of-range access at %h, PC=%h",addr,pc);
        end
        if(vvalid && vaddr>=15680) $fatal(1,"unexpected access beyond default sprite page");
        if(vready && vwe) begin
            if(gpu.fence_count>=1 && gpu.fence_count<=3) $fatal(1,"modal VRAM write");
            for(integer lane=0;lane<4;lane=lane+1)
                if(vstrobe[lane]) vram[vaddr>>2][lane*8+:8] <= vdata[lane*8+:8];
        end
        if(disp && allowed) scan[scan_addr>>5] <= scan_word;
        if(gpu.fence_count!=last_fence) begin
            last_fence <= gpu.fence_count;
            if(gpu.fence_count==1 || gpu.fence_count==4) check_pixels(0);
        end
        if(halted) begin
            if(events!=2 || ram[8'h47]!==1 || gpu.notice_code!==0 || busy || gpu.fence_count!==5)
                $fatal(1,"incorrect close/return or final fence");
            check_pixels(1);
            $display("FLASH GUI PASS %d cycles",cycles);
            $finish;
        end
    end
    initial begin
        $readmemh("flash.hex",flash);
        $readmemh("desktop.hex",desktop);
        $readmemh("editor.hex",editor);
        for(integer i=0;i<8192;i=i+1) vram[i]=0;
        repeat (4) @(negedge clk);
        rst=0;
    end
endmodule
"""

@pytest.mark.parametrize("view,choices,content",[
    ("UI_REDRAW",[(1,), (4,), (9,), (8,)],None),
    ("UI_FILE_LIST",[(0,0), (0,1,1), (0,4,0,9), (0,2)],(20,130)),
    ("UI_EDITOR_VIEW",[(0,1),(3,), (4,2),(8,0,0x105)],(20,44)),
    ("UI_MONITOR_VIEW",[(),(),()],(130,136)),
    ("UI_MINER_VIEW",[(),(),()],(7,104)),
    ("UI_CALCULATOR_VIEW",[(0,), (1,), (2,), (2,0,1)],(21,53)),
    ("UI_TERMINAL_VIEW",[(0,), (1,), (0,)],(25,48)),
    ("UI_SETTINGS_VIEW",[(0,1), (1,3), (0,3,1)],None)])
def test_only_changed_os_rows_are_painted_on_view_transitions(view,choices,content):
    display=Screen()
    for i,args in enumerate(choices):
        reference=Screen()
        for cpu in (display,reference):
            cpu.meters(2048,256,150000+256*(i//2))
            cpu.commands.clear()
            cpu.invoke(view,*args)
        assert display.gpu.display._rows==reference.gpu.display._rows
        if i:
            assert all(cmd.op!=GPUOp.CLEAR for cmd in display.commands)
            titles=[cmd.args[3] for cmd in display.commands if cmd.op==GPUOp.DRAW_TEXT]
            assert 144 not in titles and 156 not in titles
            assert (168 in titles)==(i==2)
        if content or (view=="UI_REDRAW" and args==(9,)):
            for cmd in (GPUCommand(GPUOp.COPY_BUFFER),
                        GPUCommand(GPUOp.SET_PIXEL,content or (20,48)),
                        GPUCommand(GPUOp.SWAP_BUFFER)):
                display.gpu.execute(cmd)


def test_untrusted_program_and_paint_views_start_clean():
    screen=Screen()
    for app,view in [(15,"UI_REDRAW"),(7,"UI_PAINT_VIEW")]:
        screen.write_memory(0x2100,4,app)
        screen.invoke(view)
        screen.gpu.front.set(288,6)
        screen.commands.clear()
        screen.invoke(view)
        assert any(cmd.op==GPUOp.CLEAR for cmd in screen.commands)
        assert not screen.gpu.display.get(288,6)
