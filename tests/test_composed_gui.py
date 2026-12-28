"""Compare incremental rendering with independent fresh draws on the loaded OS."""
import pytest

from shamaos.gpu import GPUCommand, GPUOp
from test_usage_and_launcher import GraphicsSession, AppCPU, firmware


UP, DOWN, LEFT, RIGHT, A, B = range(16,22)


def launch(firmware,name):
    system = GraphicsSession(firmware)
    system.switch(name)
    app = AppCPU(system)
    display = system.display
    display.commands.clear()
    app.event()
    assert display.frame_count == 1 and not display.queue
    return app, display


def event(app, display, key, *, expected=1):
    frames = display.frame_count
    display.commands.clear()
    app.event(key)
    assert display.frame_count-frames == expected
    assert not display.queue and not display.gpu.error
    if not expected:
        assert not display.commands
    return [cmd.args[3] for cmd in display.commands if cmd.op == GPUOp.DRAW_TEXT]


def glyph(value):
    return 1|(ord(value)<<8)


@pytest.mark.parametrize("name",["editor","files","miner","monitor","calculator"])
def test_one_complete_first_presentation_without_a_blank_frame(firmware,name):
    app, display = launch(firmware,name)
    operations = [cmd.op for cmd in display.commands]
    assert operations.index(GPUOp.CLEAR)<operations.index(GPUOp.SWAP_BUFFER)
    assert operations.count(GPUOp.SWAP_BUFFER)==1
    assert GPUOp.COPY_BUFFER not in operations[:operations.index(GPUOp.SWAP_BUFFER)]
    assert operations[-1]==GPUOp.FENCE
    assert any(display.gpu.display._rows[:12])
    assert all(any(display.gpu.display._rows[y:y+7]) for y in (144,156,168))


def test_editor_menus_keep_the_content_plane_and_execute_empty_edits_without_a_repaint(firmware):
    app, screen = launch(firmware,"editor")
    before = screen.gpu.display.packed()
    event(app,screen,UP,expected=0)
    assert event(app,screen,DOWN)==[4]
    assert screen.gpu.presented_rows==7
    event(app,screen,UP)
    assert screen.gpu.display.packed()==before
    event(app,screen,A)
    event(app,screen,glyph("X"))
    event(app,screen,glyph("\r"))
    event(app,screen,glyph("Z"))
    event(app,screen,B)
    old=screen.gpu.display._rows[:]
    assert event(app,screen,DOWN)==[4]
    assert old[11:]==screen.gpu.display._rows[11:]
    assert screen.gpu.presented_rows==7


def test_file_selection_and_cancel_preserve_the_directory_and_static_hints(firmware):
    app,screen=launch(firmware,"files")
    before=screen.gpu.display._rows[:]
    assert screen.lines[96].strip()=="UP/DOWN SELECT  B PARENT/EXIT"
    assert screen.lines[108].strip()=="KEYBOARD N FOLDER  R RENAME"
    event(app,screen,UP,expected=0)
    assert event(app,screen,DOWN)==[48,60]
    assert screen.gpu.presented_rows==14
    assert before[:48]==screen.gpu.display._rows[:48] and before[67:]==screen.gpu.display._rows[67:]
    event(app,screen,UP)
    assert before==screen.gpu.display._rows
    event(app,screen,RIGHT)
    assert screen.gpu.presented_rows<=49
    prior=screen.gpu.display._rows[:]
    assert event(app,screen,DOWN)==[4]
    assert screen.gpu.presented_rows==7 and prior[11:]==screen.gpu.display._rows[11:]
    event(app,screen,DOWN,expected=0)
    event(app,screen,UP)
    event(app,screen,B)
    assert before==screen.gpu.display._rows
    event(app,screen,glyph("r"))
    rename=screen.gpu.display._rows[:]
    event(app,screen,glyph("a"))
    assert 0<screen.gpu.presented_rows<=7
    event(app,screen,glyph("\b"))
    assert rename==screen.gpu.display._rows


def test_settings_never_blinks_the_preview_when_only_the_selection_moves(firmware):
    app,screen=launch(firmware,"settings")
    before=screen.gpu.display._rows[:]
    event(app,screen,UP,expected=0)
    assert event(app,screen,DOWN)==[4]
    assert not any(cmd.op==GPUOp.SET_CURSOR for cmd in screen.commands)
    assert screen.gpu.presented_rows==7 and before[11:]==screen.gpu.display._rows[11:]
    event(app,screen,LEFT,expected=0)


