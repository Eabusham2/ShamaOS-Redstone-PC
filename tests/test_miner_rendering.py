"""Check the shipped renderer against the visible Miner record contract.

The expected text is built from record values, independently of the firmware's
row loops, register allocation and hexadecimal helpers.
"""
from pathlib import Path

import pytest

from shamaos.assembler import assemble
from shamaos.isa import SYSCALLS
from shamaos.memory_map import MINER_BASE, MINER_RECORD, MINER_WORKSPACE_BYTES
from test_miner_firmware import MinerMachine


ROOT = Path(__file__).resolve().parents[1]
BASE = MINER_RECORD
HISTORY = BASE + 256
CONFIG = BASE + 384


def record(seed, valid):
    """Distinct high and low words expose truncation and wrong-base reads."""
    data = bytearray((i * 157 + seed) & 255 for i in range(128))
    for offset in (8, 12, 16, 20, 24, 28, 32, 36, 40, 112, 116, 120, 124):
        value = (0xF1234567 ^ (seed << 19) ^ (offset * 0x1020301)) & 0xFFFFFFFF
        data[offset:offset + 4] = value.to_bytes(4, "little")
    data[48:80] = bytes(range(32))
    data[80:112] = bytes(range(32)) if valid else bytes(32)
    return bytes(data)


def expected_record_rows(selected, live):
    word = lambda data, offset: int.from_bytes(data[offset:offset + 4], "little")
    hexword = lambda offset: f"{word(selected, offset):08X}"
    liveword = lambda offset: f"{word(live, offset):08X}"
    elapsed = word(live, 232) | (word(live, 248) << 32)
    rate = f"R1H/{elapsed:016X}P" if elapsed else "R-"
    valid = int(selected[48:80] <= selected[80:112])
    return [
        (44, f"G{hexword(8)} N{hexword(12)} A{hexword(20)}{hexword(16)}"),
        (56, "H " + selected[48:64].hex().upper()),
        (68, "H " + selected[64:80].hex().upper()),
        (80, "T " + selected[80:96].hex().upper()),
        (92, "T " + selected[96:112].hex().upper()),
        (104, f"S{hexword(24)} M{hexword(28)} D{hexword(40)} V{valid:08X}"),
        (116, f"N{hexword(112)} S{hexword(116)} {rate:<21} C{liveword(236)}"),
        (128, f"E{liveword(240)} X{liveword(244)} T{hexword(124)}{hexword(120)}"),
    ]


@pytest.mark.parametrize("view", ["live", "history", "empty", "target", "header"])
@pytest.mark.parametrize("elapsed,high", [(0, 0), (113, 0), (0xFFFFFFFF, 0x80000000)])
@pytest.mark.parametrize("valid", [False, True])
def test_miner_preserves_every_displayed_digit_and_row(view, elapsed, high, valid):
    source = (ROOT / "src/shamaos/firmware/miner.asm").read_text()
    result = assemble(source)
    machine = MinerMachine()
    machine.load_program([*result.words, *assemble("HLT").words])
    machine.pc = result.labels[".DRAW"]
    machine.call_stack.append(len(result.words))
    machine.regs[15] = BASE
    machine.memory[BASE:BASE + 128] = record(7, valid)
    machine.memory[HISTORY:HISTORY + 128] = record(41, not valid)
    staged = bytes((i * 41 + 29) & 255 for i in range(80))
    machine.memory[CONFIG:CONFIG + 80] = staged
    values = {
        208: {"target": 1, "header": 2}.get(view, 0),
        212: 0xA1234567,
        216: 0xFF,
        220: {"history": 1, "empty": 2}.get(view, 0),
        232: elapsed,
        236: 0x12345678,
        240: 0xFFFF0102,
        244: 0xF2345678,
        248: high,
    }
    for offset, value in values.items():
        machine.memory[BASE + offset:BASE + offset + 4] = value.to_bytes(4, "little")
    before = bytes(machine.memory[MINER_BASE:MINER_BASE + MINER_WORKSPACE_BYTES])
    machine.gpu[0x435:0x500] = b"\xA5" * 203

    if view == "empty":
        expected = [(64, "EMPTY 000000FF")]
    elif view in ("target", "header"):
        expected = [(48, f"E{values[208]:08X} A1234567")]
        expected += [(64 + 16 * row, staged[row * 20:row * 20 + 20].hex().upper()) for row in range(4)]
    else:
        ptr = HISTORY if view == "history" else BASE
        expected = expected_record_rows(bytes(machine.memory[ptr:ptr + 128]), bytes(machine.memory[BASE:BASE + 256]))

    for _ in range(20000):
        if machine.halted:
            break
        machine.step()
    assert machine.halted
    actual = [(args[3], text.decode("ascii")) for op, args, text in machine.draws if op == 12]
    assert actual == expected
    assert all(args[:3] == [0, len(text), 4] for op, args, text in machine.draws if op == 12)
    assert [op for op, _, _ in machine.draws if op != 22] == [19] + [12] * len(expected) + [20]
    assert machine.gpu[0x435:0x500] == b"\xA5" * 203
    assert bytes(machine.memory[MINER_BASE:MINER_BASE + MINER_WORKSPACE_BYTES]) == before
    assert machine.regs[15] == BASE


