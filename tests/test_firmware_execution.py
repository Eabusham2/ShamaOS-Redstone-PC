from pathlib import Path
import pytest
from firmware_machine import FLASH,FirmwareMachine,ROOT
from shamaos.flashfs import FileType,ShamaFS
from shamaos.assembler import assemble
from shamaos.memory_map import EDIT_BUF, EDIT_CTX, EDIT_NAME, RUN_STAGING
from shamaos.machine_spec import RAM_BYTES, CACHE_BYTES

A,B,UP,DOWN,LEFT,RIGHT=0x14,0x15,0x10,0x11,0x12,0x13


def editor_file(name='notes', program=False):
    m=FirmwareMachine('editor');m.settle()
    if program:m.event(DOWN)
    m.event(A);m.type(name);m.event(1,13)
    assert m.regs[8]==3
    return m


def action(m,index):
    m.event(B)
    for _ in range(index):m.event(DOWN)
    assert m.views[-1][1][1]==index
    m.event(A)


def test_editor_inserts_deletes_moves_between_lines_and_saves_exact_bytes():
    m=editor_file();m.type('ABC');m.event(LEFT);m.event(LEFT);m.type('x')
    assert bytes(m.memory[EDIT_BUF:(EDIT_BUF+4)])==b'AxBC'
    m.event(1,8);m.event(1,127)
    assert bytes(m.memory[EDIT_BUF:(EDIT_BUF+2)])==b'AC'
    m.type('\n');m.event(A)
    assert m.fs.read_file('notes.TXT')==b'A\nC'
    assert m.word(EDIT_CTX+8)==3
    assert m.word(EDIT_CTX+20)==0
    assert m.word(EDIT_CTX+36)%2==0


def test_editor_filename_extension_assemble_and_run_and_last_good_binary():
    m=editor_file('hello',True);m.type('LDI r1 42\nHLT\n')
    action(m,4)
    good=assemble('LDI r1 42\nHLT\n').to_bytes()
    assert m.fs.read_file('hello.BIN')==good
    assert not m.fs.exists('hello.ABIN')
    # An unknown mnemonic after a good save must not replace the executable.
    m.type('BROKEN\n');action(m,4)
    assert m.regs[8]==8
    assert m.fs.read_file('hello.BIN')==good
    assert m.word(EDIT_CTX+32)!=0


@pytest.mark.parametrize('length', [49149, 49152, 49153, 65535])
@pytest.mark.parametrize('run', [False, True])
def test_editor_reuses_source_tail_without_reducing_full_source_capacity(length, run):
    # Long comments exercise the complete supported source extent without
    # requiring a larger executable. Test both sides of the alignment boundary
    # and the largest editable source through the actual shipped firmware.
    source = (';' + 'x' * (length - 6) + '\nHLT\n').encode()
    assert len(source) == length
    fs = ShamaFS()
    fs.create_file('large.asm', source, FileType.ASM)
    machine = FirmwareMachine('files', fs)
    machine.settle()
    machine.event(A)
    machine.load_app('editor')
    machine.settle()
    action(machine, 5 if run else 4)
    src, size, dst, capacity = machine.assembly_requests[-1]
    extent = FLASH + fs.stat('large.asm').start_block * fs.block_size
    assert (src, size, capacity) == (EDIT_BUF if length <= 49152 else extent, length, 16380)
    expected_dst = (EDIT_BUF + length + 3) & ~3 if length <= 49152 else EDIT_BUF
    assert dst == expected_dst == machine.word(EDIT_CTX+64)
    assert EDIT_BUF <= dst <= EDIT_BUF + 65536 - capacity
    assert fs.read_file('large.asm') == source
    if not run:
        assert bytes(machine.memory[EDIT_BUF:EDIT_BUF + size]) == source
    assert fs.read_file('large.BIN') == assemble('HLT\n').to_bytes()
    if run:
        assert machine.pending_binary == assemble('HLT\n').to_bytes()
    assert len(machine.memory) == RAM_BYTES