def test_full_and_partial_graphics_requests_never_lose_a_finished_screen(firmware):
    system=GraphicsSession(firmware)
    system.switch("files")
    scr=system.display
    system.service("SYS_UI_FILE_LIST",0,0)
    old=scr.gpu.display.packed()
    frames=scr.frame_count
    # Prepare a different base view but leave the current lamps untouched.
    assert system.service("SYS_UI_FILE_LIST",512,1,0)==(0,1)
    assert scr.frame_count==frames and scr.gpu.display.packed()==old
    system.service("SYS_GPU_SUBMIT",int(GPUOp.SWAP_BUFFER))
    system.service("SYS_GPU_FENCE")
    assert scr.frame_count==frames+1 and scr.gpu.display.packed()!=old
    # STATUSBAR has no selector argument and ignores an old 512 in r1.
    system.service("SYS_UI_STATUSBAR",512)
    assert scr.frame_count==frames+2


def test_nonoverlapping_miner_bands_do_not_leave_target_digits_or_erase_controls(firmware):
    app, screen = launch(firmware, "miner")
    rows = list(screen.gpu.display._rows)
    assert event(app,screen,glyph("H")) == [28,48,64,80,96,112]
    assert screen.gpu.display._rows[103:112] == [0]*9
    assert screen.gpu.display._rows[119:140] == [0]*21
    assert screen.gpu.display._rows[:28]==rows[:28]
    assert screen.gpu.display._rows[144:]==rows[144:]
    event(app,screen,glyph("\x1b"))
    assert screen.gpu.display._rows==rows
    event(app,screen,LEFT)
    assert screen.lines[64].strip().startswith("EMPTY")
    event(app,screen,DOWN)
    assert screen.gpu.display._rows==rows


def test_cursor_and_canvas_survive_single_paint_swap(firmware):
    app, screen = launch(firmware, "paint")
    event(app,screen,A)
    assert all(c.op!=GPUOp.SET_CURSOR for c in screen.commands)
    assert screen.gpu.front.get(160,90)
    screen.commands.clear()
    app.event(RIGHT)
    assert [c.op for c in screen.commands]==[GPUOp.SET_CURSOR,GPUOp.PUSH_DIRTY,GPUOp.FENCE]
    assert screen.gpu.front.get(160,90) and screen.gpu.cursor[:2]==(161,90)
    event(app,screen,B)
    assert screen.gpu.front.get(160,90) and not screen.gpu.front.get(161,90)


def test_first_editor_key_and_reflow_start_with_a_synchronized_back_plane(firmware):
    app, screen = launch(firmware, "editor")
    event(app, screen, A)
    event(app, screen, glyph("Z"))
    event(app, screen, glyph("\r"))
    gpu = screen.gpu
    assert gpu.front.packed() == gpu.back.packed()
    for code in (glyph("A"), glyph("B"), LEFT, glyph("C"), glyph("\r"), glyph("\b"), RIGHT):
        screen.commands.clear()
        app.event(code)
        ops = [command.op for command in screen.commands]
        assert ops.count(GPUOp.SWAP_BUFFER) + ops.count(GPUOp.PUSH_DIRTY) == 1
        assert ops[-1] == GPUOp.FENCE and not screen.queue and not gpu.error
        assert gpu.front.packed() == gpu.back.packed()
        if GPUOp.SWAP_BUFFER in ops:
            assert ops[-3:] == [GPUOp.SWAP_BUFFER, GPUOp.COPY_BUFFER, GPUOp.FENCE]
            assert ops.count(GPUOp.COPY_BUFFER) == 1
        else:
            assert GPUOp.PUSH_DIRTY in ops and GPUOp.COPY_BUFFER not in ops


def test_trap_fence_is_register_only_and_serializes_prior_work_even_on_wrap(firmware):
    system = GraphicsSession(firmware)
    screen = system.display
    screen.gpu.fence_count = 0xfffffffe
    screen.queue.extend([GPUCommand(GPUOp.FENCE), GPUCommand(GPUOp.SET_PIXEL, (43, 19))])
    preserved = (7, 8, 9, 10)
    frame = bytes(range(64))
    system.memory[0x2000:0x2040] = frame
    assert system.service("SYS_GPU_FENCE", 1, 2, *preserved) == (0, 0)
    assert tuple(system.regs[3:7]) == preserved
    assert not screen.queue and screen.gpu.back.get(43, 19)
    assert screen.gpu.fence_count == 0
    screen.fault = True
    assert system.service("SYS_GPU_FENCE") == (0xfffffff6, 0xffffffff)
    assert not screen.queue and screen.gpu.fence_count == 0
    assert system.memory[0x2000:0x2040] == frame
