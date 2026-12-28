"""Exercise the actual Editor when its text pages are rented from the heap."""
import pytest

from firmware_machine import FLASH, FirmwareMachine
from shamaos.assembler import assemble
from shamaos.flashfs import FileType, ShamaFS
from shamaos.isa import SYSCALLS
from shamaos.memory_map import EDIT_BUF, EDIT_CTX
from test_firmware_execution import A, B, LEFT, RIGHT, DOWN, editor_file, action


def open_editor(source, name="large.asm", fs=None):
    if fs is None:
        fs = ShamaFS()
    fs.create_file(name, source, FileType.ASM)
    m = FirmwareMachine("files", fs)
    m.settle()
    m.event(A)
    fs.close_owner(2)
    m.load_app("editor")
    m.settle()
    assert m.regs[8] == 3 and m.regs[7] == len(source)
    return m


def test_empty_menu_cancel_new_and_confirmed_delete_release_every_page():
    m = FirmwareMachine("editor")
    m.settle()
    assert m.editor_bytes == 0
    m.event(A)
    assert m.editor_bytes == 4096
    m.event(B)
    assert m.editor_bytes == 0
    m.event(DOWN)
    m.event(A)
    m.type("T\nHLT\n")
    action(m, 3)
    m.event(A)  # cancel by default
    assert m.editor_bytes == 4096
    assert m.memory[EDIT_BUF:EDIT_BUF+4] == b"HLT\n"
    action(m, 3)
    m.event(RIGHT)
    m.event(A)
    assert m.editor_bytes == 0 and not any(m.memory[EDIT_BUF:EDIT_BUF+4096])


@pytest.mark.parametrize("length", [0, 1, 4095, 4096, 4097, 16384, 65535])
def test_transfer_reserves_only_required_pages_and_one_temporary_lookahead_byte(length):
    source = b"X" * length
    m = open_editor(source)
    assert m.editor_resizes[0] == (length+4096) & ~4095
    assert m.editor_bytes == max(4096, (length+4095) & ~4095)
    assert m.memory[EDIT_BUF:EDIT_BUF+length] == source


def test_document_growth_fails_before_any_insert_shift_then_can_retry(monkeypatch):
    original = b"A" * 4096
    m = open_editor(original)
    m.memory[EDIT_BUF + 4096] = 0x5a
    service = m.syscall

    def occupied(sid):
        if sid == SYSCALLS['SYS_EDITOR_RESIZE']:
            assert m.regs[1] == 4097
            m.regs[1:3] = [0xfffffff9, 0xffffffff]
        else:
            service(sid)

    with monkeypatch.context() as patch:
        patch.setattr(m, "syscall", occupied)
        m.type("B")
    assert m.regs[8] == 8 and m.regs[7] == 4096 and m.regs[15] == 0
    assert m.word(EDIT_CTX+20) == 0 and not m.word(EDIT_CTX+36) & 1
    assert m.memory[EDIT_BUF:EDIT_BUF+4097] == original + b"Z"
    assert m.editor_bytes == 4096
    m.event(B)
    m.type("B")
    assert m.editor_bytes == 8192
    assert m.memory[EDIT_BUF:EDIT_BUF+4097] == b"B" + original
    m.event(1, 8)
    assert m.editor_bytes == 4096
    assert m.memory[EDIT_BUF:EDIT_BUF+4096] == original
    assert not any(m.memory[EDIT_BUF+4096:EDIT_BUF+8192])


def test_short_program_can_compile_with_one_page_and_no_external_staging():
    m = editor_file("fast", True)
    m.type("LDI R1 42\nHLT\n")
    action(m, 4)
    assert m.fs.read_file("fast.BIN") == assemble("LDI R1 42\nHLT\n").to_bytes()
    assert max(m.editor_resizes) == m.editor_bytes == 4096
    assert m.assembly_requests == [(EDIT_BUF, 14, EDIT_BUF+16, 4080)]