@pytest.mark.parametrize('length', [49152, 49153, 65535])
def test_editor_saves_full_16380_byte_binary_without_reducing_source(length):
    body = b'NOP\n' * 4094 + b'HLT\n'
    source = b';' + b'x' * (length - len(body) - 2) + b'\n' + body
    fs = ShamaFS()
    fs.create_file('full.asm', source, FileType.ASM)
    machine = FirmwareMachine('files', fs)
    machine.settle(); machine.event(A)
    machine.load_app('editor'); machine.settle()
    machine.memory[EDIT_BUF+65535] = 0xa5
    action(machine, 4)
    assert machine.memory[EDIT_BUF+65535] == 0xa5
    assert machine.regs[8] == 3
    assert fs.read_file('full.asm') == source
    binary = assemble(source.decode()).to_bytes()
    assert len(binary) == 16380 > CACHE_BYTES
    assert fs.read_file('full.BIN') == binary
    src, size, dst, capacity = machine.assembly_requests[-1]
    extent = FLASH + fs.stat('full.asm').start_block * fs.block_size
    assert src == (EDIT_BUF if length <= 49152 else extent)
    assert size == length and capacity == 16380
    assert bytes(machine.memory[EDIT_BUF:EDIT_BUF+size]) == source
    if length <= 49152:
        assert bytes(machine.memory[dst:dst+len(binary)]) == binary
    assert dst+len(binary) <= RAM_BYTES and len(machine.memory) == RAM_BYTES


def test_assembly_output_over_capacity_preserves_the_last_saved_binary():
    source = b'NOP\n' * 4096
    good = assemble('HLT\n').to_bytes()
    fs = ShamaFS()
    fs.create_file('full.asm', source, FileType.ASM)
    fs.create_file('full.BIN', good, FileType.BIN)
    machine = FirmwareMachine('files', fs)
    machine.settle(); machine.event(A)
    machine.load_app('editor'); machine.settle()
    action(machine, 4)
    assert machine.regs[8] == 8 and machine.word(EDIT_CTX+32) != 0
    assert fs.read_file('full.asm') == source
    assert fs.read_file('full.BIN') == good
    assert len(machine.memory) == RAM_BYTES


def test_files_binary_launch_leaves_ram_staging_untouched():
    binary = assemble('LDI r1 42\nHLT\n').to_bytes()
    fs = ShamaFS()
    fs.create_file('run.bin', binary, FileType.BIN)
    machine = FirmwareMachine('files', fs)
    machine.memory[EDIT_BUF:] = b'\xa5' * (RAM_BYTES - EDIT_BUF)
    machine.settle()
    machine.event(A)
    assert machine.pending_binary == binary
    assert machine.memory[EDIT_BUF:] == b'\xa5' * (RAM_BYTES - EDIT_BUF)


def test_delete_initially_selects_cancel_then_requires_selecting_delete():
    m=editor_file();m.type('keep');m.event(A)
    action(m,3);assert m.regs[9]==0
    m.event(A)
    assert m.fs.read_file('notes.TXT')==b'keep'
    action(m,3);m.event(RIGHT);m.event(A)
    assert not m.fs.exists('notes.TXT')


def test_newline_at_source_capacity_is_rejected_without_overrun():
    m=editor_file()
    m.regs[7]=m.regs[15]=65535
    m.memory[(EDIT_BUF+65535)]=0xa5
    m.event(1,13)
    assert m.regs[7]==65535 and m.memory[(EDIT_BUF+65535)]==0xa5
    assert m.regs[8]==8


