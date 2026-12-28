"""Switch a drawing app back to the real flash supervisor with live GPU state."""
import pytest

from shamaos.gpu import GPUOp
from shamaos.assembler import assemble
from test_flash_supervisor import System, GPU, Launch, firmware
from test_flash_gui import Screen


class GraphicsSession(System):
    def __init__(self, image):
        self.display = Screen()
        super().__init__(image)
        self.boot()

    def read_memory(self, addr, size):
        if GPU <= addr < GPU + 4096:
            return self.display.read_memory(addr, size)
        return super().read_memory(addr, size)

    def write_memory(self, addr, size, value):
        if GPU <= addr < GPU + 4096:
            self.display.write_memory(addr, size, value & ((1 << (8*size))-1))
        else:
            super().write_memory(addr, size, value)


@pytest.mark.parametrize("home", [False, True])
def test_program_cannot_leave_desktop_clipped_or_covered(firmware, home):
    session = GraphicsSession(firmware)
    gpu = session.display.gpu
    session.service("SYS_UI_REDRAW", 1)
    original = gpu.display.packed()
    assert any(original)
    session.memory[0x14000:0x14004] = assemble("HLT").to_bytes()
    with pytest.raises(Launch):
        session.service("SYS_RUN_BUFFER", 0x14000, 4)
    session.write_memory(GPU+96,4,0x1f)
    assert session.read_memory(GPU+96,4) == 0x1f
    for op, args in [(GPUOp.SET_COLOR, (0,)), (GPUOp.SET_CLIP, (0,0,0,0)),
                     (GPUOp.SET_CURSOR, (35,11,3)), (GPUOp.NOTICE, (1,))]:
        assert session.service("SYS_GPU_SUBMIT", op, *args) == (0,0)
    if home:
        session.stopped = True
        session.controls.append(0x16)
    with pytest.raises(Launch):
        session.service(0x1001 if home else "SYS_EXIT")
    assert not session.display.queue
    assert gpu.clip == (0,0,319,179)
    assert gpu.cursor == (0,0,0) and gpu.notice_code == 0
    assert gpu.color == 1 and gpu.font == 0 and gpu.sprite_page == 0
    session.service("SYS_UI_REDRAW", 1)
    assert gpu.display.packed() == original