def test_failed_save_keeps_complete_result_and_successful_retry_clears_error():
    class FailedSaveMachine(MinerMachine):
        fail_saves = False

        def syscall(self, sid):
            if sid == SYSCALLS["SYS_MINER_SAVE_STATE"] and self.fail_saves:
                self.regs[1] = self.regs[2] = 0xFFFFFFFF
                return
            super().syscall(sid)

    machine = FailedSaveMachine()
    machine.settle()
    machine.type("T" + "ff" * 32 + "\n")
    saved_before = machine.fs.read_file("miner-state.cfg")
    machine.fail_saves = True
    machine.event(0x14)
    assert machine.word(BASE + 240) == 0xFFFFFFFF
    assert machine.word(BASE + 16) == 1
    assert machine.word(BASE + 24) == 2
    assert machine.fs.read_file("miner-state.cfg") == saved_before
    complete_result = bytes(machine.memory[BASE:BASE + 128])
    assert machine.fs.read_file("miner-history.log")[:128] == complete_result
    assert any(text.startswith(b"EFFFFFFFF") for op, _, text in machine.draws if op == 12)
    machine.fail_saves = False
    machine.event(0x15)
    assert machine.word(BASE + 240) == 0
    assert machine.word(BASE + 16) == 1
    assert machine.fs.read_file("miner-state.cfg")[48:112] == complete_result[48:112]


def test_scaled_rate_uses_both_words_and_excludes_navigation_time():
    from firmware_machine import FirmwareMachine

    class DividedMiner(MinerMachine):
        def step(self):
            # A conservative one core edge per instruction. Preserve bit 17
            # midpoint sampling and cross the 32-bit raw-counter boundary.
            self.time_counter = (self.cycle_counter << 18) | (1 << 17)
            FirmwareMachine.step(self)

    machine = DividedMiner()
    machine.settle()
    machine.type("T" + "00" * 32 + "\n")
    machine.stop_after = 1
    machine.event(0x14)
    periods = machine.word(BASE+232) | machine.word(BASE+248) << 32
    assert periods > 1_000_000
    assert int.from_bytes(machine.fs.read_file("miner-state.cfg")[120:128], "little") == periods
    assert any(f"R1H/{periods:016X}P".encode() in data for _, _, data in machine.draws)
    machine.draws.clear()
    machine.type("M")
    machine.stop_after = 2
    machine.event(0x14)
    elapsed = int.from_bytes(machine.fs.read_file("miner-state.cfg")[120:128], "little")
    last = elapsed - periods
    assert last > periods
    assert any(f"R1H/{last:016X}P".encode() in data for _, _, data in machine.draws)
    machine.event(0x10)
    assert machine.word(BASE+232) == machine.word(BASE+248) == 0
    assert b"R-" in [data for _, _, data in machine.draws if data.startswith(b"N")][-1]