def test_editor_save_as_rename_and_cancel_new_preserve_prior_document():
    m=editor_file('original');m.type('content\n');m.event(A)
    action(m,1);m.type('copy');m.event(1,13)
    assert m.fs.read_file('original.TXT')==b'content\n'
    assert m.fs.read_file('copy.TXT')==b'content\n'
    action(m,2);m.type('renamed');m.event(1,13)
    assert m.fs.read_file('renamed.TXT')==b'content\n' and not m.fs.exists('copy.TXT')
    action(m,7);m.event(B)  # cancel New Program, returning to the TXT document
    assert m.regs[11]==int(FileType.TXT) and m.regs[8]==3
    m.type('kept');m.event(A)
    assert m.fs.read_file('renamed.TXT')==b'content\nkept'


@pytest.mark.parametrize('filename',['editor.asm','files.asm','miner.asm','desktop.asm','calculator.asm','monitor.asm','paint.asm','settings.asm','terminal.asm'])
def test_files_to_editor_preserves_all_shipped_source_and_transfers_owned_handle(filename):
    source=(ROOT/'src/shamaos/firmware'/filename).read_bytes()
    if filename in ('editor.asm','files.asm','miner.asm'):
        assert len(source)>4096
    fs=ShamaFS();fs.create_file('editor.asm',source,FileType.ASM)
    m=FirmwareMachine('files',fs);m.settle();m.event(A)
    assert m.pending_app==1
    assert m.word((EDIT_CTX+8))==len(source)
    assert not any(m.memory[EDIT_BUF:EDIT_BUF+len(source)])
    handle=m.word(EDIT_CTX)
    assert fs.read_handle(handle,len(source),owner=1)==source
    fs.close_owner(2)
    m.load_app('editor');m.settle();m.type(';');m.event(A)
    assert fs.read_file('editor.asm')==b';'+source


def test_files_rejects_oversized_source_without_truncating_or_opening_editor():
    data=b'N'*65536
    fs=ShamaFS();fs.create_file('large.asm',data,FileType.ASM)
    m=FirmwareMachine('files',fs);m.settle();m.event(A)
    assert m.pending_app is None and m.regs[9]==4
    assert fs.read_file('large.asm')==data


def test_assembly_reports_explicit_line_code_and_does_not_overwrite_other_file_type():
    m=editor_file('hello',True);m.type('HLT\n')
    m.fs.create_file('hello.BIN',b'not an executable',FileType.TXT)
    action(m,4)
    assert m.regs[8]==8 and m.word((EDIT_CTX+32))==11
    assert m.fs.read_file('hello.BIN')==b'not an executable'
    rendered=[data for op,args,data in m.draws if op==12]
    assert b'LINE 00000  CODE 0B' in rendered
    m.event(B);m.event(B);m.type(';');m.event(A)
    assert m.fs.read_file('hello.ASM')==b'HLT\n;'


@pytest.mark.parametrize('source_name,binary_name',[('program','program.BIN'),('self.BIN',None)])
def test_assembly_handles_source_without_extension_and_rejects_source_binary_collision(source_name,binary_name):
    fs=ShamaFS();source=b'LDI r1 123\nHLT\n';fs.create_file(source_name,source,FileType.ASM)
    m=FirmwareMachine('files',fs);m.settle();m.event(A)
    m.load_app('editor');m.settle();action(m,4)
    assert fs.read_file(source_name)==source
    if binary_name:
        assert fs.read_file(binary_name)==assemble(source.decode()).to_bytes()
    else:
        assert m.regs[8]==8 and m.word((EDIT_CTX+32))==11
        m.event(B);m.event(B);m.type(';');m.event(A)
        assert fs.read_file(source_name)==b';'+source


def test_files_delete_cancel_and_real_folder_creation():
    fs=ShamaFS();fs.create_file('a.txt',b'intact',FileType.TXT)
    m=FirmwareMachine('files',fs);m.settle();m.event(RIGHT);m.event(A)
    assert fs.read_file('a.txt')==b'intact'
    m.event(1,ord('N'));m.type('docs');m.event(1,13)
    assert fs.stat('docs').file_type==FileType.DIR


