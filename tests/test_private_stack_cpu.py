"""Exercise both 256-word private banks against the array CPU and ISA model."""
from pathlib import Path
import shutil
import subprocess

import pytest

from shamaos.assembler import assemble
from shamaos.isa import decode_header
from shamaos.simulator import CPUReference


RTL = Path(__file__).resolve().parents[1] / 'rtl'
RESULTS = 0x6000
FAULTS = {'call stack overflow': 3, 'call stack underflow': 4,
          'data stack overflow': 5, 'data stack underflow': 6}


@pytest.fixture(scope='module')
def private_cpu(tmp_path_factory):
    if not shutil.which('iverilog') or not shutil.which('vvp'):
        pytest.skip('private CPU stack tests require Icarus Verilog')
    directory = tmp_path_factory.mktemp('private-stack')
    # Compile the unchanged default implementation beside the private variant.
    # The explicit top elaborates two CPUs and two banks, never the SoC.
    baseline = directory / 'array_cpu.sv'
    baseline.write_text((RTL / 'shama_cpu.sv').read_text().replace(
        'module shama_cpu (', 'module shama_cpu_reference (', 1))
    binary = directory / 'private.vvp'
    build = subprocess.run([
        'iverilog', '-g2012', '-I', RTL, '-s', 'tb_private_stack_cpu', '-o', binary,
        RTL / 'sha256_compress.sv', RTL / 'sha256_fixed64.sv', RTL / 'bitcoin_dsha256.sv',
        baseline, RTL / 'shama_private_stacks.svh', RTL / 'tb_private_stack_cpu.sv',
    ], capture_output=True, text=True, timeout=30)
    assert build.returncode == 0, build.stdout + build.stderr
    return binary


def reference(program, interrupt, data_bank, at_pulse):
    cpu = CPUReference()
    cpu.load_program(program.words)
    interrupted = False
    writes = fault = 0
    for _ in range(10000):
        if cpu.halted:
            break
        before = len(cpu.call_stack) + len(cpu.data_stack)
        try:
            cpu.step()
        except (RuntimeError, OverflowError) as error:
            fault = FAULTS[str(error)]
            # RTL fetches the whole instruction before the faulting EXEC.
            cpu.pc += decode_header(program.words[cpu.pc])[0].words
            break
        if len(cpu.call_stack) + len(cpu.data_stack) > before:
            writes += 1
            if interrupt and not interrupted and len(cpu.data_stack if data_bank else cpu.call_stack) == 2:
                interrupted = True
                # Setup has retired the instruction but not committed the word.
                writes -= int(not at_pulse)
                previous = cpu
                cpu = CPUReference()
                cpu.load_program(program.words)
                cpu.memory[:] = previous.memory
                if interrupt == 1:
                    cpu.pc = program.labels['.RECOVER']
                    cpu.retired_counter = previous.retired_counter
    else:
        pytest.fail('reference program failed to terminate')
    assert interrupted == bool(interrupt)
    return cpu, fault, writes


def execute(binary, tmp_path, source, *, stall=0, hold=0, interrupt=0, data_bank=0,
            at_pulse=0, dump=0):
    program = assemble(source)
    cpu, fault, writes = reference(program, interrupt, data_bank, at_pulse)
    image = tmp_path / 'program.hex'
    image.write_text('@00000000\n' + ''.join(f'{word:08x}\n' for word in program.words))
    output = subprocess.run([
        'vvp', binary, f'+program={image}', f'+stall={stall}', f'+hold={hold}',
        f'+interrupt={interrupt}', f'+data_bank={data_bank}', f'+at_pulse={at_pulse}',
        f"+jump_pc={program.labels.get('.RECOVER', 0)}", f'+dump={dump}',
    ], capture_output=True, text=True, timeout=20)
    assert output.returncode == 0, output.stdout + output.stderr
    lines = output.stdout.splitlines()
    summary = next(line for line in lines if line.startswith('END '))
    (code, pc, retired, calls, data, flags, full, pulses, interrupted, held, waits,
     loads) = map(int, summary.split()[1:])
    assert (code, pc, retired) == (fault, cpu.pc, cpu.retired_counter)
    assert (calls, data) == (len(cpu.call_stack), len(cpu.data_stack))
    assert flags == sum(int(getattr(cpu.flags, flag)) << n
                        for n, flag in enumerate(('z', 'c', 'n', 'v', 'valid')))
    assert [int(line[4:], 16) for line in lines if line.startswith('REG ')] == cpu.regs
    assert [int(line[4:], 16) for line in lines if line.startswith('MEM ')] == [
        cpu.read_memory(RESULTS + 4 * i, 4) for i in range(dump)]
    assert pulses == writes
    assert interrupted == bool(interrupt)
    assert held == (0xff if hold else 0)
    assert bool(waits) == bool(stall)
    return cpu, code, full, loads


