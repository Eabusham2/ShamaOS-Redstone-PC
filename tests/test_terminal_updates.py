"""Real RAM command lists and per-character rendering through the linked supervisor."""
import pytest

from shamaos.font5x7 import glyph_rows
from shamaos.gpu import GPUOp
from shamaos.isa import SYSCALLS
from shamaos.memory_map import TERMINAL_BUF, TERMINAL_WORKSPACE_BYTES
from firmware_machine import FirmwareMachine
from test_flash_supervisor import firmware
from test_usage_and_launcher import GraphicsSession, AppCPU


@pytest.mark.parametrize(("token","app"),[
    ("ls",2),("Rm",2),("mV",2),("CaT",2),("Run",2),("EDIT",1),
    ("MEM",4),("Gpu",4),("FlAsH",4),("Miner",3),("paint",7),("CALC",6),
])
def test_all_original_destinations(token,app):
    term = FirmwareMachine("terminal")
    term.settle()
    term.type(token)
    term.event(1,13)
    assert term.pending_app == app


def test_shared_batch_repaints_only_the_edited_character_and_erases_cleanly(firmware):
    class Terminal(GraphicsSession):
        def service(self, name, *args):
            if name == SYSCALLS["SYS_GPU_BATCH"]:
                self.batches.append(args[:2])
            return super().service(name,*args)
    os = Terminal(firmware)
    os.batches = []
    end = TERMINAL_BUF+TERMINAL_WORKSPACE_BYTES
    os.memory[end:end+4] = b"safe"
    os.switch("terminal")
    app = AppCPU(os)
    app.event()
    gpu = os.display.gpu
    empty = tuple(gpu.display._rows)
    os.display.commands.clear()

    def key(byte):
        app.event(1 | byte << 8)

    def visible(text):
        expected = list(empty)
        for n, char in enumerate(text):
            for y, bits in enumerate(glyph_rows(ord(char))):
                for x in range(5):
                    if bits & (16 >> x):
                        expected[48+y] |= 1 << (4+6*n+x)
        assert tuple(gpu.display._rows) == tuple(expected)
        assert os.memory[end:end+4] == b"safe"

    key(ord('a'))
    visible('A')
    assert gpu.presented_rows<=7
    assert os.batches == [(TERMINAL_BUF+32,3)]
    assert [c.op for c in os.display.commands] == [
        GPUOp.COPY_BUFFER,GPUOp.DRAW_CHAR,GPUOp.SWAP_BUFFER,GPUOp.FENCE]
    key(32)
    visible('A ')
    assert len(os.batches)==1
    key(ord('c'))
    visible('A C')
    key(8)
    visible('A ')
    assert os.batches[-1] == (TERMINAL_BUF+32,5)
    assert gpu.color == 1 and gpu.presented_rows<=7
    key(8)
    key(8)
    visible('')
    assert len(os.batches)==4
    os.switch('desktop')
    assert os.memory[TERMINAL_BUF:end] == bytes(TERMINAL_WORKSPACE_BYTES)
    assert os.memory[end:end+4] == b"safe"


def test_long_input_punctuation_rejection_and_reset_are_not_hash_aliases():
    terminal = FirmwareMachine("terminal")
    terminal.settle()
    terminal.type("!dit")
    terminal.event(1,13)
    assert terminal.pending_app is None and terminal.regs[9]==1
    terminal.type("p"*32)
    assert terminal.regs[8]==31 and terminal.regs[9]==0
    assert terminal.memory[TERMINAL_BUF:TERMINAL_BUF+31]==b"P"*31
    terminal.event(1,13)
    assert terminal.pending_app is None and terminal.regs[9]==1
    terminal.type("cLeAr")
    terminal.event(1,13)
    assert terminal.regs[8]==terminal.regs[9]==0
    terminal.type("rux")
    terminal.event(1,8)
    terminal.type("n")
    terminal.event(1,13)
    assert terminal.pending_app==2