def test_explorer_renders_type_and_full_size_metadata():
    fs=ShamaFS();fs.create_file('program.asm',b'NOP\n'*1600,FileType.ASM)
    m=FirmwareMachine('files',fs);m.settle()
    rendered=b' '.join(data for op,args,data in m.draws if op==12)
    assert b'program.asm' in rendered
    assert b'ASM SIZE 00001900' in rendered


def selected_name(machine):
    return machine.cstring(EDIT_NAME) if machine.regs[10] else None


def select_file(machine,name):
    for _ in range(64):
        if selected_name(machine)==name:return
        machine.event(DOWN)
    raise AssertionError(f'could not select {name!r}; selected {selected_name(machine)!r}')


def test_explorer_enters_folders_filters_direct_children_and_returns_to_parent():
    fs=ShamaFS();fs.create_file('a.txt',b'root',FileType.TXT)
    fs.create_file('docs',file_type=FileType.DIR)
    fs.create_file('docs/child.asm',b'HLT\n',FileType.ASM)
    fs.create_file('docs/sub',file_type=FileType.DIR)
    fs.create_file('docs/sub/nested.txt',b'nested',FileType.TXT)
    fs.create_file('z.txt',b'last root entry',FileType.TXT)
    m=FirmwareMachine('files',fs);m.settle()
    assert selected_name(m)=='a.txt'
    m.event(DOWN);assert selected_name(m)=='docs'
    m.event(DOWN);assert selected_name(m)=='z.txt'  # descendants are hidden at root
    m.event(UP);m.event(A)
    assert selected_name(m)=='docs/child.asm'
    assert m.word((EDIT_CTX+40))==len('docs/')
    m.event(DOWN);assert selected_name(m)=='docs/sub'
    m.event(A);assert selected_name(m)=='docs/sub/nested.txt'
    m.event(B);assert selected_name(m)=='docs/child.asm'
    m.event(B);assert selected_name(m)=='a.txt'
    m.event(B);assert m.pending_app==0


def test_explorer_initial_search_finds_current_directory_children_case_insensitively():
    fs=ShamaFS();fs.create_file('a.txt',b'root',FileType.TXT)
    fs.create_file('docs',file_type=FileType.DIR)
    fs.create_file('docs/X.txt',b'nested',FileType.TXT)
    fs.create_file('X.TXT',b'root X',FileType.TXT)
    m=FirmwareMachine('files',fs);m.settle();m.event(1,ord('x'))
    assert selected_name(m)=='X.TXT'
    m.event(1,ord('D'));m.event(A);m.event(1,ord('x'))
    assert selected_name(m)=='docs/X.txt'
    m.event(1,ord('Z'));assert selected_name(m)=='docs/X.txt'


def test_explorer_creates_and_renames_relative_names_inside_folder():
    fs=ShamaFS();fs.create_file('docs',file_type=FileType.DIR)
    fs.create_file('docs/old.txt',b'keep exact bytes',FileType.TXT)
    m=FirmwareMachine('files',fs);m.settle();m.event(A)
    m.event(1,ord('n'));m.type('new');m.event(1,13)
    assert fs.stat('docs/new').file_type==FileType.DIR and not fs.exists('new')
    select_file(m,'docs/old.txt')
    m.event(1,ord('r'));m.type('renamed.txt');m.event(1,13)
    assert fs.read_file('docs/renamed.txt')==b'keep exact bytes'
    assert not fs.exists('docs/old.txt')
    m.event(B);assert selected_name(m)=='docs'
    m.event(RIGHT);m.event(RIGHT);m.event(A)
    assert m.regs[9]==4  # nonempty folder cannot be deleted
    assert fs.read_file('docs/renamed.txt')==b'keep exact bytes'


