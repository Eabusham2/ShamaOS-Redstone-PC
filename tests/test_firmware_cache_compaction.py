"""Behavioral boundaries for the smaller Editor and Files executables."""
import pytest

from firmware_machine import FirmwareMachine, GPU
from shamaos.flashfs import FileType, ShamaFS
from shamaos.font5x7 import glyph_rows
from shamaos.gpu import GPUCommand, GPUOp, GPUReference
from shamaos.isa import SYSCALLS
from shamaos.memory_map import EDIT_BUF, EDIT_CTX


A, B, UP, DOWN, LEFT, RIGHT = 0x14, 0x15, 0x10, 0x11, 0x12, 0x13
NAME_EDIT = 0x2430


class DeferredTextMachine(FirmwareMachine):
    """Defer text reads to the next VRAM grant or fence, as in shama_gpu."""

    def __init__(self, app, fs=None):
        self.text_pending = []
        self.present_pending = False
        self.frames = self.fences = self.staging_stalls = 0
        super().__init__(app, fs)

    def retire_text(self):
        for offset, data in self.text_pending:
            assert self.gpu[offset:offset + len(data)] == data
        self.text_pending.clear()

    def write_memory(self, addr, size, value):
        if addr < GPU + 0x500 and addr + size > GPU + 0x400:
            # The direct window stalls until the raster engine and FIFO
            # are idle. Verify every prior payload before granting the store.
            if self.text_pending:
                self.staging_stalls += 1
                self.retire_text()
        super().write_memory(addr, size, value)
        if addr == GPU + 40 and value:
            op, args, data = self.draws[-1]
            if op in (GPUOp.SWAP_BUFFER, GPUOp.PUSH_DIRTY):
                assert not self.present_pending, "second presentation without a fence"
                self.present_pending = True
                self.frames += 1
            elif op == GPUOp.DRAW_TEXT:
                assert not self.present_pending
                assert len(data) == args[1] and args[1] > 0
                self.text_pending.append((0x400 + args[0], data))
            elif self.present_pending:
                assert op == GPUOp.COPY_BUFFER, "only the post-swap mirror may follow a presentation"

    def syscall(self, sid):
        if sid == SYSCALLS["SYS_GPU_FENCE"]:
            self.retire_text()
            assert self.present_pending
            self.present_pending = False
            self.fences += 1
        super().syscall(sid)

    def settle(self, limit=400000):
        super().settle(limit)
        assert not self.text_pending and not self.present_pending
        assert self.frames == self.fences
        assert not self.call_stack and not self.data_stack


def _action(machine, index):
    machine.event(B)
    for _ in range(index):
        machine.event(DOWN)
    machine.event(A)


@pytest.mark.parametrize("length", [1, 2, 3, 4, 39])
@pytest.mark.parametrize("program", [False, True])
def test_editor_extension_keeps_unaligned_names_and_full_name_capacity(length, program):
    machine = FirmwareMachine("editor")
    machine.settle()
    if program:
        machine.event(DOWN)
    machine.event(A)
    machine.memory[NAME_EDIT + 44] = 0xa5
    name = "n" * length
    machine.type(name)
    machine.event(1, 13)
    expected = name + (".ASM" if program else ".TXT")
    assert machine.regs[8] == 3
    assert machine.fs.stat(expected).file_type == (FileType.ASM if program else FileType.TXT)
    assert machine.cstring(NAME_EDIT) == expected
    assert machine.regs[6] == len(expected)
    assert machine.memory[NAME_EDIT + 44] == 0xa5


@pytest.mark.parametrize("new_action", [6, 7])
def test_editor_failed_save_before_new_document_retains_old_type_and_mode(monkeypatch, new_action):
    machine = FirmwareMachine("editor")
    machine.settle()
    machine.event(A)
    machine.type("original")
    machine.event(1, 13)
    machine.type("saved")
    machine.event(A)
    machine.type(" dirty")

    def reject_write(*args, **kwargs):
        raise OSError("injected full filesystem")

    monkeypatch.setattr(machine.fs, "write_handle", reject_write)
    _action(machine, new_action)
    assert machine.regs[8] == 8
    assert machine.regs[11] == int(FileType.TXT)
    assert machine.word(EDIT_CTX + 40) == 4
    assert machine.word(EDIT_CTX + 20) == 1
    assert machine.fs.read_file("original.TXT") == b"saved"
    assert bytes(machine.memory[EDIT_BUF:EDIT_BUF + machine.regs[7]]) == b"saved dirty"
    machine.event(B)
    assert machine.regs[8] == 4 and machine.regs[9] == new_action


