"""Behavioral boundaries for the smaller Editor and Files executables."""
import pytest

from firmware_machine import FirmwareMachine, GPU
from shamaos.flashfs import FileType, ShamaFS
from shamaos.isa import SYSCALLS
from shamaos.memory_map import EDIT_BUF, EDIT_CTX


A, B, UP, DOWN, LEFT, RIGHT = 0x14, 0x15, 0x10, 0x11, 0x12, 0x13
NAME_EDIT = 0x2430


class DeferredTextMachine(FirmwareMachine):
    """Keep submitted text busy until a fence, as an asynchronous GPU can."""

    def __init__(self, app, fs=None):
        self.text_pending = False
        self.frame_depth = 0
        self.frames = 0
        super().__init__(app, fs)

    def write_memory(self, addr, size, value):
        if addr < GPU + 0x500 and addr + size > GPU + 0x4a0:
            assert not self.text_pending, "text scratch changed before its fence"
        super().write_memory(addr, size, value)
        if addr == GPU + 40 and value:
            op = self.read_memory(GPU + 4, 4)
            if op == 0x13:
                assert self.frame_depth == 0, "nested text frame"
                self.frame_depth = 1
                self.frames += 1
            elif op == 0x14:
                assert self.frame_depth == 1, "end without a text frame"
                self.frame_depth = 0
            elif op == 0x0c:
                assert self.frame_depth == 1, "text submitted outside its frame"
                self.text_pending = True

    def syscall(self, sid):
        if sid == SYSCALLS["SYS_GPU_FENCE"]:
            self.text_pending = False
        super().syscall(sid)

    def settle(self, limit=400000):
        super().settle(limit)
        assert not self.text_pending
        assert self.frame_depth == 0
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
    assert machine.frames == sum(view == SYSCALLS["SYS_UI_FILE_LIST"] for view, _ in machine.views)


def _visible_program(source):
    machine = DeferredTextMachine("editor")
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
    return [(args[3],text) for op,args,text in machine.draws if op==0xc and args[3]>=56]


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