def test_explorer_text_view_respects_lines_and_scrolls_without_skipping_short_lines():
    fs=ShamaFS();fs.create_file('readme.txt',b'x'*46+b'\r'+b'x'*14+b'\nsecond\n\nthird\nfourth\nfifth\nsixth\nseventh\neighth\n',FileType.TXT)
    m=FirmwareMachine('files',fs);m.settle();m.draws.clear();m.event(A)
    rows=[data for op,args,data in m.draws if op==12 and args[3]>=60]
    assert rows[:3]==[b'x'*48,b'x'*12,b'second']
    m.event(DOWN);assert m.regs[7]==49
    m.draws.clear();m.event(DOWN)
    assert m.regs[7]==62
    rows=[data for op,args,data in m.draws if op==12 and args[3]>=60]
    assert rows[0]==b'second' and b'eighth' in rows
    m.event(DOWN);assert m.regs[7]==69
    m.event(DOWN);assert m.regs[7]==70
    m.event(UP);assert m.regs[7]==69
    m.event(UP);assert m.regs[7]==62
    m.event(UP);assert m.regs[7]==49
    m.event(UP);assert m.regs[7]==0


def test_settings_survive_power_cycle_and_paint_restores_cursor_style():
    settings=FirmwareMachine('settings');settings.settle()
    settings.event(DOWN);settings.event(A)  # cross -> point, keep enabled
    data=settings.fs.read_file('settings.cfg')
    assert int.from_bytes(data[4:8],'little')==3
    restored=ShamaFS.deserialize(settings.fs.serialize())
    again=FirmwareMachine('settings',restored);again.settle()
    assert again.regs[11]==3
    paint=FirmwareMachine('paint',restored);paint.settle()
    cursors=[args for op,args,data in paint.draws if op==0x12]
    assert cursors[-1][:3]==[160,90,3]
    before=len(paint.draws);paint.event(RIGHT)
    changed=paint.draws[before:]
    assert [args for op,args,data in changed if op==0x12][-1][:3]==[161,90,3]
    assert not any(op in (1,2,3,4,0x13,0x14) for op,args,data in changed)
    paint.event(A)
    ops=[op for op,args,data in paint.draws]
    assert ops[-5:]==[0x13,2,0x14,0x12,0x15]


@pytest.mark.parametrize('record', [
    (0x53434647).to_bytes(4,'little'),
    b''.join(word.to_bytes(4,'little') for word in (0x53434647,0,1)),
    b''.join(word.to_bytes(4,'little') for word in (0x53434647,0,2,0)),
])
def test_paint_and_settings_validate_complete_versioned_cursor_records(record):
    fs=ShamaFS();fs.create_file('settings.cfg',record,FileType.CFG)
    paint=FirmwareMachine('paint',fs);paint.settle()
    cursors=[args for op,args,data in paint.draws if op==0x12]
    assert cursors[-1][:3]==[160,90,1]  # Invalid settings retain the usable default.
    assert fs.read_file('settings.cfg')==record  # Paint is only a reader.
    settings=FirmwareMachine('settings',fs);settings.settle()
    assert settings.regs[11]==1
    assert fs.read_file('settings.cfg')==b''.join(
        word.to_bytes(4,'little') for word in (0x53434647,1,1,0)
    )


@pytest.mark.parametrize(('command','app'), [('ls',2),('edit',1),('mem',4),('miner',3),('paint',7),('calc',6)])
def test_terminal_matches_complete_case_insensitive_commands(command,app):
    m=FirmwareMachine('terminal');m.settle();m.type(command);m.event(1,13)
    assert m.pending_app==app


@pytest.mark.parametrize('command',['L','LST','EDITOR','MINERAL','FLASHLIGHT','RAM','RUNX'])
def test_terminal_rejects_unknown_commands_instead_of_matching_prefixes(command):
    m=FirmwareMachine('terminal');m.settle();m.type(command);m.event(1,13)
    assert m.pending_app is None
    assert m.views[-1][1][0]==1