@pytest.mark.parametrize('stall', [0, 3])
def test_all_rows_live_together_then_pop_unique_words(private_cpu, tmp_path, stall):
    values = [0xa56f00ff ^ (row * 0x01010101) for row in range(256)]
    lines = [f'LDI r15 {RESULTS}']
    for row, value in enumerate(values):
        call = 'CALLS' if row % 2 else 'CALL'
        leave = 'IRET' if row % 2 else 'RET'
        lines.extend([f'.frame{row} LDI r1 {value}', 'PUSH r1', f'{call} .frame{row+1}',
                      'POP r2', f'STW r15 r2 {4*row}', leave if row else 'HLT'])
    lines.append('.frame256 IRET')
    cpu, fault, full, _ = execute(private_cpu, tmp_path, '\n'.join(lines), stall=stall, dump=256)
    assert full and not fault and not cpu.call_stack and not cpu.data_stack
    assert [cpu.read_memory(RESULTS + 4 * row, 4) for row in range(256)] == values


@pytest.mark.parametrize('stall,hold', [(0, 0), (2, 1)])
def test_back_to_back_writes_reads_and_load_use(private_cpu, tmp_path, stall, hold):
    source = f'''
        LDI r15 {RESULTS}
        LDI r1 0x81234567
        STW r15 r1 0
        LDW r2 r15 0
        PUSH r2
        PUSH r0
        PUSH r15
        POP r3
        POP r4
        POP r5
        PUSH r5
        POP r0
        CALL .first
        STW r15 r5 4
        HLT
    .first CALLS .second
        RET
    .second IRET
    '''
    cpu, fault, _, loads = execute(private_cpu, tmp_path, source, stall=stall, hold=hold, dump=2)
    assert not fault and loads == 1
    assert cpu.regs[2:6] == [0x81234567, RESULTS, 0, 0x81234567]


@pytest.mark.parametrize('source,expected', [
    ('.loop CALL .loop', 3), ('.loop CALLS .loop', 3),
    ('RET', 4), ('IRET', 4), ('PUSH r0\n' * 257, 5), ('POP r2', 6),
], ids=['call-overflow', 'calls-overflow', 'ret-empty', 'iret-empty', 'push-overflow', 'pop-empty'])
def test_stack_faults_do_not_write_or_wrap(private_cpu, tmp_path, source, expected):
    _, code, _, _ = execute(private_cpu, tmp_path, source, stall=1)
    assert code == expected


@pytest.mark.parametrize('interrupt', [1, 2], ids=['external-jump', 'reset'])
@pytest.mark.parametrize('data_bank', [0, 1], ids=['call', 'data'])
@pytest.mark.parametrize('at_pulse', [0, 1], ids=['setup', 'pulse'])
def test_interrupt_stacked_frames_then_reuse_row_zero(
        private_cpu, tmp_path, interrupt, data_bank, at_pulse):
    # A RAM marker sends the reset path to recovery after fetching from PC 0.
    # Both old stacks must be empty even when the interrupted write committed.
    source = f'''
        LDIS r15 {RESULTS}
        LDW r14 r15 0
        CMP r14 r0
        BRS.NE .recover
        LDIS r14 1
        STW r15 r14 0
        LDI r1 0x9876abcd
        PUSH r1
        CALLS .nested
        HLT
    .nested LDI r2 0xdeadbeef
        PUSH r2
        CALL .fail
    .fail HLT
    .recover LDI r12 0xf00d0001
        PUSH r12
        CALLS .fresh
        POP r11
        {'POP r10' if data_bank else 'IRET'}
        HLT
    .fresh LDIS r4 44
        RET
    '''
    cpu, code, _, loads = execute(private_cpu, tmp_path, source, stall=2, interrupt=interrupt,
                                 data_bank=data_bank, at_pulse=at_pulse, dump=1)
    assert code == (6 if data_bank else 4)
    assert cpu.regs[11] == 0xf00d0001 and cpu.regs[4] == 44
    assert loads == (2 if interrupt == 2 else 1)