def test_editor_shared_rendering_preserves_fences_rows_and_caller_state():
    machine = DeferredTextMachine("editor")
    machine.settle()
    machine.event(A)
    machine.type("rows")
    machine.event(1, 13)
    machine.type("first\n\tsecond\n" + "long" * 14 + "\nlast")
    for event in (UP, UP, LEFT, RIGHT, DOWN):
        machine.event(event)
    machine.event(A)
    _action(machine, 2)
    machine.type("renamed")
    machine.event(1, 13)
    assert machine.fs.read_file("renamed.TXT") == b"first\n\tsecond\n" + b"long" * 14 + b"\nlast"
    assert machine.frames > 30
    assert any(op == 0x0c and b" second" in data for op, args, data in machine.draws)


def test_files_shared_rendering_preserves_fences_in_every_display_mode():
    fs = ShamaFS()
    fs.create_file("docs", file_type=FileType.DIR)
    fs.create_file("docs/readme.txt", b"one\n\ttwo\r\n\n" + b"x" * 60 + b"\nfive\nsix\nseven\neight\nnine", FileType.TXT)
    machine = DeferredTextMachine("files", fs)
    machine.settle()
    machine.event(A)  # enter docs
    machine.event(A)  # open the text viewer
    machine.event(DOWN)
    machine.event(UP)
    machine.event(B)
    machine.event(1, ord("r"))
    machine.type("renamed.txt")
    machine.event(1, 13)
    machine.event(RIGHT)
    machine.event(A)  # Cancel remains the initial deletion choice.
    machine.event(1, ord("n"))
    machine.type("empty")
    machine.event(1, 13)
    assert fs.exists("docs/renamed.txt")
    assert fs.stat("docs/empty").file_type == FileType.DIR
    machine.event(1, ord("e"))
    machine.event(A)  # enter an empty folder, including its empty-state text
    assert any(op == 0x0c and b"EMPTY FOLDER" in data for op, args, data in machine.draws)
    machine.event(B)
    machine.event(B)
    machine.event(RIGHT)
    machine.event(RIGHT)
    machine.event(A)  # A nonempty folder reports an error and keeps its contents.
    assert machine.regs[9] == 4 and fs.exists("docs/renamed.txt")
    machine.event(B)
    assert machine.frames > 30
    prepared = sum(view == SYSCALLS["SYS_UI_FILE_LIST"] and args[0] & 512 != 0
                   for view, args in machine.views)
    assert 0 < prepared < machine.frames  # Single glyphs can skip the entire view.
    assert machine.staging_stalls > 0


class PresentedEditor(DeferredTextMachine):
    """Retain the displayed glyphs across incremental edits and cursor moves."""

    def __init__(self):
        super().__init__("editor")
        self.panel = GPUReference()

    def syscall(self, sid):
        if sid == SYSCALLS["SYS_UI_EDITOR_VIEW"]:
            # The supervisor clears an entire view on a mode change. Its
            # separate title and meter bands lie outside the document area.
            self.panel = GPUReference()
        super().syscall(sid)

    def write_memory(self, addr, size, value):
        super().write_memory(addr, size, value)
        if addr == GPU + 40 and value:
            op, args, text = self.draws[-1]
            if op == GPUOp.DRAW_TEXT:
                self.panel.write_text(text, args[0])
            self.panel.execute(GPUCommand(GPUOp(op), tuple(args)))
            assert not self.panel.error


def _visible_program(source):
    machine = PresentedEditor()
    machine.settle()
    machine.event(DOWN)
    machine.event(A)
    machine.type("Z")
    machine.event(1,13)
    machine.type(source[:-1])
    machine.draws.clear()
    machine.type(source[-1])
    return machine


def _shown(machine):
    # Decode the pixels rather than requiring new draw calls for old text.
    glyphs = {tuple(glyph_rows(c)): c for c in range(32, 127)}
    panel = machine.panel.display
    cursor = (machine.word(EDIT_CTX+52), machine.word(EDIT_CTX+56), 1)
    assert machine.panel.cursor == cursor
    visible = []
    for y in range(56, 136, 10):
        line = bytearray()
        for x in range(4, 292, 6):
            shape = tuple(sum(panel.get(x+dx, y+dy) << (4-dx) for dx in range(5))
                          for dy in range(7))
            line.append(glyphs[shape])
        if line.rstrip():
            visible.append((y, bytes(line.rstrip())))
    return visible


def test_final_newline_preserves_the_program_and_advances_the_cursor():
    m = _visible_program("LDI R1 42\nHLT\n")
    assert _shown(m)==[(56,b"LDI R1 42"),(66,b"HLT")]
    assert (m.word(EDIT_CTX+52),m.word(EDIT_CTX+56))==(3,83)
    assert m.word(EDIT_CTX+28)==0 and m.word(EDIT_CTX+24)==14
    m.event(A)
    assert m.fs.read_file("Z.ASM")==b"LDI R1 42\nHLT\n"


@pytest.mark.parametrize("count", [47,48,49,95,96,97])
def test_exact_wrap_and_newline_share_one_row_boundary(count):
    m = _visible_program("K"*count+"\nB")
    rows = (count+47)//48
    assert _shown(m)==[(56+10*i,b"K"*min(48,count-i*48)) for i in range(rows)]+[(56+rows*10,b"B")]
    assert (m.word(EDIT_CTX+52),m.word(EDIT_CTX+56))==(9,63+rows*10)