def long_source_editor(source, *, existing_binary=b'last good'):
    fs = ShamaFS()
    fs.create_file('long.asm', source, FileType.ASM)
    fs.create_file('long.BIN', existing_binary, FileType.BIN)
    machine = FirmwareMachine('files', fs)
    machine.settle()
    select_file(machine, 'long.asm')
    machine.event(A)
    fs.close_owner(2)
    machine.load_app('editor')
    machine.settle()
    return machine


def test_long_dirty_source_uses_relocated_extent_and_protects_adjacent_heap():
    # The committed source moves on write. Fill its last byte with a real edit,
    # then check the compiler did not scan the stale pre-save extent.
    source = b';' + b'x' * 65528 + b'\nHLT\n'
    machine = long_source_editor(source)
    old_block = machine.fs.stat('long.asm').start_block
    machine.regs[15] = len(source)
    machine.type(';')
    assert machine.regs[7] == 65535
    machine.memory[RUN_STAGING:] = b'\xa5' * (RAM_BYTES - RUN_STAGING)
    action(machine, 4)
    assert machine.regs[8] == 3 and machine.word(EDIT_CTX+20) == 0
    new_block = machine.fs.stat('long.asm').start_block
    assert old_block != new_block
    assert machine.assembly_requests[-1][0] == FLASH + new_block * machine.fs.block_size
    assert machine.fs.read_file('long.BIN') == assemble('HLT').to_bytes()
    assert machine.fs.read_file('long.asm') == bytes(machine.memory[EDIT_BUF:EDIT_BUF+65535]) == source + b';'
    assert machine.memory[RUN_STAGING:] == b'\xa5' * (RAM_BYTES - RUN_STAGING)


@pytest.mark.parametrize('dirty', [True, False])
def test_long_source_flash_pressure_preserves_previous_binary_and_every_edit(dirty):
    source = b';' + b'x' * 65525 + b'\nHLT\n'
    machine = long_source_editor(source)
    if dirty:
        machine.regs[15] = len(source)
        machine.type(';')
    before = bytes(machine.memory[EDIT_BUF:EDIT_BUF+machine.regs[7]])
    fs = machine.fs
    fs.create_file('fill', bytes(fs.write_limit_bytes - fs.used_bytes))
    assert fs.write_protected
    action(machine, 4)
    assert machine.regs[8] == 8 and machine.word(EDIT_CTX+32) != 0
    assert fs.read_file('long.asm') == source and fs.read_file('long.BIN') == b'last good'
    assert bytes(machine.memory[EDIT_BUF:EDIT_BUF+machine.regs[7]]) == before
    assert machine.word(EDIT_CTX+20) == int(dirty)
    # If source save failed, the assembler never saw the stale extent. If the
    # output save failed, the successfully assembled prefix was restored.
    assert bool(machine.assembly_requests) == (not dirty)
    machine.event(B)
    machine.event(B)
    assert machine.regs[8] == 3


def test_failed_second_assembly_pass_restores_entire_possible_output_span():
    source = (b';' + bytes(range(32, 127)) * 690 + b'\nHLT\n')[:65535]
    machine = long_source_editor(source)
    from shamaos.isa import SYSCALLS
    original_syscall = machine.syscall

    def fail_after_partial_output(sid):
        if sid == SYSCALLS['SYS_ASSEMBLE']:
            src, length, dst, capacity = machine.regs[1:5]
            assert src >= FLASH and length == len(source) and dst == EDIT_BUF
            machine.memory[dst:dst+capacity] = b'\xab' * capacity
            machine.regs[1:3] = [0, 0x206]
        else:
            original_syscall(sid)

    machine.syscall = fail_after_partial_output
    action(machine, 4)
    assert machine.word(EDIT_CTX+32) == 0x206
    assert bytes(machine.memory[EDIT_BUF:EDIT_BUF+len(source)]) == source
    assert machine.fs.read_file('long.BIN') == b'last good'