def _draw_reference(gpu, draws):
    """Replay the firmware's actual queued commands, including transparent text."""
    from shamaos.gpu import GPUCommand, GPUOp

    for opcode, args, text in draws:
        if opcode == GPUOp.DRAW_TEXT:
            gpu.write_text(text, args[0])
        gpu.execute(GPUCommand(GPUOp(opcode), tuple(args)))
        assert not gpu.error


def _expected_lamps(lines):
    from shamaos.gpu import GPUCommand, GPUOp, GPUReference

    reference = GPUReference()
    reference.back.set(4, 6)
    reference.back.set(124, 156)
    for y, text in lines:
        reference.write_text(text.encode("ascii"))
        reference.execute(GPUCommand(GPUOp.DRAW_TEXT, (0, len(text), 4, y)))
    return reference.back.packed()


def _until_input(machine):
    for _ in range(100_000):
        machine.step()
        if machine.pc == machine.labels[".LOOP"] and not machine.events:
            return
    raise AssertionError("Miner did not return to its input loop")


def test_refresh_preserves_alternating_buffers_and_polls_after_each_attempt():
    from shamaos.gpu import GPUReference

    machine = MinerMachine()
    machine.settle()
    machine.type("T" + "00" * 32 + "\n")
    machine.draws.clear()
    machine.views.clear()
    machine.events.append(0x14 << 10)
    _until_input(machine)
    assert machine.word(BASE + 24) == 1
    assert len(machine.views) == 1
    gpu = GPUReference()
    # Existing header and meter pixels stand in for the supervisor view.
    gpu.front.set(4, 6)
    gpu.front.set(124, 156)
    _draw_reference(gpu, machine.draws)
    machine.draws.clear()
    assert gpu.front.packed() == gpu.back.packed()
    for attempt in range(1, 7):
        _until_input(machine)
        assert machine.word(BASE + 16) == attempt and not machine.draws
        assert not machine.word(BASE + 252) & 1
        # An interrupt immediately after an undisplayed attempt must still
        # find a coherent header, next nonce, digest and target.
        assert machine.memory[BASE+128:BASE+208] == machine.memory[MINER_BASE:MINER_BASE+80]
        assert machine.memory[BASE+48:BASE+112] == machine.memory[MINER_BASE+80:MINER_BASE+144]
        if attempt % 2:
            continue
        # Simulate a long computation, including a low-word counter rollover.
        if attempt == 2:
            machine.regs[7] = 0xFFFF_F000
            machine.cycle_counter = (1 << 32) + 262144
        else:
            machine.cycle_counter += 262144
        _until_input(machine)
        assert machine.word(BASE + 16) == attempt
        assert len(machine.views) == 1
        ops = [op for op, _, _ in machine.draws]
        # Copy only the affected rows in the background. The CPU must
        # never wait for a live-frame fence or clear either whole plane.
        assert ops[-2:] == [20,19] and ops.count(19) == 1
        assert not set(ops) & {1,22}
        expected = [(64,44),(4,56),(4,68)]
        if attempt == 2:
            expected.extend([(184,104),(4,116)])
        expected.append((124,128))
        assert [(args[2],args[3]) for op,args,_ in machine.draws if op==12] == expected
        # Direct text access stalls until the queue drains. A valid
        # submission therefore finishes all staging before any commands.
        for op,args,text in machine.draws:
            if op == 12:
                offset = 0x400+args[0]
                assert bytes(machine.gpu[offset:offset+args[1]]) == text
        assert all(not args[0] % 32 and not args[2] % 32 for op, args, _ in machine.draws if op == 8)
        _draw_reference(gpu, machine.draws)
        machine.draws.clear()
        live = bytes(machine.memory[BASE:BASE+256])
        assert gpu.display.packed() == _expected_lamps(expected_record_rows(live, live))
        assert gpu.presented_rows == len(expected)*7
        assert gpu.front.packed() == gpu.back.packed()
    # A Stop arriving just as a refresh becomes due wins before rendering.
    machine.cycle_counter += 262144
    machine.event(0x15)
    assert machine.word(BASE+24) == 0 and machine.word(BASE+16) == 6
    assert not any(op == 8 for op, _, _ in machine.draws)
    assert machine.fs.read_file("miner-history.log")[:128] == machine.memory[BASE:BASE+128]