def test_small_page_overflow_retries_from_flash_then_scrubs_the_scratch():
    # Only four bytes at the end of the first page. The HLT won't fit
    # alongside the preceding LDI. Let the first pass write a partial word.
    source = b"LDI R1 88\nHLT\n;" + b"x" * (4092-15)
    assert len(source) == 4092
    m = open_editor(source)
    m.memory[EDIT_BUF+16384] = 0x7d
    action(m, 4)
    assert len(m.assembly_requests) == 2
    assert m.assembly_requests[0] == (EDIT_BUF, 4092, EDIT_BUF+4092, 4)
    assert m.assembly_requests[1][0] >= FLASH
    assert m.fs.read_file("large.bin") == assemble("LDI R1 88\nHLT\n").to_bytes()
    assert m.memory[EDIT_BUF:EDIT_BUF+4092] == source
    assert max(m.editor_resizes) == 16384 and m.editor_bytes == 4096
    assert not any(m.memory[EDIT_BUF+4096:EDIT_BUF+16384])
    assert m.memory[EDIT_BUF+16384] == 0x7d


def test_full_output_larger_than_its_input_fits_and_releases_the_last_page():
    source = b"JMP 0\n" * 2047 + b"HLT\n"
    m = open_editor(source)
    expected = assemble(source.decode()).to_bytes()
    assert len(expected) == 16380 > len(source)
    assert m.editor_bytes == 12288
    action(m, 4)
    assert m.editor_bytes == 12288 and max(m.editor_resizes) == 16384
    assert m.fs.read_file("large.bin") == expected
    assert m.memory[EDIT_BUF:EDIT_BUF+len(source)] == source
    assert not any(m.memory[EDIT_BUF+12288:EDIT_BUF+16384])


def test_partial_second_pass_releases_pages_and_preserves_diagnostic(monkeypatch):
    source = b"LDI R1 88\nHLT\n;" + b"x" * 5040
    m = open_editor(source)
    service = m.syscall

    def partial_output(sid):
        if sid == SYSCALLS["SYS_ASSEMBLE"]:
            address, n, dest, cap = m.regs[1:5]
            assert (n, dest, cap) == (len(source), EDIT_BUF, 16380) and address >= FLASH
            assert m.editor_bytes == 16384
            assert m.word(EDIT_CTX + 36) & 1
            m.memory[dest:dest+cap] = b"p" * cap
            m.regs[1:3] = [0, 0x206]
        else:
            service(sid)

    monkeypatch.setattr(m, "syscall", partial_output)
    action(m, 4)
    assert m.regs[8] == 8 and m.word(EDIT_CTX+32) == 0x206
    assert not m.word(EDIT_CTX+36) & 1
    assert m.editor_bytes == 8192 and not m.fs.exists("large.bin")
    assert m.memory[EDIT_BUF:EDIT_BUF+len(source)] == source
    assert not any(m.memory[EDIT_BUF+8192:EDIT_BUF+16384])


@pytest.mark.parametrize("name", ["self.BIN", "self.bin", "self.Bin"])
def test_assembly_rejects_binary_source_extension_in_any_case(name):
    m = open_editor(b"HLT\n", name)
    action(m, 4)
    assert m.regs[8] == 8 and m.word(EDIT_CTX+32) == 11
    assert m.fs.read_file(name) == b"HLT\n" and len(m.fs.list_files()) == 1


def test_builtin_source_updates_its_lowercase_binary_and_keeps_other_files():
    fs = ShamaFS()
    fs.create_file("paint.bin", b"old", FileType.BIN)
    fs.create_file("paint.BIN", b"legacy", FileType.BIN)
    m = open_editor(b"HLT\n", "paint.asm", fs)
    action(m, 4)
    assert m.fs.read_file("paint.bin") == assemble("HLT").to_bytes()
    assert m.fs.read_file("paint.BIN") == b"legacy"