def test_files_views_final_byte_of_max_document_without_writing_any_source_ram():
    contents = b'x' * 65532 + b'\nZ!'
    fs = ShamaFS()
    fs.create_file('full.txt', contents, FileType.TXT)
    machine = FirmwareMachine('files', fs)
    sentinel = b'\xcc' * 65536
    machine.memory[EDIT_BUF:EDIT_BUF+65536] = sentinel
    machine.settle()
    machine.event(A)
    machine.regs[7] = 65532
    machine.event(DOWN)
    assert machine.regs[7] == 65533
    assert any(data == b'Z!' for _, _, data in machine.draws)
    assert bytes(machine.memory[EDIT_BUF:EDIT_BUF+65536]) == sentinel
    machine.event(LEFT)
    assert machine.pending_app == 1 and bytes(machine.memory[EDIT_BUF:EDIT_BUF+65536]) == sentinel
    fs.close_owner(2)
    machine.load_app('editor')
    machine.settle()
    assert bytes(machine.memory[EDIT_BUF:EDIT_BUF+65535]) == contents
    assert machine.memory[EDIT_BUF+65535] == 0xcc


@pytest.mark.parametrize('length', [4, 4096, 4100, 8192, 8196, 16380])
def test_files_launches_from_committed_flash_without_staging(length):
    from shamaos.isa import SYSCALLS
    binary = b'abcd' * (length // 4)
    fs = ShamaFS()
    fs.create_file('run.bin', binary, FileType.BIN)
    machine = FirmwareMachine('files', fs)
    reads, runs = [], []
    previous = machine.syscall

    def trace(sid):
        if sid == SYSCALLS['SYS_FILE_READ']:
            reads.append(tuple(machine.regs[2:4]))
        if sid == SYSCALLS['SYS_RUN_BUFFER']:
            runs.append(tuple(machine.regs[1:3]))
        previous(sid)

    machine.syscall = trace
    machine.settle()
    machine.event(A)
    assert reads == []
    assert runs == [(FLASH + fs.stat('run.bin').start_block * fs.block_size, length)]
    if length <= 8192:
        assert machine.pending_binary == binary
    else:
        assert machine.pending_app == 0 and machine.pending_binary is None


@pytest.mark.parametrize('binary', [b'', b'abc'])
def test_files_reports_invalid_binary_and_returns_to_directory(binary):
    fs = ShamaFS()
    fs.create_file('broken.bin', binary, FileType.BIN)
    machine = FirmwareMachine('files', fs)
    machine.settle()
    machine.event(A)
    assert machine.regs[9] == 4 and machine.pending_binary is None
    machine.event(B)
    assert machine.regs[9] == 0 and machine.cstring(EDIT_NAME) == 'broken.bin'


def test_files_revalidates_changed_extent_before_launch():
    fs = ShamaFS()
    fs.create_file('moved.bin', b'old!', FileType.BIN)
    machine = FirmwareMachine('files', fs)
    machine.settle()
    # Move the file by COW while the directory still displays the old extent.
    old = fs.stat('moved.bin').start_block
    fs.write_file('moved.bin', b'new!')
    assert fs.stat('moved.bin').start_block != old
    machine.event(A)
    assert machine.regs[9] == 4 and machine.pending_binary is None
    machine.event(B)
    machine.event(A)
    assert machine.pending_binary == b'new!'


def test_files_keeps_directory_on_corrupt_extent_stat():
    from shamaos.isa import SYSCALLS

    fs = ShamaFS()
    fs.create_file('bad.bin', b'good', FileType.BIN)
    machine = FirmwareMachine('files', fs)
    machine.settle()
    previous = machine.syscall

    def fail_stat(sid):
        if sid == SYSCALLS['SYS_FILE_STAT']:
            # The real filesystem uses E_IO when the table extent fails validation.
            machine.regs[1:3] = [0xfffffffb, 0xffffffff]
        else:
            assert sid != SYSCALLS['SYS_RUN_BUFFER']
            previous(sid)

    machine.syscall = fail_stat
    machine.event(A)
    assert machine.pending_binary is None and machine.regs[9] == 4
    machine.event(B)
    assert machine.regs[9] == 0


@pytest.mark.parametrize('file_type,view_first', [(FileType.ASM, False), (FileType.TXT, False), (FileType.TXT, True)])
def test_files_edit_rechecks_selected_size_before_handoff(file_type, view_first):
    fs = ShamaFS()
    fs.create_file('notes', b'old', file_type)
    machine = FirmwareMachine('files', fs)
    machine.settle()
    if view_first:
        machine.event(A)
    updated = b'newly saved full document'
    fs.write_file('notes', updated)
    machine.event(A if file_type == FileType.ASM else LEFT)
    assert machine.pending_app is None and machine.regs[9] == 4
    machine.event(B)
    machine.event(LEFT)
    assert machine.pending_app == 1
    machine.load_app('editor')
    machine.settle()
    machine.type('!')
    machine.event(A)
    assert fs.read_file('notes') == b'!' + updated


@pytest.mark.parametrize('original', [b'old', b'a' * 65535], ids=['short-file', 'full-editor-buffer'])
def test_editor_detects_growth_after_handle_transfer_before_read(original):
    fs = ShamaFS()
    fs.create_file('notes', original, FileType.TXT)
    machine = FirmwareMachine('files', fs)
    machine.settle()
    machine.event(LEFT)
    assert machine.pending_app == 1
    updated = b'a' * 65536
    fs.write_file('notes', updated)
    machine.load_app('editor')
    machine.memory[EDIT_BUF + 65536] = 0xa5
    machine.settle()
    assert machine.regs[8] == 8 and machine.word(EDIT_CTX) == 0
    assert machine.word(EDIT_CTX+8) == 0 and fs.read_file('notes') == updated
    assert machine.memory[EDIT_BUF + 65536] == 0xa5


def test_files_failed_transfer_leaves_handoff_unpublished_and_can_retry(monkeypatch):
    fs = ShamaFS()
    fs.create_file('notes', b'saved', FileType.TXT)
    machine = FirmwareMachine('files', fs)
    machine.settle()

    def fail_transfer(*args, **kwargs):
        raise OSError('injected transfer failure')

    with monkeypatch.context() as patch:
        patch.setattr(fs, 'transfer_handle', fail_transfer)
        machine.event(LEFT)
    assert machine.pending_app is None and machine.regs[9] == 4
    assert machine.word(EDIT_CTX + 12) == 0
    machine.event(B)
    machine.event(LEFT)
    assert machine.pending_app == 1
    machine.load_app('editor')
    machine.settle()
    assert machine.regs[8] == 3 and machine.memory[EDIT_BUF:EDIT_BUF + 5] == b'saved'


def test_files_viewer_edit_rechecks_the_displayed_path():
    fs = ShamaFS()
    fs.create_file('first', b'unchanged', FileType.TXT)
    machine = FirmwareMachine('files', fs)
    machine.settle()
    machine.event(A)
    fs.rename('first', 'other')
    machine.event(LEFT)
    assert machine.pending_app is None and machine.regs[9] == 4
    machine.event(B)
    assert selected_name(machine) == 'other' and fs.read_file('other') == b'unchanged'


@pytest.mark.parametrize('operation', ['rename', 'delete'])
def test_files_keeps_changed_file_when_confirming_a_stale_selection(operation):
    fs = ShamaFS()
    fs.create_file('notes', b'old', FileType.TXT)
    machine = FirmwareMachine('files', fs)
    machine.settle()
    if operation == 'rename':
        machine.event(1, ord('r'))
        machine.type('new')
    else:
        machine.event(RIGHT)
        machine.event(RIGHT)
    fs.write_file('notes', b'updated')
    if operation == 'rename':
        machine.event(1, 13)
    else:
        machine.event(A)
    assert machine.regs[9] == 4
    assert fs.read_file('notes') == b'updated' and not fs.exists('new')