def test_header_edit_changes_only_counter_and_selected_hex_row():
    from shamaos.gpu import GPUReference

    machine = MinerMachine()
    machine.settle()
    machine.draws.clear()
    machine.type("H")
    gpu = GPUReference()
    gpu.front.set(4, 6)
    gpu.front.set(124, 156)
    _draw_reference(gpu, machine.draws)
    machine.views.clear()
    for i in range(160):
        machine.draws.clear()
        machine.type("F1a5"[i % 4])
        assert not machine.views
        assert [args[3] for op, args, _ in machine.draws if op == 12] == [48, 64 + i//40 * 16]
        _draw_reference(gpu, machine.draws)
        if i in (0, 39, 40, 79, 80, 119, 120, 159):
            staged = bytes(machine.memory[CONFIG:CONFIG + 80]).hex().upper()
            lines = [(48, f"E00000002 {i+1:08X}")]
            lines.extend((64 + row*16, staged[row*40:row*40+40]) for row in range(4))
            assert gpu.display.packed() == _expected_lamps(lines)
    machine.draws.clear()
    machine.event(1, 8)
    assert [args[3] for op, args, _ in machine.draws if op == 12] == [48]


def test_running_refresh_never_touches_pending_gpu_text_or_loses_a_stop():
    machine = MinerMachine()
    machine.settle()
    machine.type("T"+"00"*32+"\n")
    machine.events.append(0x14<<10)
    _until_input(machine)
    _until_input(machine)
    machine.draws.clear()
    before = bytes(machine.gpu[0x400:0x500])
    # An active raster and an idle engine with a nonempty queue both
    # retain ownership, even beyond the refresh deadline.
    for count, status in enumerate([1, 0x1000, 16, 0x1ff1], 2):
        machine.gpu[:4] = status.to_bytes(4,"little")
        machine.cycle_counter += 262144
        _until_input(machine)
        assert machine.word(BASE+16)==count and not machine.draws
        assert bytes(machine.gpu[0x400:0x500])==before
    machine.gpu[:4] = bytes(4)
    _until_input(machine)
    assert machine.word(BASE+16)==5 and machine.draws[-1][0]==19
    assert not any(op==22 for op,args,data in machine.draws)
    pending = bytes(machine.gpu[0x400:0x500])
    machine.draws.clear()
    machine.gpu[:4] = (1).to_bytes(4,"little")
    _until_input(machine)
    assert machine.word(BASE+16)==6 and not machine.draws
    assert bytes(machine.gpu[0x400:0x500])==pending
    machine.gpu[:4] = bytes(4)
    machine.event(0x15)
    assert machine.fs.read_file("miner-history.log")[:128]==machine.memory[BASE:BASE+128]


def test_live_refresh_submits_immutable_slots_and_repaints_changed_rate_only():
    from shamaos.gpu import GPUReference
    m = MinerMachine()
    m.settle()
    m.type("T"+"00"*32+"\n")
    m.draws.clear()
    m.events.append(0x14<<10)
    _until_input(m)
    gpu = GPUReference()
    gpu.front.set(4,6)
    gpu.front.set(124,156)
    _draw_reference(gpu,m.draws)
    m.draws.clear()

    for i,period in enumerate((0x100000022,0x100000022,0x200000022,0,0x33)):
        _until_input(m)
        m.memory[BASE+232:BASE+236]=(period & 0xffffffff).to_bytes(4,"little")
        m.memory[BASE+248:BASE+252]=(period >> 32).to_bytes(4,"little")
        m.cycle_counter += 262144
        _until_input(m)
        rows = [a[3] for op,a,_ in m.draws if op==12]
        assert (104 in rows)==(i==0)
        assert (116 in rows)==(i!=1)
        _draw_reference(gpu,m.draws)
        live=bytes(m.memory[BASE:BASE+256])
        assert gpu.display.packed()==_expected_lamps(expected_record_rows(live,live))
        m.draws.clear()