@pytest.mark.parametrize("keyboard",[False,True])
def test_top_and_bottom_scroll_limits_keep_all_eight_rows(keyboard):
    m = _visible_program("A\nB\nC\nD\nE\nF\nG\nH\nI")
    assert _shown(m)==[(56+10*i,bytes([66+i])) for i in range(8)]
    assert m.word(EDIT_CTX+28)==2
    assert m.word(EDIT_CTX+56)==133
    def nav(direction):
        m.draws.clear()
        if keyboard: m.event(1,0x80+direction-UP)
        else: m.event(direction)
    for _ in range(8): nav(UP)
    assert m.word(EDIT_CTX+28)==0 and m.word(EDIT_CTX+24)==1
    assert _shown(m)[0]==(56,b"A")
    nav(LEFT)
    assert m.word(EDIT_CTX+52)==3
    nav(RIGHT)
    for _ in range(8): nav(DOWN)
    assert m.word(EDIT_CTX+24)==17 and m.word(EDIT_CTX+56)==133


def test_last_byte_of_full_source_keeps_a_complete_bounded_view():
    m = _visible_program("A")
    data = b"K"*65535
    m.memory[EDIT_BUF:EDIT_BUF+len(data)]=data
    m.regs[7]=len(data)
    m.regs[15]=len(data)-1
    m.draws.clear()
    m.event(RIGHT)
    assert m.word(EDIT_CTX+24)==len(data)
    assert m.word(EDIT_CTX+28)==len(data)-8*48
    assert _shown(m)==[(56+y*10,b"K"*48) for y in range(8)]
    assert (m.word(EDIT_CTX+52),m.word(EDIT_CTX+56))==(291,133)


def test_visible_caret_never_inverts_a_letter_in_either_neighboring_row():
    m = _visible_program("ABC\nDEF")
    glyphs = {(4+6*col+x,56+10*row+y) for row in range(8) for col in range(48)
              for x in range(5) for y in range(7)}
    for action in [LEFT]*7+[RIGHT]*7+[UP,DOWN]:
        m.event(action)
        x,y = m.word(EDIT_CTX+52),m.word(EDIT_CTX+56)
        cursor = {(x+offset,y) for offset in range(-2,3)} | {(x,y+offset) for offset in range(-2,3)}
        assert not cursor.intersection(glyphs)
        assert all(0<=u<320 and 51<=v<140 for u,v in cursor)


def test_append_tab_cursor_and_newline_update_only_affected_pixels():
    m = _visible_program("ABC")
    assert _shown(m) == [(56, b"ABC")]
    assert [op for op, _, _ in m.draws] == [0x0b, 0x12, 0x14, 0x13]
    assert m.draws[0][1][:3] == [ord("C"), 16, 56]
    assert 0 < m.panel.presented_rows <= 12
    m.views.clear()
    m.type("\tX")
    assert _shown(m) == [(56, b"ABC X")]
    body = m.panel.front.packed()
    for code,key in ((LEFT,0),(RIGHT,0),(1,13)):
        m.draws.clear()
        m.event(code, key)
        assert m.panel.front.packed() == body
        assert [op for op, _, _ in m.draws] == [0x12, 0x15]
        assert 0 < m.panel.presented_rows <= 10
    assert m.panel.cursor == (3, 73, 1)
    assert not m.views


def test_mid_line_reflow_preserves_static_bands_and_wipes_old_tail():
    m = _visible_program("ABC\nDEF")
    m.views.clear()
    for x,y in ((123, 5), (11, 44), (150, 157)):
        m.panel.front.set(x, y)
        m.panel.back.set(x, y)  # Mirror the same stationary GUI bands on both planes.
    header = m.panel.front._rows[:56]
    footer = m.panel.front._rows[136:]
    m.event(LEFT)
    m.type("X")
    assert _shown(m) == [(56,b"ABC"), (66,b"DEXF")]
    m.event(1,8)
    m.event(1,127)
    assert _shown(m) == [(56,b"ABC"), (66,b"DE")]
    assert m.panel.front._rows[:56] == header
    assert m.panel.front._rows[136:] == footer
    assert m.panel.presented_rows == 80
    assert not m.views


def test_filename_glyph_erasure_and_color_recovery_without_base_view_calls():
    m = PresentedEditor()
    m.settle()
    m.event(A)
    m.views.clear()
    m.type("AB")
    before = m.panel.front.packed()
    m.type("C")
    assert m.panel.front.packed() != before
    m.event(1,8)
    assert m.panel.front.packed() == before
    assert m.panel.color == 1 and m.panel.presented_rows <= 7
    assert not m.views
    m.type("X\n")
    assert m.fs.exists("ABX.TXT")
    m.type("C")
    assert _shown(m) == [(56,b"C")]
